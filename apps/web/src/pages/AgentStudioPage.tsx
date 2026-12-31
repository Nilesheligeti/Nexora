import { useCallback, useEffect, useState } from "react";
import {
  createAgent,
  deleteAgent,
  duplicateAgent,
  getAgent,
  getExecutionLogs,
  listAgents,
  listTools,
  startExecution,
  updateAgent,
} from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { AgentRecord, ExecutionLogItem, ToolRecord } from "../types";

export function AgentStudioPage({ ws, token }: { ws: string; token: string }) {
  const [agents, setAgents] = useState<AgentRecord[]>([]);
  const [tools, setTools] = useState<ToolRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [agentType, setAgentType] = useState("specialist");
  const [systemPrompt, setSystemPrompt] = useState("You are a concise, citation-grounded specialist agent.");
  const [temperature, setTemperature] = useState(0.2);
  const [maxSteps, setMaxSteps] = useState(5);
  const [selectedTools, setSelectedTools] = useState<string[]>([]);
  const [testQuery, setTestQuery] = useState("Summarize workspace capabilities.");
  const [logs, setLogs] = useState<ExecutionLogItem[]>([]);
  const [statusMsg, setStatusMsg] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [aRes, tRes] = await Promise.all([listAgents(ws, token), listTools(ws, token).catch(() => ({ data: [] }))]);
      setAgents(aRes.data);
      setTools(tRes.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load agents.");
    }
  }, [ws, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleSelect = async (id: string) => {
    setSelectedId(id);
    setError("");
    const res = await getAgent(ws, id, token);
    const a = res.data;
    setSlug(a.slug);
    setName(a.name);
    setDescription(a.description);
    setAgentType(a.agent_type);
    setSystemPrompt(a.configuration?.system_prompt ?? "");
    setTemperature(a.configuration?.temperature ?? 0.2);
    setMaxSteps(a.configuration?.max_steps ?? 5);
    setSelectedTools(a.configuration?.tool_ids ?? []);
  };

  const handleSave = async () => {
    setError("");
    setStatusMsg("");
    try {
      const config = {
        system_prompt: systemPrompt,
        temperature: Number(temperature),
        max_steps: Number(maxSteps),
        tool_ids: selectedTools,
        grounding_enabled: true,
      };
      if (selectedId) {
        await updateAgent(ws, selectedId, token, { name, description, agent_type: agentType, configuration: config });
        setStatusMsg("Agent updated (new immutable version published).");
      } else {
        const res = await createAgent(ws, token, { slug, name, description, agent_type: agentType, configuration: config });
        setSelectedId(res.data.id);
        setStatusMsg(`Created agent '${res.data.name}'.`);
      }
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed.");
    }
  };

  const handleDuplicate = async () => {
    if (!selectedId) return;
    try {
      const copySlug = `${slug}-copy-${Math.floor(Math.random() * 900 + 100)}`;
      await duplicateAgent(ws, selectedId, token, copySlug, `${name} (Copy)`);
      setStatusMsg("Agent duplicated.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Duplicate failed.");
    }
  };

  const handleDelete = async () => {
    if (!selectedId) return;
    try {
      await deleteAgent(ws, selectedId, token);
      setSelectedId(null);
      setSlug("");
      setName("");
      setStatusMsg("Agent deleted.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Delete failed.");
    }
  };

  const handleTest = async () => {
    if (!selectedId) return;
    setError("");
    setStatusMsg("");
    try {
      const res = await startExecution(ws, token, { agent_id: selectedId, input_query: testQuery });
      setStatusMsg(`Test execution ${res.data.status}: ${res.data.id}`);
      const logRes = await getExecutionLogs(ws, res.data.id, token);
      setLogs(logRes.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Test execution failed.");
    }
  };

  const toggleTool = (toolName: string) => {
    setSelectedTools((prev) => (prev.includes(toolName) ? prev.filter((t) => t !== toolName) : [...prev, toolName]));
  };

  return (
    <>
      <PageHeader
        title="Agent Studio"
        subtitle="Create, edit, version, assign tools, test agents, and inspect execution logs."
        actions={
          <button
            className="btn"
            onClick={() => {
              setSelectedId(null);
              setSlug("");
              setName("");
              setDescription("");
              setSelectedTools([]);
            }}
          >
            New Agent
          </button>
        }
      />
      {error && <ErrorBanner message={error} />}
      {statusMsg && <div className="banner-ok">{statusMsg}</div>}

      <div className="grid-2">
        <section className="card">
          <h2>Workspace Agents ({agents.length})</h2>
          {agents.length === 0 ? (
            <EmptyState text="No custom agents yet. Create your first agent on the right." />
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Type</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {agents.map((a) => (
                  <tr
                    key={a.id}
                    style={{ cursor: "pointer", background: selectedId === a.id ? "var(--accent-soft)" : undefined }}
                    onClick={() => void handleSelect(a.id)}
                  >
                    <td>
                      <strong>{a.name}</strong>
                      <div className="mono hint-muted">{a.slug}</div>
                    </td>
                    <td>{a.agent_type}</td>
                    <td><StatusBadge status={a.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="card">
          <h2>{selectedId ? `Edit Agent` : "Create Agent"}</h2>
          <div className="field-grid">
            <label className="field">
              <span>Slug</span>
              <input value={slug} disabled={Boolean(selectedId)} onChange={(e) => setSlug(e.target.value)} placeholder="policy-analyst" />
            </label>
            <label className="field">
              <span>Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Policy Analyst" />
            </label>
          </div>
          <label className="field">
            <span>Description</span>
            <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this agent specializes in" />
          </label>
          <div className="field-grid">
            <label className="field">
              <span>Type</span>
              <select value={agentType} onChange={(e) => setAgentType(e.target.value)}>
                <option value="specialist">specialist</option>
                <option value="supervisor">supervisor</option>
                <option value="router">router</option>
                <option value="custom">custom</option>
              </select>
            </label>
            <label className="field">
              <span>Temperature ({temperature})</span>
              <input type="number" min={0} max={2} step={0.1} value={temperature} onChange={(e) => setTemperature(Number(e.target.value))} />
            </label>
            <label className="field">
              <span>Max Steps</span>
              <input type="number" min={1} max={50} value={maxSteps} onChange={(e) => setMaxSteps(Number(e.target.value))} />
            </label>
          </div>
          <label className="field">
            <span>System Prompt</span>
            <textarea value={systemPrompt} onChange={(e) => setSystemPrompt(e.target.value)} />
          </label>
          <div className="field">
            <span>Assigned Tools</span>
            <div className="row">
              {tools.map((t) => (
                <button
                  key={t.name}
                  type="button"
                  className={`btn ${selectedTools.includes(t.name) ? "primary" : ""}`}
                  onClick={() => toggleTool(t.name)}
                >
                  {t.name}
                </button>
              ))}
              {tools.length === 0 && <span className="hint-muted">Connect AI Engine to list tools.</span>}
            </div>
          </div>
          <div className="actions">
            <button className="btn primary" onClick={() => void handleSave()}>{selectedId ? "Save New Version" : "Create Agent"}</button>
            {selectedId && <button className="btn" onClick={() => void handleDuplicate()}>Duplicate</button>}
            {selectedId && <button className="btn danger" onClick={() => void handleDelete()}>Delete</button>}
          </div>

          {selectedId && (
            <div style={{ marginTop: "1.2rem", borderTop: "1px solid var(--border)", paddingTop: "1rem" }}>
              <h3>Test Agent</h3>
              <div className="row">
                <input
                  style={{ flex: 1, background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.5rem", color: "var(--text-primary)" }}
                  value={testQuery}
                  onChange={(e) => setTestQuery(e.target.value)}
                />
                <button className="btn primary" onClick={() => void handleTest()}>Run Test</button>
              </div>
              {logs.length > 0 && (
                <div style={{ marginTop: "0.75rem" }}>
                  {logs.map((l) => (
                    <div key={l.id} className="mono hint-muted">
                      [{l.level}] {l.message}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </>
  );
}
