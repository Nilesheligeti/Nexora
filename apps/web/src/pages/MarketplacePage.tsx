import { useEffect, useState } from "react";
import { createAgent, fetchMarketplace } from "../api";
import { EmptyState, ErrorBanner, PageHeader } from "../components/UI";
import type { MarketplaceAgent } from "../types";

export function MarketplacePage({ ws, token }: { ws: string; token: string }) {
  const [agents, setAgents] = useState<MarketplaceAgent[]>([]);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    fetchMarketplace(ws, token)
      .then((res) => setAgents(res.data))
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load marketplace."));
  }, [ws, token]);

  const installAgent = async (a: MarketplaceAgent) => {
    setError("");
    setMsg("");
    try {
      await createAgent(ws, token, {
        slug: `${a.agent_id.replace(/_/g, "-")}-${Math.floor(Math.random() * 900 + 100)}`,
        name: a.name,
        description: a.description,
        agent_type: "specialist",
        configuration: {
          system_prompt: `Role: ${a.role}. ${a.description}`,
          temperature: 0.2,
          max_steps: 5,
          tool_ids: a.tool_permissions,
          grounding_enabled: true,
        },
      });
      setMsg(`Cloned '${a.name}' into your workspace Agent Studio.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Clone failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="Agent Marketplace"
        subtitle="Built-in specialized AI workers registered live in the AgentForge runtime."
      />
      {error && <ErrorBanner message={error} />}
      {msg && <div className="banner-ok">{msg}</div>}
      {agents.length === 0 ? (
        <div className="card"><EmptyState text="No runtime agents returned from AI Engine." /></div>
      ) : (
        <div className="grid-3">
          {agents.map((a) => (
            <article key={a.agent_id} className="card" style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: "0.75rem" }}>
              <div>
                <div className="row-between">
                  <h3 style={{ margin: 0 }}>{a.name}</h3>
                  <span className="badge info">{a.role}</span>
                </div>
                <p className="hint-muted" style={{ margin: "0.5rem 0" }}>{a.description}</p>
                <div className="row">
                  {a.capabilities.map((c) => (
                    <span key={c} className="badge">{c}</span>
                  ))}
                </div>
                <div className="mono hint-muted" style={{ marginTop: "0.6rem" }}>
                  timeout: {a.timeout_seconds}s · retries: {a.max_retries}
                </div>
              </div>
              <button className="btn primary" onClick={() => void installAgent(a)}>
                Add to Workspace
              </button>
            </article>
          ))}
        </div>
      )}
    </>
  );
}
