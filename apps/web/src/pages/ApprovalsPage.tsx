import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { approveItem, listApprovals, rejectItem } from "../api";
import { EmptyState, ErrorBanner, PageHeader, Spinner, StatusBadge, useToast } from "../components/UI";
import type { ApprovalItem } from "../types";

type FilterTab = "PENDING" | "APPROVED" | "REJECTED" | "ALL";

function formatRelative(iso: string, mode: "past" | "future"): string {
  const diffMs = mode === "future" ? new Date(iso).getTime() - Date.now() : Date.now() - new Date(iso).getTime();
  const absMin = Math.round(Math.abs(diffMs) / 60_000);
  if (mode === "future") {
    if (diffMs <= 0) return "expired";
    if (absMin < 1) return "expires in <1m";
    if (absMin < 60) return `expires in ${absMin}m`;
    const hrs = Math.round(absMin / 60);
    return `expires in ${hrs}h`;
  }
  if (absMin < 1) return "just now";
  if (absMin < 60) return `${absMin}m ago`;
  const hrs = Math.round(absMin / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.round(hrs / 24)}d ago`;
}

export function ApprovalsPage({
  ws,
  token,
  onPendingChange,
}: {
  ws: string;
  token: string;
  onPendingChange?: (count: number) => void;
}) {
  const { notify } = useToast();
  const [filter, setFilter] = useState<FilterTab>("PENDING");
  const [allItems, setAllItems] = useState<ApprovalItem[]>([]);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [decidingIds, setDecidingIds] = useState<Map<string, "approve" | "reject">>(() => new Map());
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());

  const refresh = useCallback(
    async (bypassCache = false) => {
      try {
        const res = await listApprovals(ws, token, "ALL", bypassCache);
        setAllItems(res.data);
        const pendingCount = res.data.filter((a) => a.status === "PENDING").length;
        onPendingChange?.(pendingCount);
        setError("");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load approvals.");
      }
    },
    [ws, token, onPendingChange],
  );

  useEffect(() => {
    void refresh(false);
  }, [refresh]);

  const counts = useMemo(() => {
    let pending = 0;
    let approved = 0;
    let rejected = 0;
    for (const item of allItems) {
      if (item.status === "PENDING") pending++;
      else if (item.status === "APPROVED") approved++;
      else if (item.status === "REJECTED") rejected++;
    }
    return { PENDING: pending, APPROVED: approved, REJECTED: rejected, ALL: allItems.length };
  }, [allItems]);

  const visibleItems = useMemo(() => {
    if (filter === "ALL") return allItems;
    return allItems.filter((item) => item.status === filter);
  }, [allItems, filter]);

  const togglePreview = useCallback((id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const handleDecision = useCallback(
    async (approval: ApprovalItem, action: "approve" | "reject") => {
      if (decidingIds.has(approval.id)) return;
      const decisionText = reason.trim();
      const previous = allItems;
      const nextStatus = action === "approve" ? "APPROVED" : "REJECTED";

      setError("");
      setDecidingIds((prev) => new Map(prev).set(approval.id, action));

      // Optimistic update: removes immediately from Pending tab & updates counts/badge.
      setAllItems((prev) => {
        const updated = prev.map((it) =>
          it.id === approval.id ? { ...it, status: nextStatus, decision_reason: decisionText || it.decision_reason } : it,
        );
        onPendingChange?.(updated.filter((it) => it.status === "PENDING").length);
        return updated;
      });

      try {
        if (action === "approve") {
          await approveItem(ws, approval.id, token, decisionText);
          notify("Approved — resuming execution in background.", "success");
        } else {
          await rejectItem(ws, approval.id, token, decisionText);
          notify("Rejected — execution cancelled.", "info");
        }
        void refresh(true);
      } catch (err) {
        // Restore prior state on failure so nothing disappears silently.
        setAllItems(previous);
        onPendingChange?.(previous.filter((it) => it.status === "PENDING").length);
        const message = err instanceof Error ? err.message : `Failed to ${action} approval.`;
        setError(message);
        notify(message, "error");
      } finally {
        setDecidingIds((prev) => {
          const next = new Map(prev);
          next.delete(approval.id);
          return next;
        });
      }
    },
    [allItems, decidingIds, notify, onPendingChange, reason, refresh, token, ws],
  );

  const tabs: Array<{ id: FilterTab; label: string }> = [
    { id: "PENDING", label: "Pending" },
    { id: "APPROVED", label: "Approved" },
    { id: "REJECTED", label: "Rejected" },
    { id: "ALL", label: "All" },
  ];

  return (
    <>
      <PageHeader
        title="Approvals"
        subtitle="Human-in-the-loop inbox for paused LangGraph checkpoints requiring explicit approve/reject decisions."
        actions={
          <button type="button" className="btn sm" onClick={() => void refresh(true)}>
            Refresh
          </button>
        }
      />
      {error && <ErrorBanner message={error} />}

      <div className="row-between">
        <div className="tab-bar" role="tablist" aria-label="Approval status filters">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={filter === tab.id}
              className={`tab-btn ${filter === tab.id ? "active" : ""}`}
              onClick={() => setFilter(tab.id)}
            >
              <span>{tab.label}</span>
              <span className="mono">{counts[tab.id]}</span>
            </button>
          ))}
        </div>
      </div>

      <section className="card">
        <label className="field">
          <span>Optional Decision Reason</span>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Audit note recorded with decision..."
          />
        </label>

        {visibleItems.length === 0 ? (
          <EmptyState
            text={
              filter === "PENDING"
                ? "All caught up — no pending approvals waiting."
                : "No approval requests match this filter."
            }
          />
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Risk</th>
                  <th>Status</th>
                  <th>Timing</th>
                  <th>Decision</th>
                </tr>
              </thead>
              <tbody>
                {visibleItems.map((a) => {
                  const inFlight = decidingIds.get(a.id);
                  const expanded = expandedIds.has(a.id);
                  return (
                    <tr key={a.id}>
                      <td>
                        <strong>{a.kind}</strong>
                        <div className="hint-muted">{a.summary}</div>
                        <div className="mono hint-muted">exec: {a.execution_id}</div>
                        <button
                          type="button"
                          className="trace-toggle"
                          onClick={() => togglePreview(a.id)}
                        >
                          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                          <span>{expanded ? "Hide payload preview" : "Preview payload"}</span>
                        </button>
                        {expanded && (
                          <pre className="approval-preview">
                            {JSON.stringify(a.preview_payload ?? {}, null, 2)}
                          </pre>
                        )}
                      </td>
                      <td>
                        <StatusBadge status={a.risk_level} />
                      </td>
                      <td>
                        <StatusBadge status={a.status} />
                      </td>
                      <td className="mono hint-muted">
                        <div>{formatRelative(a.created_at, "past")}</div>
                        {a.status === "PENDING" && <div>{formatRelative(a.expires_at, "future")}</div>}
                      </td>
                      <td>
                        {a.status === "PENDING" ? (
                          <div className="row">
                            <button
                              type="button"
                              className="btn primary sm"
                              disabled={Boolean(inFlight)}
                              onClick={() => void handleDecision(a, "approve")}
                            >
                              {inFlight === "approve" && <Spinner size={12} />}
                              <span>{inFlight === "approve" ? "Approving..." : "Approve"}</span>
                            </button>
                            <button
                              type="button"
                              className="btn danger sm"
                              disabled={Boolean(inFlight)}
                              onClick={() => void handleDecision(a, "reject")}
                            >
                              {inFlight === "reject" && <Spinner size={12} />}
                              <span>{inFlight === "reject" ? "Rejecting..." : "Reject"}</span>
                            </button>
                          </div>
                        ) : (
                          <span className="hint-muted">{a.decision_reason || "Decided"}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
