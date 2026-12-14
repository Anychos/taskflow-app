from collections import defaultdict
from time import perf_counter, sleep

from sqlalchemy import and_, case, cast, Float, func, literal, or_, select, Text

from app.ai.access import current_document, visible_document
from app.ai.indexing import index_status, catalog_digest, text_config
from app.ai.models import Chunk, Document
from app.ai.providers import ProviderError, elapsed_ms
from app.ai.schemas import RetrievedChunk
from app.errors import ApiError

RRF_K = 60


def resolve_index(db, parameters):
    if not parameters.embedding_model_id:
        raise ApiError(409, "EMBEDDING_MODEL_REQUIRED", "Выберите embedding-модель и постройте индекс")
    current = catalog_digest(db)
    state, index = index_status(db, parameters, current)
    if index is None:
        code = {"Index Failed": "INDEX_FAILED", "Indexing": "INDEX_PROCESSING"}.get(state, "INDEX_REQUIRED")
        raise ApiError(409, code, f"Индекс недоступен. Состояние: {state}")
    warning = None if index.corpus_version == current and state == "Index Ready" else (
        f"Используется предыдущий опубликованный индекс. Состояние: {state}"
    )
    return index, warning


def eligible(actor, index, filters, fault=None, *, active=True):
    rules = [
        Chunk.index_version == index.id,
        Chunk.embedding_model_id == index.embedding_model_id,
        Chunk.embedding_dimension == index.embedding_dimension,
        visible_document(actor, active_only=active and (filters is None or filters.status == "ACTIVE")),
    ]
    if fault:
        rules.append(Document.synthetic.is_(True))
    if filters:
        if filters.status == "ARCHIVED":
            rules.append(Document.status == "ARCHIVED")
        if fault == "RAG-010":
            rules.append(Document.category == "__ai_lab_invalid_category__")
        elif filters.category:
            rules.append(Document.category == filters.category)
        if filters.document_code:
            rules.append(Document.document_code == filters.document_code)
        if filters.version:
            rules.append(Document.version == filters.version)
        if filters.metadata:
            rules.append(Document.attributes.contains(filters.metadata))
    return and_(*rules)


def candidate_query(rules):
    return select(
        Document.id.label("document_id"), Document.document_code, Document.version.label("document_version"),
        Document.title.label("document_title"), Chunk.id.label("chunk_id"), Chunk.chunk_index,
        Chunk.content.label("chunk_content"), Chunk.token_count, Chunk.attributes.label("chunk_metadata"),
        Chunk.section_title, Document.attributes.label("document_metadata"),
    ).join_from(Chunk, Document, Chunk.document_id == Document.id).where(rules)


def lexical_score(question):
    cases = []
    matches = []
    for language in ("ru", "en", "other"):
        lexemes = func.plainto_tsquery(text_config(language), question)
        # Loosen the generated AND expression for natural-language questions.
        # PostgreSQL has already normalized and quoted each user-supplied lexeme.
        query = func.to_tsquery(text_config("other"), func.replace(cast(lexemes, Text), " & ", " | "))
        lang = Document.language == language
        matches.append(and_(lang, Chunk.search_terms.op("@@")(query)))
        cases.append((lang, func.ts_rank_cd(Chunk.search_terms, query)))
    return case(*cases, else_=0).label("score"), or_(*matches)


def vector_results(db, rules, vector, threshold, limit):
    # Materialize eligible rows before distance calculation. The SQL planner cannot
    # compare embeddings from another snapshot or an incompatible vector space.
    candidates = candidate_query(rules).add_columns(Chunk.embedding).cte("eligible_vectors").prefix_with(
        "MATERIALIZED", dialect="postgresql",
    )
    similarity = (1 - candidates.c.embedding.cosine_distance(vector)).label("score")
    columns = [column for column in candidates.c if column.key != "embedding"]
    return list(db.execute(
        select(*columns, similarity).where(similarity >= threshold).order_by(
            similarity.desc(), candidates.c.document_code, candidates.c.document_version, candidates.c.chunk_index,
        ).limit(limit),
    ).mappings())


def lexical_results(db, rules, question, limit):
    score, match = lexical_score(question)
    return list(db.execute(candidate_query(rules).add_columns(score).where(match).order_by(
        score.desc(), Document.document_code, Document.version, Chunk.chunk_index,
    ).limit(limit)).mappings())


def fuse(vector, lexical):
    data = {}
    scores = defaultdict(float)
    ranks = defaultdict(dict)
    for name, candidates in (("vector", vector), ("keyword", lexical)):
        for rank, candidate in enumerate(candidates, 1):
            id = candidate["chunk_id"]
            data[id] = candidate
            scores[id] += 1 / (RRF_K + rank)
            ranks[id][name] = rank
    return sorted(
        [dict(row) | {"score": scores[id], "strategy_ranks": ranks[id]} for id, row in data.items()],
        key=lambda row: (-row["score"], row["document_code"], row["document_version"], row["chunk_index"]),
    )


def as_result(row, strategy, rank, score_type):
    data = {field: row[field] for field in (
        "document_id", "document_code", "document_version", "document_title", "chunk_id",
        "chunk_index", "chunk_content", "token_count", "score",
    )}
    metadata = dict(row["document_metadata"]) | row["chunk_metadata"]
    metadata["section_title"] = row["section_title"]
    if "strategy_ranks" in row:
        metadata["strategy_ranks"] = row["strategy_ranks"]
    return RetrievedChunk(**data, retrieval_rank=rank, retrieval_strategy=strategy, score_type=score_type, metadata=metadata)


def retrieve(db, actor, index, parameters, question, filters, provider, stage, *, fault=None):
    vector = None
    usage = None
    strategy = parameters.retrieval_strategy
    limit = parameters.retrieval_top_k
    candidates = limit * 3 if strategy == "hybrid" else limit
    if strategy in ("vector", "hybrid"):
        with stage("query_embedding"):
            if fault == "RAG-011":
                raise ProviderError(504, "PROVIDER_TIMEOUT", "Провайдер модели не ответил вовремя")
            response = provider.embed([question], index.embedding_model_id)
            vector, usage = response.vectors[0], response.usage
            if len(vector) != index.embedding_dimension:
                raise ProviderError(502, "EMBEDDING_DIMENSION", "Размерность запроса несовместима с индексом")
    with stage("retrieval"):
        rules = eligible(actor, index, filters, fault)
        if fault == "RAG-014":
            sleep(0.65)
        vectors = vector_results(db, rules, vector, parameters.similarity_threshold, candidates) if vector is not None else []
        lexical = lexical_results(db, rules, question, candidates) if strategy in ("keyword", "hybrid") else []
        rows, score_type = {
            "vector": (vectors, "cosine_similarity"),
            "keyword": (lexical, "ts_rank_cd"),
            "hybrid": (fuse(vectors, lexical), "rrf"),
        }[strategy]
        results = [as_result(row, strategy, i, score_type) for i, row in enumerate(rows[:limit], 1)]
        if fault == "RAG-001":
            results = results[1::2]
        if fault == "RAG-004":
            results.reverse()
        if fault in {"RAG-002", "RAG-003"}:
            injected_rules = eligible(actor, index, None, fault, active=fault == "RAG-002")
            known_chunk_ids = [result.chunk_id for result in results]
            if fault == "RAG-003":
                codes = [result.document_code for result in results]
                ordering = (Document.document_code.in_(codes).desc(), Document.document_code, Chunk.chunk_index)
                injected_rules = and_(injected_rules, ~current_document())
            else:
                ordering = (Document.document_code, Chunk.chunk_index)
                injected_rules = and_(injected_rules, Document.attributes.contains({"scenario": "distractor"}))
            injected = db.execute(candidate_query(and_(injected_rules, Chunk.id.not_in(known_chunk_ids)))
                                  .add_columns(literal(0.0, Float).label("score"))
                                  .order_by(*ordering).limit(1)).mappings().first()
            if injected:
                results = [as_result(injected, strategy, 1, "injected"), *results][:limit]
        for rank, result in enumerate(results, 1):
            result.retrieval_rank = rank
        return results, usage


def timed_stage(timings):
    from contextlib import contextmanager

    @contextmanager
    def stage(name):
        start = perf_counter()
        try:
            yield
        finally:
            timings[name] = elapsed_ms(start)
    return stage
