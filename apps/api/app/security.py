"""Authentication, JWT, Argon2id hashing, AES-256-GCM encryption, and RBAC dependencies."""

from __future__ import annotations

import hashlib
import os
import time
import uuid
from dataclasses import dataclass

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import ApiSettings
from app.models import User, Workspace, WorkspaceMember

_ph = PasswordHasher()
_bearer = HTTPBearer(auto_error=False)

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "builder": 2,
    "admin": 3,
    "owner": 4,
}


@dataclass(frozen=True)
class AuthUser:
    id: uuid.UUID
    email: str
    display_name: str
    role: str


@dataclass(frozen=True)
class WorkspaceContext:
    user: AuthUser
    workspace_id: uuid.UUID
    workspace_role: str


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, Exception):
        return False


def mint_access_token(
    settings: ApiSettings,
    *,
    user_id: uuid.UUID,
    email: str,
    role: str,
    ttl_seconds: int = 3600,
) -> tuple[str, int]:
    now = int(time.time())
    exp = now + ttl_seconds
    payload = {
        "sub": str(user_id),
        "email": email,
        "role": role,
        "jti": uuid.uuid4().hex,
        "iss": "agentforge-api",
        "aud": "agentforge-web",
        "iat": now,
        "exp": exp,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return token, ttl_seconds


def decode_access_token(settings: ApiSettings, token: str) -> dict:
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=["HS256"],
        audience="agentforge-web",
        issuer="agentforge-api",
        options={"require": ["sub", "exp", "iat", "jti"]},
    )


def _derive_encryption_key(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def encrypt_secret(plaintext: str, key_material: str) -> tuple[bytes, str]:
    """Encrypt BYOK API keys using AES-256-GCM (nonce prepended)."""
    if not key_material:
        raise ValueError("FIELD_ENCRYPTION_KEY is required to store provider API keys.")
    key = _derive_encryption_key(key_material)
    aes = AESGCM(key)
    nonce = os.urandom(12)
    ciphertext = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    return nonce + ciphertext, "aes256gcm-v1"


def decrypt_secret(blob: bytes, key_material: str) -> str:
    key = _derive_encryption_key(key_material)
    aes = AESGCM(key)
    nonce, ciphertext = blob[:12], blob[12:]
    return aes.decrypt(nonce, ciphertext, None).decode("utf-8")


async def get_db(request: Request):
    """FastAPI dependency yielding a transactional async SQLAlchemy session."""
    async with request.app.state.db.session_scope() as session:
        yield session


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_db),
) -> AuthUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization bearer token.",
        )
    settings: ApiSettings = request.app.state.settings
    try:
        claims = decode_access_token(settings, credentials.credentials)
        user_id = uuid.UUID(str(claims["sub"]))
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired token: {exc}",
        ) from exc

    user = (
        await session.execute(
            select(User).where(User.id == user_id, User.deleted_at.is_(None), User.is_active.is_(True))
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found or inactive.",
        )
    return AuthUser(id=user.id, email=user.email, display_name=user.display_name, role=user.role)


def require_workspace_role(min_role: str = "viewer"):
    """Return a dependency validating workspace existence and caller RBAC rank."""
    required_rank = ROLE_RANK[min_role]

    async def _check(
        workspace_id: uuid.UUID,
        user: AuthUser = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ) -> WorkspaceContext:
        ws = (
            await session.execute(
                select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if ws is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found.")

        if user.role == "superadmin":
            return WorkspaceContext(user=user, workspace_id=workspace_id, workspace_role="owner")

        membership = (
            await session.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == workspace_id,
                    WorkspaceMember.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have access to this workspace.",
            )
        if ROLE_RANK.get(membership.role, 0) < required_rank:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Workspace role '{min_role}' or higher is required.",
            )
        return WorkspaceContext(user=user, workspace_id=workspace_id, workspace_role=membership.role)

    return _check
