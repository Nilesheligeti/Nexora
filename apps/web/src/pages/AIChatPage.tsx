import { useCallback, useEffect, useState } from "react";
import {
  approveItem,
  executionEventsUrl,
  executionWsUrl,
  listApprovals,
  listConversations,
  listMessages,
  rejectItem,
  startExecution,
} from "../api";
import { EmptyState, ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import { ModelSelector } from "../ModelSelector";
import type { ApprovalItem, ConversationItem, LLMProviderId, MessageItem } from "../types";

export function AIChatPage({ ws, token }: { ws: string; token: string }) {
  const [conversations, setConversations] = useState<ConversationItem[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [prompt, setPrompt] = useState("");
  const [modelChoice, setModelChoice] = useState<{ provider: LLMProviderId; model: string } | null>(null);
  const [liveEvents, setLiveEvents] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showModels, setShowModels] = useState(false);

  const loadSidebar = useCallback(async () => {
    try {
      const [c, a] = await Promise.all([listConversations(ws, token), listApprovals(ws, token, "PENDING")]);
      setConversations(c.data);
      setApprovals(a.data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load chat metadata.");
    }
  }, [ws, token]);

  useEffect(() => {
    void loadSidebar();
  }, [loadSidebar]);

  useEffect(() => {
    if (!activeConvId) return;
    listMessages(ws, activeConvId, token)
      .then((res) => setMessages(res.data))
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load messages."));
  }, [ws, token, activeConvId]);

  const subscribeEvents = useCallback(
    async (executionId: string) => {
      const received = await new Promise<boolean>((resolve) => {
        try {
          const socket = new WebSocket(executionWsUrl(ws, executionId, token));
          let sawAny = false;
          socket.onmessage = (evt) => {
            try {
              const data = JSON.parse(String(evt.data));
              if (data.event_type && data.event_type !== "ws.terminal") {
                sawAny = true;
                setLiveEvents((prev) => [...prev, String(data.event_type)]);
              }
            } catch {
              /* ignore malformed frame */
            }
          };
          socket.onerror = () => resolve(sawAny);
          socket.onclose = () => resolve(sawAny);
        } catch {
          resolve(false);
        }
      });
      if (received) return;

      const streamResp = await fetch(executionEventsUrl(ws, executionId), {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (streamResp.ok && streamResp.body) {
        const reader = streamResp.body.getReader();
        const decoder = new TextDecoder();
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          const chunk = decoder.decode(value, { stream: true });
          const lines = chunk.split("\n").filter((l) => l.startsWith("event:"));
          if (lines.length) setLiveEvents((prev) => [...prev, ...lines.map((l) => l.replace("event:", "").trim())]);
        }
      }
    },
    [ws, token],
  );

  const handleSend = async () => {
    const text = prompt.trim();
    if (!text) return;
    setBusy(true);
    setError("");
    setLiveEvents([]);
    setMessages((prev) => [
      ...prev,
      { id: `local-${Date.now()}`, role: "user", content: text, citations: [], execution_id: null, created_at: new Date().toISOString() },
    ]);
    setPrompt("");
    try {
      const res = await startExecution(ws, token, {
        input_query: text,
        conversation_id: activeConvId,
        options: modelChoice ? { provider: modelChoice.provider, model: modelChoice.model } : {},
      });
      const ex = res.data as typeof res.data & {
        citations?: Array<{ source?: string; title?: string; file_name?: string }>;
        pending_approval?: { summary?: string; kind?: string };
      };
      if (ex.conversation_id) setActiveConvId(ex.conversation_id);
      if (ex.output_text) {
        setMessages((prev) => [
          ...prev,
          {
            id: ex.id,
            role: "assistant",
            content: ex.output_text ?? "",
            citations: ex.citations ?? [],
            execution_id: ex.id,
            created_at: new Date().toISOString(),
          },
        ]);
      } else if (ex.status === "WAITING_HITL") {
        setMessages((prev) => [
          ...prev,
          {
            id: `${ex.id}-hitl`,
            role: "assistant",
            content: `Paused for human approval: ${ex.pending_approval?.summary || ex.pending_approval?.kind || "Approve or reject above to resume execution."}`,
            citations: [],
            execution_id: ex.id,
            created_at: new Date().toISOString(),
          },
        ]);
      }
      await subscribeEvents(ex.id);
      await loadSidebar();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Execution failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async (approvalId: string) => {
    try {
      await approveItem(ws, approvalId, token, "Approved in AI Chat");
      await loadSidebar();
      if (activeConvId) {
        const refreshed = await listMessages(ws, activeConvId, token);
        setMessages(refreshed.data);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Approval failed.");
    }
  };

  return (
    <>
      <PageHeader
        title="AI Chat"
        subtitle="Multi-agent chat with conversation history, model selection, SSE execution visibility, citations, and HITL approvals."
        actions={
          <button className="btn" onClick={() => setShowModels((v) => !v)}>
            {showModels ? "Hide Model Selector" : modelChoice ? `${modelChoice.provider}: ${modelChoice.model}` : "Select Model"}
          </button>
        }
      />
      {error && <ErrorBanner message={error} />}
      {showModels && <ModelSelector workspaceId={ws} accessToken={token} onSelect={setModelChoice} />}

      {approvals.length > 0 && (
        <section className="card">
          <h3>Pending Approvals ({approvals.length})</h3>
          {approvals.map((ap) => (
            <div key={ap.id} className="row-between" style={{ padding: "0.45rem 0", borderBottom: "1px solid var(--border)" }}>
              <div>
                <strong>{ap.kind}</strong> — {ap.summary} <StatusBadge status={ap.risk_level} />
              </div>
              <div className="row">
                <button className="btn primary" onClick={() => void handleApprove(ap.id)}>Approve</button>
                <button className="btn danger" onClick={() => rejectItem(ws, ap.id, token).then(loadSidebar)}>Reject</button>
              </div>
            </div>
          ))}
        </section>
      )}

      <div className="chat-shell">
        <aside className="card">
          <div className="row-between" style={{ marginBottom: "0.75rem" }}>
            <h3 style={{ margin: 0 }}>Conversations</h3>
            <button
              className="btn"
              onClick={() => {
                setActiveConvId(null);
                setMessages([]);
              }}
            >
              New
            </button>
          </div>
          {conversations.length === 0 ? (
            <EmptyState text="No saved conversations yet." />
          ) : (
            <div className="nav-list">
              {conversations.map((c) => (
                <button
                  key={c.id}
                  className={`nav-item ${activeConvId === c.id ? "active" : ""}`}
                  onClick={() => setActiveConvId(c.id)}
                >
                  {c.title.slice(0, 32)}
                </button>
              ))}
            </div>
          )}
        </aside>

        <section className="card" style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
          <div className="chat-messages">
            {messages.length === 0 ? (
              <EmptyState text="Ask a question about your documents, calculations, or multi-step research." />
            ) : (
              messages.map((m) => (
                <div key={m.id} className={`chat-bubble ${m.role === "user" ? "user" : "assistant"}`}>
                  <div>{m.content}</div>
                  {m.citations.length > 0 && (
                    <div className="row" style={{ marginTop: "0.5rem" }}>
                      {m.citations.map((c, idx) => (
                        <span key={idx} className="badge info">
                          {c.source || c.file_name || `source-${idx + 1}`}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {liveEvents.length > 0 && (
            <div className="row">
              <span className="hint-muted">Agent Trace Events:</span>
              {liveEvents.map((ev, i) => (
                <span key={i} className="badge info mono">{ev}</span>
              ))}
            </div>
          )}

          <div className="row">
            <input
              style={{ flex: 1, background: "var(--bg-canvas)", border: "1px solid var(--border)", borderRadius: "8px", padding: "0.65rem 0.85rem", color: "var(--text-primary)" }}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && !e.shiftKey && void handleSend()}
              placeholder="Ask AgentForge..."
              disabled={busy}
            />
            <button className="btn primary" onClick={() => void handleSend()} disabled={busy || !prompt.trim()}>
              {busy ? "Running..." : "Send"}
            </button>
          </div>
        </section>
      </div>
    </>
  );
}
