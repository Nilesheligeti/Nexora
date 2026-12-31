import { useCallback, useEffect, useState } from "react";
import { cancelExecution, getExecution, getExecutionLogs, listExecutions } from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { ExecutionLogItem, ExecutionRecord } from "../types";

export function ExecutionCenterPage({ ws, token }: { ws: string; token: string }) {
  const [runs, setRuns] = useState<ExecutionRecord[]>([]);
  const [selected, setSelected] = useState<ExecutionRecord | null>(null);
  const [logs, setLogs] = useState<ExecutionLogItem[]>([]);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await listExecutions(ws, token);
      setRuns(res.data);
      if (res.data.length > 0 && !selected) {
        await inspect(res.data[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load executions.");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ws, token]);

  const inspect = async (id: string) => {
    try {
      const [det, lg] = await Promise.all([getExecution(ws, id, token), getExecutionLogs(ws, id, token)]);
      setSelected(det.data);
      setLogs(lg.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load execution details.");
    }
  };

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleCancel = async (id: string) => {
    try {
      await cancelExecution(ws, id, token);
      await inspect(id);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cancel failed.");
    }
  };

  const durationMs =
    selected?.started_at && selected?.completed_at
      ? Math.max(0, new Date(selected.completed_at).getTime() - new Date(selected.started_at).getTime())
      : null;

  return (
    <>
      <PageHeader
        title="Execution Center"
        subtitle="Inspect live execution status, step timeline, input/output, logs, duration, errors, and token usage."
        actions={<button className="btn" onClick={() => void refresh()}>Refresh</button>}
      />
      {error && <ErrorBanner message={error} />}

      <div className="grid-2">
        <section className="card">
          <h2>Active &amp; Recent Runs</h2>
          {runs.length === 0 ? (
            <EmptyState text="No executions found." />
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Query</th>
                  <th>Status</th>
                  <th>Tokens</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr
                    key={r.id}
                    style={{ cursor: "pointer", background: selected?.id === r.id ? "var(--accent-soft)" : undefined }}
                    onClick={() => void inspect(r.id)}
                  >
                    <td>{r.input_query.slice(0, 48)}</td>
                    <td><StatusBadge status={r.status} /></td>
                    <td className="mono">{r.tokens_prompt + r.tokens_completion}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="card">
          {!selected ? (
            <EmptyState text="Select an execution to inspect timeline and logs." />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
              <div className="row-between">
                <h2 style={{ margin: 0 }}>Run Details</h2>
                <div className="row">
                  <StatusBadge status={selected.status} />
                  {["QUEUED", "RUNNING", "WAITING_HITL"].includes(selected.status) && (
                    <button className="btn danger" onClick={() => void handleCancel(selected.id)}>Cancel</button>
                  )}
                </div>
              </div>
              <div className="mono hint-muted">
                ID: {selected.id} · Duration: {durationMs !== null ? `${durationMs} ms` : "—"} · Tokens:{" "}
                {selected.tokens_prompt + selected.tokens_completion}
              </div>
              <div>
                <strong>Input:</strong>
                <div className="hint-muted">{selected.input_query}</div>
              </div>
              <div>
                <strong>Output:</strong>
                <div className="hint-muted">{selected.output_text || "—"}</div>
              </div>
              {selected.error_message && <ErrorBanner message={`${selected.error_code ?? "ERROR"}: ${selected.error_message}`} />}

              <h3>Timeline Events ({selected.events?.length ?? 0})</h3>
              <div className="table-wrap">
                <table>
                  <tbody>
                    {(selected.events ?? []).map((ev) => (
                      <tr key={ev.id}>
                        <td className="mono">#{ev.sequence_no}</td>
                        <td className="mono">{ev.event_type}</td>
                        <td className="hint-muted">{ev.node_key || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <h3>Logs ({logs.length})</h3>
              <div style={{ maxHeight: "200px", overflowY: "auto", background: "var(--bg-canvas)", padding: "0.6rem", borderRadius: "8px" }}>
                {logs.length === 0 ? (
                  <span className="hint-muted">No logs recorded.</span>
                ) : (
                  logs.map((l) => (
                    <div key={l.id} className="mono hint-muted">
                      [{l.level}] {l.message}
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </section>
      </div>
    </>
  );
}
