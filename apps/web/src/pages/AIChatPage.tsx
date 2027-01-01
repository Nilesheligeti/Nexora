import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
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
import { EmptyState, ErrorBanner, PageHeader, Spinner, StatusBadge, useToast } from "../components/UI";
import { ModelSelector } from "../ModelSelector";
import type { ApprovalItem, ConversationItem, LLMProviderId, MessageItem } from "../types";

const STARTER_PROMPTS = [
  {
    label: "Math + Evaluation",
    text: "Calculate 17 percent of 850",
  },
  {
    label: "Live Web Research (HITL)",
    text: "Research the latest developments in AI.",
  },
  {
    label: "RAG Policy Check",
    text: "Analyze our security policy document and calculate 17 percent of 850",
  },
];

export function AIChatPage({
  ws,
  token,
  onPendingChange,
}: {
  ws: string;
  token: string;
  onPendingChange?: (count: number) => void;
}) {
  const { notify } = useToast();
  const [conversations, setConversations] = useState<ConversationItem[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [decidingIds, setDecidingIds] = useState<Map<string, "approve" | "reject">>(() => new Map());
  const [prompt, setPrompt] = useState("");
  const [modelChoice, setModelChoice] = useState<{ provider: LLMProviderId; model: string } | null>(null);
  const [liveEvents, setLiveEvents] = useState<string[]>([]);
  const [traceExpanded, setTraceExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [resumingExecId, setResumingExecId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [showModels, setShowModels] = useState(false);

  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const activeSocketRef = useRef<WebSocket | null>(null);
  const activeAbortRef = useRef<AbortController | null>(null);
  const pollTimerRef = useRef<number | null>(null);

  const cleanupStreams = useCallback(() => {
    if (activeSocketRef.current) {
      activeSocketRef.current.close();
      activeSocketRef.current = null;
    }
    if (activeAbortRef.current) {
      activeAbortRef.current.abort();
      activeAbortRef.current = null;
    }
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => cleanupStreams, [cleanupStreams]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, busy, resumingExecId]);

  // Auto-resize textarea height cleanly.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [prompt]);

  const loadSidebar = useCallback(
    async (bypassApprovalsCache = false) => {
      try {
        const [c, a] = await Promise.all([
          listConversations(ws, token),
          listApprovals(ws, token, "PENDING", bypassApprovalsCache),
        ]);
        setConversations(c.data);
        setApprovals(a.data);
        onPendingChange?.(a.data.length);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load chat metadata.");
      }
    },
    [ws, token, onPendingChange],
  );

  useEffect(() => {
    void loadSidebar(false);
  }, [loadSidebar]);

  useEffect(() => {
    if (!activeConvId) return;
    listMessages(ws, activeConvId, token)
      .then((res) => setMessages(res.data))
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load messages."));
  }, [ws, token, activeConvId]);

  const subscribeEvents = useCallback(
    async (executionId: string) => {
      cleanupStreams();
      const wsResult = await new Promise<boolean>((resolve) => {
        let settled = false;
        let sawAny = false;
        const finish = (ok: boolean) => {
          if (settled) return;
          settled = true;
          resolve(ok);
        };
        const connectTimer = window.setTimeout(() => {
          if (!sawAny) {
            try {
              activeSocketRef.current?.close();
            } catch {
              /* ignore */
            }
            finish(false);
          }
        }, 1500);

        try {
          const socket = new WebSocket(executionWsUrl(ws, executionId, token));
          activeSocketRef.current = socket;
          const buffered: string[] = [];

          socket.onopen = () => {
            window.clearTimeout(connectTimer);
          };
          socket.onmessage = (evt) => {
            try {
              const data = JSON.parse(String(evt.data));
              if (data.event_type && data.event_type !== "ws.terminal") {
                sawAny = true;
                buffered.push(String(data.event_type));
                setLiveEvents([...buffered]);
              }
            } catch {
              /* ignore malformed frame */
            }
          };
          socket.onerror = () => {
            window.clearTimeout(connectTimer);
            finish(sawAny);
          };
          socket.onclose = () => {
            window.clearTimeout(connectTimer);
            if (activeSocketRef.current === socket) activeSocketRef.current = null;
            finish(sawAny);
          };
        } catch {
          window.clearTimeout(connectTimer);
          finish(false);
        }
      });

      if (wsResult) return;

      const controller = new AbortController();
      activeAbortRef.current = controller;
      try {
        const streamResp = await fetch(executionEventsUrl(ws, executionId), {
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
        });
        if (streamResp.ok && streamResp.body) {
          const reader = streamResp.body.getReader();
          const decoder = new TextDecoder();
          const collected: string[] = [];
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            const chunk = decoder.decode(value, { stream: true });
            const lines = chunk
              .split("\n")
              .filter((l) => l.startsWith("event:"))
              .map((l) => l.replace("event:", "").trim());
            if (lines.length) {
              collected.push(...lines);
              setLiveEvents([...collected]);
            }
          }
        }
      } catch {
        /* aborted on unmount/switch */
      } finally {
        if (activeAbortRef.current === controller) activeAbortRef.current = null;
      }
    },
    [cleanupStreams, token, ws],
  );

  const pollForResumedMessages = useCallback(
    (convId: string, execId: string, baselineCount: number) => {
      if (pollTimerRef.current !== null) window.clearInterval(pollTimerRef.current);
      setResumingExecId(execId);
      let attempts = 0;
      pollTimerRef.current = window.setInterval(async () => {
        attempts++;
        try {
          const [msgRes, apRes] = await Promise.all([
            listMessages(ws, convId, token),
            listApprovals(ws, token, "PENDING", true),
          ]);
          setApprovals(apRes.data);
          onPendingChange?.(apRes.data.length);
          if (msgRes.data.length > baselineCount || attempts >= 60) {
            setMessages(msgRes.data);
            setResumingExecId(null);
            if (pollTimerRef.current !== null) {
              window.clearInterval(pollTimerRef.current);
              pollTimerRef.current = null;
            }
          }
        } catch {
          if (attempts >= 60 && pollTimerRef.current !== null) {
            setResumingExecId(null);
            window.clearInterval(pollTimerRef.current);
            pollTimerRef.current = null;
          }
        }
      }, 2000);
    },
    [onPendingChange, token, ws],
  );

  const handleSend = useCallback(
    async (overrideText?: string) => {
      const text = (overrideText ?? prompt).trim();
      if (!text || busy) return;
      setBusy(true);
      setError("");
      setLiveEvents([]);
      setMessages((prev) => [
        ...prev,
        {
          id: `local-${Date.now()}`,
          role: "user",
          content: text,
          citations: [],
          execution_id: null,
          created_at: new Date().toISOString(),
        },
      ]);
      setPrompt("");
      try {
        const res = await startExecution(ws, token, {
          input_query: text,
          conversation_id: activeConvId,
          options: modelChoice ? { provider: modelChoice.provider, model: modelChoice.model } : {},
        });
        const ex = res.data as typeof res.data & {
          citations?: Array<{ source?: string; title?: string; file_name?: string; url?: string }>;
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
        // Release input immediately once execution response is rendered — stream trace in background.
        setBusy(false);
        void subscribeEvents(ex.id);
        void loadSidebar(true);
      } catch (err) {
        const message = err instanceof Error ? err.message : "Execution failed.";
        setError(message);
        notify(message, "error");
        setBusy(false);
      }
    },
    [activeConvId, busy, loadSidebar, modelChoice, notify, prompt, subscribeEvents, token, ws],
  );

  const handleDecision = useCallback(
    async (ap: ApprovalItem, action: "approve" | "reject") => {
      if (decidingIds.has(ap.id)) return;
      const previous = approvals;
      setError("");
      setDecidingIds((prev) => new Map(prev).set(ap.id, action));

      // Optimistically remove the resolved approval and clear the paused placeholder bubble.
      setApprovals((prev) => {
        const next = prev.filter((item) => item.id !== ap.id);
        onPendingChange?.(next.length);
        return next;
      });
      setMessages((prev) => prev.filter((m) => m.id !== `${ap.execution_id}-hitl`));

      try {
        if (action === "approve") {
          await approveItem(ws, ap.id, token, "Approved in AI Chat");
          notify("Approved — resuming execution in background.", "success");
          if (activeConvId) {
            const baseline = messages.filter((m) => m.id !== `${ap.execution_id}-hitl`).length;
            pollForResumedMessages(activeConvId, ap.execution_id, baseline);
          }
        } else {
          await rejectItem(ws, ap.id, token, "Rejected in AI Chat");
          notify("Rejected — execution cancelled.", "info");
        }
        void loadSidebar(true);
      } catch (err) {
        setApprovals(previous);
        onPendingChange?.(previous.length);
        const message = err instanceof Error ? err.message : `Failed to ${action} approval.`;
        setError(message);
        notify(message, "error");
      } finally {
        setDecidingIds((prev) => {
          const next = new Map(prev);
          next.delete(ap.id);
          return next;
        });
      }
    },
    [activeConvId, approvals, decidingIds, loadSidebar, messages, notify, onPendingChange, pollForResumedMessages, token, ws],
  );

  const handleSelectConversation = useCallback(
    (id: string | null) => {
      cleanupStreams();
      setResumingExecId(null);
      setLiveEvents([]);
      setActiveConvId(id);
      if (id === null) setMessages([]);
    },
    [cleanupStreams],
  );

  return (
    <>
      <PageHeader
        title="AI Chat"
        subtitle="Multi-agent chat with live WebSocket trace events, RAG citations, model selection, and instant HITL approvals."
        actions={
          <button type="button" className="btn" onClick={() => setShowModels((v) => !v)}>
            {showModels
              ? "Hide Model Selector"
              : modelChoice
                ? `${modelChoice.provider}: ${modelChoice.model}`
                : "Select Model"}
          </button>
        }
      />
      {error && <ErrorBanner message={error} />}
      {showModels && <ModelSelector workspaceId={ws} accessToken={token} onSelect={setModelChoice} />}

      {approvals.length > 0 && (
        <section className="card" aria-label="Pending approvals">
          <h3 style={{ marginBottom: "0.45rem" }}>Pending Approvals ({approvals.length})</h3>
          {approvals.map((ap) => {
            const inFlight = decidingIds.get(ap.id);
            return (
              <div key={ap.id} className="row-between approval-bar-item">
                <div>
                  <strong>{ap.kind}</strong> — {ap.summary} <StatusBadge status={ap.risk_level} />
                </div>
                <div className="row">
                  <button
                    type="button"
                    className="btn primary sm"
                    disabled={Boolean(inFlight)}
                    onClick={() => void handleDecision(ap, "approve")}
                  >
                    {inFlight === "approve" && <Spinner size={12} />}
                    <span>{inFlight === "approve" ? "Approving..." : "Approve"}</span>
                  </button>
                  <button
                    type="button"
                    className="btn danger sm"
                    disabled={Boolean(inFlight)}
                    onClick={() => void handleDecision(ap, "reject")}
                  >
                    {inFlight === "reject" && <Spinner size={12} />}
                    <span>{inFlight === "reject" ? "Rejecting..." : "Reject"}</span>
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}

      <div className="chat-shell">
        <aside className="card">
          <div className="row-between" style={{ marginBottom: "0.75rem" }}>
            <h3 style={{ margin: 0 }}>Conversations</h3>
            <button type="button" className="btn sm" onClick={() => handleSelectConversation(null)}>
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
                  type="button"
                  className={`nav-item ${activeConvId === c.id ? "active" : ""}`}
                  onClick={() => handleSelectConversation(c.id)}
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
              <EmptyState text="Start a conversation or try one of these live multi-agent workflows:">
                <div className="starter-grid">
                  {STARTER_PROMPTS.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      className="starter-card"
                      onClick={() => void handleSend(item.text)}
                    >
                      <span className="starter-label">{item.label}</span>
                      <span>{item.text}</span>
                    </button>
                  ))}
                </div>
              </EmptyState>
            ) : (
              messages.map((m) => (
                <div key={m.id} className={`chat-bubble ${m.role === "user" ? "user" : "assistant"}`}>
                  <div>{m.content}</div>
                  {m.citations.length > 0 && (
                    <div className="row" style={{ marginTop: "0.55rem" }}>
                      {m.citations.map((c, idx) => {
                        const label = c.title || c.file_name || c.source || `source-${idx + 1}`;
                        const href = (c as { url?: string }).url || (c.source?.startsWith("http") ? c.source : "");
                        return href ? (
                          <a
                            key={idx}
                            href={href}
                            target="_blank"
                            rel="noreferrer"
                            className="badge info"
                          >
                            {label}
                          </a>
                        ) : (
                          <span key={idx} className="badge info">
                            {label}
                          </span>
                        );
                      })}
                    </div>
                  )}
                </div>
              ))
            )}

            {(busy || resumingExecId) && (
              <div className="chat-bubble assistant" style={{ display: "inline-flex", alignItems: "center", gap: "0.6rem" }}>
                <span className="typing-dots" aria-hidden="true">
                  <span />
                  <span />
                  <span />
                </span>
                <span className="hint-muted">
                  {resumingExecId ? "Resuming approved workflow..." : "Agents working..."}
                </span>
              </div>
            )}
            <div ref={messagesEndRef} />
          </div>

          {liveEvents.length > 0 && (
            <div>
              <button
                type="button"
                className="trace-toggle"
                onClick={() => setTraceExpanded((v) => !v)}
              >
                {traceExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                <span>Agent trace events ({liveEvents.length})</span>
              </button>
              {traceExpanded && (
                <div className="row" style={{ marginTop: "0.35rem" }}>
                  {liveEvents.map((ev, i) => (
                    <span key={i} className="badge info mono">
                      {ev}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

          <div className="chat-composer">
            <textarea
              ref={textareaRef}
              rows={1}
              className="chat-textarea"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void handleSend();
                }
              }}
              placeholder="Ask Nexora... (Enter to send, Shift+Enter for newline)"
              disabled={busy}
            />
            <button
              type="button"
              className="btn primary"
              onClick={() => void handleSend()}
              disabled={busy || !prompt.trim()}
            >
              {busy && <Spinner size={13} />}
              <span>{busy ? "Sending..." : "Send"}</span>
            </button>
          </div>
        </section>
      </div>
    </>
  );
}
