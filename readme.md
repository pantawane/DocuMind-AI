# DocuMind AI — Agentic IT Support RAG

FastAPI verifies Supabase access tokens and checks PostgreSQL organization memberships. The browser is a read-only preview. Chat and ingestion remain disabled. Use synthetic data only.

See [release checks and Phase 5 design](docs/security/07-release-checks.md).

## Stack

| Layer | Technology | Purpose |
|---|---|---|
| API | FastAPI | `/api/health`, `/api/chat`, `/api/ingest` on port 8080 |
| Agent workflow | LangGraph | Stateful routing, evidence grading, retry, web fallback |
| LLM | Groq (`ChatGroq`) | Routing, grading, rewriting, answer generation |
| Embeddings | HuggingFace `all-MiniLM-L6-v2` | Local 384-dimensional embeddings |
| Vector DB | Pinecone | Private enterprise knowledge base |
| External search | Tavily | Fallback when the company KB is insufficient |
| Audit | SQLite (`data/audit.db`) | Stores questions and decision traces. Use synthetic data only. |
| Packaging | Docker | Reproducible deployment |

## Project structure

```
app/
  __init__.py
  main.py              # FastAPI app factory, lifespan, tracing middleware
  api/
    __init__.py
    routes.py          # /api/health, /api/chat, /api/ingest (+ upload guardrails)
    deps.py            # FastAPI dependencies (settings provider)
    exceptions.py      # Centralized exception handlers
    schemas.py         # Pydantic request/response models
  core/
    __init__.py
    config.py          # Pydantic settings and numeric constraints
    logging.py         # Structured JSON logging with redaction
    exceptions.py      # Base application exceptions
  rag/
    __init__.py
    state.py           # LangGraph AgentState; RouteDecision; EvidenceGrade
    workflow.py        # Graph assembly, ask(), generate_from_kb (backward-compatible)
    nodes.py           # Graph node implementations (route, retrieve, grade, generate, ...)
  providers/
    __init__.py
    llm.py             # Shared ChatGroq factory/singleton
    embeddings.py      # Shared HuggingFaceEmbeddings factory/singleton
    vectorstore.py     # Pinecone index lifecycle, retriever, add_documents
    web_search.py      # Cancellable Tavily requests via HTTPX
  services/
    __init__.py
    ingestion.py       # load_file(), chunk_documents(), SUPPORTED
    audit.py           # SQLite audit write over the repository
  repositories/
    __init__.py
    audit_repository.py  # SQLite audit persistence abstraction
  db/
    __init__.py
    session.py         # SQLite connections and schema initialization
  guardrails/
    __init__.py
    upload_guardrails.py # Upload validation: admin key, type, size, duplicate
  observability/
    __init__.py
    tracing.py         # Request ID propagation
data/
  sample_kb/           # Sample knowledge base (tracked)
tests/
  test_pilot_guardrails.py   # 9 pilot unit tests (must pass unchanged)
  test_config.py             # Configuration validation regressions
  test_guardrails.py         # Upload guardrail regressions
  test_regressions.py  # Provider deadlines, log privacy and HTTP contracts
tests/e2e/             # Playwright browser tests
.env                   # Runtime secrets — never committed (.gitignored)
.env.example           # Placeholder-only template
run.py                 # uvicorn entry point (127.0.0.1:8080)
Dockerfile
ingest_sample_kb.py    # One-off sample KB ingestion
requirements.txt
```

Only directories with an immediate purpose exist under `app/`; there is no empty scaffolding.

## Configuration

Copy `.env.example` to `.env` and fill in the real values:

| Variable | Required | Default | Meaning |
|---|---|---|---|
| `GROQ_API_KEY` | For model calls | - | Groq API key |
| `TAVILY_API_KEY` | For web fallback | - | Tavily search API key |
| `PINECONE_API_KEY` | For retrieval and indexing | - | Pinecone API key |
| `PINECONE_INDEX_NAME` | No | `fde-it-support-rag` | Pinecone index name |
| `PINECONE_NAMESPACE` | No | `company-it-kb` | Pinecone namespace |
| `GROQ_MODEL` | No | `openai/gpt-oss-20b` | Groq model |
| `EMBEDDING_MODEL` | No | `sentence-transformers/all-MiniLM-L6-v2` | Embedding model (384 dims) |
| `ADMIN_API_KEY` | No | — | Pilot only. The API ignores this key |
| `MAX_UPLOAD_MB` | No | `25` | Max upload size (1–500) |
| `CHUNK_SIZE` | No | `900` | Document chunk size |
| `CHUNK_OVERLAP` | No | `120` | Document chunk overlap |
| `GROQ_TIMEOUT` | No | `30` | Groq request timeout (seconds) |
| `TAVILY_TIMEOUT` | No | `30` | Tavily request timeout (seconds) |
| `PINECONE_TIMEOUT` | No | `30` | Pinecone request timeout (seconds) |
| `APP_ENV` | No | `development` | Application environment |

Providers check credentials on first use. The offline suite requires no keys.
Tavily allows four concurrent requests per process. The fifth receives HTTP 503.
On timeout the client cancels the request and returns HTTP 504. Pinecone uses
a shared readiness budget for index setup and per-attempt timeouts for queries
and uploads. Retries and multiple batches can extend total runtime.

## Installation

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Edit .env and add your API keys
```

## Running

```bash
python run.py
```

Open `http://127.0.0.1:8080` for the disabled preview or
`http://127.0.0.1:8080/docs` for the FastAPI API docs.

## Testing

Run the pilot unit test suite (9 tests, must pass unchanged):

```bash
python -m unittest tests.test_pilot_guardrails -v
```

Run the offline suite with application credentials and dotenv loading disabled.

```bash
python -m integration offline
```

See the [disposable PostgreSQL test guide](docs/database/09-database-acceptance-testing.md)
for integration tests and the [release checks](docs/security/07-release-checks.md)
for the security review.

Run the [Playwright tests](tests/e2e/README.md) against a running local instance.

```bash
pip install -r tests/e2e/requirements.txt
python -m playwright install chromium
python -m pytest tests/e2e --base-url http://127.0.0.1:8080
```

## API endpoints

- `GET /api/health` — `{"status": "ok", "service": "..."}`
- `GET/POST/PATCH /api/profiles/me` requires a verified Bearer access token.
- Tenant routes also require one `X-Organization-ID` UUID. Membership writes require a current session and an active organization administrator. New enrollment requires operator approval.
- `POST /api/chat` requires an active membership. Valid requests return 503.
- `POST /api/ingest` requires a current session and a KB or organization administrator. Valid upload envelopes return 503 before multipart parsing.
