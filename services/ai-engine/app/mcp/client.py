"""MCP Client Manager supporting server connections, tool discovery, registration, and execution."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from agentforge_common.url_safety import validate_outbound_url

from app.mcp.registry import ToolRegistry
from app.mcp.types import MCPServerConfig, ToolDefinition


class MCPClientManager:
    """Connects to MCP servers (Streamable HTTP JSON-RPC 2.0), discovers tools, and registers them."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        transports: dict[str, httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self.registry = registry
        self.servers: dict[str, MCPServerConfig] = {}
        self.transports = transports or {}
        self.server_health: dict[str, str] = {}

    def register_server(self, config: MCPServerConfig) -> MCPServerConfig:
        if config.transport == "streamable_http":
            validate_outbound_url(config.endpoint_or_command, allow_loopback=True)
        self.servers[config.server_id] = config
        self.server_health[config.server_id] = "registered"
        return config

    def unregister_server(self, server_id: str) -> None:
        self.servers.pop(server_id, None)
        self.server_health.pop(server_id, None)
        prefix = f"mcp:{server_id}:"
        for tool in self.registry.list_tools(enabled_only=False):
            if tool.name.startswith(prefix):
                self.registry.unregister(tool.name)

    def list_servers(self) -> list[dict[str, Any]]:
        return [
            {
                **cfg.model_dump(exclude={"headers"}),
                "has_auth_headers": bool(cfg.headers),
                "health_status": self.server_health.get(cfg.server_id, "unknown"),
            }
            for cfg in self.servers.values()
        ]

    async def _rpc_call(self, cfg: MCPServerConfig, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if cfg.transport != "streamable_http":
            raise NotImplementedError(
                f"Transport '{cfg.transport}' requires an external stdio subprocess host."
            )
        endpoint = validate_outbound_url(cfg.endpoint_or_command, allow_loopback=True)
        rpc_body = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex[:8],
            "method": method,
            "params": params,
        }
        headers = {"Content-Type": "application/json", **cfg.headers}
        transport = self.transports.get(cfg.server_id)
        async with httpx.AsyncClient(timeout=cfg.timeout_seconds, transport=transport) as client:
            resp = await client.post(endpoint, headers=headers, json=rpc_body)
            resp.raise_for_status()
            data = resp.json()
        if "error" in data and data["error"]:
            raise RuntimeError(f"MCP error: {data['error']}")
        return dict(data.get("result") or {})

    async def discover_and_register(self, server_id: str) -> list[ToolDefinition]:
        """Call MCP `tools/list` on the server and register discovered tools into ToolRegistry."""
        cfg = self.servers.get(server_id)
        if cfg is None:
            raise KeyError(f"MCP server '{server_id}' is not registered.")
        if not cfg.enabled:
            self.server_health[server_id] = "disabled"
            return []

        try:
            result = await self._rpc_call(cfg, "tools/list", {})
            self.server_health[server_id] = "healthy"
        except Exception:
            self.server_health[server_id] = "degraded"
            raise

        discovered: list[ToolDefinition] = []
        for raw_tool in result.get("tools") or []:
            remote_name = str(raw_tool.get("name") or "").strip()
            if not remote_name:
                continue
            qualified_name = f"mcp:{server_id}:{remote_name}"
            defn = ToolDefinition(
                name=qualified_name,
                description=str(raw_tool.get("description") or ""),
                input_schema=dict(raw_tool.get("inputSchema") or {}),
                source="mcp",
                server_id=server_id,
                risk_level=cfg.default_risk_level,
                requires_approval=cfg.require_approval_by_default,
                timeout_seconds=cfg.timeout_seconds,
                enabled=True,
            )

            async def _handler(
                args: dict[str, Any],
                ctx: dict[str, Any],
                _cfg: MCPServerConfig = cfg,
                _rname: str = remote_name,
            ) -> Any:
                res = await self._rpc_call(_cfg, "tools/call", {"name": _rname, "arguments": args})
                blocks = res.get("content") or []
                if res.get("isError"):
                    msg = "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))
                    raise RuntimeError(msg or f"MCP tool '{_rname}' returned error.")
                texts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
                if len(texts) == 1:
                    try:
                        return json.loads(texts[0])
                    except Exception:
                        return texts[0]
                return texts or res

            self.registry.register(defn, _handler)
            discovered.append(defn)

        return discovered
