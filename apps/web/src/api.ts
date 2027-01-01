import type {
  AgentRecord,
  ApprovalItem,
  AuthUser,
  CapabilitiesResponse,
  ConnectivityTestResponse,
  ConversationItem,
  DiscoverModelsResponse,
  ExecutionLogItem,
  ExecutionRecord,
  KGGraphData,
  KnowledgeDoc,
  LLMProviderId,
  MarketplaceAgent,
  MCPServerItem,
  MessageItem,
  MonitoringSummary,
  ProviderCatalogResponse,
  ReadinessResponse,
  ToolRecord,
  WorkflowRecord,
  WorkspaceSummary,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "/api").replace(/\/$/, "");

// Lightweight in-memory stale-while-revalidate cache for sidebar tab switches.
const GET_CACHE_TTL_MS = 10_000;
const getCache = new Map<string, { at: number; data: unknown }>();

export function clearApiCache(prefix = ""): void {
  if (!prefix) {
    getCache.clear();
    return;
  }
  for (const key of getCache.keys()) {
    if (key.includes(prefix)) getCache.delete(key);
  }
}

async function cachedGet<T>(path: string, token: string, ttlMs = GET_CACHE_TTL_MS): Promise<T> {
  const key = `${token.slice(-12)}:${path}`;
  const hit = getCache.get(key);
  if (hit && Date.now() - hit.at < ttlMs) {
    return hit.data as T;
  }
  const data = await request<T>(path, {}, token);
  getCache.set(key, { at: Date.now(), data });
  return data;
}

async function request<T>(path: string, init: RequestInit = {}, token?: string): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (!(init.body instanceof FormData) && init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!resp.ok) {
    let msg = `Request failed (${resp.status})`;
    try {
      const body = await resp.json();
      msg = String(body.detail || body.message || msg);
    } catch {
      /* keep status fallback */
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

export const fetchReadiness = () => request<ReadinessResponse>("/readyz");
export const fetchCapabilities = () => request<CapabilitiesResponse>("/v1/capabilities");

// Auth & Workspaces
export const loginUser = (email: string, password: string) =>
  request<{
    data: { access_token: string; user: AuthUser; workspaces: WorkspaceSummary[] };
  }>("/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });

export const registerUser = (email: string, password: string, display_name: string, workspace_name?: string) =>
  request<{
    data: { access_token: string; user: AuthUser; default_workspace: WorkspaceSummary };
  }>("/v1/auth/register", {
    method: "POST",
    body: JSON.stringify({ email, password, display_name, workspace_name }),
  });

export const fetchMe = (token: string) =>
  request<{ data: { user: AuthUser; workspaces: WorkspaceSummary[] } }>("/v1/auth/me", {}, token);

export const fetchMembers = (ws: string, token: string) =>
  request<{ data: Array<{ user_id: string; email: string; display_name: string; role: string }> }>(
    `/v1/workspaces/${ws}/members`,
    {},
    token,
  );

// Monitoring & Marketplace
export const fetchMonitoringSummary = (ws: string, token: string) =>
  cachedGet<{ data: MonitoringSummary }>(`/v1/workspaces/${ws}/monitoring/summary`, token, 8_000);

export const fetchMarketplace = (ws: string, token: string) =>
  cachedGet<{ data: MarketplaceAgent[] }>(`/v1/workspaces/${ws}/marketplace`, token, 30_000);

// Agents
export const listAgents = (ws: string, token: string) =>
  cachedGet<{ data: AgentRecord[]; meta: { total: number } }>(`/v1/workspaces/${ws}/agents`, token, 15_000);

export const getAgent = (ws: string, id: string, token: string) =>
  request<{ data: AgentRecord }>(`/v1/workspaces/${ws}/agents/${id}`, {}, token);

export const createAgent = async (ws: string, token: string, payload: Record<string, unknown>) => {
  const res = await request<{ data: AgentRecord }>(`/v1/workspaces/${ws}/agents`, { method: "POST", body: JSON.stringify(payload) }, token);
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

export const updateAgent = async (ws: string, id: string, token: string, payload: Record<string, unknown>) => {
  const res = await request<{ data: AgentRecord }>(
    `/v1/workspaces/${ws}/agents/${id}`,
    { method: "PATCH", body: JSON.stringify(payload) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

export const deleteAgent = async (ws: string, id: string, token: string) => {
  const res = await request<{ data: { deleted: boolean } }>(`/v1/workspaces/${ws}/agents/${id}`, { method: "DELETE" }, token);
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

export const duplicateAgent = async (ws: string, id: string, token: string, slug: string, name: string) => {
  const res = await request<{ data: AgentRecord }>(
    `/v1/workspaces/${ws}/agents/${id}/duplicate`,
    { method: "POST", body: JSON.stringify({ slug, name }) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

// Workflows
export const listWorkflows = (ws: string, token: string) =>
  cachedGet<{ data: WorkflowRecord[] }>(`/v1/workspaces/${ws}/workflows`, token, 15_000);

export const getWorkflow = (ws: string, id: string, token: string) =>
  request<{ data: WorkflowRecord }>(`/v1/workspaces/${ws}/workflows/${id}`, {}, token);

export const createWorkflow = async (ws: string, token: string, payload: { slug: string; name: string; description?: string }) => {
  const res = await request<{ data: WorkflowRecord }>(
    `/v1/workspaces/${ws}/workflows`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

export const saveWorkflowGraph = async (ws: string, id: string, token: string, payload: Record<string, unknown>) => {
  const res = await request<{ data: { workflow_id: string; version_number: number; validation: { valid: boolean; errors: Array<{ message: string }> } } }>(
    `/v1/workspaces/${ws}/workflows/${id}/graph`,
    { method: "PUT", body: JSON.stringify(payload) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/`);
  return res;
};

export const validateWorkflowGraph = (ws: string, id: string, token: string, payload: Record<string, unknown>) =>
  request<{ data: { valid: boolean; errors: Array<{ code: string; message: string }>; warnings: Array<{ code: string; message: string }> } }>(
    `/v1/workspaces/${ws}/workflows/${id}/validate`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );

// Executions & Conversations
export const startExecution = (ws: string, token: string, payload: Record<string, unknown>) =>
  request<{ data: ExecutionRecord }>(
    `/v1/workspaces/${ws}/executions`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );

export const listExecutions = (ws: string, token: string, status?: string) =>
  request<{ data: ExecutionRecord[]; meta: { total: number } }>(
    `/v1/workspaces/${ws}/executions${status ? `?status=${encodeURIComponent(status)}` : ""}`,
    {},
    token,
  );

export const getExecution = (ws: string, id: string, token: string) =>
  request<{ data: ExecutionRecord }>(`/v1/workspaces/${ws}/executions/${id}`, {}, token);

export const getExecutionLogs = (ws: string, id: string, token: string) =>
  request<{ data: ExecutionLogItem[] }>(`/v1/workspaces/${ws}/executions/${id}/logs`, {}, token);

export const cancelExecution = (ws: string, id: string, token: string) =>
  request<{ data: ExecutionRecord }>(`/v1/workspaces/${ws}/executions/${id}/cancel`, { method: "POST" }, token);

export function executionEventsUrl(ws: string, executionId: string): string {
  return `${API_BASE}/v1/workspaces/${ws}/executions/${executionId}/events`;
}

export function executionWsUrl(ws: string, executionId: string, token: string): string {
  const base = API_BASE.startsWith("http")
    ? API_BASE.replace(/^http/i, "ws")
    : `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}${API_BASE}`;
  return `${base}/v1/workspaces/${ws}/executions/${executionId}/ws?token=${encodeURIComponent(token)}`;
}

export const listConversations = (ws: string, token: string) =>
  request<{ data: ConversationItem[] }>(`/v1/workspaces/${ws}/conversations`, {}, token);

export const listMessages = (ws: string, convId: string, token: string) =>
  request<{ data: MessageItem[] }>(`/v1/workspaces/${ws}/conversations/${convId}/messages`, {}, token);

// Models & Providers
export const fetchProviderCatalog = (ws: string, token: string) =>
  request<ProviderCatalogResponse>(`/v1/workspaces/${ws}/models/catalog`, {}, token);

export const discoverProviderModels = (
  ws: string,
  token: string,
  payload: { provider: LLMProviderId; provider_id?: string | null; base_url?: string | null; api_key?: string | null },
) =>
  request<DiscoverModelsResponse>(
    `/v1/workspaces/${ws}/models/discover`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );

export const saveProviderConfig = (ws: string, token: string, payload: Record<string, unknown>) =>
  request<{ data: { id: string } }>(
    `/v1/workspaces/${ws}/models/providers`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );

export const testSavedProvider = (ws: string, token: string, providerId: string) =>
  request<ConnectivityTestResponse>(
    `/v1/workspaces/${ws}/models/providers/${providerId}/test`,
    { method: "POST" },
    token,
  );

// Approvals
export const listApprovals = (ws: string, token: string, status = "PENDING", bypassCache = false) => {
  const path = `/v1/workspaces/${ws}/approvals?status=${status}`;
  return bypassCache
    ? request<{ data: ApprovalItem[] }>(path, {}, token)
    : cachedGet<{ data: ApprovalItem[] }>(path, token, 5_000);
};

export const approveItem = async (ws: string, id: string, token: string, reason = "") => {
  const res = await request<{ data: ApprovalItem & { execution?: { id: string; status: string } } }>(
    `/v1/workspaces/${ws}/approvals/${id}/approve`,
    { method: "POST", body: JSON.stringify({ reason }) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/approvals`);
  clearApiCache(`/v1/workspaces/${ws}/monitoring`);
  return res;
};

export const rejectItem = async (ws: string, id: string, token: string, reason = "") => {
  const res = await request<{ data: ApprovalItem & { execution?: { id: string; status: string } } }>(
    `/v1/workspaces/${ws}/approvals/${id}/reject`,
    { method: "POST", body: JSON.stringify({ reason }) },
    token,
  );
  clearApiCache(`/v1/workspaces/${ws}/approvals`);
  clearApiCache(`/v1/workspaces/${ws}/monitoring`);
  return res;
};

// Knowledge Base & Knowledge Graph
export const listDocuments = (ws: string, token: string) =>
  request<{ data: KnowledgeDoc[] }>(`/v1/workspaces/${ws}/documents`, {}, token);

export const uploadDocument = (ws: string, token: string, file: File, visibility: "private" | "workspace") => {
  const form = new FormData();
  form.append("file", file);
  form.append("visibility", visibility);
  return request<{ data: Record<string, unknown> }>(
    `/v1/workspaces/${ws}/documents`,
    { method: "POST", body: form },
    token,
  );
};

export const searchDocuments = (ws: string, token: string, query: string) =>
  request<{ data: { results: Array<Record<string, unknown>>; citations: Array<{ source: string; snippet: string }>; quarantined_chunks: number } }>(
    `/v1/workspaces/${ws}/documents/search`,
    { method: "POST", body: JSON.stringify({ query, top_k: 5 }) },
    token,
  );

export const deleteDocument = (ws: string, id: string, token: string) =>
  request<{ data: { deleted: boolean } }>(`/v1/workspaces/${ws}/documents/${id}`, { method: "DELETE" }, token);

export const fetchKGGraph = (ws: string, token: string) =>
  request<{ data: KGGraphData }>(`/v1/workspaces/${ws}/kg/graph`, {}, token);

export const fetchKGPath = (ws: string, token: string, source: string, target: string) =>
  request<{ data: { found: boolean; hops?: number; path: string[]; edges: Array<Record<string, unknown>> } }>(
    `/v1/workspaces/${ws}/kg/path?source=${encodeURIComponent(source)}&target=${encodeURIComponent(target)}`,
    {},
    token,
  );

// MCP Tools & Servers
export const listTools = (ws: string, token: string) =>
  request<{ data: ToolRecord[] }>(`/v1/workspaces/${ws}/tools`, {}, token);

export const listMCPServers = (ws: string, token: string) =>
  request<{ data: MCPServerItem[] }>(`/v1/workspaces/${ws}/mcp/servers`, {}, token);

export const registerMCPServer = (ws: string, token: string, payload: Record<string, unknown>) =>
  request<{ data: MCPServerItem }>(
    `/v1/workspaces/${ws}/mcp/servers`,
    { method: "POST", body: JSON.stringify(payload) },
    token,
  );

export const discoverMCPTools = (ws: string, token: string, serverId: string) =>
  request<{ data: { tools: ToolRecord[] } }>(
    `/v1/workspaces/${ws}/mcp/servers/${serverId}/discover`,
    { method: "POST" },
    token,
  );

export const executeTool = (ws: string, token: string, name: string, argumentsObj: Record<string, unknown>, approved = false) =>
  request<{ data: { ok: boolean; output: unknown; error?: string; latency_ms: number } }>(
    `/v1/workspaces/${ws}/tools/${encodeURIComponent(name)}/execute`,
    { method: "POST", body: JSON.stringify({ arguments: argumentsObj, approved }) },
    token,
  );
