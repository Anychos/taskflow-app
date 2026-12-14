from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.database import Base
from app.models import utcnow


class Profile(Base):
    __tablename__ = "ai_profiles"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(12), default="EMPLOYEE")
    department: Mapped[str | None] = mapped_column(String(60))
    categories: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    qa_access: Mapped[bool] = mapped_column(default=False)
    lab_account: Mapped[bool] = mapped_column(default=False)
    fault_profile: Mapped[str | None] = mapped_column(String(7))


class Document(Base):
    __tablename__ = "ai_documents"
    __table_args__ = (
        UniqueConstraint("document_code", "version", name="uq_ai_document_version"),
        Index("ix_ai_documents_category", "category", "status"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_code: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(240))
    category: Mapped[str] = mapped_column(String(60))
    department: Mapped[str | None] = mapped_column(String(60))
    content: Mapped[str]
    language: Mapped[str] = mapped_column(String(12))
    version: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(10))
    access_level: Mapped[str] = mapped_column(String(16))
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attributes: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    page_starts: Mapped[list] = mapped_column(JSONB, default=list)
    checksum: Mapped[str] = mapped_column(String(64))
    synthetic: Mapped[bool] = mapped_column(default=False)


class Configuration(Base):
    __tablename__ = "ai_configurations"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_ai_config_version"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(80))
    version: Mapped[int]
    parameters: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IndexVersion(Base):
    __tablename__ = "ai_indexes"
    __table_args__ = (Index("ix_ai_indexes_lookup", "signature", "status", "created_at"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    signature: Mapped[str] = mapped_column(String(64))
    embedding_model_id: Mapped[str] = mapped_column(String(240))
    embedding_dimension: Mapped[int | None]
    chunk_size: Mapped[int]
    chunk_overlap: Mapped[int]
    corpus_version: Mapped[str | None] = mapped_column(String(64))
    parameters: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="PENDING")
    target_document_id: Mapped[UUID | None] = mapped_column(ForeignKey("ai_documents.id"))
    chunk_count: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Chunk(Base):
    __tablename__ = "ai_chunks"
    __table_args__ = (
        UniqueConstraint("index_version", "document_id", "chunk_index", name="uq_ai_chunk_position"),
        Index("ix_ai_chunk_search", "search_terms", postgresql_using="gin"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("ai_documents.id"))
    chunk_index: Mapped[int]
    content: Mapped[str]
    section_title: Mapped[str | None]
    token_count: Mapped[int]
    attributes: Mapped[dict] = mapped_column("metadata", JSONB)
    embedding: Mapped[list] = mapped_column(Vector())
    embedding_model_id: Mapped[str] = mapped_column(String(240))
    embedding_dimension: Mapped[int]
    index_version: Mapped[UUID] = mapped_column(ForeignKey("ai_indexes.id", ondelete="CASCADE"))
    search_terms: Mapped[str] = mapped_column(TSVECTOR)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conversation(Base):
    __tablename__ = "ai_conversations"
    __table_args__ = (Index("ix_ai_conversation_owner", "user_id", "updated_at"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Run(Base):
    __tablename__ = "ai_runs"
    __table_args__ = (Index("ix_ai_run_owner", "user_id", "created_at"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID | None] = mapped_column(ForeignKey("ai_conversations.id", ondelete="SET NULL"))
    configuration_id: Mapped[UUID] = mapped_column(ForeignKey("ai_configurations.id"))
    question: Mapped[str]
    answer: Mapped[str]
    mode: Mapped[str] = mapped_column(String(10))
    configuration_snapshot: Mapped[dict] = mapped_column(JSONB)
    model_id: Mapped[str] = mapped_column(String(240))
    embedding_model_id: Mapped[str | None] = mapped_column(String(240))
    corpus_version: Mapped[str | None] = mapped_column(String(64))
    index_version: Mapped[UUID | None]
    prompt_version: Mapped[str] = mapped_column(String(32))
    trace_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    token_usage: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    latency: Mapped[dict] = mapped_column(JSONB)
    citations: Mapped[list] = mapped_column(JSONB)
    sources: Mapped[list] = mapped_column(JSONB)
    diagnostics: Mapped[dict] = mapped_column(JSONB)
    fault_profile: Mapped[str | None] = mapped_column(String(7))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Message(Base):
    __tablename__ = "ai_messages"
    __table_args__ = (Index("ix_ai_messages_conversation", "conversation_id", "created_at"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("ai_conversations.id", ondelete="CASCADE"))
    run_id: Mapped[UUID] = mapped_column(ForeignKey("ai_runs.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    content: Mapped[str]
    model_id: Mapped[str | None] = mapped_column(String(240))
    rag_config_id: Mapped[UUID] = mapped_column(ForeignKey("ai_configurations.id"))
    trace_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
