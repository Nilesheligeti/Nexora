"""RFC 9457 Problem Details helpers shared across AgentForge HTTP services."""

from __future__ import annotations

from typing import Any

from agentforge_common.logging import get_correlation_id


def problem_response(
    *,
    status: int,
    title: str,
    detail: str,
    error_code: str,
    problem_type: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": problem_type or f"https://agentforge.local/errors/{error_code.lower().replace('_', '-')}",
        "title": title,
        "status": int(status),
        "detail": detail,
        "error_code": error_code,
        "correlation_id": get_correlation_id(),
    }
    if extra:
        body.update(extra)
    return body
