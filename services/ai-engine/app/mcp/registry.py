"""ToolRegistry enforcing permissions, timeouts, structured logging, and HITL approval gates."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from agentforge_common.logging import get_logger

from app.mcp.types import ToolCallResult, ToolDefinition

logger = get_logger("agentforge.mcp.tools")

ToolHandler = Callable[[dict[str, Any], dict[str, Any]], Awaitable[Any]]


class ToolPermissionError(PermissionError):
    """Raised when a caller lacks permission to invoke a tool."""


class ToolRegistry:
    """Central registry for built-in and MCP-discovered tools."""

    def __init__(self) -> None:
        self._defs: dict[str, ToolDefinition] = {}
        self._handlers: dict[str, ToolHandler] = {}

    def register(self, definition: ToolDefinition, handler: ToolHandler, *, replace: bool = True) -> None:
        if not replace and definition.name in self._defs:
            raise ValueError(f"Tool '{definition.name}' is already registered.")
        self._defs[definition.name] = definition
        self._handlers[definition.name] = handler

    def unregister(self, name: str) -> None:
        self._defs.pop(name, None)
        self._handlers.pop(name, None)

    def get_definition(self, name: str) -> ToolDefinition | None:
        defn = self._defs.get(name)
        return defn if defn is not None and defn.enabled else None

    def list_tools(self, *, enabled_only: bool = True) -> list[ToolDefinition]:
        items = list(self._defs.values())
        if enabled_only:
            items = [t for t in items if t.enabled]
        return sorted(items, key=lambda t: t.name)

    def is_allowed(self, tool_name: str, allowed_tools: set[str] | list[str] | None) -> bool:
        defn = self.get_definition(tool_name)
        if defn is None:
            return False
        if allowed_tools is None:
            return True
        return tool_name in set(allowed_tools)

    def requires_approval(self, tool_name: str) -> bool:
        defn = self.get_definition(tool_name)
        if defn is None:
            return False
        return bool(defn.requires_approval or defn.risk_level in {"high", "critical"})

    async def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
        allowed_tools: set[str] | list[str] | None = None,
        approved: bool = False,
        timeout_override: float | None = None,
    ) -> ToolCallResult:
        """Execute a tool strictly enforcing existence, permissions, approval gate, timeout, and logging."""
        defn = self.get_definition(tool_name)
        if defn is None:
            return ToolCallResult(
                ok=False,
                tool_name=tool_name,
                error=f"Tool '{tool_name}' is not registered or disabled.",
                error_code="TOOL_NOT_FOUND",
            )

        if not self.is_allowed(tool_name, allowed_tools):
            msg = f"Permission denied for tool '{tool_name}'."
            logger.warning(msg, extra={"fields": {"tool": tool_name}})
            return ToolCallResult(
                ok=False,
                tool_name=tool_name,
                error=msg,
                error_code="PERMISSION_DENIED",
                blocked_reason="permission",
            )

        if self.requires_approval(tool_name) and not approved:
            msg = f"Tool '{tool_name}' requires human approval before execution (risk={defn.risk_level})."
            logger.info(msg, extra={"fields": {"tool": tool_name, "risk_level": defn.risk_level}})
            return ToolCallResult(
                ok=False,
                tool_name=tool_name,
                error=msg,
                error_code="APPROVAL_REQUIRED",
                blocked_reason="approval",
            )

        handler = self._handlers[tool_name]
        timeout_s = timeout_override if timeout_override is not None else defn.timeout_seconds
        started = time.perf_counter()
        try:
            output = await asyncio.wait_for(handler(arguments, dict(context or {})), timeout=timeout_s)
            latency = round((time.perf_counter() - started) * 1000, 2)
            logger.info(
                "Tool executed successfully",
                extra={"fields": {"tool": tool_name, "source": defn.source, "latency_ms": latency}},
            )
            return ToolCallResult(ok=True, tool_name=tool_name, output=output, latency_ms=latency)
        except asyncio.TimeoutError:
            latency = round((time.perf_counter() - started) * 1000, 2)
            logger.warning(
                "Tool execution timed out",
                extra={"fields": {"tool": tool_name, "timeout_seconds": timeout_s}},
            )
            return ToolCallResult(
                ok=False,
                tool_name=tool_name,
                error=f"Tool '{tool_name}' timed out after {timeout_s}s.",
                error_code="TOOL_TIMEOUT",
                latency_ms=latency,
            )
        except Exception as exc:
            latency = round((time.perf_counter() - started) * 1000, 2)
            logger.warning(
                "Tool execution failed: %s",
                type(exc).__name__,
                extra={"fields": {"tool": tool_name, "latency_ms": latency}},
            )
            return ToolCallResult(
                ok=False,
                tool_name=tool_name,
                error=str(exc),
                error_code=type(exc).__name__,
                latency_ms=latency,
            )
