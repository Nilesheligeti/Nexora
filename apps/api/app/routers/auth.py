"""Authentication, user profile, workspace, and membership RBAC routes."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response
from app.models import User, Workspace, WorkspaceMember
from app.security import (
    AuthUser,
    WorkspaceContext,
    get_current_user,
    get_db,
    hash_password,
    mint_access_token,
    require_workspace_role,
    verify_password,
)

router = APIRouter(prefix="/v1", tags=["auth & workspaces"])


class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=2, max_length=160)
    workspace_name: str | None = Field(default=None, min_length=2, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class WorkspaceCreateRequest(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,98}[a-z0-9]$")
    name: str = Field(min_length=2, max_length=200)
    description: str = ""


class MemberAssignRequest(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    role: Literal["owner", "admin", "builder", "viewer"] = "viewer"


def _slugify(value: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:60] or "workspace"
    return f"{base}-{uuid.uuid4().hex[:6]}"


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, request: Request, session: AsyncSession = Depends(get_db)):
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Valid email address is required.")

    existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    user = User(
        email=email,
        display_name=payload.display_name.strip(),
        password_hash=hash_password(payload.password),
        role="user",
        is_active=True,
    )
    session.add(user)
    await session.flush()

    ws_name = (payload.workspace_name or f"{user.display_name}'s Workspace").strip()
    ws = Workspace(slug=_slugify(ws_name), name=ws_name, description="Default personal workspace")
    session.add(ws)
    await session.flush()

    session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
    await session.flush()

    token, expires_in = mint_access_token(
        request.app.state.settings, user_id=user.id, email=user.email, role=user.role
    )
    return ok_response(
        {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "user": {"id": str(user.id), "email": user.email, "display_name": user.display_name, "role": user.role},
            "default_workspace": {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "role": "owner"},
        }
    )


@router.post("/auth/login")
async def login(payload: LoginRequest, request: Request, session: AsyncSession = Depends(get_db)):
    email = payload.email.strip().lower()
    user = (
        await session.execute(
            select(User).where(User.email == email, User.deleted_at.is_(None), User.is_active.is_(True))
        )
    ).scalar_one_or_none()
    if user is None or not verify_password(user.password_hash, payload.password):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    user.last_login_at = datetime.now(UTC)
    await session.flush()

    rows = (
        await session.execute(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user.id, Workspace.deleted_at.is_(None))
        )
    ).all()
    token, expires_in = mint_access_token(
        request.app.state.settings, user_id=user.id, email=user.email, role=user.role
    )
    return ok_response(
        {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "user": {"id": str(user.id), "email": user.email, "display_name": user.display_name, "role": user.role},
            "workspaces": [
                {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "role": role}
                for ws, role in rows
            ],
        }
    )


@router.get("/auth/me")
async def me(user: AuthUser = Depends(get_current_user), session: AsyncSession = Depends(get_db)):
    rows = (
        await session.execute(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user.id, Workspace.deleted_at.is_(None))
        )
    ).all()
    return ok_response(
        {
            "user": {"id": str(user.id), "email": user.email, "display_name": user.display_name, "role": user.role},
            "workspaces": [
                {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "role": role}
                for ws, role in rows
            ],
        }
    )


@router.post("/workspaces", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    payload: WorkspaceCreateRequest,
    user: AuthUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
):
    exists = (await session.execute(select(Workspace).where(Workspace.slug == payload.slug))).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(status_code=409, detail=f"Workspace slug '{payload.slug}' already exists.")
    ws = Workspace(slug=payload.slug, name=payload.name, description=payload.description)
    session.add(ws)
    await session.flush()
    session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
    await session.flush()
    return ok_response({"id": str(ws.id), "slug": ws.slug, "name": ws.name, "description": ws.description, "role": "owner"})


@router.get("/workspaces")
async def list_workspaces(user: AuthUser = Depends(get_current_user), session: AsyncSession = Depends(get_db)):
    rows = (
        await session.execute(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == user.id, Workspace.deleted_at.is_(None))
            .order_by(Workspace.created_at.desc())
        )
    ).all()
    return ok_response(
        [
            {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "description": ws.description, "role": role}
            for ws, role in rows
        ]
    )


@router.get("/workspaces/{workspace_id}/members")
async def list_members(
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    rows = (
        await session.execute(
            select(User, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == ctx.workspace_id, User.deleted_at.is_(None))
        )
    ).all()
    return ok_response(
        [
            {"user_id": str(u.id), "email": u.email, "display_name": u.display_name, "role": role}
            for u, role in rows
        ]
    )


@router.post("/workspaces/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
async def assign_member(
    payload: MemberAssignRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
    session: AsyncSession = Depends(get_db),
):
    if payload.role == "owner" and ctx.workspace_role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a workspace owner can grant the 'owner' role.",
        )
    target = (
        await session.execute(
            select(User).where(User.email == payload.email.strip().lower(), User.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User with that email does not exist.")
    existing = (
        await session.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == ctx.workspace_id,
                WorkspaceMember.user_id == target.id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.role = payload.role
    else:
        session.add(WorkspaceMember(workspace_id=ctx.workspace_id, user_id=target.id, role=payload.role))
    await session.flush()
    return ok_response({"user_id": str(target.id), "email": target.email, "role": payload.role})
