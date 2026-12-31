import { useEffect, useState } from "react";
import { fetchMonitoringSummary } from "../api";
import { EmptyState, ErrorBanner, MetricCard, PageHeader, StatusBadge } from "../components/UI";
import type { MonitoringSummary } from "../types";

export function MonitoringPage({ ws, token }: { ws: string; token: string }) {
  const [summary, setSummary] = useState<MonitoringSummary | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    fetchMonitoringSummary(ws, token)
      .then((res) => setSummary(res.data))
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load telemetry."));
  }, [ws, token]);

  return (
    <>
      <PageHeader
        title="Monitoring"
        subtitle="Real-time infrastructure probes, execution status distribution, and cumulative usage."
      />
      {error && <ErrorBanner message={error} />}
      {!summary ? (
        <div className="card"><EmptyState text="Loading live telemetry..." /></div>
      ) : (
        <>
          <div className="grid-4">
            <MetricCard label="Total Runs" value={summary.counts.executions_total} />
            <MetricCard label="Prompt Tokens" value={summary.usage.tokens_prompt.toLocaleString()} />
            <MetricCard label="Completion Tokens" value={summary.usage.tokens_completion.toLocaleString()} />
            <MetricCard label="Total Cost (USD)" value={`$${summary.usage.cost_usd.toFixed(4)}`} />
          </div>

          <div className="grid-2">
            <section className="card">
              <h2>Executions by Status</h2>
              {Object.keys(summary.executions_by_status).length === 0 ? (
                <EmptyState text="No executions yet." />
              ) : (
                <table>
                  <tbody>
                    {Object.entries(summary.executions_by_status).map(([st, cnt]) => (
                      <tr key={st}>
                        <td><StatusBadge status={st} /></td>
                        <td className="mono">{cnt}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
            <section className="card">
              <h2>Service Readiness Probes</h2>
              <table>
                <tbody>
                  <tr><td>PostgreSQL</td><td><StatusBadge status={summary.health.postgres.status} /></td><td className="mono">{summary.health.postgres.latency_ms ?? "—"} ms</td></tr>
                  <tr><td>Redis</td><td><StatusBadge status={summary.health.redis.status} /></td><td className="mono">{summary.health.redis.latency_ms ?? "—"} ms</td></tr>
                  <tr><td>AI Engine</td><td><StatusBadge status={summary.health.ai_engine.status} /></td><td className="mono">{summary.health.ai_engine.latency_ms ?? "—"} ms</td></tr>
                </tbody>
              </table>
            </section>
          </div>
        </>
      )}
    </>
  );
}
