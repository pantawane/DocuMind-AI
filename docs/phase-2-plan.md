# DocuMind AI Rebirth — Day 1 Phase 2 Implementation Plan

- **Project:** DocuMind AI Rebirth
- **Stage:** Day 1 — Phase 2 (Repository cleanup and architecture restructuring)
- **Date:** 2026-12-29
- **Branch:** `codex/pilot-citations-and-upload-guardrails`
- **Status:** Approved plan — ready for implementation
- **Constraint:** Read-only analysis completed. No files modified yet. No `.env` values read or exposed. No external APIs called. No Git history modified.

---

## Context

DocuMind AI is an Agentic RAG application for internal IT support, built with FastAPI, LangGraph, Groq, HuggingFace embeddings, Pinecone, Tavily, and SQLite. Day 1 Phase 1 completed a read-only architecture audit that established the technical baseline. Phase 2 establishes a maintainable, production-oriented foundation without implementing new features.

The existing pilot unit test suite has **nine passing tests** in `tests/test_pilot_guardrails.py` that must continue to pass unchanged.

### Key findings driving this plan

1. **Duplicate LLM initialization:** `app/rag/workflow.py:14-27` (`llm()`) and `app/rag/vectorstore.py:51-60` (`get_llm()`) both instantiate `ChatGroq` independently.
2. **Hardcoded configuration:** chunk size 900/overlap 120 in `app/services/ingestion.py:29`; top_k default 4 in `app/core/config.py:18`; `max_retries` 1 in `app/core/config.py:19`.
3. **Unpinned dependencies:** `langchain-groq`, `langchain-huggingface` in `requirements.txt`.
4. **`.gitignore` excludes `tests/` directory**; `.dockerignore` excludes `.env`, `.git`, tests, venv.
5. **`tests/e2e/` exists** with Playwright tests but is gitignored by root `.gitignore`.
6. **SQLite audit DB** uses new connection per write with no WAL or pooling.
7. **Graph compiled once at import time** in `app/rag/workflow.py:220`.

### Engineering reason

The codebase is functional but tightly coupled, with configuration scattered, duplicate service initialization, and no separation between API concerns, provider concerns, and persistence concerns. Restructuring into a modular monolith with explicit boundaries improves testability, debuggability, and maintainability without introducing microservices or unnecessary patterns.

### Trade-offs

Moving files changes import paths, which risks breaking existing tests that patch specific module attributes (e.g., `routes.settings`, `vectorstore.settings`, `workflow.generate_from_kb`). Mitigation: keep backward-compatible imports/re-exports where tests reference them, and run the 9-unit-test suite after every step.

### Impact on maintainability

Positive — clearer ownership of concerns, single responsibility per module, centralized configuration and error handling, testable providers and guardrails.

---

## A. Proposed Directory Structure

```
app/
  __init__.py
  main.py                          # FastAPI app factory; lifespan events; router registration; static/templates
  api/
    __init__.py
    routes.py                      # /api/health, /api/chat, /api/ingest
    deps.py                        # FastAPI dependencies (settings provider)
    exceptions.py                  # Centralized exception handlers
    schemas.py                     # Pydantic request/response models
  core/
    __init__.py
    config.py                      # Pydantic Settings; env-file loading; validation; required/optional fields
    logging.py                     # Structured logging configuration
    exceptions.py                  # Base application exceptions
  rag/
    __init__.py
    state.py                       # LangGraph AgentState TypedDict; RouteDecision; EvidenceGrade
    workflow.py                    # LangGraph StateGraph assembly; build_graph(); ask() entry point
    nodes.py                       # Individual graph nodes (route, retrieve, grade, generate, etc.)
  services/
    __init__.py
    ingestion.py                   # load_file(); chunk_documents(); SUPPORTED
    audit.py                       # SQLite audit write (thin wrapper over repository)
  providers/
    __init__.py
    llm.py                         # Shared LLM factory/singleton (ChatGroq)
    embeddings.py                  # Shared embedding factory/singleton (HuggingFaceEmbeddings)
    vectorstore.py                 # Pinecone index lifecycle; retriever; add_documents; ensure_index
    web_search.py                  # Cancellable HTTPX search adapter
  repositories/
    __init__.py
    audit_repository.py            # SQLite audit persistence abstraction
  db/
    __init__.py
    session.py                     # Database connection/session management (WAL, pooling)
  guardrails/
    __init__.py
    upload_guardrails.py           # Upload validation: admin key, type, size, duplicate
  observability/
    __init__.py
    tracing.py                     # Request ID, duration, error category
```

Only directories with an immediate purpose are introduced. No empty scaffolding.

---

## B. File-by-File Restructuring Plan

| Current location | Proposed location | Responsibility | Reason for moving | Imports affected | Tests affected |
|------------------|-------------------|----------------|-------------------|------------------|----------------|
| `app/main.py` | `app/main.py` (unchanged) | FastAPI app factory; logging; settings; DB init; router; static/templates | Keep entry point stable | `app.api.routes`, `app.core.config`, `app.core.logging`, `app.services.audit` | `tests/e2e` |
| `app/api/routes.py` | `app/api/routes.py` | HTTP endpoints: health, chat, ingest | Keep but refactor to use deps/schemas/exceptions/guardrails | `app.core.config`, `app.rag.workflow`, `app.rag.vectorstore`, `app.services.ingestion`, `app.services.audit` | `tests/test_pilot_guardrails.py`, `tests/e2e` |
| `app/api/routes.py` → new `app/api/deps.py` | `app/api/deps.py` | FastAPI dependencies (settings provider) | Extract module-level `settings = get_settings()` | `app.core.config` | None |
| `app/api/routes.py` → new `app/api/exceptions.py` | `app/api/exceptions.py` | Centralized exception handlers | Centralize error handling | `app.core.exceptions` | None |
| `app/api/routes.py` → new `app/api/schemas.py` | `app/api/schemas.py` | Pydantic request/response models | Type-safe API contracts | `pydantic` | None |
| `app/core/config.py` | `app/core/config.py` | Pydantic Settings; env-file; validation | Keep; enhance with required/optional, validation, safe defaults | `pydantic_settings` | `tests/test_pilot_guardrails.py` (patches `routes.settings`, `vectorstore.settings`) |
| `app/core/logging.py` | `app/core/logging.py` | Structured logging | Enhance with request ID, duration, redaction | `logging` | None |
| `app/core/exceptions.py` | `app/core/exceptions.py` (new) | Base application exceptions | New; centralized exception types | None | None |
| `app/rag/state.py` | `app/rag/state.py` (unchanged) | LangGraph state; structured decision models | Keep | `typing`, `pydantic`, `langchain_core.documents` | `tests/test_pilot_guardrails.py` |
| `app/rag/workflow.py` | `app/rag/workflow.py` | LangGraph graph assembly; `ask()` entry point | Keep graph assembly; move node implementations out | `app.rag.state`, `app.providers.llm`, `app.providers.web_search`, `app.providers.vectorstore` | `tests/test_pilot_guardrails.py` (tests `generate_from_kb` via `workflow.generate_from_kb`) |
| `app/rag/workflow.py` → new `app/rag/nodes.py` | `app/rag/nodes.py` | Individual graph nodes: route, retrieve, grade, generate, etc. | Single responsibility; testable nodes | `app.rag.state`, `app.providers.*` | `tests/test_pilot_guardrails.py` |
| `app/rag/vectorstore.py` | `app/providers/vectorstore.py` | Pinecone index lifecycle; retriever; `add_documents` | Move to providers layer; remove duplicate `get_llm()` | `app.core.config`, `app.providers.embeddings` | `tests/test_pilot_guardrails.py` (patches `vectorstore.settings`, `vectorstore.Pinecone`) |
| `app/rag/vectorstore.py` → `app/providers/embeddings.py` | `app/providers/embeddings.py` (new) | Embedding factory/singleton | Extract from vectorstore; eliminate duplicate LLM | `app.core.config` | None |
| `app/rag/vectorstore.py` → `app/providers/llm.py` | `app/providers/llm.py` (new) | LLM factory/singleton (ChatGroq) | Extract duplicate `llm()` from workflow and `get_llm()` from vectorstore | `app.core.config` | None |
| `app/rag/workflow.py` → `app/providers/web_search.py` | `app/providers/web_search.py` (new) | Cancellable Tavily HTTPX adapter | Bound concurrent searches and timeouts | `app.core.config` | `tests/test_regressions.py` |
| `app/services/ingestion.py` | `app/services/ingestion.py` (unchanged) | Document loading; chunking; SUPPORTED | Keep; make chunk params configurable via settings | `langchain_core.documents`, `langchain_text_splitters`, `langchain_community.document_loaders`, `docx` | `tests/test_pilot_guardrails.py` (tests `chunk_documents`) |
| `app/services/audit.py` | `app/services/audit.py` | SQLite audit write | Keep; move connection management to `app/db/session.py` | `sqlite3`, `app.core.config` | None |
| `app/services/audit.py` → `app/repositories/audit_repository.py` | `app/repositories/audit_repository.py` (new) | Audit persistence abstraction | Repository pattern for testability | `app.db.session` | None |
| `app/services/audit.py` → `app/db/session.py` | `app/db/session.py` (new) | Database connection/session management | New; connection pooling, WAL | `sqlite3`, `app.core.config` | None |
| `app/api/routes.py` → `app/guardrails/upload_guardrails.py` | `app/guardrails/upload_guardrails.py` (new) | Upload validation: admin key, type, size, duplicate | Extract guardrails from routes; single responsibility | `app.core.config` | `tests/test_pilot_guardrails.py` |
| `app/observability/tracing.py` | `app/observability/tracing.py` (new) | Request ID, duration, error category | New; structured observability | None | None |
| `run.py` | `run.py` (unchanged) | Uvicorn entry point | Keep | `app.main:app` | None |
| `ingest_sample_kb.py` | `ingest_sample_kb.py` (unchanged) | One-off sample KB ingestion script | Keep as-is | `app.core.config`, `app.services.ingestion`, `app.rag.vectorstore` | None |
| `create_project.py` | `create_project.py` (unchanged) | Scaffolding script | Keep as-is | None | None |
| `Dockerfile` | `Dockerfile` (unchanged) | Container build | Keep; may update COPY paths if structure changes | None | None |
| `requirements.txt` | `requirements.txt` | Dependencies | Pin all versions | None | None |
| `.gitignore` | `.gitignore` | Git exclusions | Review; ensure runtime artifacts excluded | None | None |
| `.dockerignore` | `.dockerignore` | Docker exclusions | Review; ensure runtime artifacts excluded | None | None |
| `.env` | `.env` (do not touch) | Runtime secrets | Never read, never modify | None | None |
| `.env.example` | `.env.example` (new) | Placeholder env template | New; placeholder-only values | None | None |
| `tests/test_pilot_guardrails.py` | `tests/test_pilot_guardrails.py` (unchanged) | 9 passing unit tests | Must continue to pass | `app.api.routes`, `app.rag.vectorstore`, `app.rag.workflow`, `app.services.ingestion` | N/A |
| `tests/e2e/test_documind_e2e.py` | `tests/e2e/test_documind_e2e.py` (unchanged) | Playwright E2E | Keep | None | N/A |
| `data/sample_kb/` | `data/sample_kb/` (unchanged) | Sample knowledge base | Preserve | None | N/A |
| `readme.md` | `readme.md` | Documentation | Rewrite to reflect actual stack and structure | None | N/A |

---

## C. Files to Keep Unchanged

- `run.py` — entry point; no changes needed.
- `app/main.py` — app factory; may need import updates but structural responsibility unchanged.
- `app/rag/state.py` — TypedDict and pydantic models; well-designed.
- `app/services/ingestion.py` — loading and chunking; make chunk params configurable via settings but keep file location.
- `app/services/audit.py` — audit write; move connection management but keep write function.
- `ingest_sample_kb.py` — one-off script.
- `create_project.py` — scaffolding script.
- `Dockerfile` — container build; may update COPY targets.
- `data/sample_kb/` — sample knowledge base; preserve.
- `tests/test_pilot_guardrails.py` — 9 passing tests; must not break.
- `tests/e2e/test_documind_e2e.py` — E2E tests; keep.
- `.env` — do not touch.

---

## D. Files Requiring Modifications

1. `app/core/config.py` — Add required/optional field distinction, validation, safe defaults, configurable chunking/retrieval/timeout parameters.
2. `app/core/logging.py` — Replace `basicConfig` with structured logging (request ID, timestamp, level, component, duration, error category, redaction).
3. `app/core/exceptions.py` — New file; base application exceptions.
4. `app/api/deps.py` — New file; FastAPI dependencies.
5. `app/api/exceptions.py` — New file; centralized exception handlers.
6. `app/api/schemas.py` — New file; Pydantic request/response models.
7. `app/api/routes.py` — Refactor to use deps/schemas/exceptions; extract guardrails.
8. `app/rag/workflow.py` — Remove node implementations; keep graph assembly and `ask()`. Maintain backward-compatible import of `generate_from_kb` for existing tests.
9. `app/rag/nodes.py` — New file; graph node implementations.
10. `app/rag/vectorstore.py` — Move to `app/providers/vectorstore.py`; remove duplicate `get_llm()`.
11. `app/providers/llm.py` — New file; shared LLM factory.
12. `app/providers/embeddings.py` — New file; shared embedding factory.
13. `app/providers/web_search.py` — New file; shared web search factory.
14. `app/repositories/audit_repository.py` — New file; audit persistence abstraction.
15. `app/db/session.py` — New file; database connection management.
16. `app/guardrails/upload_guardrails.py` — New file; upload validation logic.
17. `app/observability/tracing.py` — New file; structured observability.
18. `requirements.txt` — Pin all dependency versions.
19. `.gitignore` — Review exclusions for runtime artifacts.
20. `.dockerignore` — Review exclusions.
21. `.env.example` — New file; placeholder-only template.
22. `readme.md` — Rewrite documentation.

---

## E. Dead Code Removal Recommendations

1. **Duplicate `get_llm()` in `app/rag/vectorstore.py:51-60`** — Remove; use shared `app/providers/llm.py`. Reason: two separate `ChatGroq` singletons in different modules is tight coupling and wastes memory. Verify no external import of `vectorstore.get_llm` before removal (grep needed).
2. **Module-level `settings = get_settings()` in `app/api/routes.py:11`, `app/rag/workflow.py:12`, `app/rag/vectorstore.py:8`** — Replace with dependency injection or lazy accessor. Reason: module-level settings bind configuration at import time, preventing runtime config changes and complicating testing.
3. **`create_project.py`** — Not dead code but scaffolding; keep as-is (not part of runtime).
4. **`app/main.py` module-level `init_db()` call** — Keep but move into lifespan event for better lifecycle control.

---

## F. Configuration Improvement Plan

### Current (`app/core/config.py`)
- `Settings` class with pydantic-settings, `env_file=.env`, `extra="ignore"`.
- All fields have defaults; no distinction between required and optional.
- `get_settings()` is `lru_cache` singleton.

### Proposed changes (final)
- Provider API keys keep safe defaults (`""`) and are **not** validated at startup; each provider validates its key when it is used (`app/providers/llm.py`, `app/providers/web_search.py`, `app/providers/vectorstore.py`).
- Keep optional fields with safe defaults: `pinecone_index_name`, `pinecone_namespace`, `embedding_model`, `groq_model`, `top_k`, `max_retries`, `max_upload_mb`, `app_env`, `app_name`.
- Add configurable chunking: `chunk_size` (default 900), `chunk_overlap` (default 120), used by `app/services/ingestion.py`.
- Config validation: `top_k` must be positive (`gt=0`); `max_retries` must be bounded (`ge=0, le=10`); `chunk_overlap` must be less than `chunk_size` (model validator).
- Add configurable external service timeouts: `groq_timeout`, `tavily_timeout`, `pinecone_timeout`.
- Add `model_config` with `env_file_encoding='utf-8'`.

### Affected files
`app/core/config.py`, `app/api/routes.py` (module-level settings), `app/rag/workflow.py` (module-level settings), `app/rag/vectorstore.py` (module-level settings), `app/services/ingestion.py` (hardcoded chunk params), `tests/test_pilot_guardrails.py` (patches `routes.settings`, `vectorstore.settings`).

---

## G. Logging and Exception Architecture

### Logging (`app/core/logging.py` + `app/observability/tracing.py`)
- Structured logging with JSON-formatted output via Python `logging`.
- Each log record: timestamp (ISO 8601 UTC), log level, component name (logger name), request ID, execution duration, error category, message.
- Request ID generated at API entry (middleware in `app/main.py`) and propagated through context variables; live duration computed from the request start time.
- Exception diagnostics retain the error type and request context. Tracebacks and raw exception messages are omitted. Ordinary messages still receive token-pattern redaction.
- The raw user question is never logged. Exception handlers log only the client-safe message and error code; `internal_detail` is diagnostic and is never logged or returned to the client.
- Log levels: INFO for normal flow, WARNING for retries, ERROR for failures.

### Exception handling (`app/core/exceptions.py` + `app/api/exceptions.py`)
Base hierarchy:
- `DocuMindError` (base) → `ConfigurationError`, `IngestionError`, `RetrievalError`, `ExternalProviderError`, `AuthenticationError`, `AuthorizationError`, `ValidationError`.
- Each exception carries: `message` (client-safe), `error_code`, `internal_detail` (diagnostic, not returned to client), `status_code`.
- FastAPI exception handlers in `app/api/exceptions.py` return `{"detail": message}` to preserve the error response contract the frontend expects; `internal_detail` is never logged or leaked to the client.
- Unexpected exceptions are converted to 500 `{"detail": "Internal server error"}`.

### Affected files
`app/core/exceptions.py` (new), `app/api/exceptions.py` (new), `app/api/routes.py` (refactor), `app/rag/workflow.py` (wrap node calls), `app/providers/vectorstore.py` (wrap Pinecone calls), `app/services/ingestion.py` (wrap file parsing).

---

## H. Dependency Management Plan

### Current `requirements.txt` issues
- `langchain-groq` — unpinned.
- `langchain-huggingface` — unpinned.
- All others pinned.

### Proposed
- Pin `langchain-groq` and `langchain-huggingface` to versions compatible with current installed environment (inspect `.venv` or `pip freeze` output — do not install).
- Pin `sentence-transformers==6.0.0` (the currently installed version).
- Do not upgrade any dependencies blindly.
- `python-dotenv` is already present; keep.
- Keep stdlib `logging` only (minimal abstraction principle — prefer stdlib over adding `structlog`).
- Create `.env.example` with placeholder-only values (no real secrets).

### Provider timeouts (final)
- `groq_timeout` is passed to `ChatGroq(timeout=...)` in `app/providers/llm.py`.
- Pinecone index lookup and creation use HTTPX with a shared monotonic readiness budget. The data SDK receives `_request_timeout` on query and upsert. Retries can extend total runtime.
- Tavily uses HTTPX with per-operation timeouts, a cancellable asyncio deadline (504), and four concurrent slots per process (503 when saturated).

### Affected files
`requirements.txt`, `.env.example` (new).

---

## I. Implementation Sequence

Order matters to keep tests green at every step.

### Step 1 — Repository hygiene
- Confirm `.gitignore` excludes: `.env`, `.venv/`, `__pycache__/`, `*.pyc`, `data/audit.db`, `uploads/`, `.pytest_cache/`, `tests/e2e/.pytest_cache/`.
- Confirm `.dockerignore` excludes: `.env`, `.git`, tests, venv, `__pycache__`.
- Preserve `data/sample_kb/` (tracked, not ignored).
- Identify tracked sensitive artifacts: `.env` (check git status — if tracked, add to `.gitignore` but do not delete from history; do not rewrite Git history).

### Step 2 — Configuration (`app/core/config.py`)
- Add required/optional distinction, validation, chunking params, timeout params.
- Keep `get_settings()` lru_cache but prepare for DI.

### Step 3 — Providers layer (extract duplicates)
- Create `app/providers/llm.py` (shared ChatGroq factory).
- Create `app/providers/embeddings.py` (shared HuggingFaceEmbeddings factory).
- Create `app/providers/web_search.py` for bounded Tavily searches.
- Update `app/rag/workflow.py` to import from providers instead of module-level `llm()`.
- Update `app/providers/vectorstore.py` to import from providers; remove `get_llm()` duplicate.
- Verify `tests/test_pilot_guardrails.py` still passes (it patches `vectorstore.settings` and `vectorstore.Pinecone`).

### Step 4 — Database/session (`app/db/session.py`, `app/repositories/audit_repository.py`)
- Extract connection management from `app/services/audit.py`.
- SQLite WAL journaling is intentionally **not** enabled: PostgreSQL migration is scheduled for Phase 3, so SQLite stays in its default journal mode. Audit table creation and `write_audit` are preserved unchanged.

### Step 5 — Guardrails (`app/guardrails/upload_guardrails.py`)
- Extract upload validation from `app/api/routes.py`.
- Keep same validation logic and HTTP status codes.

### Step 6 — API layer (`app/api/deps.py`, `app/api/schemas.py`, `app/api/exceptions.py`, `app/api/routes.py`)
- Add Pydantic schemas.
- Add exception handlers.
- Refactor routes to use deps/schemas/exceptions/guardrails.

### Step 7 — Workflow nodes (`app/rag/nodes.py`)
- Extract node implementations from `app/rag/workflow.py`.
- Keep `build_graph()` and `ask()` in `workflow.py`.
- Maintain backward-compatible import of `generate_from_kb` for existing tests.

### Step 8 — Logging and observability (`app/core/logging.py`, `app/observability/tracing.py`)
- Structured logging with request ID.
- Propagate request ID through LangGraph state.

### Step 9 — Dependency management (`requirements.txt`, `.env.example`)
- Pin unpinned deps.
- Create `.env.example` placeholder template.

### Step 10 — Documentation (`readme.md`)
- Rewrite to reflect actual stack, structure, env vars, testing.

### Step 11 — Verification
- Run `tests/test_pilot_guardrails.py` (9 tests must pass).
- Run `tests/e2e/` against local instance (if Playwright available).
- Manual smoke test of `/api/health`, `/api/chat`, `/api/ingest`.

---

## J. Regression Testing Strategy

### Unit tests must not break
`tests/test_pilot_guardrails.py` has 9 passing tests covering:
- Chunk section preservation (`test_chunks_keep_their_markdown_section`) — depends on `app/services/ingestion.py:chunk_documents`.
- Citation title/path/page/section (`test_answer_citations_include_source_location_without_local_path`) — depends on `app/rag/workflow.py:generate_from_kb` (tested directly via `workflow.generate_from_kb`).
- Upload guardrails: 503, 401, 413, 400 (empty), 400 (filename), 409 (duplicate) — depend on `app/api/routes.py` helper functions.
- Pinecone dimension mismatch safety — depends on `app/rag/vectorstore.py:ensure_index`.

When moving `generate_from_kb` to `app/rag/nodes.py`, the test imports `workflow.generate_from_kb` directly. Keep a re-export in `workflow.py`. **Do not modify tests** — keep function names and locations where tests reference them, or add backward-compatible imports.

### E2E tests
`tests/e2e/test_documind_e2e.py` tests against a live instance. Ensure `/api/chat` and `/api/ingest` contracts unchanged.

### Test each step
After every implementation step, run `python -m pytest tests/test_pilot_guardrails.py -v` (or `unittest`) to confirm 9 tests still pass.

### No new features
Regression protection means preserving existing behavior, not adding coverage for new behavior (though new tests for new modules are acceptable).

---

## K. Risks and Rollback Strategy

| Risk | Likelihood | Impact | Mitigation | Rollback |
|------|-----------|--------|------------|----------|
| Breaking `tests/test_pilot_guardrails.py` imports | Medium | High | Keep `generate_from_kb` importable from `workflow.py`; run tests after each step | `git checkout` on affected files |
| Duplicate `get_llm()` removal breaks external import | Low | Medium | Grep for `get_llm` imports before removal; keep wrapper | Restore from git |
| Configuration changes break `lru_cache` settings access | Low | Medium | Keep `get_settings()` signature unchanged | Restore config.py |
| Pinecone provider move breaks `ensure_index()` | Low | High | Keep function signature; update imports in `routes.py` | Restore vectorstore.py |
| `.env` accidentally committed | Low | Critical | Add to `.gitignore` immediately; never read contents | Remove from git index (not history) |

Rollback: No Git history rewriting is allowed. Rollback during implementation means using `git checkout` on individual files or `git stash`. The plan file itself is the only artifact created during planning.

---

## L. Acceptance Criteria

- [ ] 9 pilot unit tests in `tests/test_pilot_guardrails.py` pass unchanged.
- [ ] No `.env` values read or exposed during implementation.
- [ ] No external APIs called during implementation.
- [ ] No Git history modified.
- [ ] No user files deleted.
- [ ] Duplicate `get_llm()` eliminated; single LLM factory in `app/providers/llm.py`.
- [ ] Chunk size, chunk overlap, top_k, max_retries, timeouts configurable via `app/core/config.py`.
- [ ] Provider API keys validated when each provider is used (not at startup); application starts without them.
- [ ] `top_k` positive, `max_retries` bounded, `chunk_overlap` < `chunk_size` enforced by config validation.
- [ ] `.env.example` created with placeholder-only values.
- [ ] `requirements.txt` all dependencies pinned.
- [ ] `readme.md` updated with actual stack, env vars, installation, port 8080, testing instructions.
- [ ] New directories (`app/providers/`, `app/db/`, `app/repositories/`, `app/guardrails/`, `app/observability/`) contain only files with immediate purpose.
- [ ] `/api/health`, `/api/chat`, `/api/ingest` contracts unchanged (same request/response shapes).
- [ ] Upload guardrails return same HTTP status codes (503, 401, 413, 400, 409).
- [ ] Pinecone dimension-mismatch protection preserved (no index deletion on mismatch).

---

## M. Day 1 Phase 2.1 — Final architecture corrections

The following corrections were applied on top of the Phase 2 implementation (this section overrides conflicting statements elsewhere in the plan):

| # | Correction | Where implemented | Regression test |
|---|------------|-------------------|-----------------|
| 1 | Provider API keys are validated when each provider is used, not at startup | `app/main.py` (lifespan no longer calls validation); `app/providers/llm.py`, `app/providers/web_search.py`, `app/providers/vectorstore.py` raise at use | `tests/test_regressions.py::ProviderKeyValidationAtUseTests`, `tests/test_config.py::SettingsTests::test_settings_construct_without_provider_keys_no_startup_validation` |
| 2 | Chunk size/overlap read from `settings.chunk_size` / `settings.chunk_overlap` | `app/services/ingestion.py:chunk_documents` | `tests/test_regressions.py::IngestionUsesConfiguredChunkingTests` |
| 3 | Config validation: `top_k > 0`, `max_retries` bounded, `chunk_overlap < chunk_size` | `app/core/config.py` (`Field(gt=0)`, `Field(ge=0, le=10)`, model validator) | `tests/test_config.py::SettingsTests` |
| 4 | Pinecone control and data request timeouts, Tavily cancellation and concurrency cap | `app/providers/vectorstore.py`, `app/providers/web_search.py` | `tests/test_regressions.py::PineconeTimeoutTests`, `::TavilyTimeoutTests` |
| 5 | Raw user question removed from logs; secrets/provider details excluded; duration + error category in every log record | `app/api/routes.py`, `app/api/exceptions.py`, `app/core/logging.py`, `app/observability/tracing.py`, `app/main.py` | `tests/test_regressions.py::LoggingSanitisationTests` |
| 6 | `sentence-transformers==6.0.0` pinned | `requirements.txt` | `tests/test_config.py` (installed version check implicit; pinned in file) |
| 7 | SQLite WAL removed; audit table creation and `write_audit` preserved | `app/db/session.py` | `tests/test_regressions.py::SQLiteNoWALTests` |
| 8 | Pydantic response schemas connected to endpoints via `response_model` | `app/api/routes.py` (`HealthResponse`, `ChatResponse`, `IngestResponse`) | `tests/test_regressions.py::SchemaWiringTests` |
| 9 | Error responses preserve the `detail` field contract | `app/api/exceptions.py` (`{"detail": ...}`) | `tests/test_regressions.py::ErrorContractTests` |
| 10 | Regression tests proving runtime behaviour | `tests/test_regressions.py`, `tests/test_config.py` | — |
| 11 | Runtime artifacts reported, nothing deleted or re-tracked | See final implementation report | — |
| 12 | This document updated | `docs/phase-2-plan.md` | — |

Preserved unchanged: the nine pilot tests in `tests/test_pilot_guardrails.py`, HTTP status codes of the upload guardrails (503/401/413/400/409), Pinecone dimension-mismatch protection (no index deletion), `run.py`, `app/rag/state.py`, `ingest_sample_kb.py`, `create_project.py`, `Dockerfile`, `data/sample_kb/`, `.env`.

## Security and Execution Rules

- Do not access `.env` or credentials.
- Do not read uploaded private documents.
- Do not read audit database contents.
- Do not call external APIs.
- Do not modify Git history.
- Do not delete existing user files.
- Do not modify files yet (implementation pending approval).

---

## How to resume in a fresh Claude Code session

1. Open `docs/phase-2-plan.md` — this is the complete approved plan.
2. Review Section L (Acceptance Criteria) to confirm what "done" looks like.
3. Begin implementation at Section I, Step 1 (Repository hygiene).
4. After each step, run `python -m pytest tests/test_pilot_guardrails.py -v` to confirm the 9 pilot tests still pass.
5. Do not touch `.env`, do not call external APIs, do not modify Git history.
