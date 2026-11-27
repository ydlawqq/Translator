/**
 * Typed API client for the Translator backend.
 * Mirrors docs/API_CONTRACTS.md and backend/app/schemas/*.py exactly.
 * All paths are relative — Next.js rewrites proxy /api/* to the backend.
 */

// ---------------------------------------------------------------------------
// Types (mirroring backend/app/schemas)
// ---------------------------------------------------------------------------

export interface Paper {
  arxiv_id: string;
  title: string;
  authors: string[];
  abstract: string | null;
  published: string | null;
  updated: string | null;
  categories: string[];
  primary_category: string | null;
  pdf_url: string;
  abs_url: string;
  comment: string | null;
  version: number;
  relevance_score: number | null;
}

export interface PaperDetails extends Paper {
  has_source: boolean | null;
}

export interface SearchFilters {
  categories: string[];
  date_from: string | null;
  date_to: string | null;
  authors: string[];
  max_results: number;
  sort_by: "relevance" | "submittedDate";
}

export interface SearchRequest {
  query: string;
  filters?: Partial<SearchFilters>;
  page?: number;
}

export interface SearchResponse {
  search_id: string;
  query: string;
  filters: SearchFilters;
  papers: Paper[];
  total: number;
  page: number;
  created_at: string;
}

export interface HealthResponse {
  status: string;
  app: string;
  version: string;
  research_agent_configured: boolean;
  translation_providers: string[];
  database: boolean;
}

export interface AgentChatRequest {
  session_id: string | null;
  message: string;
  /** true = disable the provider thinking phase where supported (faster first token). */
  fast?: boolean;
}

export type AgentRole = "user" | "assistant" | "tool";

export interface AgentMessage {
  id: string;
  role: AgentRole;
  content: string;
  tool_name: string | null;
  created_at: string;
}

export interface AgentSessionSummary {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface AgentSessionListResponse {
  sessions: AgentSessionSummary[];
}

export interface AgentSessionDetail {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: AgentMessage[];
}

export interface ProviderInfo {
  id: string;
  name: string;
  available: boolean;
  models_count: number;
  message: string | null;
}

export interface PricingInfo {
  input_per_1m: number;
  output_per_1m: number;
  currency: string;
}

export interface ModelInfo {
  model_id: string;
  provider_id: string;
  display_name: string;
  description: string | null;
  context_window: number | null;
  available: boolean;
  pricing: PricingInfo | null;
  message: string | null;
}

export interface EstimateCostRequest {
  model_id: string;
  arxiv_id: string;
  target_language: string;
}

export interface EstimateCostResponse {
  model_id: string;
  arxiv_id: string;
  estimated_input_tokens: number | null;
  estimated_output_tokens: number | null;
  estimated_cost: number | null;
  currency: string;
  cost_estimation_available: boolean;
  message: string | null;
}

export type TranslationMode = "auto" | "latex" | "pdf";

export interface TranslationSettings {
  mode: TranslationMode;
  chunk_char_limit: number;
  keep_glossary: boolean;
  max_blocks_per_call: number;
}

export type TaskStatus =
  | "queued"
  | "downloading"
  | "extracting"
  | "processing"
  | "translating"
  | "generating_pdf"
  | "completed"
  | "failed"
  | "cancelled";

export const STAGE_ORDER: TaskStatus[] = [
  "queued",
  "downloading",
  "extracting",
  "processing",
  "translating",
  "generating_pdf",
  "completed",
];

export interface TranslationCreateRequest {
  arxiv_id: string;
  target_language: string;
  model_id: string;
  settings?: Partial<TranslationSettings>;
  budget_limit_usd?: number | null;
}

export interface TranslationCreateResponse {
  task_id: string;
  status: string;
  detail: string | null;
}

export interface TranslationResultInfo {
  download_url: string;
  file_size: number | null;
  pages: number | null;
  mode: TranslationMode | null;
}

export interface TranslationTaskResponse {
  task_id: string;
  arxiv_id: string;
  paper_title: string | null;
  target_language: string;
  model_id: string;
  status: TaskStatus;
  status_message: string | null;
  progress_percent: number;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  estimated_cost: number | null;
  actual_cost: number | null;
  tokens_used: Record<string, number>;
  result: TranslationResultInfo | null;
  error: string | null;
  settings: TranslationSettings | null;
}

export interface CancelResponse {
  task_id: string;
  status: TaskStatus;
  detail: string | null;
}

export interface LanguageInfo {
  code: string;
  name: string;
}

export interface HistoryItem {
  item_id: string;
  type: "search" | "translation";
  title: string;
  status: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface UserSettings {
  default_target_language: string | null;
  default_translation_model: string | null;
}

// SSE payloads ---------------------------------------------------------------

export interface AgentSessionEvent {
  session_id: string;
  title: string;
}

export interface AgentDeltaEvent {
  content: string;
}

/** Ephemeral thinking tokens (GLM-style reasoning); not stored in history. */
export interface AgentReasoningEvent {
  content: string;
}

export interface AgentToolEvent {
  tool: string;
  status: "running" | "done";
  detail: string | null;
}

export interface AgentResultsEvent {
  papers: Paper[];
  query: string;
  total: number;
}

export interface AgentDoneEvent {
  session_id: string;
  message_id: string;
}

export interface AgentErrorEvent {
  code: string;
  message: string;
  hint: string | null;
}

export interface TaskStatusEvent {
  task_id: string;
  status: TaskStatus;
  progress_percent: number;
  status_message: string | null;
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function parseErrorDetail(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body?.detail === "string" && body.detail) return body.detail;
    if (body?.detail != null) return JSON.stringify(body.detail);
  } catch {
    // ignore JSON parse errors on error responses
  }
  return `Ошибка запроса (HTTP ${res.status})`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      ...(init?.body != null ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (!res.ok) {
    throw new ApiError(res.status, await parseErrorDetail(res));
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// SSE parsing (for POST /api/agent/chat streaming)
// ---------------------------------------------------------------------------

export interface SSEEvent {
  event: string;
  data: string;
}

function parseRawSSEBlock(block: string): SSEEvent | null {
  let event = "message";
  const dataLines: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trimStart());
    }
  }
  if (event === "message" && dataLines.length === 0) return null;
  return { event, data: dataLines.join("\n") };
}

/**
 * Reads a `text/event-stream` response (e.g. from POST /api/agent/chat) and
 * invokes `onEvent` for every parsed event. Blocks until the stream ends.
 */
export async function consumeSSEStream(
  response: Response,
  onEvent: (event: SSEEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  if (!response.body) {
    throw new ApiError(response.status, "Ответ не содержит тела потока");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const processBlock = (raw: string) => {
    const normalized = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    const parsed = parseRawSSEBlock(normalized);
    if (parsed) onEvent(parsed);
  };

  try {
    for (;;) {
      if (signal?.aborted) {
        await reader.cancel();
        return;
      }
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let sep = buffer.indexOf("\n\n");
      while (sep !== -1) {
        processBlock(buffer.slice(0, sep));
        buffer = buffer.slice(sep + 2);
        sep = buffer.indexOf("\n\n");
      }
    }
    if (buffer.trim().length > 0) processBlock(buffer);
  } finally {
    reader.releaseLock();
  }
}

// ---------------------------------------------------------------------------
// Endpoints
// ---------------------------------------------------------------------------

export const api = {
  health(): Promise<HealthResponse> {
    return request<HealthResponse>("/api/health");
  },

  search(body: SearchRequest): Promise<SearchResponse> {
    return request<SearchResponse>("/api/search", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  getSearch(searchId: string): Promise<SearchResponse> {
    return request<SearchResponse>(`/api/search/${encodeURIComponent(searchId)}`);
  },

  getPaper(arxivId: string): Promise<PaperDetails> {
    return request<PaperDetails>(`/api/papers/${encodeURIComponent(arxivId)}`);
  },

  getAgentSessions(): Promise<AgentSessionListResponse> {
    return request<AgentSessionListResponse>("/api/agent/sessions");
  },

  getAgentSession(sessionId: string): Promise<AgentSessionDetail> {
    return request<AgentSessionDetail>(
      `/api/agent/sessions/${encodeURIComponent(sessionId)}`
    );
  },

  /**
   * Starts the agent chat SSE stream. Consume the returned Response with
   * `consumeSSEStream`. Event names: session, delta, tool, results, done, error.
   */
  async agentChat(
    body: AgentChatRequest,
    signal?: AbortSignal
  ): Promise<Response> {
    const res = await fetch("/api/agent/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify(body),
      signal,
    });
    if (!res.ok) {
      throw new ApiError(res.status, await parseErrorDetail(res));
    }
    return res;
  },

  getProviders(): Promise<{ providers: ProviderInfo[] }> {
    return request("/api/translation/providers");
  },

  getModels(providerId?: string): Promise<{ models: ModelInfo[] }> {
    const query = providerId
      ? `?provider_id=${encodeURIComponent(providerId)}`
      : "";
    return request(`/api/translation/models${query}`);
  },

  getModel(modelId: string): Promise<ModelInfo> {
    return request(`/api/translation/models/${encodeURIComponent(modelId)}`);
  },

  getLanguages(): Promise<{ languages: LanguageInfo[] }> {
    return request("/api/translation/languages");
  },

  estimateCost(body: EstimateCostRequest): Promise<EstimateCostResponse> {
    return request("/api/translation/estimate-cost", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  createTranslation(
    body: TranslationCreateRequest
  ): Promise<TranslationCreateResponse> {
    return request("/api/translations", {
      method: "POST",
      body: JSON.stringify(body),
    });
  },

  getTranslations(): Promise<{ translations: TranslationTaskResponse[] }> {
    return request("/api/translations");
  },

  getTranslation(taskId: string): Promise<TranslationTaskResponse> {
    return request(`/api/translations/${encodeURIComponent(taskId)}`);
  },

  cancelTranslation(taskId: string): Promise<CancelResponse> {
    return request(
      `/api/translations/${encodeURIComponent(taskId)}/cancel`,
      { method: "POST" }
    );
  },

  retryTranslation(taskId: string): Promise<TranslationCreateResponse> {
    return request(
      `/api/translations/${encodeURIComponent(taskId)}/retry`,
      { method: "POST" }
    );
  },

  getHistory(limit = 50): Promise<{ items: HistoryItem[] }> {
    return request(`/api/history?limit=${limit}`);
  },

  deleteHistoryItem(itemId: string): Promise<void> {
    return request(
      `/api/history/${itemId
        .split("/")
        .map(encodeURIComponent)
        .join("/")}`,
      { method: "DELETE" }
    );
  },

  getSettings(): Promise<{ settings: UserSettings }> {
    return request("/api/settings");
  },

  putSettings(body: UserSettings): Promise<{ settings: UserSettings }> {
    return request("/api/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    });
  },
};

// ---------------------------------------------------------------------------
// Small shared helpers
// ---------------------------------------------------------------------------

export const ACTIVE_TASK_STATUSES: TaskStatus[] = [
  "queued",
  "downloading",
  "extracting",
  "processing",
  "translating",
  "generating_pdf",
];

export function isTaskActive(status: TaskStatus): boolean {
  return ACTIVE_TASK_STATUSES.includes(status);
}

export function paperPdfUrl(arxivId: string): string {
  return `/api/papers/${encodeURIComponent(arxivId)}/pdf`;
}
