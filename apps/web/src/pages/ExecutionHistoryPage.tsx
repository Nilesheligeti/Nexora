import { useCallback, useEffect, useState } from "react";
import { listExecutions } from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { ExecutionRecord } from "../types";

export function ExecutionHistoryPage({ ws, token }: { ws: string; token: string }) {
  const [status, setStatus] = useState("");
  const [runs, setRuns] = useState<ExecutionRecord[]>([]);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await listExecutions(ws, token, status || undefined);
      setRuns(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load history.");
    }
  }, [ws, token, status]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <>
      <PageHeader
        title="Execution History"
        subtitle="Persistent audit log of all workspace executions, evaluation scores, tokens, and costs."
        actions={
          <select
            style={{ background: "var(--bg-surface)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.45rem", color: "var(--text-primary)" }}
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">All Statuses</option>
            <option value="COMPLETED">COMPLETED</option>
            <option value="RUNNING">RUNNING</option>
            <option value="WAITING_HITL">WAITING_HITL</option>
            <option value="FAILED">FAILED</option>
            <option value="CANCELLED">CANCELLED</option>
          </select>
        }
      />
      {error && <ErrorBanner message={error} />}
      <section className="card">
        {runs.length === 0 ? (
          <EmptyState text="No executions recorded for this filter." />
        ) : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Query</th><th>Status</th><th>Score</th><th>Tokens</th><th>Cost</th><th>Created</th></tr></thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id}>
                    <td>{r.input_query.slice(0, 64)}</td>
                    <td><StatusBadge status={r.status} /></td>
                    <td className="mono">{r.evaluation_score ?? "—"}</td>
                    <td className="mono">{r.tokens_prompt + r.tokens_completion}</td>
                    <td className="mono">${r.cost_usd.toFixed(4)}</td>
                    <td className="mono">{new Date(r.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
