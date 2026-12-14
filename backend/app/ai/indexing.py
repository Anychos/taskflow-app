from hashlib import sha256
import json
import logging
from threading import Event
from time import perf_counter

from sqlalchemy import func, insert, literal_column, select, text, update

from app.ai.ingestion import chunk_text
from app.ai.models import Chunk, Document, IndexVersion
from app.ai.providers import elapsed_ms, embedding_provider
from app.ai.schemas import Parameters
from app.config import settings
from app.database import SessionLocal, engine
from app.errors import ApiError
from app.models import utcnow

logger = logging.getLogger("taskflow.ai")
BATCH_SIZE = 8


def digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def index_signature(parameters: Parameters) -> str:
    return digest([
        str(settings.embedding_base_url), parameters.embedding_model_id,
        parameters.chunk_size, parameters.chunk_overlap, "section-byte4-v1",
    ])


def document_query():
    # Historical versions are available for synthetic drills under the same ACL.
    return select(Document).where(Document.deleted_at.is_(None), Document.status != "DRAFT").order_by(Document.id)


def catalog_digest(db):
    state = db.execute(select(
        Document.document_code, Document.version, Document.checksum, Document.language, Document.page_starts,
        Document.status, Document.access_level, Document.category, Document.department, Document.attributes,
        Document.effective_from, Document.effective_until,
    ).where(Document.deleted_at.is_(None), Document.status != "DRAFT").order_by(Document.document_code, Document.version))
    return digest([list(row) for row in state])


def matching_indexes(parameters):
    return select(IndexVersion).where(IndexVersion.signature == index_signature(parameters))


def ready_index(db, parameters):
    return db.scalar(matching_indexes(parameters).where(IndexVersion.status == "READY")
                     .order_by(IndexVersion.created_at.desc()).limit(1))


def index_status(db, parameters, corpus_version):
    latest = db.scalar(matching_indexes(parameters).order_by(IndexVersion.created_at.desc()).limit(1))
    ready = ready_index(db, parameters)
    if latest and latest.status in ("PROCESSING", "PENDING"):
        return "Indexing", ready
    if latest and latest.status == "FAILED":
        return "Index Failed", ready
    if ready and ready.corpus_version == corpus_version:
        return "Index Ready", ready
    return "Reindex Required", ready


def enqueue(db, parameters, target_id=None):
    if not parameters.embedding_model_id:
        raise ApiError(409, "EMBEDDING_MODEL_REQUIRED", "Выберите embedding-модель")
    db.execute(text("SELECT pg_advisory_xact_lock(51244, 2)"))
    pending = db.scalar(matching_indexes(parameters).where(IndexVersion.status.in_(("PENDING", "PROCESSING")))
                        .order_by(IndexVersion.created_at).limit(1))
    if pending:
        return pending
    job = IndexVersion(
        signature=index_signature(parameters), embedding_model_id=parameters.embedding_model_id,
        chunk_size=parameters.chunk_size, chunk_overlap=parameters.chunk_overlap,
        parameters=parameters.model_dump(mode="json"), target_document_id=target_id,
    )
    db.add(job)
    db.commit()
    return job


def text_config(language):
    name = {"ru": "pg_catalog.russian", "en": "pg_catalog.english"}.get(language, "pg_catalog.simple")
    return literal_column(f"'{name}'::regconfig")


def build_index(job_id, stopped: Event):
    started = perf_counter()
    try:
        with SessionLocal() as db:
            job = db.get(IndexVersion, job_id)
            parameters = Parameters.model_validate(job.parameters)
            if job.signature != index_signature(parameters):
                raise ApiError(409, "INDEX_CONFIGURATION_CHANGED", "Настройки провайдера изменились. Запустите индексацию снова.")
            previous = ready_index(db, parameters)
            # Recording the digest and reading the documents uses one repeatable snapshot.
            db.expunge_all()
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            with SessionLocal(bind=connection) as db:
                version = catalog_digest(db)
                documents = db.scalars(document_query()).all()
                db.expunge_all()
        if not documents:
            raise ApiError(409, "INDEX_EMPTY_CORPUS", "В корпусе нет опубликованных документов")
        provider = embedding_provider()
        expected_dimension = None
        rows = []
        with SessionLocal() as db:
            # One document request can reuse other chunks if their immutable source text is unchanged.
            if job.target_document_id and previous:
                cached = db.execute(
                    select(Chunk, Document.language).join(Document, Document.id == Chunk.document_id)
                    .where(Chunk.index_version == previous.id, Chunk.document_id != job.target_document_id),
                ).all()
                for old, language in cached:
                    rows.append({
                        "document_id": old.document_id, "chunk_index": old.chunk_index, "content": old.content,
                        "section_title": old.section_title, "token_count": old.token_count, "attributes": old.attributes,
                        "embedding": old.embedding, "language": language,
                    })
                expected_dimension = previous.embedding_dimension if rows else None
        cached_docs = {row["document_id"] for row in rows}
        pending = []
        for document in documents:
            if document.id in cached_docs:
                continue
            for index, chunk in enumerate(chunk_text(document.content, document.page_starts, job.chunk_size, job.chunk_overlap)):
                pending.append({
                    "document_id": document.id, "chunk_index": index, "content": chunk.content,
                    "section_title": chunk.section_title, "token_count": chunk.token_count,
                    "attributes": {"page": chunk.page, "checksum": document.checksum}, "language": document.language,
                })
        indexed_ids = {document.id for document in documents}
        rows = [row for row in rows if row["document_id"] in indexed_ids]
        for offset in range(0, len(pending), BATCH_SIZE):
            if stopped.is_set():
                raise ApiError(503, "INDEX_INTERRUPTED", "Индексация прервана перезапуском TaskFlow")
            batch = pending[offset:offset + BATCH_SIZE]
            response = provider.embed([row["content"] for row in batch], job.embedding_model_id)
            vectors = response.vectors
            if response.usage is not None:
                logger.info(json.dumps({"event": "ai_index_embedding_usage", "index_id": str(job_id),
                                        "batch": offset // BATCH_SIZE, "usage": response.usage}))
            if len(vectors) != len(batch):
                raise ApiError(502, "EMBEDDING_INVALID", "Получен неполный пакет embeddings")
            if expected_dimension is None:
                expected_dimension = len(vectors[0])
            if any(len(vector) != expected_dimension for vector in vectors):
                raise ApiError(502, "EMBEDDING_DIMENSION", "Размерность embeddings изменилась во время индексации")
            for row, vector in zip(batch, vectors, strict=True):
                rows.append(row | {"embedding": vector})
        if not rows or expected_dimension is None:
            raise ApiError(409, "INDEX_EMPTY_CORPUS", "Документы не содержат пригодного текста")
        with SessionLocal.begin() as db:
            job = db.get(IndexVersion, job_id, with_for_update=True)
            for language in {row["language"] for row in rows}:
                values = [
                    {key: value for key, value in row.items() if key != "language"}
                    | {"embedding_model_id": job.embedding_model_id, "embedding_dimension": expected_dimension,
                       "index_version": job.id}
                    for row in rows if row["language"] == language
                ]
                # Build a language-specific tsvector without returning vector payloads to callers.
                for row in values:
                    terms = func.to_tsvector(text_config(language), row["content"])
                    db.execute(insert(Chunk).values(**row, search_terms=terms))
            job.embedding_dimension = expected_dimension
            job.chunk_count = len(rows)
            job.corpus_version = version
            job.status = "READY"
            job.finished_at = utcnow()
        logger.info(json.dumps({"event": "ai_index_ready", "index_id": str(job_id), "chunks": len(rows),
                                "latency_ms": elapsed_ms(started)}))
    except Exception as error:
        if not isinstance(error, ApiError):
            logger.error("Unexpected indexing failure for %s (%s)", job_id, type(error).__name__)
        code = error.code if isinstance(error, ApiError) else "INDEX_FAILED"
        message = error.message if isinstance(error, ApiError) else "Сбой индексации"
        with SessionLocal.begin() as db:
            job = db.get(IndexVersion, job_id, with_for_update=True)
            if job:
                job.status = "PENDING" if code == "INDEX_INTERRUPTED" else "FAILED"
                job.error_code = code
                job.error_message = message
                job.finished_at = utcnow() if job.status == "FAILED" else None
        logger.warning(json.dumps({"event": "ai_index_failed", "index_id": str(job_id), "code": code,
                                   "latency_ms": elapsed_ms(started)}))


def poll_jobs(stopped: Event):
    while not stopped.is_set():
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as leader:
                if leader.scalar(text("SELECT pg_try_advisory_lock(51244, 3)")):
                    try:
                        with SessionLocal.begin() as db:
                            db.execute(update(IndexVersion).where(IndexVersion.status == "PROCESSING").values(status="PENDING"))
                        while not stopped.is_set():
                            with SessionLocal.begin() as db:
                                job_id = db.scalar(select(IndexVersion.id).where(IndexVersion.status == "PENDING")
                                                   .order_by(IndexVersion.created_at).limit(1).with_for_update())
                                if job_id is not None:
                                    db.execute(update(IndexVersion).where(IndexVersion.id == job_id).values(
                                        status="PROCESSING", error_code=None, error_message=None,
                                    ))
                            if job_id is None:
                                stopped.wait(1)
                            else:
                                build_index(job_id, stopped)
                    finally:
                        leader.execute(text("SELECT pg_advisory_unlock(51244, 3)"))
        except Exception as error:
            logger.warning("AI indexing worker unavailable (%s)", type(error).__name__)
        stopped.wait(2)
