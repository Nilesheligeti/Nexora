import { useCallback, useEffect, useState } from "react";
import { approveItem, listApprovals, rejectItem } from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { ApprovalItem } from "../types";

export function ApprovalsPage({ ws, token }: { ws: string; token: string }) {
  const [filter, setFilter] = useState("PENDING");
  const [items, setItems] = useState<ApprovalItem[]>([]);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await listApprovals(ws, token, filter);
      setItems(res.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load approvals.");
    }
  }, [ws, token, filter]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <>
      <PageHeader
        title="Approvals"
        subtitle="Human-in-the-loop inbox for paused LangGraph checkpoints requiring explicit approve/reject decisions."
        actions={
          <select
            style={{ background: "var(--bg-surface)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.45rem", color: "var(--text-primary)" }}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="PENDING">Pending</option>
            <option value="ALL">All</option>
          </select>
        }
      />
      {error && <ErrorBanner message={error} />}

      <section className="card">
        <label className="field">
          <span>Optional Decision Reason</span>
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Audit note recorded with decision..." />
        </label>
        {items.length === 0 ? (
          <EmptyState text="No approval requests match this filter." />
        ) : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Action</th><th>Risk</th><th>Status</th><th>Expires</th><th>Decision</th></tr></thead>
              <tbody>
                {items.map((a) => (
                  <tr key={a.id}>
                    <td>
                      <strong>{a.kind}</strong>
                      <div className="hint-muted">{a.summary}</div>
                      <div className="mono hint-muted">exec: {a.execution_id}</div>
                    </td>
                    <td><StatusBadge status={a.risk_level} /></td>
                    <td><StatusBadge status={a.status} /></td>
                    <td className="mono">{new Date(a.expires_at).toLocaleString()}</td>
                    <td>
                      {a.status === "PENDING" ? (
                        <div className="row">
                          <button className="btn primary" onClick={() => void approveItem(ws, a.id, token, reason).then(refresh)}>Approve</button>
                          <button className="btn danger" onClick={() => void rejectItem(ws, a.id, token, reason).then(refresh)}>Reject</button>
                        </div>
                      ) : (
                        <span className="hint-muted">{a.decision_reason || "Decided"}</span>
                      )}
                    </td>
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
