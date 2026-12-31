import re
from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit

from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import ConfigurationError

BASE_DIR = Path(__file__).resolve().parents[2]

# --- Supabase Auth (Phase 4.3) ---
#
# Authentication configuration is a separate settings class, independent of
# the application runtime database configuration in ``Settings``. Every field
# defaults to an empty or safe value so imports and offline tests never need
# credentials or network access. Protected features fail closed: they must
# call ``require_auth_configured`` before any authentication-dependent
# operation.

_AUTH_JWKS_PATH = "/auth/v1/.well-known/jwks.json"
_AUTH_ISSUER_PATH = "/auth/v1"
_PROJECT_JWT_ALGORITHM = "ES256"  # Supabase current key: ECC P-256


class Settings(BaseSettings):
    # --- Provider API keys (optional at load, validated when each provider is used) ---
    # Keys are never mandatory at startup: each provider raises a clear error
    # only when an operation actually needs the key
    # (see ``app/providers/llm.py``, ``app/providers/web_search.py``,
    # ``app/providers/vectorstore.py``).
    groq_api_key: str = Field(default="", repr=False, exclude=True)
    tavily_api_key: str = Field(default="", repr=False, exclude=True)
    pinecone_api_key: str = Field(default="", repr=False, exclude=True)

    # --- Optional (safe defaults) ---
    app_name: str = "DocuMind AI Agentic RAG Copilot"
    app_env: str = "development"
    pinecone_index_name: str = "fde-it-support-rag"
    pinecone_namespace: str = "company-it-kb"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    groq_model: str = "openai/gpt-oss-20b"
    top_k: int = Field(default=4, gt=0)
    max_retries: int = Field(default=1, ge=0, le=10)
    admin_api_key: str = Field(default="", repr=False, exclude=True)
    enrollment_approvals: frozenset[tuple[UUID, UUID]] = Field(
        default_factory=frozenset, repr=False, exclude=True
    )
    max_upload_mb: int = Field(default=25, ge=1, le=500)
    chunk_size: int = Field(default=900, ge=1)
    chunk_overlap: int = Field(default=120, ge=0)
    groq_timeout: int = Field(default=30, ge=1)
    tavily_timeout: int = Field(default=30, ge=1)
    pinecone_timeout: int = Field(default=30, ge=1)

    # PostgreSQL is opt-in. Check the URL and CA only on first use.
    database_url: SecretStr | None = Field(default=None, repr=False, exclude=True)
    db_security_digest: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")
    db_pool_size: int = Field(default=3, gt=0)
    db_max_overflow: int = Field(default=2, ge=0)
    db_pool_timeout: int = Field(default=10, gt=0)
    db_pool_recycle: int = Field(default=1800, gt=0)
    db_connect_timeout: int = Field(default=5, gt=0, le=2147483647)
    db_statement_timeout_ms: int = Field(default=5000, gt=0, le=2147483647)
    db_ssl_root_cert: str = ""

    # --- Frontend CORS (explicit origins only; never a wildcard) ---
    cors_origins: list[str] = Field(default_factory=list)

    @field_validator("cors_origins")
    @classmethod
    def _explicit_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            parsed = urlsplit(origin)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or "*" in origin or "\\" in origin
                    or not origin.isascii() or not origin.isprintable() or " " in origin
                    or origin != f"{parsed.scheme}://{parsed.netloc}"
                    or parsed.netloc.endswith(":") or parsed.port == 0):
                raise ValueError("CORS requires explicit HTTP(S) origins without paths")
        return origins

    # --- Paths ---
    audit_db_path: str = str(BASE_DIR / "data" / "audit.db")
    upload_dir: str = str(BASE_DIR / "uploads")
    sample_kb_dir: str = str(BASE_DIR / "data" / "sample_kb")

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _validate_chunk_overlap_less_than_chunk_size(self) -> "Settings":
        """Chunk overlap must be smaller than chunk size."""
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be less than chunk_size")
        return self


def _project_origin(value: str) -> str:
    """Accept an HTTPS DNS or IPv4 origin, optionally with a port."""
    error = "SUPABASE_PROJECT_URL must be a valid HTTPS origin."
    # urlsplit silently removes some control characters before parsing.
    if not value.isascii() or not value.isprintable() or any(c in value for c in " ?#"):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
        if host and re.fullmatch(r"[0-9.]+", host):
            IPv4Address(host)
    except ValueError:
        # Parser exceptions can contain raw configuration values.
        raise ValueError(error) from None

    if (parsed.scheme != "https" or not host or len(host) > 253
            or parsed.path not in ("", "/") or port == 0):
        raise ValueError(error)
    if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
           for label in host.split(".")):
        raise ValueError(error)
    authority = host if port is None else f"{host}:{port}"
    # Reject credentials, empty ports and ambiguous authority syntax.
    if parsed.netloc.lower() != authority:
        raise ValueError(error)
    return f"https://{authority}"


class AuthSettings(BaseSettings):
    """Supabase Auth configuration.

    Separate from :class:`Settings` so authentication configuration and
    application runtime database configuration are independently loadable.
    All fields are optional at load time: when ``supabase_project_url`` is
    empty, authentication is not configured and every protected feature must
    fail closed (see :func:`require_auth_configured`).

    Trusted URLs are derived from the configured project URL: the issuer is
    ``{project_url}/auth/v1`` and the JWKS URL is
    ``{project_url}/auth/v1/.well-known/jwks.json`` unless explicitly
    provided. Explicit values must match the derived URLs exactly.
    """

    supabase_project_url: str = Field(default="")
    supabase_jwt_issuer: str = Field(default="")
    supabase_jwt_audience: str = Field(default="authenticated")
    supabase_jwt_algorithm: str = Field(default=_PROJECT_JWT_ALGORITHM)
    supabase_jwks_url: str = Field(default="")
    # Only the online session check uses a publishable key.
    supabase_publishable_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    auth_http_timeout: int = Field(default=10, ge=1, le=300)
    auth_jwks_cache_seconds: int = Field(default=900, ge=60, le=86400)

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _validate_auth_configuration(self) -> "AuthSettings":
        if not self.supabase_project_url:
            if self.supabase_jwt_issuer or self.supabase_jwks_url:
                raise ValueError("Auth endpoints require SUPABASE_PROJECT_URL.")
            return self

        origin = _project_origin(self.supabase_project_url)
        issuer = origin + _AUTH_ISSUER_PATH
        jwks = origin + _AUTH_JWKS_PATH
        if self.supabase_jwt_issuer not in ("", issuer):
            raise ValueError("SUPABASE_JWT_ISSUER must match the project issuer.")
        if self.supabase_jwks_url not in ("", jwks):
            raise ValueError("SUPABASE_JWKS_URL must match the project JWKS endpoint.")
        if self.supabase_jwt_audience != "authenticated":
            raise ValueError("SUPABASE_JWT_AUDIENCE must be authenticated.")
        algorithm = self.supabase_jwt_algorithm.strip().upper()
        if algorithm != _PROJECT_JWT_ALGORITHM:
            raise ValueError("SUPABASE_JWT_ALGORITHM is unsupported.")

        self.supabase_project_url = origin
        self.supabase_jwt_issuer = issuer
        self.supabase_jwks_url = jwks
        self.supabase_jwt_algorithm = algorithm
        return self

    @property
    def is_configured(self) -> bool:
        """True when Supabase Auth configuration is present."""
        return bool(self.supabase_project_url)


@lru_cache
def get_auth_settings() -> AuthSettings:
    """Return the cached Supabase Auth settings.

    Constructing them never requires credentials or network access.
    """
    return AuthSettings()


def require_auth_configured(settings: AuthSettings | None = None) -> None:
    """Fail closed unless Supabase Auth is configured.

    Protected features call this before any authentication-dependent
    operation. Missing configuration raises :class:`ConfigurationError`
    (HTTP 503) instead of silently opening or closing access.
    """
    if settings is None:
        settings = get_auth_settings()
    if not settings.is_configured:
        raise ConfigurationError(
            "Supabase Auth is not configured. Set SUPABASE_PROJECT_URL to enable protected features.",
            error_code="auth.not_configured",
            status_code=503,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
