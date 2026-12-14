from sqlalchemy import select, text

from app.ai.indexing import index_status
from app.ai.models import Configuration
from app.ai.providers import embedding_provider, llm_provider, provider_health
from app.ai.schemas import ConfigurationOut, Parameters
from app.config import settings
from app.errors import ApiError

DEFAULT_NAME = "По умолчанию"


def latest_named(db, name):
    return db.scalar(select(Configuration).where(Configuration.name == name)
                     .order_by(Configuration.version.desc()).limit(1))


def initial_configuration(db):
    existing = latest_named(db, DEFAULT_NAME)
    if existing is not None:
        return existing
    llm_model = settings.llm_model_id or provider_health(llm_provider(), "", "llm").model_id
    embedding_model = settings.embedding_model_id or provider_health(embedding_provider(), "", "embedding").model_id
    if not llm_model:
        raise ApiError(503, "MODEL_UNAVAILABLE", "Укажите LLM_MODEL_ID или запустите модель в LM Studio")
    parameters = Parameters(
        llm_model_id=llm_model, embedding_model_id=embedding_model, context_window=settings.ai_context_window,
        context_budget=min(4096, settings.ai_context_window - 1024), timeout_seconds=settings.llm_timeout_seconds,
    )
    db.execute(text("SELECT pg_advisory_xact_lock(51244, 4)"))
    existing = latest_named(db, DEFAULT_NAME)
    if existing is not None:
        return existing
    result = Configuration(name=DEFAULT_NAME, version=1, parameters=parameters.model_dump(mode="json"))
    db.add(result)
    db.commit()
    return result


def get_configuration(db, id=None):
    if id is None:
        return initial_configuration(db)
    result = db.get(Configuration, id)
    if result is None:
        raise ApiError(404, "CONFIGURATION_NOT_FOUND", "Конфигурация не найдена")
    return result


def save_configuration(db, body, previous=None):
    db.execute(text("SELECT pg_advisory_xact_lock(51244, 4)"))
    latest = latest_named(db, body.name)
    if previous is None and latest is not None:
        raise ApiError(409, "CONFIGURATION_NAME_EXISTS", "Имя занято. Создайте версию существующей конфигурации")
    if previous is not None and (body.name != previous.name or latest.id != previous.id):
        raise ApiError(409, "CONFIGURATION_VERSION_CONFLICT", "Редактируйте последнюю версию под тем же именем")
    row = Configuration(name=body.name, version=(latest.version + 1 if latest else 1),
                        parameters=body.parameters.model_dump(mode="json"))
    db.add(row)
    db.commit()
    return row


def configuration_data(db, row, corpus_version):
    params = Parameters.model_validate(row.parameters)
    state, index = index_status(db, params, corpus_version)
    return ConfigurationOut(
        id=row.id, name=row.name, version=row.version, created_at=row.created_at,
        parameters=params, index_state=state, index_version=index.id if index else None,
    )
