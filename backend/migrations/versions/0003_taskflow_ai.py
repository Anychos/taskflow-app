"""Add the TaskFlow Knowledge Assistant schema without modifying existing data."""

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

revision = "0003_taskflow_ai"
down_revision = "0002_notification_outbox"


def uuid(name, foreign_key=None, *, primary=False, nullable=False, ondelete=None):
    references = [sa.ForeignKey(foreign_key, ondelete=ondelete)] if foreign_key else []
    return sa.Column(name, sa.Uuid(), *references, primary_key=primary, nullable=nullable)


def string(name, length, *, nullable=False):
    return sa.Column(name, sa.String(length), nullable=nullable)


def timestamp(name, *, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def jsonb(name, *, nullable=False):
    return sa.Column(name, JSONB(), nullable=nullable)


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "ai_profiles",
        uuid("user_id", "users.id", primary=True, ondelete="CASCADE"),
        string("role", 12), string("department", 60, nullable=True), jsonb("categories", nullable=True),
        sa.Column("qa_access", sa.Boolean(), nullable=False), sa.Column("lab_account", sa.Boolean(), nullable=False),
        string("fault_profile", 7, nullable=True),
    )
    op.create_table(
        "ai_documents",
        uuid("id", primary=True), string("document_code", 64), string("title", 240), string("category", 60),
        string("department", 60, nullable=True), sa.Column("content", sa.String(), nullable=False),
        string("language", 12), string("version", 32), string("status", 10), string("access_level", 16),
        timestamp("effective_from"), timestamp("effective_until", nullable=True), timestamp("created_at"),
        timestamp("updated_at"), timestamp("deleted_at", nullable=True), jsonb("metadata"), jsonb("page_starts"),
        string("checksum", 64), sa.Column("synthetic", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("document_code", "version", name="uq_ai_document_version"),
    )
    op.create_index("ix_ai_documents_category", "ai_documents", ["category", "status"])
    op.create_table(
        "ai_configurations",
        uuid("id", primary=True), string("name", 80), sa.Column("version", sa.Integer(), nullable=False),
        jsonb("parameters"), timestamp("created_at"),
        sa.UniqueConstraint("name", "version", name="uq_ai_config_version"),
    )
    op.create_table(
        "ai_indexes",
        uuid("id", primary=True), string("signature", 64), string("embedding_model_id", 240),
        sa.Column("embedding_dimension", sa.Integer()), sa.Column("chunk_size", sa.Integer(), nullable=False),
        sa.Column("chunk_overlap", sa.Integer(), nullable=False), string("corpus_version", 64, nullable=True),
        jsonb("parameters"), string("status", 12), uuid("target_document_id", "ai_documents.id", nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False), string("error_code", 80, nullable=True),
        string("error_message", 500, nullable=True), timestamp("created_at"), timestamp("finished_at", nullable=True),
    )
    op.create_index("ix_ai_indexes_lookup", "ai_indexes", ["signature", "status", "created_at"])
    op.create_table(
        "ai_chunks",
        uuid("id", primary=True), uuid("document_id", "ai_documents.id"),
        sa.Column("chunk_index", sa.Integer(), nullable=False), sa.Column("content", sa.String(), nullable=False),
        sa.Column("section_title", sa.String()), sa.Column("token_count", sa.Integer(), nullable=False),
        jsonb("metadata"), sa.Column("embedding", Vector(), nullable=False), string("embedding_model_id", 240),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        uuid("index_version", "ai_indexes.id", ondelete="CASCADE"),
        sa.Column("search_terms", TSVECTOR(), nullable=False), timestamp("created_at"),
        sa.UniqueConstraint("index_version", "document_id", "chunk_index", name="uq_ai_chunk_position"),
    )
    op.create_index("ix_ai_chunk_search", "ai_chunks", ["search_terms"], postgresql_using="gin")
    op.create_table(
        "ai_conversations",
        uuid("id", primary=True), uuid("user_id", "users.id", ondelete="CASCADE"), string("title", 160),
        timestamp("created_at"), timestamp("updated_at"),
    )
    op.create_index("ix_ai_conversation_owner", "ai_conversations", ["user_id", "updated_at"])
    op.create_table(
        "ai_runs",
        uuid("id", primary=True), uuid("user_id", "users.id", ondelete="CASCADE"),
        uuid("conversation_id", "ai_conversations.id", nullable=True, ondelete="SET NULL"),
        uuid("configuration_id", "ai_configurations.id"),
        sa.Column("question", sa.String(), nullable=False), sa.Column("answer", sa.String(), nullable=False),
        string("mode", 10), jsonb("configuration_snapshot"), string("model_id", 240),
        string("embedding_model_id", 240, nullable=True), string("corpus_version", 64, nullable=True),
        uuid("index_version", nullable=True), string("prompt_version", 32), string("trace_id", 32, nullable=True),
        string("status", 32), jsonb("token_usage", nullable=True), jsonb("latency"),
        jsonb("citations"), jsonb("sources"), jsonb("diagnostics"),
        string("fault_profile", 7, nullable=True), timestamp("created_at"),
    )
    op.create_index("ix_ai_run_owner", "ai_runs", ["user_id", "created_at"])
    op.create_table(
        "ai_messages",
        uuid("id", primary=True), uuid("conversation_id", "ai_conversations.id", ondelete="CASCADE"),
        uuid("run_id", "ai_runs.id", ondelete="CASCADE"), string("role", 12),
        sa.Column("content", sa.String(), nullable=False), string("model_id", 240, nullable=True),
        uuid("rag_config_id", "ai_configurations.id"), string("trace_id", 32, nullable=True),
        string("status", 32), timestamp("created_at"),
    )
    op.create_index("ix_ai_messages_conversation", "ai_messages", ["conversation_id", "created_at"])


def downgrade():
    for table in (
        "ai_messages", "ai_runs", "ai_conversations", "ai_chunks",
        "ai_indexes", "ai_configurations", "ai_documents", "ai_profiles",
    ):
        op.drop_table(table)
