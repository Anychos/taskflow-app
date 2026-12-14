from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
from time import perf_counter, time_ns
from uuid import UUID, uuid4

import httpx

from app.ai.providers import elapsed_ms
from app.config import settings

logger = logging.getLogger("taskflow.ai")


def configured():
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key.get_secret_value())


def langfuse_state():
    if not settings.langfuse_enabled:
        return "disabled"
    if configured():
        try:
            with httpx.Client(timeout=1.5, trust_env=False) as client:
                response = client.get(str(settings.langfuse_host).rstrip("/") + "/api/public/health")
                if response.is_success:
                    return "configured"
        except httpx.HTTPError:
            pass
    return "unavailable"


def attr(key, value):
    if isinstance(value, bool):
        data = {"boolValue": value}
    elif isinstance(value, int):
        data = {"intValue": str(value)}
    elif isinstance(value, float):
        data = {"doubleValue": value}
    elif isinstance(value, list):
        data = {"arrayValue": {"values": [attr(key, item)["value"] for item in value]}}
    else:
        data = {"stringValue": str(value)}
    return {"key": key, "value": data}


@dataclass
class Trace:
    run_id: UUID
    started: int = field(default_factory=time_ns)
    stages: list[tuple] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def stage(self, name):
        time_start, perf_start = time_ns(), perf_counter()
        failed = False
        try:
            yield
        except Exception:
            failed = True
            raise
        finally:
            self.timings[name] = elapsed_ms(perf_start)
            self.stages.append((name, time_start, time_ns(), failed))

    def export(self, metadata: dict, usage: dict | None, embedding_usage: dict | None):
        if not settings.langfuse_enabled:
            return None, None
        if not configured():
            return None, "Langfuse включён. Задайте ключи проекта для экспорта."

        def span(name, start, end, failed, parent=None):
            span_id = uuid4().hex[:16]
            attributes = [attr(f"langfuse.observation.metadata.{key}", value)
                          for key, value in metadata.items() if value is not None]
            attributes.append(attr("langfuse.trace.name", "TaskFlow AI"))
            if name == "llm_generation":
                attributes += [
                    attr("langfuse.observation.type", "generation"),
                    attr("gen_ai.request.model", metadata["model_id"]),
                ]
                for provider_key, otel_key in [
                    ("prompt_tokens", "gen_ai.usage.input_tokens"),
                    ("completion_tokens", "gen_ai.usage.output_tokens"),
                ]:
                    if usage and isinstance(usage.get(provider_key), int):
                        attributes.append(attr(otel_key, usage[provider_key]))
            if name == "query_embedding" and embedding_usage:
                attributes.append(attr("langfuse.observation.type", "embedding"))
                if isinstance(embedding_usage.get("prompt_tokens"), int):
                    attributes.append(attr("gen_ai.usage.input_tokens", embedding_usage["prompt_tokens"]))
            data = {
                "traceId": self.run_id.hex, "spanId": span_id, "name": name, "kind": 1,
                "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
                "attributes": attributes, "status": {"code": 2 if failed else 1},
            }
            if parent:
                data["parentSpanId"] = parent
            return data

        root = span("TaskFlow AI", self.started, time_ns(), metadata.get("error_type") is not None)
        spans = [root, *(span(*item, parent=root["spanId"]) for item in self.stages)]
        payload = {"resourceSpans": [{
            "resource": {"attributes": [attr("service.name", "taskflow-ai")]},
            "scopeSpans": [{"scope": {"name": "taskflow.ai"}, "spans": spans}],
        }]}
        try:
            with httpx.Client(
                timeout=2, trust_env=False,
                auth=(settings.langfuse_public_key, settings.langfuse_secret_key.get_secret_value()),
            ) as client:
                response = client.post(
                    str(settings.langfuse_host).rstrip("/") + "/api/public/otel/v1/traces",
                    json=payload, headers={"x-langfuse-ingestion-version": "4"},
                )
            if response.is_success:
                try:
                    rejected = response.json().get("partialSuccess", {}).get("rejectedSpans", 0)
                except (ValueError, AttributeError):
                    rejected = 0
                if not int(rejected):
                    return self.run_id.hex, None
            logger.warning("Langfuse did not accept trace %s (HTTP %s)", self.run_id, response.status_code)
        except (httpx.HTTPError, ValueError) as error:
            logger.warning("Langfuse export failed for trace %s (%s)", self.run_id, type(error).__name__)
        return None, "Трейс сохранён локально. Langfuse не принял экспорт."
