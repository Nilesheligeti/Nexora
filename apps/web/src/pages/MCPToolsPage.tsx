import { useCallback, useEffect, useState } from "react";
import { discoverMCPTools, executeTool, listMCPServers, listTools, registerMCPServer } from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { MCPServerItem, ToolRecord } from "../types";

export function MCPToolsPage({ ws, token }: { ws: string; token: string }) {
  const [tools, setTools] = useState<ToolRecord[]>([]);
  const [servers, setServers] = useState<MCPServerItem[]>([]);
  const [serverId, setServerId] = useState("");
  const [serverName, setServerName] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [calcExpr, setCalcExpr] = useState("18 * 25");
  const [toolOutput, setToolOutput] = useState("");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [t, s] = await Promise.all([listTools(ws, token), listMCPServers(ws, token)]);
      setTools(t.data);
      setServers(s.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load MCP registry.");
    }
  }, [ws, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleAddServer = async () => {
    if (!serverId.trim() || !endpoint.trim()) return;
    setError("");
    try {
      await registerMCPServer(ws, token, {
        server_id: serverId.trim(),
        name: serverName.trim() || serverId.trim(),
        transport: "streamable_http",
        endpoint_or_command: endpoint.trim(),
      });
      setServerId("");
      setServerName("");
      setEndpoint("");
      setMsg("MCP server registered.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to register server.");
    }
  };

  const handleDiscover = async (id: string) => {
    setError("");
    try {
      const res = await discoverMCPTools(ws, token, id);
      setMsg(`Discovered ${res.data.tools.length} tool(s) from '${id}'.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Discovery failed.");
    }
  };

  const handleTestCalc = async () => {
    setError("");
    try {
      const res = await executeTool(ws, token, "calculator", { expression: calcExpr }, false);
      setToolOutput(JSON.stringify(res.data, null, 2));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Tool execution failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="MCP Tools"
        subtitle="Manage built-in tools, external MCP servers, tool discovery, risk levels, and approval policies."
      />
      {error && <ErrorBanner message={error} />}
      {msg && <div className="banner-ok">{msg}</div>}

      <div className="grid-2">
        <section className="card">
          <h2>Register MCP Server (Streamable HTTP)</h2>
          <div className="field-grid">
            <label className="field"><span>Server ID</span><input value={serverId} onChange={(e) => setServerId(e.target.value)} placeholder="tracker" /></label>
            <label className="field"><span>Name</span><input value={serverName} onChange={(e) => setServerName(e.target.value)} placeholder="Issue Tracker" /></label>
          </div>
          <label className="field"><span>Endpoint URL</span><input value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="https://mcp.example.local/rpc" /></label>
          <button className="btn primary" onClick={() => void handleAddServer()}>Register Server</button>
        </section>

        <section className="card">
          <h2>Quick Tool Runner (calculator)</h2>
          <div className="row">
            <input
              style={{ flex: 1, background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
              value={calcExpr}
              onChange={(e) => setCalcExpr(e.target.value)}
            />
            <button className="btn primary" onClick={() => void handleTestCalc()}>Execute</button>
          </div>
          {toolOutput && <pre className="mono hint-ok" style={{ marginTop: "0.75rem", whiteSpace: "pre-wrap" }}>{toolOutput}</pre>}
        </section>
      </div>

      <section className="card">
        <h2>Connected MCP Servers ({servers.length})</h2>
        {servers.length === 0 ? (
          <EmptyState text="No external MCP servers registered yet." />
        ) : (
          <table>
            <thead><tr><th>Server</th><th>Transport</th><th>Health</th><th>Action</th></tr></thead>
            <tbody>
              {servers.map((s) => (
                <tr key={s.server_id}>
                  <td><strong>{s.name}</strong><div className="mono hint-muted">{s.endpoint_or_command}</div></td>
                  <td className="mono">{s.transport}</td>
                  <td><StatusBadge status={s.health_status} /></td>
                  <td><button className="btn" onClick={() => void handleDiscover(s.server_id)}>Discover Tools</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="card">
        <h2>Registered Tools ({tools.length})</h2>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Tool</th><th>Source</th><th>Risk</th><th>Approval</th><th>Timeout</th></tr></thead>
            <tbody>
              {tools.map((t) => (
                <tr key={t.name}>
                  <td><strong className="mono">{t.name}</strong><div className="hint-muted">{t.description}</div></td>
                  <td>{t.source}</td>
                  <td><StatusBadge status={t.risk_level} /></td>
                  <td>{t.requires_approval ? "Required" : "Auto"}</td>
                  <td className="mono">{t.timeout_seconds}s</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
