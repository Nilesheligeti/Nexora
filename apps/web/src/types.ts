export type PageId =
  | "dashboard"
  | "chat"
  | "studio"
  | "marketplace"
  | "workflows"
  | "executions"
  | "knowledge"
  | "kg"
  | "mcp"
  | "models"
  | "approvals"
  | "history"
  | "monitoring"
  | "settings";

export interface AuthUser {
  id: string;
  email: string;
  display_name: string;
  role: string;
}

export interface WorkspaceSummary {
  id: string;
  slug: string;
  name: string;
  role: string;
}

export interface DependencyCheck {
  status: string;
  schema?: string;
  url?: string;
  latency_ms?: number | null;
  error?: string;
}

export interface ReadinessResponse {
  status: "ready" | "degraded";
  service: string;
  checks: {
    postgres: DependencyCheck;
    redis: DependencyCheck;
    ai_engine: DependencyCheck;
  };
}

export interface CapabilitiesResponse {
  service: string;
  version: string;
  env: string;
  features: {
    safety_fail_closed: boolean;
    grounding_verification: boolean;
    evidence_quality: boolean;
    web_hitl: boolean;
    agent_memory: boolean;
  };
  uploads: {
    max_bytes: number;
    embedding_backend: string;
  };
  ai_engine: {
    status?: string;
    default_provider?: string;
    providers?: Record<string, { configured: boolean; default_model: string | null }>;
    aliases?: Record<string, string>;
  };
}

export type LLMProviderId = "ollama" | "groq" | "gemini" | "deepseek" | "openai";

export interface ProviderCatalogEntry {
  id: LLMProviderId;
  label: string;
  local: boolean;
  requires_key: boolean;
  configured: boolean;
  workspace_provider_id: string | null;
  reachable?: boolean | null;
  model_count?: number;
  default_model?: string | null;
  is_default: boolean;
}

export interface ProviderCatalogResponse {
  data: { default_provider: LLMProviderId; providers: ProviderCatalogEntry[] };
}

export interface DiscoveredModel {
  id: string;
  label: string;
  provider: LLMProviderId;
  supports_streaming: boolean;
  context_window?: number | null;
}

export interface DiscoverModelsResponse {
  data: {
    provider: LLMProviderId;
    models: DiscoveredModel[];
    error_code?: string;
    error?: string;
  };
}

export interface ConnectivityTestResponse {
  data: {
    provider_id?: string;
    reachable: boolean;
    authenticated?: boolean | null;
    http_status?: number | null;
    model_count?: number;
    latency_ms?: number | null;
    error_code?: string;
    reason?: string;
    error?: string;
  };
}

export interface MonitoringSummary {
  counts: {
    agents: number;
    workflows: number;
    documents: number;
    providers: number;
    pending_approvals: number;
    executions_total: number;
  };
  executions_by_status: Record<string, number>;
  usage: {
    tokens_prompt: number;
    tokens_completion: number;
    cost_usd: number;
  };
  health: {
    postgres: DependencyCheck;
    redis: DependencyCheck;
    ai_engine: DependencyCheck;
  };
}

export interface AgentRecord {
  id: string;
  slug: string;
  name: string;
  description: string;
  agent_type: string;
  status: string;
  active_version_id: string | null;
  created_at: string;
  updated_at: string;
  configuration?: {
    llm_configuration_id: string | null;
    system_prompt: string;
    temperature: number;
    max_steps: number;
    tool_ids: string[];
    grounding_enabled: boolean;
  };
}

export interface MarketplaceAgent {
  agent_id: string;
  name: string;
  role: string;
  description: string;
  capabilities: string[];
  tool_permissions: string[];
  timeout_seconds: number;
  max_retries: number;
  model_alias: string;
}

export interface WorkflowRecord {
  id: string;
  slug: string;
  name: string;
  description: string;
  status: string;
  version_number: number;
  created_at: string;
  updated_at: string;
  nodes?: Array<{
    node_key: string;
    node_type: string;
    label: string;
    agent_id: string | null;
    position_x: number;
    position_y: number;
  }>;
  edges?: Array<{
    edge_key: string;
    source_key: string;
    target_key: string;
    condition_expression: string | null;
    label: string;
  }>;
}

export interface ExecutionEventItem {
  id: string;
  sequence_no: number;
  event_type: string;
  node_key: string | null;
  payload: Record<string, unknown>;
  occurred_at: string;
}

export interface ExecutionLogItem {
  id: string;
  node_key: string | null;
  level: string;
  logger_name: string;
  message: string;
  context: Record<string, unknown>;
  created_at: string;
}

export interface ExecutionRecord {
  id: string;
  status: string;
  input_query: string;
  output_text: string | null;
  workflow_id: string | null;
  agent_id: string | null;
  conversation_id: string | null;
  route: string | null;
  evaluation_score: number | null;
  tokens_prompt: number;
  tokens_completion: number;
  cost_usd: number;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  events?: ExecutionEventItem[];
}

export interface ApprovalItem {
  id: string;
  execution_id: string;
  kind: string;
  risk_level: string;
  summary: string;
  preview_payload: Record<string, unknown>;
  status: string;
  decision_reason: string | null;
  expires_at: string;
  created_at: string;
}

export interface KnowledgeDoc {
  id: string;
  file_name: string;
  visibility: string;
  mime_type: string;
  size_bytes: number;
  page_count: number | null;
  chunk_count: number;
  status: string;
  embedding_profile: string;
  created_at: string;
}

export interface ToolRecord {
  name: string;
  description: string;
  source: string;
  server_id: string | null;
  risk_level: string;
  requires_approval: boolean;
  timeout_seconds: number;
  enabled: boolean;
}

export interface MCPServerItem {
  server_id: string;
  name: string;
  transport: string;
  endpoint_or_command: string;
  default_risk_level: string;
  require_approval_by_default: boolean;
  health_status: string;
}

export interface KGGraphData {
  nodes: Array<{ id: string; label: string; degree: number; frequency: number }>;
  edges: Array<{
    source: string;
    target: string;
    predicate: string;
    file_name: string;
    page_number: number;
    document_id: string;
  }>;
}

export interface ConversationItem {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface MessageItem {
  id: string;
  role: string;
  content: string;
  citations: Array<{ source?: string; title?: string; url?: string; file_name?: string; page_number?: number; snippet?: string }>;
  execution_id: string | null;
  created_at: string;
}
