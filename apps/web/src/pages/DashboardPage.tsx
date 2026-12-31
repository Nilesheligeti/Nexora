import { useEffect, useState } from "react";
import { fetchMonitoringSummary, listExecutions } from "../api";
import { EmptyState, ErrorBanner, MetricCard, PageHeader, StatusBadge } from "../components/UI";
import type { ExecutionRecord, MonitoringSummary, PageId } from "../types";

export function DashboardPage({
  ws,
  token,
  onNavigate,
}: {
  ws: string;
  token: string;
  onNavigate: (page: PageId) => void;
}) {
  const [summary, setSummary] = useState<MonitoringSummary | null>(null);
  const [recent, setRecent] = useState<ExecutionRecord[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    Promise.all([fetchMonitoringSummary(ws, token), listExecutions(ws, token)])
      .then(([sum, ex]) => {
        if (!active) return;
        setSummary(sum.data);
        setRecent(ex.data.slice(0, 6));
      })
      .catch((err) => active && setError(err instanceof Error ? err.message : "Failed to load dashboard."));
    return () => {
      active = false;
    };
  }, [ws, token]);

  return (
    <>
      <PageHeader
        title="Dashboard"
        subtitle="Live workspace metrics directly from PostgreSQL and AI Engine readiness probes."
        actions={
          <>
            <button className="btn" onClick={() => onNavigate("studio")}>
              New Agent
            </button>
            <button className="btn primary" onClick={() => onNavigate("chat")}>
              Open AI Chat
            </button>
          </>
        }
      />
      {error && <ErrorBanner message={error} />}

      <div className="grid-4">
        <MetricCard label="Agents" value={summary?.counts.agents ?? "—"} sub="Active in workspace" />
        <MetricCard label="Workflows" value={summary?.counts.workflows ?? "—"} sub="Saved DAG pipelines" />
        <MetricCard label="Documents" value={summary?.counts.documents ?? "—"} sub="Indexed for RAG & KG" />
        <MetricCard label="Executions" value={summary?.counts.executions_total ?? "—"} sub="Persisted runs" />
        <MetricCard label="Pending Approvals" value={summary?.counts.pending_approvals ?? "—"} sub="HITL queue" />
        <MetricCard
          label="Total Tokens"
          value={
            summary ? (summary.usage.tokens_prompt + summary.usage.tokens_completion).toLocaleString() : "—"
          }
          sub="Prompt + completion"
        />
      </div>

      <div className="grid-2">
        <section className="card">
          <h2>Infrastructure Health</h2>
          {summary ? (
            <table>
              <tbody>
                <tr>
                  <td>PostgreSQL</td>
                  <td><StatusBadge status={summary.health.postgres.status} /></td>
                  <td className="mono">{summary.health.postgres.latency_ms ?? "—"} ms</td>
                </tr>
                <tr>
                  <td>Redis</td>
                  <td><StatusBadge status={summary.health.redis.status} /></td>
                  <td className="mono">{summary.health.redis.latency_ms ?? "—"} ms</td>
                </tr>
                <tr>
                  <td>AI Engine</td>
                  <td><StatusBadge status={summary.health.ai_engine.status} /></td>
                  <td className="mono">{summary.health.ai_engine.latency_ms ?? "—"} ms</td>
                </tr>
              </tbody>
            </table>
          ) : (
            <EmptyState text="Loading health probes..." />
          )}
        </section>

        <section className="card">
          <div className="row-between">
            <h2>Recent Executions</h2>
            <button className="btn" onClick={() => onNavigate("history")}>View All</button>
          </div>
          {recent.length === 0 ? (
            <EmptyState text="No executions recorded yet. Start a run in AI Chat or Workflow Builder." />
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Query</th>
                    <th>Status</th>
                    <th>Created</th>
                  </tr>
                </thead>
                <tbody>
                  {recent.map((ex) => (
                    <tr key={ex.id}>
                      <td>{ex.input_query.slice(0, 56)}</td>
                      <td><StatusBadge status={ex.status} /></td>
                      <td className="mono">{new Date(ex.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </>
  );
}
