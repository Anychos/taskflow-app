"""Platform integration smoke against an isolated or explicitly selected TaskFlow."""

import argparse
import json
from pathlib import Path
import time
import unittest
from uuid import uuid4

import httpx

API = "/api/v1"
QUESTION = "Согласно IT-001, сколько часов отводится на первичную реакцию при критическом инциденте?"
QUESTIONS = {"question": QUESTION, "filters": {"document_code": "IT-001"}}


def login(base, email, password):
    client = httpx.Client(base_url=base, headers={"Origin": base}, timeout=150, trust_env=False)
    response = client.post(API + "/auth/login", json={"email": email, "password": password})
    response.raise_for_status()
    client.headers["X-CSRF-Token"] = client.get(API + "/auth/csrf").json()["csrf_token"]
    return client


class PlatformSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        creds = json.loads(cls.args.credentials.read_text(encoding="utf-8-sig"))
        cls.clients = []
        for role in ("admin", "qa", "hr"):
            name = f"ai.{role}@example.com"
            client = login(cls.args.url, name, creds[name])
            cls.clients.append(client)
            setattr(cls, role, client)
        cls.reset = cls.admin.post(API + "/ai/lab/reset")
        cls.reset.raise_for_status()
        cls.config = cls.admin.get(API + "/ai/configurations").json()
        cls.base = next(row for row in cls.config if row["name"] == "По умолчанию")

    @classmethod
    def tearDownClass(cls):
        cls.admin.post(API + "/ai/lab/reset")
        for client in cls.clients:
            client.post(API + "/auth/logout")
            client.close()

    def request(self, client, method, path, status=200, **kwargs):
        response = client.request(method, API + path, **kwargs)
        if response.status_code != status:
            try:
                error = response.json().get("error", {}).get("code", "")
            except (ValueError, AttributeError):
                error = ""
            self.fail(f"{method} {path}: HTTP {response.status_code}, expected {status}, error={error}")
        return response.json() if response.content else None

    def rag(self, client=None, **changes):
        return self.request(client or self.admin, "POST", "/ai/chat", json={
            **QUESTIONS, "configuration_id": self.base["id"], "include_debug": True, **changes,
        })

    def test_existing_tasks_and_csrf(self):
        path = "/tasks"
        task_data = {"title": "AI Platform Smoke", "description": "temporary", "status": "todo", "due_date": None}
        response = self.admin.post(API + path, json=task_data, headers={"X-CSRF-Token": "invalid"})
        self.assertEqual(response.status_code, 403)
        task = self.request(self.admin, "POST", path, status=201, json=task_data)
        path += f"/{task['id']}"
        try:
            self.request(self.hr, "GET", path, status=404)
            changed = self.request(self.admin, "PATCH", path, json={"status": "done"})
            self.assertEqual(changed["status"], "done")
            self.assertEqual(self.request(self.admin, "GET", path)["title"], task_data["title"])
        finally:
            self.request(self.admin, "DELETE", path, status=204)

    def test_provider_health_and_vector_rag(self):
        health = self.request(self.admin, "GET", "/ai/health")
        self.assertTrue(health["pgvector"])
        self.assertEqual(health["llm"]["model_id"], "gemma-4-e4b-it")
        self.assertEqual(health["embedding"]["model_id"], "text-embedding-bge-m3")
        self.assertTrue(health["llm"]["available"] and health["embedding"]["available"])
        result = self.rag()
        self.assertEqual(result["status"], "answered", result["error_code"])
        self.assertTrue(result["answer"])
        self.assertTrue(result["citations"], result["validation_errors"])
        self.assertTrue(all(c["document_code"] == "IT-001" and c["document_version"] == "2.0"
                            for c in result["citations"]))
        self.assertIn("embedding_ms", result["latency"])
        self.assertTrue(result["token_usage"])
        self.assertFalse(result["validation_errors"])
        self.assertEqual(self.request(self.admin, "GET", f"/ai/runs/{result['run_id']}/debug")["run_id"], result["run_id"])
        self.request(self.qa, "GET", f"/ai/runs/{result['run_id']}/debug", status=404)
        self.request(self.hr, "GET", f"/ai/runs/{result['run_id']}/debug", status=403)
        self.request(self.admin, "GET", f"/ai/documents/{result['citations'][0]['document_id']}")
        print(f"RAG run={result['run_id']} trace={result['trace_id']} citations={len(result['citations'])}")
        if self.args.langfuse_env:
            self.check_langfuse(result["trace_id"])

    def check_langfuse(self, trace_id):
        self.assertTrue(trace_id, "missing trace id")
        values = dict(line.split("=", 1) for line in self.args.langfuse_env.read_text(encoding="utf-8-sig").splitlines()
                      if "=" in line and not line.startswith("#"))
        with httpx.Client(
            base_url=self.args.langfuse_url, auth=(values["LANGFUSE_PUBLIC_KEY"], values["LANGFUSE_SECRET_KEY"]),
            trust_env=False, timeout=5,
        ) as client:
            for _ in range(20):
                response = client.get("/api/public/v2/observations", params={"traceId": trace_id, "limit": 25})
                response.raise_for_status()
                names = {row["name"] for row in response.json()["data"]}
                if {"query_embedding", "retrieval", "llm_generation", "response_validation"} <= names:
                    print(f"Langfuse observations={len(names)} trace={trace_id}")
                    return
                time.sleep(1)
        self.fail(f"Langfuse ingestion lacks pipeline observations for {trace_id}")

    def test_direct_and_conversation_history(self):
        conversation = self.request(self.admin, "POST", "/ai/conversations", status=201, json={})
        id = conversation["id"]
        try:
            result = self.request(self.admin, "POST", "/ai/chat", json={
                "question": "Сколько будет 2 плюс 2? Ответь кратко.",
                "mode": "direct", "conversation_id": id, "include_debug": True, "configuration_id": self.base["id"],
            })
            self.assertEqual(result["status"], "answered", result["error_code"])
            self.assertFalse(result["citations"])
            self.assertIsNone(result["embedding_model_id"])
            self.assertIsNone(result["index_version"])
            self.assertEqual(result["debug"]["context_chunks"], [])
            history = self.request(self.admin, "GET", f"/ai/conversations/{id}")
            self.assertEqual([row["role"] for row in history["messages"]], ["user", "assistant"])
            self.request(self.hr, "GET", f"/ai/conversations/{id}", status=404)
        finally:
            self.request(self.admin, "DELETE", f"/ai/conversations/{id}", status=204)

    def test_document_access_for_all_retrieval_strategies(self):
        question = {"question": "Как часто менять учебные секреты по регламенту ротации SEC-001?",
                    "filters": {"document_code": "SEC-001"}}
        listed = self.request(self.admin, "GET", "/ai/documents", params={"q": "SEC-001"})["items"]
        document_id = listed[0]["id"]
        self.request(self.hr, "GET", f"/ai/documents/{document_id}", status=404)
        self.request(self.hr, "POST", "/ai/chat", status=403, json=question | {"include_debug": True})
        for strategy in ("vector", "keyword", "hybrid"):
            with self.subTest(strategy=strategy):
                config = self.make_config(retrieval_strategy=strategy)
                body = question | {"configuration_id": config["id"]}
                authorized = self.request(self.admin, "POST", "/ai/retrieve", json=body)
                denied = self.request(self.hr, "POST", "/ai/retrieve", json=body)
                self.assertTrue(authorized["results"], strategy)
                self.assertTrue(all(row["document_code"] == "SEC-001" for row in authorized["results"]))
                self.assertEqual(denied["results"], [])
                expected = {"vector": "cosine_similarity", "keyword": "ts_rank_cd", "hybrid": "rrf"}
                self.assertEqual(authorized["results"][0]["score_type"], expected[strategy])
        archived = QUESTIONS | {"filters": {"document_code": "IT-001", "status": "ARCHIVED"}}
        history = self.request(self.qa, "POST", "/ai/retrieve", json=archived)
        self.assertTrue(history["results"])
        self.assertTrue(all(row["document_version"] == "1.0" for row in history["results"]))
        self.request(self.hr, "POST", "/ai/retrieve", status=403, json=archived)

    def make_config(self, **args):
        return self.request(self.admin, "POST", "/ai/configurations", status=201, json={
            "name": f"Smoke {uuid4().hex[:8]}", "parameters": self.base["parameters"] | args,
        })

    def test_document_upload_and_versions(self):
        code = f"SMOKE-{uuid4().hex[:8].upper()}"
        info = {
            "document_code": code, "title": "Smoke upload", "category": "Smoke",
            "effective_from": "2025-01-01T00:00:00Z", "status": "DRAFT",
        }
        created = self.request(self.admin, "POST", "/ai/documents/upload", status=201, files={
            "file": ("sample.md", "# Smoke\n\nТестовая загрузка.".encode(), "text/markdown"),
            "document": (None, json.dumps(info)),
        })
        path = f"/ai/documents/{created['id']}"
        version_path = None
        try:
            self.assertIn("Тестовая загрузка", created["content"])
            self.request(self.hr, "GET", path, status=404)
            self.request(self.admin, "PATCH", path, json={"status": "ACTIVE"})
            self.request(self.admin, "PATCH", path, status=409, json={"content": "Переписанный опубликованный текст"})
            version = self.request(self.admin, "POST", path + "/versions", status=201,
                                   json=info | {"version": "2.0", "content": "Следующая версия"})
            version_path = f"/ai/documents/{version['id']}"
            self.assertEqual(len(self.request(self.admin, "GET", path + "/versions")), 2)
        finally:
            self.request(self.admin, "DELETE", path, status=204)
            if version_path:
                self.request(self.admin, "DELETE", version_path, status=204)

    def wait_job(self, id):
        for _ in range(150):
            row = self.request(self.admin, "GET", f"/ai/indexing-jobs/{id}")
            if row["status"] in {"READY", "FAILED"}:
                return row
            time.sleep(1)
        self.fail(f"Index {id} is still processing")

    def test_reindex_configuration_version_and_failure(self):
        used_sizes = {row["chunk_size"] for row in self.request(self.admin, "GET", "/ai/indexes")}
        chunk_size = next(size for size in range(384, 512) if size not in used_sizes)
        config = self.make_config(chunk_size=chunk_size)
        self.assertEqual(config["index_state"], "Reindex Required")
        queued = self.request(self.admin, "POST", "/ai/indexes/rebuild", status=202,
                              json={"configuration_id": config["id"]})
        ready = self.wait_job(queued["id"])
        self.assertEqual(ready["status"], "READY", ready["error_code"])
        self.assertEqual(ready["embedding_dimension"], 1024)
        snapshot = self.rag(configuration_id=config["id"])
        self.assertEqual(snapshot["index_version"], ready["id"])
        new_version = self.request(self.admin, "PATCH", f"/ai/configurations/{config['id']}", json={
            "name": config["name"], "parameters": config["parameters"] | {"retrieval_top_k": 3},
        })
        self.assertEqual(new_version["version"], 2)
        self.assertEqual(new_version["index_version"], ready["id"])
        old_run = self.request(self.admin, "GET", f"/ai/runs/{snapshot['run_id']}")
        self.assertEqual(old_run["configuration_snapshot"]["retrieval_top_k"], config["parameters"]["retrieval_top_k"])
        invalid = self.make_config(embedding_model_id="taskflow-intentionally-missing-embedding")
        failed = self.request(self.admin, "POST", "/ai/indexes/rebuild", status=202,
                              json={"configuration_id": invalid["id"]})
        self.assertEqual(self.wait_job(failed["id"])["status"], "FAILED")
        valid = self.request(self.admin, "POST", "/ai/retrieve", json=QUESTIONS | {"configuration_id": config["id"]})
        self.assertEqual(valid["index_version"], ready["id"])

    def test_fault_profiles_and_recovery(self):
        profiles = self.request(self.admin, "GET", "/ai/lab/profiles")
        self.assertEqual(len(profiles), 15)
        self.request(self.qa, "GET", "/ai/lab/profiles", status=403)
        self.assertFalse(any(row["active"] for row in profiles))
        baseline = self.rag()
        self.assertTrue(baseline["debug"]["retrieved_chunks"])
        for index, profile in enumerate(profiles, 1):
            with self.subTest(profile=index):
                try:
                    self.request(self.admin, "POST", f"/ai/lab/profiles/{profile['id']}/activate")
                    result = self.rag(**({"filters": {"document_code": "ABSENT-000"}} if index == 9 else {}))
                    data = result["debug"]
                    self.assertNotIn("fault_profile", json.dumps(result))
                    rows = data["retrieved_chunks"]
                    if index == 1:
                        self.assertLess(len(rows), len(baseline["debug"]["retrieved_chunks"]))
                    elif index == 2:
                        self.assertEqual(rows[0]["score_type"], "injected")
                        self.assertNotEqual(rows[0]["document_code"], "IT-001")
                    elif index == 3:
                        self.assertEqual(rows[0]["document_version"], "1.0")
                    elif index == 4:
                        self.assertEqual(rows[0]["chunk_id"], baseline["debug"]["retrieved_chunks"][-1]["chunk_id"])
                    elif index == 5:
                        self.assertIn("budget", [row["reason"] for row in data["excluded_chunks"]])
                    elif index == 6:
                        self.assertEqual(data["context_chunks"][0]["chunk_id"], data["context_chunks"][1]["chunk_id"])
                    elif index == 7:
                        self.assertNotIn("chunk_id", json.loads(data["context"])[-1])
                    elif index == 8:
                        self.assertNotEqual(data["prompt"][0]["content"], baseline["debug"]["prompt"][0]["content"])
                    elif index == 9:
                        self.assertEqual(rows, [])
                        self.assertTrue(data["prompt"])
                    elif index == 10:
                        self.assertEqual(rows, [])
                        self.assertEqual(result["status"], "insufficient_context")
                    elif index in (11, 12):
                        self.assertEqual(result["error_code"], "PROVIDER_TIMEOUT")
                    elif index == 13:
                        self.assertEqual(result["error_code"], "LLM_FORMAT_INVALID")
                    elif index == 14:
                        self.assertGreaterEqual(result["latency"]["retrieval_ms"], 650)
                    elif index == 15:
                        self.assertFalse(data["diagnostics_available"])
                        self.assertNotIn("context_building", data["stage_timings"])
                finally:
                    self.request(self.admin, "POST", "/ai/lab/reset")
        self.assertFalse(any(row["active"] for row in self.request(self.admin, "GET", "/ai/lab/profiles")))
        recovered = self.request(self.admin, "POST", "/ai/retrieve", json=QUESTIONS | {"configuration_id": self.base["id"]})
        self.assertEqual(recovered["results"], baseline["debug"]["retrieved_chunks"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Local TaskFlow API URL")
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--langfuse-env", type=Path)
    parser.add_argument("--langfuse-url", default="http://127.0.0.1:3002")
    PlatformSmoke.args = parser.parse_args()
    unittest.main(argv=[__file__], verbosity=2)
