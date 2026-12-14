from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Version = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$")]
DocumentCode = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,63}$")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400_000)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Strategy = Literal["vector", "keyword", "hybrid"]
DocumentState = Literal["DRAFT", "ACTIVE", "ARCHIVED"]
AccessLevel = Literal["PUBLIC", "INTERNAL", "DEPARTMENT_ONLY", "ADMIN_ONLY"]
Mode = Literal["rag", "direct"]
ModelStatus = Literal["answered", "insufficient_context", "clarification_required", "conflicting_sources", "refused"]
RunStatus = Literal[
    "answered", "insufficient_context", "clarification_required", "conflicting_sources", "refused", "provider_error",
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentInfo(Input):
    title: Title
    category: Label
    department: Label | None = None
    language: Literal["ru", "en", "other"] = "ru"
    version: Version = "1.0"
    status: DocumentState = "DRAFT"
    access_level: AccessLevel = "INTERNAL"
    effective_from: AwareDatetime
    effective_until: AwareDatetime | None = None
    metadata: dict[str, Annotated[str, Field(max_length=400)]] = Field(default_factory=dict, max_length=30)

    @model_validator(mode="after")
    def check_visibility(self):
        if self.effective_until and self.effective_until <= self.effective_from:
            raise ValueError("effective_until must be after effective_from")
        if self.access_level == "DEPARTMENT_ONLY" and not self.department:
            raise ValueError("Department required for DEPARTMENT_ONLY")
        if any(len(key) > 60 for key in self.metadata):
            raise ValueError("Metadata key exceeds 60 characters")
        return self


class DocumentUpload(DocumentInfo):
    document_code: DocumentCode


class DocumentCreate(DocumentUpload):
    content: Content


class DocumentPatch(Input):
    title: Title | None = None
    category: Label | None = None
    department: Label | None = None
    content: Content | None = None
    language: Literal["ru", "en", "other"] | None = None
    status: DocumentState | None = None
    access_level: AccessLevel | None = None
    effective_from: AwareDatetime | None = None
    effective_until: AwareDatetime | None = None
    metadata: dict[str, str] | None = None


class DocumentSummary(DocumentUpload):
    id: UUID
    created_at: datetime
    updated_at: datetime
    checksum: str
    synthetic: bool
    indexed_chunks: int = 0


class DocumentDetail(DocumentSummary):
    content: str


class DocumentPage(BaseModel):
    items: list[DocumentSummary]
    categories: list[str]
    total: int


class AccessOut(BaseModel):
    role: Literal["ADMIN", "EMPLOYEE"]
    department: str | None
    can_debug: bool
    can_manage_documents: bool
    can_manage_configurations: bool
    can_use_lab: bool


class Setup(BaseModel):
    enabled: bool
    access: AccessOut


class Parameters(Input):
    provider: Literal["openai_compatible"] = "openai_compatible"
    llm_model_id: ModelId
    embedding_model_id: ModelId | None = None
    chunk_size: int = Field(default=512, ge=32, le=2048)
    chunk_overlap: int = Field(default=64, ge=0)
    retrieval_top_k: int = Field(default=5, ge=1, le=30)
    retrieval_strategy: Strategy = "vector"
    similarity_threshold: float = Field(default=0.25, ge=-1, le=1, allow_inf_nan=False)
    temperature: float = Field(default=0.2, ge=0, le=2, allow_inf_nan=False)
    top_p: float = Field(default=0.9, gt=0, le=1, allow_inf_nan=False)
    max_tokens: int = Field(default=768, ge=32, le=8192)
    timeout_seconds: float = Field(default=120, gt=0, le=300)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    context_window: int = Field(default=10000, ge=2048, le=262144)
    context_budget: int = Field(default=4096, ge=32, le=32768)
    prompt_version: Literal["v1"] = "v1"
    require_citations: bool = True
    allow_abstention: bool = True

    @model_validator(mode="after")
    def check_budgets(self):
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        if self.context_budget + self.max_tokens + 256 > self.context_window:
            raise ValueError("context_budget and max_tokens exceed the context window allowance")
        return self


class ConfigurationCreate(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    parameters: Parameters


class ConfigurationOut(ConfigurationCreate):
    id: UUID
    version: int
    created_at: datetime
    index_state: Literal["Index Ready", "Reindex Required", "Indexing", "Index Failed"]
    index_version: UUID | None


class IndexRequest(Input):
    configuration_id: UUID | None = None


class IndexOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    embedding_model_id: str
    embedding_dimension: int | None
    chunk_size: int
    chunk_overlap: int
    corpus_version: str | None
    status: Literal["PENDING", "PROCESSING", "READY", "FAILED"]
    target_document_id: UUID | None
    chunk_count: int
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class SearchFilters(Input):
    category: Label | None = None
    document_code: DocumentCode | None = None
    version: Version | None = None
    metadata: dict[str, Annotated[str, Field(max_length=400)]] = Field(default_factory=dict, max_length=10)
    status: Literal["ACTIVE", "ARCHIVED"] = "ACTIVE"


class RetrieveRequest(Input):
    question: Question
    configuration_id: UUID | None = None
    filters: SearchFilters = Field(default_factory=SearchFilters)


class ChatRequest(RetrieveRequest):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"question": "Как обрабатываются критические инциденты?", "mode": "rag"}]},
    )
    conversation_id: UUID | None = None
    mode: Mode = "rag"
    include_debug: bool = False


class RetrievedChunk(BaseModel):
    document_id: UUID
    document_code: str
    document_title: str
    document_version: str
    chunk_id: UUID
    chunk_index: int
    chunk_content: str
    retrieval_rank: int
    retrieval_strategy: Strategy
    score: float
    score_type: Literal["cosine_similarity", "ts_rank_cd", "rrf", "injected"]
    metadata: dict
    token_count: int


class RetrieveOut(BaseModel):
    results: list[RetrievedChunk]
    configuration_id: UUID
    corpus_version: str
    index_version: UUID
    latency: dict[str, float]
    embedding_token_usage: dict | None


class Citation(BaseModel):
    document_id: UUID
    document_code: str
    document_title: str
    document_version: str
    chunk_id: UUID
    chunk_index: int
    page: int | None = None


class Generated(Input):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24_000)]
    status: ModelStatus
    citations: list[str] = Field(max_length=50)


class RunDebug(BaseModel):
    retrieved_chunks: list[RetrievedChunk]
    context_chunks: list[RetrievedChunk]
    excluded_chunks: list[dict]
    context: str | None = None
    prompt: list[dict[str, str]] | None = None
    raw_response: str | None = None
    model_status: ModelStatus | None = None
    finish_reason: str | None = None
    validation_errors: list[str]
    warnings: list[str]
    error_code: str | None = None
    diagnostics_available: bool = True
    stage_timings: dict[str, float] = Field(default_factory=dict)
    embedding_token_usage: dict | None = None


class RunOut(BaseModel):
    run_id: UUID
    conversation_id: UUID | None
    question: str
    answer: str
    status: RunStatus
    mode: Mode
    citations: list[Citation]
    model_id: str
    embedding_model_id: str | None
    rag_config_id: UUID
    configuration_snapshot: dict
    corpus_version: str | None
    index_version: UUID | None
    prompt_version: str
    trace_id: str | None
    latency_ms: float
    latency: dict[str, float]
    token_usage: dict | None
    embedding_token_usage: dict | None
    validation_errors: list[str]
    warnings: list[str]
    error_code: str | None
    debug: RunDebug | None = None
    created_at: datetime


class ConversationCreate(Input):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] = "Новый диалог"


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    id: UUID
    run_id: UUID
    role: Literal["user", "assistant"]
    content: str
    status: RunStatus
    citations: list[Citation]
    created_at: datetime


class ConversationDetail(ConversationSummary):
    messages: list[MessageOut]


class ProviderModel(BaseModel):
    id: str
    kind: Literal["llm", "embedding", "unknown"]


class ProviderHealth(BaseModel):
    available: bool
    model_id: str | None
    models: list[ProviderModel] = Field(default_factory=list)
    error_code: str | None = None
    latency_ms: float


class ProviderModels(BaseModel):
    llm: ProviderHealth
    embedding: ProviderHealth


class Health(ProviderModels):
    status: Literal["ok", "degraded"]
    pgvector: str | None
    langfuse: Literal["disabled", "configured", "unavailable"]


class LabScenario(BaseModel):
    id: UUID
    symptoms: str
    task: str
    active: bool
