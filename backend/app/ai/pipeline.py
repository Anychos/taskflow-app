from datetime import timedelta
import json
import logging
from time import perf_counter
from uuid import uuid4

from sqlalchemy import select

from app.ai.access import actor_for, source_access
from app.ai.generation import (
    DIRECT_PROMPT, active_prompt, build_context, parse_response, user_prompt, validate_citations,
)
from app.ai.ingestion import estimate_tokens
from app.ai.models import Conversation, Message, Run
from app.ai.providers import embedding_provider, elapsed_ms, llm_provider
from app.ai.retrieval import resolve_index, retrieve
from app.ai.schemas import ChatRequest, Generated, Parameters, RunDebug, RunOut
from app.ai.telemetry import Trace
from app.errors import ApiError
from app.models import utcnow

logger = logging.getLogger("taskflow.ai")


def conversation_for(db, actor, id, *, lock=False):
    query = select(Conversation).where(Conversation.id == id, Conversation.user_id == actor.user_id)
    result = db.scalar(query.with_for_update() if lock else query)
    if result is None:
        raise ApiError(404, "CONVERSATION_NOT_FOUND", "Диалог не найден")
    return result


def run_for(db, actor, id):
    row = db.scalar(select(Run).where(Run.id == id, Run.user_id == actor.user_id))
    if row is None or not source_access(db, actor, row.sources):
        raise ApiError(404, "RUN_NOT_FOUND", "Запуск не найден или источник больше недоступен")
    return row


def run_out(row, include_debug=False):
    diagnostics = row.diagnostics
    return RunOut(
        run_id=row.id, conversation_id=row.conversation_id, question=row.question, answer=row.answer,
        status=row.status, mode=row.mode, citations=row.citations, model_id=row.model_id,
        embedding_model_id=row.embedding_model_id, rag_config_id=row.configuration_id,
        configuration_snapshot=row.configuration_snapshot, corpus_version=row.corpus_version, index_version=row.index_version,
        prompt_version=row.prompt_version, trace_id=row.trace_id, latency_ms=row.latency["total_ms"],
        latency=row.latency, token_usage=row.token_usage, validation_errors=diagnostics["validation_errors"],
        embedding_token_usage=diagnostics.get("embedding_token_usage"),
        warnings=diagnostics["warnings"], error_code=diagnostics["error_code"], created_at=row.created_at,
        debug=RunDebug.model_validate(diagnostics) if include_debug else None,
    )


def chat(db, actor, config, body: ChatRequest, *, llm=None, embeddings=None):
    started = perf_counter()
    trace = Trace(uuid4())
    diagnostics = RunDebug(retrieved_chunks=[], context_chunks=[], excluded_chunks=[], validation_errors=[], warnings=[])
    with trace.stage("request_validation"):
        parameters = Parameters.model_validate(config.parameters)
        configuration_id = config.id
        fault = actor.fault_profile if actor.lab and body.mode == "rag" else None
    with trace.stage("authorization"):
        if body.conversation_id:
            conversation_for(db, actor, body.conversation_id)
        db.commit()

    citations, status, answer = [], "provider_error", ""
    index = None
    usage = None
    try:
        if body.mode == "rag":
            with trace.stage("index_resolution"):
                index, warning = resolve_index(db, parameters)
                if warning:
                    diagnostics.warnings.append(warning)
                db.commit()

            diagnostics.retrieved_chunks, diagnostics.embedding_token_usage = retrieve(
                db, actor, index, parameters, body.question, body.filters,
                embeddings or embedding_provider(), trace.stage, fault=fault,
            )
            # Do not keep a transaction open during inference.
            db.commit()
            with trace.stage("context_building"):
                system = active_prompt(parameters, fault)
                (diagnostics.context_chunks, diagnostics.excluded_chunks, diagnostics.context, sources) = build_context(
                    body.question, diagnostics.retrieved_chunks, parameters, system, fault,
                )
            message = user_prompt(body.question, diagnostics.context)
            if not diagnostics.context_chunks and parameters.allow_abstention and fault != "RAG-009":
                status = "insufficient_context"
                answer = "В доступных источниках недостаточно сведений для ответа."
        else:
            system, message = DIRECT_PROMPT, body.question
            if estimate_tokens(system + message) + parameters.max_tokens + 256 > parameters.context_window:
                raise ApiError(422, "CONTEXT_BUDGET", "Вопрос не помещается в окно модели")

        if status != "insufficient_context":
            with trace.stage("prompt_building"):
                prompt = [{"role": "system", "content": system}, {"role": "user", "content": message}]
                diagnostics.prompt = prompt
            with trace.stage("llm_generation"):
                if fault == "RAG-012":
                    raise ApiError(504, "PROVIDER_TIMEOUT", "Провайдер модели не ответил вовремя")
                completion = (llm or llm_provider()).complete(
                    prompt, parameters, Generated.model_json_schema() if body.mode == "rag" else None,
                )
                diagnostics.raw_response = completion.content[:64_000] if completion.content is not None else None
                diagnostics.finish_reason = completion.finish_reason
                diagnostics.warnings += list(completion.warnings)
                usage = completion.usage
                if fault == "RAG-013":
                    diagnostics.raw_response = (diagnostics.raw_response or "") + "\n{"
            with trace.stage("response_validation"):
                if not diagnostics.raw_response or not diagnostics.raw_response.strip():
                    raise ApiError(502, "LLM_EMPTY_RESPONSE", "Модель вернула пустой ответ")
                if completion.finish_reason == "length":
                    diagnostics.validation_errors.append("GENERATION_TRUNCATED")
                    raise ApiError(502, "LLM_OUTPUT_TRUNCATED", "Модель достигла лимита генерации")
                if body.mode == "rag":
                    result = parse_response(diagnostics.raw_response)
                    if result is None:
                        diagnostics.validation_errors.append("RESPONSE_SCHEMA_INVALID")
                        raise ApiError(502, "LLM_FORMAT_INVALID", "Модель вернула ответ в неверном формате")
                    diagnostics.model_status = result.status
                    status, answer = result.status, result.answer
                    actor = actor_for(db, actor.user_id)
                    citations, errors = validate_citations(db, actor, index, sources, result, parameters.require_citations)
                    diagnostics.validation_errors += errors
                else:
                    status, answer = "answered", diagnostics.raw_response.strip()
        else:
            with trace.stage("response_validation"):
                pass
    except ApiError as error:
        status, answer = "provider_error", error.message
        diagnostics.error_code = error.code

    with trace.stage("response_delivery"):
        source_ids = sorted({str(chunk.document_id) for chunk in diagnostics.retrieved_chunks})
        actor = actor_for(db, actor.user_id)
        if not source_access(db, actor, source_ids):
            # A document can be restricted or deleted while the model is generating.
            raise ApiError(403, "AI_SOURCE_ACCESS_CHANGED", "Доступ к источнику изменился. Повторите запрос")
        corpus_version = index.corpus_version if index else None
        index_version = index.id if index else None
        snapshot = parameters.model_dump(mode="json") | {"name": config.name, "version": config.version}
        db.commit()

    trace_id, warning = trace.export({
        "run_id": str(trace.run_id), "model_id": parameters.llm_model_id,
        "embedding_model_id": parameters.embedding_model_id if index else None,
        "prompt_version": parameters.prompt_version, "rag_config_id": str(configuration_id),
        "index_version": str(index_version) if index is not None else None, "corpus_version": corpus_version,
        "retrieval_strategy": parameters.retrieval_strategy if body.mode == "rag" else None,
        "retrieved_document_ids": source_ids, "retrieved_chunk_ids": [str(chunk.chunk_id) for chunk in diagnostics.retrieved_chunks],
        "retrieval_scores": [chunk.score for chunk in diagnostics.retrieved_chunks],
        "error_type": diagnostics.error_code, "fault_profile_id": fault, "status": status,
        "latency_ms": elapsed_ms(started),
    }, usage, diagnostics.embedding_token_usage)
    if warning:
        diagnostics.warnings.append(warning)
    diagnostics.stage_timings = dict(trace.timings)
    latency = {"total_ms": elapsed_ms(started)}
    for measured, label in (("query_embedding", "embedding_ms"), ("retrieval", "retrieval_ms"),
                            ("llm_generation", "generation_ms")):
        if measured in trace.timings:
            latency[label] = trace.timings[measured]
    if fault == "RAG-015":
        diagnostics.stage_timings.pop("context_building", None)
        diagnostics.diagnostics_available = False

    conversation = conversation_for(db, actor, body.conversation_id, lock=True) if body.conversation_id else None
    # Recheck after a potentially slow telemetry export and before saving or returning content.
    actor = actor_for(db, actor.user_id)
    if not source_access(db, actor, source_ids):
        raise ApiError(403, "AI_SOURCE_ACCESS_CHANGED", "Доступ к источнику изменился. Повторите запрос")
    row = Run(
        id=trace.run_id, user_id=actor.user_id, conversation_id=conversation.id if conversation else None,
        configuration_id=configuration_id, question=body.question, answer=answer, mode=body.mode,
        configuration_snapshot=snapshot, model_id=parameters.llm_model_id,
        embedding_model_id=parameters.embedding_model_id if index else None,
        corpus_version=corpus_version, index_version=index_version, prompt_version=parameters.prompt_version,
        trace_id=trace_id, status=status, token_usage=usage, latency=latency,
        citations=[item.model_dump(mode="json") for item in citations], sources=source_ids,
        diagnostics=diagnostics.model_dump(mode="json"), fault_profile=fault,
    )
    db.add(row)
    db.flush()
    if conversation:
        now = utcnow()
        if conversation.title == "Новый диалог":
            conversation.title = body.question[:160]
        conversation.updated_at = now
        for role, content, created in (("user", body.question, now), ("assistant", answer, now + timedelta(microseconds=1))):
            db.add(Message(
                conversation_id=conversation.id, run_id=row.id, role=role, content=content,
                model_id=parameters.llm_model_id if role == "assistant" else None, rag_config_id=configuration_id,
                trace_id=trace_id, status=status, created_at=created,
            ))
    db.commit()
    logger.info(json.dumps({
        "event": "ai_run", "run_id": str(row.id), "trace_id": trace_id, "status": status,
        "model_id": parameters.llm_model_id, "latency": latency, "error_code": diagnostics.error_code,
        "validation_errors": diagnostics.validation_errors,
    }))
    return run_out(row, body.include_debug and actor.debug)
