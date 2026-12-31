"""Persistent approval request store supporting expiration timeouts and atomic one-time decisions."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel


class ApprovalExpiredError(RuntimeError):
    """Raised when attempting to decide an approval request past its expiry."""


class ApprovalConflictError(RuntimeError):
    """Raised when attempting to decide an approval request that is no longer PENDING."""


class ApprovalRecord(BaseModel):
    approval_id: str
    run_id: str
    workspace_id: str
    requested_for_user: str
    tool_name: str
    risk_level: str
    summary: str
    arguments_preview: dict[str, Any]
    status: str  # PENDING | APPROVED | REJECTED | EXPIRED
    decided_by: str | None = None
    reason: str = ""
    created_at: str
    expires_at: str
    decided_at: str | None = None


class ApprovalStore:
    """Durable file-backed HITL approval store with expiration and single-decision enforcement."""

    def __init__(self, persist_path: str | Path = "data/approvals/approvals.json") -> None:
        self.persist_path = Path(persist_path)
        self._items: dict[str, ApprovalRecord] = {}
        self._load()

    def _load(self) -> None:
        if not self.persist_path.exists():
            return
        try:
            raw = json.loads(self.persist_path.read_text(encoding="utf-8"))
            self._items = {k: ApprovalRecord.model_validate(v) for k, v in raw.items()}
        except Exception:
            self._items = {}

    def _save(self) -> None:
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        self.persist_path.write_text(
            json.dumps({k: v.model_dump() for k, v in self._items.items()}, indent=2),
            encoding="utf-8",
        )

    def _expire_stale(self) -> None:
        now = datetime.now(UTC)
        changed = False
        for rec in self._items.values():
            if rec.status == "PENDING" and datetime.fromisoformat(rec.expires_at) <= now:
                rec.status = "EXPIRED"
                changed = True
        if changed:
            self._save()

    def create(
        self,
        *,
        run_id: str,
        workspace_id: str,
        requested_for_user: str,
        tool_name: str,
        risk_level: str,
        summary: str,
        arguments_preview: dict[str, Any],
        ttl_seconds: float = 3600.0,
    ) -> ApprovalRecord:
        now = datetime.now(UTC)
        rec = ApprovalRecord(
            approval_id=f"apr_{uuid.uuid4().hex[:12]}",
            run_id=run_id,
            workspace_id=workspace_id,
            requested_for_user=requested_for_user,
            tool_name=tool_name,
            risk_level=risk_level,
            summary=summary,
            arguments_preview=dict(arguments_preview),
            status="PENDING",
            created_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=ttl_seconds)).isoformat(),
        )
        self._items[rec.approval_id] = rec
        self._save()
        return rec

    def get(self, approval_id: str) -> ApprovalRecord | None:
        self._expire_stale()
        return self._items.get(approval_id)

    def list_requests(self, *, status: str = "PENDING", workspace_id: str | None = None) -> list[ApprovalRecord]:
        self._expire_stale()
        items = list(self._items.values())
        if status.upper() != "ALL":
            items = [i for i in items if i.status == status.upper()]
        if workspace_id is not None:
            items = [i for i in items if i.workspace_id == workspace_id]
        return sorted(items, key=lambda i: i.created_at, reverse=True)

    def decide(
        self,
        approval_id: str,
        *,
        action: str,
        decided_by: str,
        reason: str = "",
    ) -> ApprovalRecord:
        self._expire_stale()
        rec = self._items.get(approval_id)
        if rec is None:
            raise KeyError(f"Approval request '{approval_id}' not found.")
        if rec.status == "EXPIRED":
            raise ApprovalExpiredError(f"Approval request '{approval_id}' has expired.")
        if rec.status != "PENDING":
            raise ApprovalConflictError(f"Approval request '{approval_id}' is already {rec.status}.")

        norm = action.strip().lower()
        if norm not in {"approve", "approved", "reject", "rejected"}:
            raise ValueError("action must be 'approve' or 'reject'.")
        rec.status = "APPROVED" if norm in {"approve", "approved"} else "REJECTED"
        rec.decided_by = decided_by
        rec.reason = reason
        rec.decided_at = datetime.now(UTC).isoformat()
        self._save()
        return rec
