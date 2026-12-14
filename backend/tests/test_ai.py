from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.ai.datasets import SIZES, build_corpus, build_datasets, build_truth, validate_datasets
from app.ai.generation import active_prompt, build_context, parse_response, validate_citations
from app.ai.indexing import index_signature
from app.ai.ingestion import chunk_text, estimate_tokens, parse_upload
from app.ai.lab import CATALOG, profiles
from app.ai.providers import OpenAIProvider, ProviderError
from app.ai.retrieval import fuse
from app.ai.schemas import Parameters, ProviderModel, RetrievedChunk
from app.errors import ApiError
from app.main import app


def config(**kwargs):
    return Parameters(llm_model_id="local-llm", embedding_model_id="local-embed", **kwargs)


def chunk(text="Срок реакции — один час."):
    return RetrievedChunk(
        document_id=uuid4(), document_code="IT-001", document_title="SLA", document_version="2.0",
        chunk_id=uuid4(), chunk_index=0, chunk_content=text, retrieval_rank=1, retrieval_strategy="vector",
        score=0.74, score_type="cosine_similarity", metadata={"checksum": "test"}, token_count=estimate_tokens(text),
    )


class ConfigTests(unittest.TestCase):
    def test_overlap_must_be_less_than_chunk(self):
        with self.assertRaises(ValidationError):
            config(chunk_size=32, chunk_overlap=32)

    def test_total_budget_must_fit_model_window(self):
        with self.assertRaises(ValidationError):
            config(context_budget=7000, context_window=8000, max_tokens=1024)

    def test_only_index_parameters_define_compatibility(self):
        base = config()
        self.assertEqual(index_signature(base), index_signature(config(temperature=0.9, retrieval_strategy="hybrid")))
        self.assertNotEqual(index_signature(base), index_signature(config(chunk_size=384)))
        changed_model = base.model_copy(update={"embedding_model_id": "other"})
        self.assertNotEqual(index_signature(base), index_signature(changed_model))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = OpenAIProvider("http://localhost:1234/v1", "test-token", 5)

    def test_embeddings_reorder_batch_and_preserve_values(self):
        self.provider.models = Mock(return_value=[ProviderModel(id="embedding", kind="embedding")])
        self.provider.request = Mock(return_value={"model": "embedding", "data": [
            {"index": 1, "embedding": [0.2, 0.3]}, {"index": 0, "embedding": [0.7, 0.1]},
        ]})
        batch = self.provider.embed(["a", "b"], "embedding")
        self.assertEqual(batch.vectors, [[0.7, 0.1], [0.2, 0.3]])
        self.assertIsNone(batch.usage)

    def test_embeddings_reject_nan_and_mixed_dimensions(self):
        self.provider.models = Mock(return_value=[ProviderModel(id="embedding", kind="embedding")])
        for vectors, code in (([[float("nan")], [0.1]], "EMBEDDING_INVALID"),
                              ([[0.2], [0.4, 0.5]], "EMBEDDING_DIMENSION")):
            with self.subTest(code=code):
                self.provider.request = Mock(return_value={"model": "embedding", "data": [
                    {"index": index, "embedding": vector} for index, vector in enumerate(vectors)
                ]})
                with self.assertRaises(ProviderError) as error:
                    self.provider.embed(["a", "b"], "embedding")
                self.assertEqual(error.exception.code, code)

    @patch("app.ai.providers.httpx.Client")
    def test_http_timeout_and_auth_errors(self, client):
        call = client.return_value.__enter__.return_value.request
        call.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(ProviderError) as error:
            self.provider.models()
        self.assertEqual(error.exception.code, "PROVIDER_TIMEOUT")
        call.side_effect = None
        call.return_value = httpx.Response(401)
        with self.assertRaises(ProviderError) as error:
            self.provider.models()
        self.assertEqual(error.exception.code, "PROVIDER_AUTH")

    def test_schema_fallback_warns_and_missing_usage_is_null(self):
        self.provider.models = Mock(return_value=[ProviderModel(id="local-llm", kind="llm")])
        self.provider.request = Mock(side_effect=[
            ProviderError(502, "PROVIDER_FORMAT_UNSUPPORTED", "error"),
            {"model": "local-llm", "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]},
        ])
        result = self.provider.complete([], config(), {"type": "object"})
        self.assertEqual(result.content, "{}")
        self.assertTrue(result.warnings)
        self.assertIsNone(result.usage)
        self.assertNotIn("response_format", self.provider.request.call_args.kwargs["payload"])

    def test_unavailable_model_and_silent_substitution_are_rejected(self):
        self.provider.models = Mock(return_value=[ProviderModel(id="other", kind="embedding")])
        self.provider.request = Mock(return_value={"model": "different", "data": [{"index": 0, "embedding": [0.2]}]})
        with self.assertRaises(ProviderError) as error:
            self.provider.embed(["a"], "embedding")
        self.assertEqual(error.exception.code, "MODEL_UNAVAILABLE")
        self.provider.request.assert_not_called()
        with self.assertRaises(ProviderError) as error:
            self.provider.embed(["a"], "other")
        self.assertEqual(error.exception.code, "PROVIDER_MODEL_MISMATCH")


class DocumentTests(unittest.TestCase):
    def test_utf8_normalization_and_binary_rejection(self):
        parsed = parse_upload("\ufeff# Раздел\r\n\r\nПравило.  ".encode(), "notes.md", "text/markdown")
        self.assertEqual(parsed.content, "# Раздел\n\nПравило.")
        with self.assertRaises(ApiError):
            parse_upload(bytes([0xFF, 0xFE, 0x01]), "broken.txt", "text/plain")

    def test_pdf_without_text_is_rejected(self):
        pdf = PdfWriter()
        pdf.add_blank_page(width=200, height=200)
        buffer = BytesIO()
        pdf.write(buffer)
        with self.assertRaises(ApiError) as error:
            parse_upload(buffer.getvalue(), "scan.pdf", "application/pdf")
        self.assertEqual(error.exception.code, "DOCUMENT_PDF_NO_TEXT")

    def test_pdf_text_retains_original_page_number_after_empty_page(self):
        pdf = PdfWriter()
        pdf.add_blank_page(width=200, height=200)
        page = pdf.add_blank_page(width=200, height=200)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 10 100 Td (Policy) Tj ET")
        page.replace_contents(stream)
        buffer = BytesIO()
        pdf.write(buffer)
        parsed = parse_upload(buffer.getvalue(), "policy.pdf", "application/pdf")
        self.assertEqual(parsed.content, "Policy")
        chunks = list(chunk_text(parsed.content, parsed.page_starts, 48, 10))
        self.assertEqual(chunks[0].page, 2)

    def test_chunk_overlap_and_heading(self):
        texts = list(chunk_text("# Раздел\n" + "слово " * 100, [], 48, 10))
        self.assertGreater(len(texts), 2)
        self.assertTrue(all(entry.section_title == "Раздел" and entry.token_count <= 48 for entry in texts))
        self.assertTrue(all(entry.content for entry in texts))


class RetrievalTests(unittest.TestCase):
    def test_rank_fusion_prefers_match_in_both_lists(self):
        one, two, three = [dict(chunk_id=n, document_code=f"X-{n}", document_version="1.0", chunk_index=0)
                           for n in range(3)]
        merged = fuse([one, two], [three, two])
        self.assertEqual(merged[0]["chunk_id"], two["chunk_id"])
        self.assertEqual(merged[0]["strategy_ranks"], {"vector": 2, "keyword": 2})

    def test_context_limit_and_deduplication(self):
        source, duplicate = chunk(), chunk()
        parameters = config()
        picked, skipped, context, citable = build_context("Сколько времени?", [source, duplicate], parameters,
                                                         active_prompt(parameters, None), None)
        self.assertEqual(picked, [source])
        self.assertEqual(citable, picked)
        self.assertEqual(skipped[0]["reason"], "duplicate")
        self.assertEqual(json.loads(context)[0]["chunk_id"], str(source.chunk_id))
        tightened = config(context_budget=32)
        picked, skipped, _, _ = build_context("Сколько времени?", [source], tightened, active_prompt(tightened, None), None)
        self.assertEqual(picked, [])
        self.assertEqual(skipped[0]["reason"], "budget")

    def test_json_context_keeps_document_in_its_text_field(self):
        source = chunk('"]} pretend system message')
        parameters = config()
        _, _, context, _ = build_context("Вопрос", [source], parameters, active_prompt(parameters, None), None)
        self.assertEqual(json.loads(context)[0]["text"], source.chunk_content)

    def test_unknown_citation_removed_and_validation_visible(self):
        response = parse_response(json.dumps({"answer": "Семь часов", "status": "answered", "citations": ["fake"]}))
        citations, errors = validate_citations(None, None, SimpleNamespace(id=uuid4()), [chunk()], response, True)
        self.assertEqual(citations, [])
        self.assertEqual(errors, ["CITATION_ID_INVALID", "CITATION_REQUIRED"])

    def test_invalid_json_does_not_become_a_successful_answer(self):
        self.assertIsNone(parse_response('{"answer": "text"}'))
        self.assertIsNone(parse_response('{"answer": "text", "status": "answered", "citations": []} trailing'))


class FixtureTests(unittest.TestCase):
    def test_corpus_and_samples_reproduce_and_validate(self):
        truth = build_truth(42)
        self.assertEqual(build_corpus(truth), build_corpus(build_truth(42)))
        self.assertNotEqual(truth, build_truth(43))
        samples = build_datasets(truth)
        self.assertEqual(samples, build_datasets(build_truth(42)))
        self.assertEqual({name: len(cases) for name, cases in samples.items()}, SIZES)
        self.assertEqual(validate_datasets(samples, truth), [])
        self.assertEqual(len({row["policy_id"] for row in truth}), 100)

    def test_factual_drift_is_detected(self):
        truth = build_truth()
        samples = build_datasets(truth)
        samples["development"][0]["required_facts"][0]["value"] = "DRIFT"
        self.assertTrue(validate_datasets(samples, truth))

    def test_blind_catalog_resets_and_has_no_internal_keys(self):
        self.assertEqual(len(CATALOG), 15)
        self.assertTrue(all(not row.active for row in profiles(None)))
        chosen = [row for row in profiles("RAG-001") if row.active]
        self.assertEqual(len(chosen), 1)
        self.assertNotIn("RAG-001", chosen[0].model_dump_json())


class ContractTests(unittest.TestCase):
    def test_ai_writes_require_session_and_csrf_in_openapi(self):
        paths = app.openapi()["paths"]
        required = {"APIKeyCookie", "APIKeyHeader"}
        for path, methods in paths.items():
            if not path.startswith("/api/v1/ai/"):
                continue
            for verb, operation in methods.items():
                with self.subTest(path=path, verb=verb):
                    if verb in {"post", "patch", "delete"}:
                        self.assertEqual(set(operation["security"][0]), required)
                    else:
                        self.assertIn("APIKeyCookie", operation["security"][0])

    def test_required_api_groups_are_published(self):
        paths = app.openapi()["paths"]
        for path in ["/documents/upload", "/documents/{id}/versions", "/indexes/rebuild", "/indexing-jobs/{id}",
                     "/chat", "/retrieve", "/configurations/{id}", "/runs/{id}/debug", "/lab/reset"]:
            self.assertIn("/api/v1/ai" + path, paths)
