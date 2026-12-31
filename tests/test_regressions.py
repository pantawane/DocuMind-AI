"""Regression tests proving the Day 1 Phase 2.1 architecture corrections
affect runtime behaviour.

No real secrets are used and no external APIs are called: providers and
external clients are mocked throughout.
"""

import asyncio
import json
import logging
import threading
import time
import unittest
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.api.exceptions import register_exception_handlers
from app.api.routes import ChatRequest
from app.core.config import Settings
from app.core.exceptions import DocuMindError, ExternalProviderError
from app.core.logging import StructuredFormatter
from app.db.session import get_connection, init_db
from app.observability.tracing import (
    error_category_var,
    request_id_var,
    request_start_var,
)
from app.providers import vectorstore, web_search
from app.providers.vectorstore import IndexInfo, ensure_index
from app.services.ingestion import chunk_documents


class ProviderKeyValidationAtUseTests(unittest.TestCase):
    """Correction 1: keys are validated when each provider is used, not at startup."""

    def test_settings_loads_without_provider_keys(self):
        settings = Settings(groq_api_key="", tavily_api_key="", pinecone_api_key="")
        self.assertEqual((settings.groq_api_key, settings.tavily_api_key, settings.pinecone_api_key), ("", "", ""))

    def test_llm_raises_when_groq_key_missing(self):
        import app.providers.llm as llm_module

        llm_module._llm = None
        with patch.object(llm_module.settings, "groq_api_key", ""):
            with self.assertRaises(RuntimeError) as raised:
                llm_module.get_llm()
        self.assertIn("GROQ_API_KEY", str(raised.exception))

    def test_web_search_raises_when_tavily_key_missing(self):
        with patch.object(web_search.settings, "tavily_api_key", ""):
            with self.assertRaises(RuntimeError) as raised:
                web_search.run_tavily_search("offline")
        self.assertIn("TAVILY_API_KEY", str(raised.exception))

    def test_vectorstore_raises_when_pinecone_key_missing(self):
        import app.providers.vectorstore as vectorstore_module

        with patch.object(vectorstore_module.settings, "pinecone_api_key", ""):
            with self.assertRaises(RuntimeError) as raised:
                ensure_index(pc=Mock())
        self.assertIn("PINECONE_API_KEY", str(raised.exception))


class IngestionUsesConfiguredChunkingTests(unittest.TestCase):
    """Correction 2: chunk_documents uses settings.chunk_size / chunk_overlap."""

    def test_chunk_documents_respects_configured_sizes(self):
        long_text = "word " * 400
        docs = [Document(page_content=long_text, metadata={"source": "x.md"})]
        with patch(
            "app.services.ingestion.get_settings",
            return_value=SimpleNamespace(chunk_size=64, chunk_overlap=8),
        ):
            chunks = chunk_documents(docs)

        self.assertGreater(len(chunks), 1)
        # Every chunk must respect the configured chunk size (plus separators).
        self.assertTrue(all(len(chunk.page_content) <= 90 for chunk in chunks))


class PineconeTimeoutTests(unittest.TestCase):
    def setUp(self):
        credentials = patch.multiple(
            vectorstore.settings, pinecone_api_key="offline-key",
            pinecone_timeout=1, pinecone_index_name="test-index",
        )
        credentials.start()
        self.addCleanup(credentials.stop)

    def test_create_index_receives_configured_timeout(self):
        fake_pc = Mock()
        fake_pc.describe_index.side_effect = [None, IndexInfo(384, "unused", False)]
        with patch("app.providers.vectorstore.time.sleep"), patch(
            "app.providers.vectorstore.time.monotonic", side_effect=[0, 0, 0.1, 0.2, 0.3, 1.1]
        ):
            with self.assertRaises(TimeoutError):
                ensure_index(pc=fake_pc)
        fake_pc.create_index.assert_called_once_with("test-index", 384, timeout=0.9)
        self.assertEqual(fake_pc.describe_index.call_count, 2)

    def test_ready_index_is_returned_without_polling(self):
        fake_pc = Mock()
        fake_pc.describe_index.return_value = IndexInfo(384, "example.invalid", True)
        with patch.object(vectorstore, "Pinecone") as sdk:
            index = ensure_index(pc=fake_pc)
        fake_pc.create_index.assert_not_called()
        sdk.return_value.Index.assert_called_once_with(host="example.invalid")
        self.assertIs(index, sdk.return_value.Index.return_value)

    def test_http_deadlines_and_concurrent_creation(self):
        request = httpx.Request("GET", "https://example.invalid")
        ready = {"dimension": 384, "host": "example.invalid", "status": {"ready": True}}
        with patch.object(httpx, "get", side_effect=[
            httpx.Response(404, request=request),
            httpx.Response(200, json=ready, request=request),
        ]) as get, patch.object(httpx, "post", return_value=httpx.Response(409)) as post, \
             patch.object(vectorstore, "Pinecone"):
            ensure_index()
        self.assertEqual(get.call_count, 2)
        post.assert_called_once()
        for call in [*get.call_args_list, post.call_args]:
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertLessEqual(call.kwargs["timeout"], 1)

    def test_lookup_and_upload_forward_transport_timeout(self):
        index = Mock()
        index.config.api_key = "offline-key"
        index.config.host = "example.invalid"
        index.query.return_value = {"matches": []}
        embeddings = Mock()
        embeddings.embed_query.return_value = [0.1]
        embeddings.embed_documents.return_value = [[0.1]]
        with patch.object(vectorstore, "_vectorstore", None), \
             patch.object(vectorstore, "ensure_index", return_value=index), \
             patch.object(vectorstore, "get_embeddings", return_value=embeddings):
            vectorstore.get_retriever().invoke("hello")
            vectorstore.add_documents([Document(page_content="sample")])
        for operation in [index.query, index.upsert]:
            operation.assert_called_once()
            self.assertEqual(operation.call_args.kwargs["_request_timeout"], 1)

    def test_real_sdk_converts_timeout_to_transport_setting(self):
        # Stop at urllib3, after the installed SDK has prepared each request.
        pc = vectorstore.Pinecone(api_key="offline-key")
        with pc.Index(host="example.invalid") as raw_index:
            index = vectorstore.TimedIndex(raw_index, 7)
            with patch("urllib3.PoolManager.request", side_effect=TimeoutError) as network:
                with self.assertRaises(TimeoutError):
                    index.query(vector=[0.1], top_k=1)
                with self.assertRaises(TimeoutError):
                    index.upsert(vectors=[("sample", [0.1])])
        self.assertEqual(network.call_count, 2)
        for call in network.call_args_list:
            self.assertEqual(call.kwargs["timeout"].total, 7)


class TavilyTimeoutTests(unittest.TestCase):
    def setUp(self):
        credentials = patch.multiple(web_search.settings, tavily_api_key="offline-key", tavily_timeout=1)
        credentials.start()
        self.addCleanup(credentials.stop)

    def test_timeout_cancels_request_and_frees_slot(self):
        cancelled = []

        async def stall(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        with patch.object(web_search, "_search_slots", threading.BoundedSemaphore(1)), \
             patch.object(httpx, "AsyncClient") as factory:
            client = factory.return_value.__aenter__.return_value
            client.post = AsyncMock(side_effect=stall)
            with patch.object(web_search.settings, "tavily_timeout", 0.05):
                with self.assertRaises(ExternalProviderError) as raised:
                    web_search.run_tavily_search("slow")
            self.assertEqual(raised.exception.status_code, 504)
            self.assertEqual(raised.exception.error_code, "external_provider.timeout")
            self.assertEqual(cancelled, [True])
            factory.return_value.__aexit__.assert_awaited_once()
            client.post = AsyncMock(return_value=httpx.Response(
                200, json={"results": []}, request=httpx.Request("POST", "https://example.invalid")
            ))
            self.assertEqual(web_search.run_tavily_search("retry"), {"results": []})
            factory.assert_called_with(timeout=1)

    def test_transport_timeout_maps_to_504(self):
        with patch.object(httpx.AsyncClient, "post", side_effect=httpx.ReadTimeout("private")):
            with self.assertRaises(ExternalProviderError) as raised:
                web_search.run_tavily_search("slow")
        self.assertEqual(raised.exception.status_code, 504)
        self.assertNotIn("private", str(raised.exception))

    def test_busy_search_does_not_start_another_request(self):
        slot = threading.BoundedSemaphore(1)
        with slot, patch.object(web_search, "_search_slots", slot), patch.object(httpx, "AsyncClient") as client:
            with self.assertRaises(ExternalProviderError) as raised:
                web_search.run_tavily_search("busy")
        self.assertEqual(raised.exception.status_code, 503)
        client.assert_not_called()


class LoggingSanitisationTests(unittest.TestCase):
    """Correction 5: no raw questions, no secrets, duration + error category."""

    def test_structured_log_redacts_credentials_and_includes_duration_and_category(self):
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(StructuredFormatter())
        logger = logging.getLogger("regression.test")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

        token_id = request_id_var.set("req-123")
        token_start = request_start_var.set(time.perf_counter())
        token_cat = error_category_var.set("external_provider.error")
        try:
            logger.error("connecting with sk-1234567890abcdef and tvly-xyz-private")
            output = stream.getvalue()
        finally:
            logger.removeHandler(handler)
            request_id_var.reset(token_id)
            request_start_var.reset(token_start)
            error_category_var.reset(token_cat)

        record = json.loads(output.strip().splitlines()[-1])
        self.assertEqual(record["request_id"], "req-123")
        self.assertEqual(record["error_category"], "external_provider.error")
        self.assertIsInstance(record["duration_ms"], (int, float))
        self.assertNotIn("sk-1234567890abcdef", output)
        self.assertNotIn("tvly-xyz-private", output)
        self.assertIn("[REDACTED]", output)

    def test_chained_exception_text_is_excluded_from_json(self):
        try:
            try:
                raise ValueError("private source document")
            except ValueError as cause:
                raise RuntimeError("private provider payload") from cause
        except RuntimeError as exc:
            record = logging.LogRecord(
                "provider", logging.ERROR, __file__, 1, "failed: %s", (exc,),
                (type(exc), exc, exc.__traceback__),
            )
            output = StructuredFormatter().format(record)
        self.assertEqual(json.loads(output)["exception_type"], "RuntimeError")
        self.assertNotIn("private", output)
        self.assertNotIn("Traceback", output)

    def test_chat_failure_log_excludes_the_raw_question(self):
        import app.api.routes as routes_module

        stream = StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        routes_module.logger.addHandler(handler)
        routes_module.logger.setLevel(logging.DEBUG)
        try:
            with self.assertRaises(DocuMindError) as raised:
                routes_module.chat(ChatRequest(question="RAW SECRET QUESTION THAT MUST NOT BE LOGGED"))
            error = raised.exception
            self.assertEqual(error.status_code, 503)
            self.assertEqual(error.error_code, "retrieval.not_available")
        finally:
            routes_module.logger.removeHandler(handler)

        output = stream.getvalue()
        self.assertNotIn("RAW SECRET QUESTION THAT MUST NOT BE LOGGED", output)
        self.assertIn("retrieval.not_available", output)


class ErrorContractTests(unittest.TestCase):
    """Correction 9: error responses use the ``detail`` field the frontend expects."""

    def test_caller_controlled_request_id_never_enters_logging_context(self):
        from app.main import app
        from app.observability.tracing import get_request_id

        client = TestClient(app)
        observed = []

        def observe():
            observed.append(get_request_id())
            return SimpleNamespace(app_name="test")

        with patch("app.api.routes.get_settings_dependency", side_effect=observe):
            response = client.get("/api/health", headers={"x-request-id": "private-credential"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(observed, [response.headers["x-request-id"]])
        self.assertRegex(observed[0], r"^[0-9a-f]{32}$")

    def test_unexpected_exception_stays_inside_request_boundary(self):
        from app.main import app

        # Default TestClient re-raises any error that reaches the server.
        client = TestClient(app)
        with patch("app.api.routes.get_settings_dependency", side_effect=RuntimeError("private data")), \
             self.assertLogs("app.api.exceptions", level="ERROR") as logs:
            response = client.get("/api/health")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Internal server error"})
        self.assertTrue(response.headers["x-request-id"])
        self.assertNotIn("private data", str(logs.output))

    def test_documind_error_returns_detail(self):
        app_ = FastAPI()
        register_exception_handlers(app_)

        @app_.get("/documind")
        def endpoint():
            raise DocuMindError(
                message="index not ready",
                error_code="retrieval.error",
                status_code=502,
                internal_detail="must not leak: sk-1234567890abcdef",
            )

        client = TestClient(app_, raise_server_exceptions=False)
        response = client.get("/documind")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"detail": "index not ready"})

    def test_unexpected_error_returns_detail(self):
        app_ = FastAPI()
        register_exception_handlers(app_)

        @app_.get("/boom")
        def endpoint():
            raise RuntimeError("unexpected")

        client = TestClient(app_, raise_server_exceptions=False)
        response = client.get("/boom")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Internal server error"})


class SchemaWiringTests(unittest.TestCase):
    """Correction 8: Pydantic response schemas connected to their endpoints."""

    @classmethod
    def setUpClass(cls):
        from app.main import app  # imports without running the lifespan

        cls.app = app

    def _route(self, path, method):
        for route in self.app.routes:
            if getattr(route, "path", None) == path and method in (getattr(route, "methods") or set()):
                return route
        raise AssertionError(f"no route {method} {path}")

    def test_health_endpoint_uses_health_response(self):
        from app.api.schemas import HealthResponse

        self.assertIs(self._route("/api/health", "GET").response_model, HealthResponse)

    def test_chat_endpoint_uses_chat_response(self):
        from app.api.schemas import ChatResponse

        self.assertIs(self._route("/api/chat", "POST").response_model, ChatResponse)

    def test_ingest_endpoint_uses_ingest_response(self):
        from app.api.schemas import IngestResponse

        self.assertIs(self._route("/api/ingest", "POST").response_model, IngestResponse)


class SQLiteNoWALTests(unittest.TestCase):
    """Correction 7: WAL journaling removed, audit table creation preserved."""

    def test_get_connection_executes_no_wal_pragma(self):
        con = Mock()
        with patch("app.db.session.sqlite3.connect", return_value=con):
            get_connection()
        con.execute.assert_not_called()

    def test_init_db_creates_audit_table_without_wal(self):
        con = Mock()
        with patch("app.db.session.sqlite3.connect", return_value=con):
            init_db()
        executed = [str(call.args[0]) for call in con.execute.call_args_list]
        self.assertTrue(any("CREATE TABLE" in statement for statement in executed))
        self.assertFalse(any("journal_mode=WAL" in statement for statement in executed))
        con.commit.assert_called_once()
        con.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
