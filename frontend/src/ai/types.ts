export type Access = {
  role: "ADMIN" | "EMPLOYEE";
  department: string | null;
  can_debug: boolean;
  can_manage_documents: boolean;
  can_manage_configurations: boolean;
  can_use_lab: boolean;
};

export type Setup = { enabled: boolean; access: Access };

export type Configuration = {
  id: string;
  name: string;
  version: number;
  parameters: Parameters;
  index_state: string;
  index_version: string | null;
};

export type Parameters = {
  provider: "openai_compatible";
  llm_model_id: string;
  embedding_model_id: string | null;
  retrieval_strategy: "vector" | "keyword" | "hybrid";
  chunk_size: number;
  chunk_overlap: number;
  retrieval_top_k: number;
  similarity_threshold: number;
  temperature: number;
  top_p: number;
  max_tokens: number;
  timeout_seconds: number;
  seed: number | null;
  context_window: number;
  context_budget: number;
  prompt_version: "v1";
  require_citations: boolean;
  allow_abstention: boolean;
};

export type Provider = {
  available: boolean;
  model_id: string | null;
  models: { id: string; kind: string }[];
  error_code: string | null;
  latency_ms: number;
};

export type Providers = { llm: Provider; embedding: Provider };
export type Health = Providers & { status: string; pgvector: string | null; langfuse: string };

export type IndexJob = {
  id: string;
  status: "PENDING" | "PROCESSING" | "READY" | "FAILED";
  embedding_model_id: string;
  embedding_dimension: number | null;
  chunk_count: number;
  error_message: string | null;
  error_code: string | null;
  corpus_version: string | null;
};

export type DocumentFields = {
  document_code: string;
  title: string;
  category: string;
  department: string | null;
  language: "ru" | "en" | "other";
  version: string;
  status: "DRAFT" | "ACTIVE" | "ARCHIVED";
  access_level: "PUBLIC" | "INTERNAL" | "DEPARTMENT_ONLY" | "ADMIN_ONLY";
  effective_from: string;
  effective_until: string | null;
  metadata: Record<string, string>;
};

export type DocumentSummary = DocumentFields & {
  id: string;
  updated_at: string;
  created_at: string;
  indexed_chunks: number;
  checksum: string;
};

export type Document = DocumentSummary & { content: string };
export type DocumentPage = { items: DocumentSummary[]; categories: string[]; total: number };

export type Citation = {
  chunk_id: string;
  document_id: string;
  document_code: string;
  document_title: string;
  document_version: string;
  chunk_index: number;
  page: number | null;
};

export type Chunk = Citation & {
  chunk_content: string;
  retrieval_rank: number;
  retrieval_strategy: string;
  score_type: string;
  score: number;
  metadata: Record<string, unknown>;
};

export type RunDebug = {
  retrieved_chunks: Chunk[];
  context_chunks: Chunk[];
  excluded_chunks: { chunk_id: string; reason: string }[];
  context: string | null;
  prompt: { role: string; content: string }[] | null;
  raw_response: string | null;
  model_status: string | null;
  finish_reason: string | null;
  diagnostics_available: boolean;
  stage_timings: Record<string, number>;
};

export type Run = {
  run_id: string;
  answer: string;
  question: string;
  status: string;
  mode: "rag" | "direct";
  model_id: string;
  embedding_model_id: string | null;
  trace_id: string | null;
  index_version: string | null;
  corpus_version: string | null;
  prompt_version: string;
  rag_config_id: string;
  configuration_snapshot: Record<string, unknown>;
  latency_ms: number;
  latency: Record<string, number>;
  citations: Citation[];
  validation_errors: string[];
  warnings: string[];
  error_code: string | null;
  token_usage: Record<string, unknown> | null;
  embedding_token_usage: Record<string, unknown> | null;
  debug: RunDebug | null;
};

export type Conversation = { id: string; title: string };
export type ChatMessage = {
  id: string;
  run_id: string;
  role: "user" | "assistant";
  content: string;
  status: string;
  citations: Citation[];
};
export type ConversationDetail = Conversation & { messages: ChatMessage[] };

export type Profile = { id: string; symptoms: string; task: string; active: boolean };
