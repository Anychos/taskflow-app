import hashlib
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, or_, select, text

from app.ai.access import visible_document_history
from app.ai.ingestion import validate_text
from app.ai.models import Chunk, Document, IndexVersion
from app.ai.schemas import DocumentCreate, DocumentDetail, DocumentPatch, DocumentSummary
from app.errors import ApiError
from app.models import utcnow


def doc_data(document):
    return {
        name: getattr(document, name)
        for name in DocumentCreate.model_fields.keys() - {"metadata"}
    } | {"metadata": document.attributes}


def document_data(document, chunk_count=0, *, detail=False):
    data = doc_data(document)
    if not detail:
        data.pop("content")
    values = dict(
        id=document.id, created_at=document.created_at, updated_at=document.updated_at,
        checksum=document.checksum, synthetic=document.synthetic, indexed_chunks=chunk_count,
    )
    schema = DocumentDetail if detail else DocumentSummary
    return schema(**data, **values)


def lock_catalog(db):
    db.execute(text("SELECT pg_advisory_xact_lock(51244, 1)"))


def load_document(db, actor, id: UUID, *, lock=False):
    statement = select(Document).where(Document.id == id, visible_document_history(actor))
    if lock:
        statement = statement.with_for_update()
    document = db.scalar(statement)
    if not document:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "Документ не найден")
    return document


def assert_publishable(db, data, ignore=None):
    if data.status != "ACTIVE":
        return
    query = select(Document.id).where(
        Document.document_code == data.document_code, Document.status == "ACTIVE",
        Document.deleted_at.is_(None),
        or_(Document.effective_until.is_(None), Document.effective_until > data.effective_from),
    )
    if data.effective_until:
        query = query.where(Document.effective_from < data.effective_until)
    if ignore:
        query = query.where(Document.id != ignore)
    if db.scalar(query.limit(1)):
        raise ApiError(409, "DOCUMENT_EFFECTIVE_OVERLAP", "Период пересекается с активной версией документа")


def add_document(db, data: DocumentCreate, *, synthetic=False, page_starts=None):
    lock_catalog(db)
    if db.scalar(select(Document.id).where(
        Document.document_code == data.document_code, Document.version == data.version,
    )):
        raise ApiError(409, "DOCUMENT_VERSION_EXISTS", "Версия документа уже существует")
    assert_publishable(db, data)
    content = validate_text(data.content)
    document = Document(
        **data.model_dump(exclude={"metadata", "content"}), attributes=data.metadata, content=content,
        checksum=hashlib.sha256(content.encode()).hexdigest(), synthetic=synthetic, page_starts=page_starts or [],
    )
    db.add(document)
    db.flush()
    return document


def patch_document(db, actor, id, patch: DocumentPatch):
    lock_catalog(db)
    document = load_document(db, actor, id, lock=True)
    changes = patch.model_dump(exclude_unset=True)
    if document.status != "DRAFT" and (
        changes.get("status") == "DRAFT"
        or any(name in changes and changes[name] != getattr(document, name)
               for name in ("content", "language", "title"))
    ):
        raise ApiError(409, "DOCUMENT_NEW_VERSION_REQUIRED", "Изменение опубликованного текста требует новой версии")
    try:
        data = DocumentCreate.model_validate(doc_data(document) | changes)
    except ValidationError:
        raise ApiError(422, "DOCUMENT_INVALID", "Некорректные поля, права или период действия документа") from None
    assert_publishable(db, data, ignore=id)
    if "content" in changes:
        document.page_starts = []
    content = validate_text(data.content)
    for name, value in data.model_dump(exclude={"content", "metadata"}).items():
        setattr(document, name, value)
    document.content = content
    document.attributes = data.metadata
    document.checksum = hashlib.sha256(content.encode()).hexdigest()
    document.updated_at = utcnow()
    db.flush()
    return document


def current_chunk_counts(db, ids):
    if not ids:
        return {}
    # Use one published index for coherent counts across the catalog.
    index_id = db.scalar(
        select(IndexVersion.id).where(IndexVersion.status == "READY").order_by(IndexVersion.created_at.desc()).limit(1),
    )
    if index_id is None:
        return {}
    return dict(db.execute(select(Chunk.document_id, func.count()).where(
        Chunk.index_version == index_id, Chunk.document_id.in_(ids),
    ).group_by(Chunk.document_id)).all())
