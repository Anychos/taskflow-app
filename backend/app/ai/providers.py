from dataclasses import dataclass
from math import isfinite
from time import perf_counter, sleep
from typing import Protocol

import httpx

from app.ai.schemas import Parameters, ProviderHealth, ProviderModel
from app.config import settings
from app.errors import ApiError


class ProviderError(ApiError):
    pass


@dataclass(frozen=True)
class Completion:
    content: str
    finish_reason: str | None
    usage: dict | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: list[list[float]]
    usage: dict | None


class LLMProvider(Protocol):
    def models(self) -> list[ProviderModel]: ...

    def complete(
        self, messages: list[dict[str, str]], parameters: Parameters, result_schema: dict | None,
    ) -> Completion: ...


class EmbeddingProvider(Protocol):
    def models(self) -> list[ProviderModel]: ...

    def embed(self, texts: list[str], model: str) -> EmbeddingBatch: ...


def elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


def usage_counts(data):
    if not isinstance(data, dict):
        return None
    counts = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if type(data.get(key)) is int and data[key] >= 0:
            counts[key] = data[key]
    for key in ("prompt_tokens_details", "completion_tokens_details"):
        if isinstance(data.get(key), dict):
            details = {name: value for name, value in data[key].items() if type(value) is int and value >= 0}
            if details:
                counts[key] = details
    return counts or None


class OpenAIProvider:
    def __init__(self, base: str, api_key: str, timeout: float):
        self.base = base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.timeout = timeout
        self.verified_models: set[str] = set()

    def request(self, method, path, *, payload=None, timeout=None):
        try:
            with httpx.Client(
                base_url=self.base + "/", headers=self.headers,
                timeout=httpx.Timeout(timeout or self.timeout, connect=5), trust_env=False,
            ) as client:
                response = client.request(method, path, json=payload)
        except httpx.TimeoutException:
            raise ProviderError(504, "PROVIDER_TIMEOUT", "Провайдер модели не ответил вовремя") from None
        except httpx.HTTPError:
            raise ProviderError(503, "PROVIDER_UNAVAILABLE", "Не удалось подключиться к провайдеру модели") from None

        if response.status_code in {401, 403}:
            raise ProviderError(502, "PROVIDER_AUTH", "Провайдер отклонил учётные данные")
        if response.status_code == 404:
            raise ProviderError(503, "MODEL_UNAVAILABLE", "Модель или endpoint недоступны")
        if response.status_code in {429, 500, 502, 503, 504}:
            raise ProviderError(503, "PROVIDER_UNAVAILABLE", "Провайдер временно недоступен")
        if response.is_error:
            reason = response.text[:4096].lower()
            if "response_format" in reason or "json_schema" in reason or "grammar" in reason:
                raise ProviderError(502, "PROVIDER_FORMAT_UNSUPPORTED", "Модель не приняла структурированный формат")
            if "seed" in reason and any(word in reason for word in ("unsupported", "not support", "unknown")):
                raise ProviderError(502, "PROVIDER_SEED_UNSUPPORTED", "Провайдер не поддерживает seed")
            if "context" in reason and any(word in reason for word in ("length", "window", "overflow")):
                raise ProviderError(422, "MODEL_CONTEXT_LIMIT", "Провайдер отклонил запрос из-за размера контекста")
            if "model" in reason and any(word in reason for word in ("not found", "not loaded", "not supported")):
                raise ProviderError(503, "MODEL_UNAVAILABLE", "Выбранная модель недоступна")
            raise ProviderError(502, "PROVIDER_REJECTED", "Провайдер отклонил параметры запроса")
        try:
            data = response.json()
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        raise ProviderError(502, "PROVIDER_INVALID_RESPONSE", "Провайдер вернул невалидный JSON")

    def models(self) -> list[ProviderModel]:
        data = self.request("GET", "models", timeout=min(self.timeout, 5))
        rows = data.get("data")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows
        ):
            raise ProviderError(502, "PROVIDER_INVALID_RESPONSE", "Некорректный список моделей")
        result = []
        for row in rows:
            model_id = row["id"]
            kind = row.get("type")
            if kind not in {"llm", "embedding"}:
                if model_id == settings.embedding_model_id or "embed" in model_id.lower():
                    kind = "embedding"
                else:
                    kind = "llm" if model_id == settings.llm_model_id else "unknown"
            result.append(ProviderModel(id=model_id, kind=kind))
        return result

    def complete(
        self, messages: list[dict[str, str]], parameters: Parameters, result_schema: dict | None,
    ) -> Completion:
        self.verify_model(parameters.llm_model_id, "llm")
        body = {
            "model": parameters.llm_model_id, "messages": messages, "stream": False,
            "temperature": parameters.temperature, "top_p": parameters.top_p, "max_tokens": parameters.max_tokens,
        }
        if parameters.seed is not None:
            body["seed"] = parameters.seed
        if result_schema:
            body["response_format"] = {
                "type": "json_schema", "json_schema": {"name": "taskflow_answer", "strict": True, "schema": result_schema},
            }
        warnings = []
        for _attempt in range(3):
            try:
                data = self.request("POST", "chat/completions", payload=body, timeout=parameters.timeout_seconds)
                break
            except ProviderError as error:
                if error.code == "PROVIDER_FORMAT_UNSUPPORTED" and "response_format" in body:
                    del body["response_format"]
                    warnings.append("Провайдер отклонил JSON Schema. Ответ проверен локально.")
                elif error.code == "PROVIDER_SEED_UNSUPPORTED" and "seed" in body:
                    del body["seed"]
                    warnings.append("Провайдер отклонил seed. Запрос выполнен без этого параметра.")
                else:
                    raise
        if "seed" in body:
            warnings.append("Seed передан провайдеру. API не подтверждает воспроизводимость.")
        self.verify_response_model(data, parameters.llm_model_id)
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
            finish_reason = choice.get("finish_reason")
        except (KeyError, IndexError, AttributeError, TypeError):
            raise ProviderError(502, "PROVIDER_INVALID_RESPONSE", "Некорректный ответ модели") from None
        return Completion(
            content=content if isinstance(content, str) else "",
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            usage=usage_counts(data.get("usage")),
            warnings=tuple(warnings),
        )

    def embed(self, texts: list[str], model: str) -> EmbeddingBatch:
        self.verify_model(model, "embedding")
        for attempt in range(2):
            try:
                data = self.request("POST", "embeddings", payload={"model": model, "input": texts})
                break
            except ProviderError as error:
                if attempt or error.code not in {"PROVIDER_UNAVAILABLE", "PROVIDER_TIMEOUT"}:
                    raise
                sleep(0.25)
        self.verify_response_model(data, model)
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise ProviderError(502, "EMBEDDING_INVALID", "Провайдер вернул неверное количество векторов")
        vectors = {}
        for row in rows:
            index = row.get("index") if isinstance(row, dict) else None
            vector = row.get("embedding") if isinstance(row, dict) else None
            if type(index) is not int or index in vectors or not 0 <= index < len(texts):
                raise ProviderError(502, "EMBEDDING_INVALID", "Некорректный порядок embedding-векторов")
            if not isinstance(vector, list) or not 1 <= len(vector) <= 16000 or not all(
                type(value) in (float, int) and abs(value) <= 3.4e38 and isfinite(value) for value in vector
            ) or not any(abs(value) >= 1e-38 for value in vector):
                raise ProviderError(502, "EMBEDDING_INVALID", "Некорректные значения embedding-вектора")
            vectors[index] = vector
        dimensions = {len(vector) for vector in vectors.values()}
        if len(dimensions) > 1:
            raise ProviderError(502, "EMBEDDING_DIMENSION", "Embedding-векторы имеют разную размерность")
        return EmbeddingBatch(
            [vectors[index] for index in range(len(texts))], usage_counts(data.get("usage")),
        )

    def verify_model(self, model: str, kind: str):
        if model in self.verified_models:
            return
        if not any(row.id == model and row.kind in {kind, "unknown"} for row in self.models()):
            raise ProviderError(503, "MODEL_UNAVAILABLE", "Выбранная модель отсутствует в списке провайдера")
        self.verified_models.add(model)

    @staticmethod
    def verify_response_model(data, expected):
        if data.get("model") != expected:
            raise ProviderError(502, "PROVIDER_MODEL_MISMATCH", "Провайдер вернул данные для другой модели")


def llm_provider() -> LLMProvider:
    return OpenAIProvider(str(settings.llm_base_url), settings.llm_api_key.get_secret_value(), settings.llm_timeout_seconds)


def embedding_provider() -> EmbeddingProvider:
    return OpenAIProvider(
        str(settings.embedding_base_url), settings.embedding_api_key.get_secret_value(), settings.embedding_timeout_seconds,
    )


def provider_health(provider: LLMProvider | EmbeddingProvider, model_id: str, kind: str) -> ProviderHealth:
    started = perf_counter()
    try:
        models = provider.models()
    except ProviderError as error:
        return ProviderHealth(available=False, model_id=model_id or None, error_code=error.code, latency_ms=elapsed_ms(started))
    eligible = [model for model in models if model.kind in {kind, "unknown"}]
    selected = model_id or (eligible[0].id if eligible else None)
    available = selected is not None and any(model.id == selected for model in eligible)
    return ProviderHealth(
        available=available, model_id=selected, models=eligible,
        error_code=None if available else "MODEL_UNAVAILABLE", latency_ms=elapsed_ms(started),
    )
