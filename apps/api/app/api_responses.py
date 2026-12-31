"""Standard API response envelope helpers."""

from __future__ import annotations

from typing import Any

from agentforge_common.logging import get_correlation_id


def ok_response(data: Any, *, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "data": data,
        "correlation_id": get_correlation_id(),
    }
    if meta is not None:
        body["meta"] = meta
    return body


def page_response(items: list[Any], *, total: int, limit: int, offset: int) -> dict[str, Any]:
    return ok_response(
        items,
        meta={
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + len(items)) < total,
        },
    )
