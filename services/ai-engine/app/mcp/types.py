"""Shared MCP tool and server connection types."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ToolRiskLevel = Literal["low", "medium", "high", "critical"]
MCPTransport = Literal["stdio", "streamable_http"]


class ToolDefinition(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    source: Literal["builtin", "mcp"] = "builtin"
    server_id: str | None = None
    risk_level: ToolRiskLevel = "low"
    requires_approval: bool = False
    timeout_seconds: float = Field(default=15.0, ge=0.05, le=120.0)
    enabled: bool = True


class ToolCallResult(BaseModel):
    ok: bool
    tool_name: str
    output: Any = None
    error: str | None = None
    error_code: str | None = None
    latency_ms: float = 0.0
    blocked_reason: str | None = None


class MCPServerConfig(BaseModel):
    server_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    transport: MCPTransport
    endpoint_or_command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=15.0, ge=0.1, le=120.0)
    default_risk_level: ToolRiskLevel = "medium"
    require_approval_by_default: bool = True
    enabled: bool = True
