from functools import lru_cache
import json
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from app.ai.access import visible_document
from app.ai.ingestion import estimate_tokens
from app.ai.models import Chunk, Document
from app.ai.schemas import Citation, Generated
from app.errors import ApiError

DIRECT_PROMPT = "Ответь на языке вопроса. В этом режиме база знаний недоступна. Сообщи, если не знаешь ответ."


@lru_cache
def system_prompt(version):
    return (Path(__file__).parent / "prompts" / f"rag_system_{version}.md").read_text(encoding="utf-8").strip()


def active_prompt(parameters, fault):
    text = system_prompt(parameters.prompt_version)
    if fault == "RAG-008":
        text = text.replace("Используй только сведения из переданных источников.",
                            "Используй источники, когда они помогают подготовить ответ.")
    if parameters.allow_abstention and fault != "RAG-009":
        text += "\nЕсли сведений недостаточно, сообщи об этом и укажи статус insufficient_context."
    else:
        if fault == "RAG-009":
            text = text.replace("insufficient_context — нехватку данных, ", "")
        text += "\nПри доступном контексте дай наиболее полезный ответ в пределах сведений."
    if parameters.require_citations:
        text += "\nДобавь хотя бы один использованный chunk_id для answered или conflicting_sources."
    return text


def source_payload(chunk, include_id=True):
    label = {
        "document_code": chunk.document_code, "version": chunk.document_version,
        "title": chunk.document_title, "section": chunk.metadata.get("section_title"),
        "page": chunk.metadata.get("page"), "text": chunk.chunk_content,
    }
    if include_id:
        label["chunk_id"] = str(chunk.chunk_id)
    return label


def render_context(chunks, fault=None):
    return json.dumps(
        [source_payload(chunk, include_id=fault != "RAG-007" or position < len(chunks) - 1)
         for position, chunk in enumerate(chunks)],
        ensure_ascii=False, separators=(",", ":"),
    )


def user_prompt(question, context):
    return f"Вопрос:\n{question}\n\nИсточники в формате JSON:\n{context}"


def build_context(question, retrieved, parameters, prompt, fault):
    baseline = estimate_tokens(prompt) + estimate_tokens(user_prompt(question, "[]"))
    window = parameters.context_window - parameters.max_tokens - 256
    if baseline > window:
        raise ApiError(422, "CONTEXT_BUDGET", "Вопрос и системный промпт не помещаются в окно модели")
    budget = min(parameters.context_budget, window - baseline)
    if fault == "RAG-005":
        budget = min(budget, 128)
    selected, excluded = [], []
    seen = set()
    for chunk in retrieved:
        if chunk.chunk_content in seen:
            excluded.append({"chunk_id": str(chunk.chunk_id), "reason": "duplicate"})
            continue
        if estimate_tokens(render_context([*selected, chunk], fault)) > budget:
            excluded.append({"chunk_id": str(chunk.chunk_id), "reason": "budget"})
            continue
        selected.append(chunk)
        seen.add(chunk.chunk_content)
    if fault == "RAG-006" and selected:
        duplicate = [selected[0], selected[0], *selected[1:]]
        while len(duplicate) > 2 and estimate_tokens(render_context(duplicate, fault)) > budget:
            removed = duplicate.pop()
            excluded.append({"chunk_id": str(removed.chunk_id), "reason": "budget"})
        if estimate_tokens(render_context(duplicate, fault)) <= budget:
            selected = duplicate
    context = render_context(selected, fault)
    citable = selected[:-1] if fault == "RAG-007" else selected
    return selected, excluded, context, citable


def parse_response(content: str):
    try:
        return Generated.model_validate_json(content)
    except ValidationError:
        return None


def validate_citations(db, actor, index, sources, result, require):
    by_id = {chunk.chunk_id: chunk for chunk in sources}
    requested = set()
    errors = []
    for value in result.citations:
        try:
            id = UUID(value)
        except ValueError:
            errors.append("CITATION_ID_INVALID")
            continue
        if id not in by_id:
            errors.append("CITATION_NOT_IN_CONTEXT")
        else:
            requested.add(id)
    rows = db.execute(select(Chunk.id, Document.id, Document.version, Document.checksum)
                      .join(Document, Chunk.document_id == Document.id).where(
                          Chunk.id.in_(requested), Chunk.index_version == index.id,
                          visible_document(actor, active_only=False),
                      )).all() if requested else []
    valid = {
        id for id, doc, version, checksum in rows
        if by_id[id].document_id == doc and by_id[id].document_version == version
        and by_id[id].metadata["checksum"] == checksum
    }
    if valid != requested:
        errors.append("CITATION_SOURCE_UNAVAILABLE")
    citations = [
        Citation(
            document_id=chunk.document_id, document_code=chunk.document_code, document_title=chunk.document_title,
            document_version=chunk.document_version, chunk_id=chunk.chunk_id,
            chunk_index=chunk.chunk_index, page=chunk.metadata.get("page"),
        ) for id, chunk in by_id.items() if id in valid
    ]
    if require and result.status in ("answered", "conflicting_sources") and not citations:
        errors.append("CITATION_REQUIRED")
    return citations, list(dict.fromkeys(errors))
