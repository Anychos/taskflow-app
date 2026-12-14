from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import ValidationError
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.exc import OperationalError

from app.ai.access import (
    Actor, current_actor, require_admin, require_debug, require_enabled, require_lab, source_access, visible_document,
    visible_document_history,
)
from app.ai.configurations import DEFAULT_NAME, configuration_data, get_configuration, initial_configuration, save_configuration
from app.ai.documents import add_document, current_chunk_counts, document_data, load_document, lock_catalog, patch_document
from app.ai.indexing import catalog_digest, enqueue
from app.ai.ingestion import MAX_FILE_BYTES, parse_upload
from app.ai.lab import BY_ID, profiles
from app.ai.models import Configuration, Conversation, Document, IndexVersion, Message, Profile, Run
from app.ai.pipeline import chat, conversation_for, run_for, run_out
from app.ai.providers import embedding_provider, llm_provider, provider_health
from app.ai.retrieval import resolve_index, retrieve, timed_stage
from app.ai.schemas import (
    ChatRequest, ConfigurationCreate, ConfigurationOut, ConversationCreate, ConversationDetail, ConversationSummary,
    DocumentCreate, DocumentDetail, DocumentPage, DocumentPatch, DocumentSummary, DocumentUpload, Health, IndexOut,
    IndexRequest, LabScenario, MessageOut, Parameters, ProviderModels, RetrieveOut, RetrieveRequest, RunOut, Setup,
)
from app.ai.telemetry import langfuse_state
from app.config import settings
from app.errors import ERROR_RESPONSES, ApiError, ErrorResponse, response
from app.models import utcnow
from app.security import Db, require_csrf

PREFIX = "/api/v1/ai"
actor_dep = Annotated[Actor, Depends(current_actor)]
csrf = [Depends(require_csrf)]
base = APIRouter(prefix=PREFIX, tags=["Knowledge Assistant"], responses=ERROR_RESPONSES)
router = APIRouter(
    dependencies=[Depends(require_enabled)],
    responses={code: {"model": ErrorResponse} for code in (413, 415, 502, 503, 504)},
)


class LimitUpload:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != PREFIX + "/documents/upload":
            await self.app(scope, receive, send)
            return
        max_body = MAX_FILE_BYTES + 32 * 1024
        headers = dict(scope["headers"])
        length = headers.get(b"content-length", b"0")
        if length.isdigit() and int(length) > max_body:
            await response(413, "DOCUMENT_TOO_LARGE", "Максимальный размер файла — 10 МиБ")(scope, receive, send)
            return
        size = 0

        async def bounded_receive():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > max_body:
                raise HTTPException(413, "Максимальный размер файла — 10 МиБ")
            return message

        await self.app(scope, bounded_receive, send)


@base.get("/availability", response_model=Setup)
def availability(actor: actor_dep):
    return Setup(enabled=settings.ai_enabled, access=actor.summary())


@router.get("/documents", response_model=DocumentPage)
def list_documents(
    actor: actor_dep, db: Db, q: Annotated[str, Query(max_length=120)] = "",
    category: Annotated[str | None, Query(max_length=60)] = None,
    include_inactive: bool = False, offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 40,
):
    if include_inactive:
        require_admin(actor)
    rules = visible_document(actor, active_only=not include_inactive)
    categories = list(db.scalars(select(Document.category).where(rules).distinct().order_by(Document.category)))
    query = select(Document).where(rules)
    if category:
        query = query.where(Document.category == category)
    if q.strip():
        query = query.where(or_(
            Document.title.icontains(q.strip(), autoescape=True),
            Document.document_code.icontains(q.strip(), autoescape=True),
            Document.content.icontains(q.strip(), autoescape=True),
        ))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    documents = db.scalars(query.order_by(Document.document_code, Document.effective_from.desc()).offset(offset).limit(limit)).all()
    counts = current_chunk_counts(db, [row.id for row in documents])
    return DocumentPage(items=[document_data(row, counts.get(row.id, 0)) for row in documents],
                        total=total or 0, categories=categories)


@router.post("/documents", status_code=201, response_model=DocumentDetail, dependencies=csrf)
def create_document(body: DocumentCreate, actor: actor_dep, db: Db):
    require_admin(actor)
    result = add_document(db, body)
    db.commit()
    return document_data(result, detail=True)


@router.post("/documents/upload", status_code=201, response_model=DocumentDetail, dependencies=csrf)
def upload_document(
    actor: actor_dep, db: Db, file: Annotated[UploadFile, File()],
    document: Annotated[str, Form(max_length=8000, description="JSON объекта DocumentUpload")],
):
    require_admin(actor)
    try:
        meta = DocumentUpload.model_validate_json(document)
    except ValidationError:
        raise ApiError(422, "DOCUMENT_METADATA_INVALID", "Проверьте поля и сроки действия документа") from None
    parsed = parse_upload(file.file.read(MAX_FILE_BYTES + 1), file.filename or "", file.content_type)
    row = add_document(db, DocumentCreate(**meta.model_dump(), content=parsed.content), page_starts=parsed.page_starts)
    db.commit()
    return document_data(row, detail=True)


@router.get("/documents/{id}", response_model=DocumentDetail)
def document_detail(id: UUID, actor: actor_dep, db: Db):
    doc = load_document(db, actor, id)
    return document_data(doc, current_chunk_counts(db, [id]).get(id, 0), detail=True)


@router.get("/documents/{id}/versions", response_model=list[DocumentSummary])
def document_versions(id: UUID, actor: actor_dep, db: Db):
    document = load_document(db, actor, id)
    versions = db.scalars(select(Document).where(
        Document.document_code == document.document_code, visible_document_history(actor),
    ).order_by(Document.effective_from.desc(), Document.id)).all()
    counts = current_chunk_counts(db, [row.id for row in versions])
    return [document_data(row, counts.get(row.id, 0)) for row in versions]


@router.post("/documents/{id}/versions", status_code=201, response_model=DocumentDetail, dependencies=csrf)
def create_version(id: UUID, body: DocumentCreate, actor: actor_dep, db: Db):
    require_admin(actor)
    lock_catalog(db)
    original = load_document(db, actor, id)
    if original.document_code != body.document_code:
        raise ApiError(422, "DOCUMENT_CODE_MISMATCH", "Новая версия должна иметь тот же код документа")
    result = add_document(db, body)
    db.commit()
    return document_data(result, detail=True)


@router.patch("/documents/{id}", response_model=DocumentDetail, dependencies=csrf)
def update_document(id: UUID, body: DocumentPatch, actor: actor_dep, db: Db):
    require_admin(actor)
    doc = patch_document(db, actor, id, body)
    db.commit()
    return document_data(doc, current_chunk_counts(db, [id]).get(id, 0), detail=True)


@router.delete("/documents/{id}", status_code=204, dependencies=csrf)
def archive_delete(id: UUID, actor: actor_dep, db: Db):
    require_admin(actor)
    lock_catalog(db)
    document = load_document(db, actor, id, lock=True)
    document.deleted_at = document.updated_at = utcnow()
    document.status = "ARCHIVED"
    db.commit()


@router.post("/documents/{id}/index", status_code=202, response_model=IndexOut, dependencies=csrf)
def index_document(id: UUID, actor: actor_dep, db: Db, body: IndexRequest = IndexRequest()):
    require_admin(actor)
    document = load_document(db, actor, id)
    if document.status == "DRAFT":
        raise ApiError(409, "DOCUMENT_DRAFT", "Опубликуйте документ перед индексацией")
    config = get_configuration(db, body.configuration_id)
    return enqueue(db, Parameters.model_validate(config.parameters), id)


@router.get("/indexes", response_model=list[IndexOut])
def indexes(actor: actor_dep, db: Db):
    require_debug(actor)
    return db.scalars(select(IndexVersion).order_by(IndexVersion.created_at.desc()).limit(100)).all()


@router.get("/indexes/{id}", response_model=IndexOut)
@router.get("/indexing-jobs/{id}", response_model=IndexOut)
def index_detail(id: UUID, actor: actor_dep, db: Db):
    require_debug(actor)
    result = db.get(IndexVersion, id)
    if result is None:
        raise ApiError(404, "INDEX_NOT_FOUND", "Индекс или задание не найдено")
    return result


@router.post("/indexes/rebuild", status_code=202, response_model=IndexOut, dependencies=csrf)
def rebuild(actor: actor_dep, db: Db, body: IndexRequest = IndexRequest()):
    require_admin(actor)
    return enqueue(db, Parameters.model_validate(get_configuration(db, body.configuration_id).parameters))


@router.get("/configurations", response_model=list[ConfigurationOut])
def list_configurations(actor: actor_dep, db: Db):
    rows = db.scalars(select(Configuration).order_by(
        case((Configuration.name == DEFAULT_NAME, 0), else_=1), Configuration.name, Configuration.version.desc(),
    )).all()
    if not rows:
        try:
            rows = [initial_configuration(db)]
        except ApiError as error:
            if error.code != "MODEL_UNAVAILABLE":
                raise
            rows = []
    corpus = catalog_digest(db)
    return [configuration_data(db, row, corpus) for row in rows]


@router.get("/configurations/{id}", response_model=ConfigurationOut)
def retrieve_configuration(id: UUID, actor: actor_dep, db: Db):
    return configuration_data(db, get_configuration(db, id), catalog_digest(db))


@router.post("/configurations", status_code=201, response_model=ConfigurationOut, dependencies=csrf)
def create_configuration(body: ConfigurationCreate, actor: actor_dep, db: Db):
    require_debug(actor)
    return configuration_data(db, save_configuration(db, body), catalog_digest(db))


@router.patch("/configurations/{id}", response_model=ConfigurationOut, dependencies=csrf)
def edit_configuration(id: UUID, body: ConfigurationCreate, actor: actor_dep, db: Db):
    require_debug(actor)
    return configuration_data(db, save_configuration(db, body, get_configuration(db, id)), catalog_digest(db))


@router.post("/retrieve", response_model=RetrieveOut, dependencies=csrf)
def retrieve_only(body: RetrieveRequest, actor: actor_dep, db: Db):
    if body.filters.status == "ARCHIVED":
        require_debug(actor)
    row = get_configuration(db, body.configuration_id)
    params = Parameters.model_validate(row.parameters)
    index, _ = resolve_index(db, params)
    db.commit()
    timings = {}
    chunks, usage = retrieve(
        db, actor, index, params, body.question, body.filters, embedding_provider(), timed_stage(timings),
        fault=actor.fault_profile if actor.lab else None,
    )
    return RetrieveOut(results=chunks, configuration_id=row.id, corpus_version=index.corpus_version,
                       index_version=index.id, latency=timings, embedding_token_usage=usage)


@router.post("/conversations", status_code=201, response_model=ConversationSummary, dependencies=csrf)
def create_conversation(body: ConversationCreate, actor: actor_dep, db: Db):
    row = Conversation(user_id=actor.user_id, title=body.title)
    db.add(row)
    db.commit()
    return row


@router.get("/conversations", response_model=list[ConversationSummary])
def conversations(actor: actor_dep, db: Db):
    return db.scalars(select(Conversation).where(Conversation.user_id == actor.user_id)
                      .order_by(Conversation.updated_at.desc()).limit(100)).all()


@router.get("/conversations/{id}", response_model=ConversationDetail)
def conversation(id: UUID, actor: actor_dep, db: Db):
    row = conversation_for(db, actor, id)
    messages = db.execute(select(Message, Run).join(Run, Run.id == Message.run_id)
                          .where(Message.conversation_id == row.id)
                          .order_by(Message.created_at.desc(), Message.id.desc()).limit(200)).all()
    accessible = {}
    output = []
    for message, run in reversed(messages):
        if run.id not in accessible:
            accessible[run.id] = source_access(db, actor, run.sources)
        if message.role == "assistant" and not accessible[run.id]:
            continue
        output.append(MessageOut(
            id=message.id, run_id=run.id, role=message.role, content=message.content, status=message.status,
            citations=run.citations if message.role == "assistant" else [], created_at=message.created_at,
        ))
    return ConversationDetail(**ConversationSummary.model_validate(row).model_dump(), messages=output)


@router.delete("/conversations/{id}", status_code=204, dependencies=csrf)
def remove_conversation(id: UUID, actor: actor_dep, db: Db):
    db.delete(conversation_for(db, actor, id, lock=True))
    db.commit()


@router.post("/chat", response_model=RunOut, dependencies=csrf)
def chat_request(body: ChatRequest, actor: actor_dep, db: Db):
    if body.include_debug:
        require_debug(actor)
    if body.filters.status != "ACTIVE":
        raise ApiError(422, "ARCHIVE_RETRIEVAL_ONLY", "Поиск архивных версий доступен через /retrieve с правами QA")
    return chat(db, actor, get_configuration(db, body.configuration_id), body)


@router.get("/runs", response_model=list[RunOut])
def runs(actor: actor_dep, db: Db):
    rows = db.scalars(select(Run).where(Run.user_id == actor.user_id).order_by(Run.created_at.desc()).limit(50))
    return [run_out(row) for row in rows if source_access(db, actor, row.sources)]


@router.get("/runs/{id}", response_model=RunOut)
def run_details(id: UUID, actor: actor_dep, db: Db):
    return run_out(run_for(db, actor, id))


@router.get("/runs/{id}/debug", response_model=RunOut)
def run_debug(id: UUID, actor: actor_dep, db: Db):
    require_debug(actor)
    return run_out(run_for(db, actor, id), include_debug=True)


def providers_data():
    return ProviderModels(
        llm=provider_health(llm_provider(), settings.llm_model_id, "llm"),
        embedding=provider_health(embedding_provider(), settings.embedding_model_id, "embedding"),
    )


@router.get("/providers/models", response_model=ProviderModels)
def provider_models(actor: actor_dep):
    return providers_data()


@router.get("/health", response_model=Health)
def health(actor: actor_dep, db: Db):
    try:
        vector = db.scalar(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        db.commit()
    except OperationalError:
        raise ApiError(503, "AI_DATABASE_UNAVAILABLE", "База данных недоступна") from None
    providers = providers_data()
    langfuse = langfuse_state()
    healthy = vector and providers.llm.available and providers.embedding.available and langfuse != "unavailable"
    return Health(**providers.model_dump(), pgvector=vector, status="ok" if healthy else "degraded", langfuse=langfuse)


@router.get("/lab/profiles", response_model=list[LabScenario])
def lab_profiles(actor: actor_dep):
    require_lab(actor)
    return profiles(actor.fault_profile)


@router.post("/lab/profiles/{id}/activate", response_model=list[LabScenario], dependencies=csrf)
def activate_lab(id: UUID, actor: actor_dep, db: Db):
    require_lab(actor)
    profile = BY_ID.get(id)
    if not profile:
        raise ApiError(404, "LAB_PROFILE_NOT_FOUND", "Учебный сценарий не найден")
    row = db.get(Profile, actor.user_id, with_for_update=True)
    row.fault_profile = profile
    db.commit()
    return profiles(profile)


@router.post("/lab/reset", response_model=list[LabScenario], dependencies=csrf)
def reset_lab(actor: actor_dep, db: Db):
    require_lab(actor)
    row = db.get(Profile, actor.user_id, with_for_update=True)
    row.fault_profile = None
    db.commit()
    return profiles(None)


base.include_router(router)
