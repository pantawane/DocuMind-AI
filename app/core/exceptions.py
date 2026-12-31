"""Base application exceptions.

Every exception carries a client-safe ``message``, a stable ``error_code``, an
``internal_detail`` excluded from logs and client responses, and an
HTTP ``status_code`` used by the API exception handlers.
"""

from typing import Optional


class DocuMindError(Exception):
    """Base exception for all DocuMind application errors."""

    def __init__(
        self,
        message: str,
        error_code: str = "documind.error",
        internal_detail: Optional[str] = None,
        status_code: int = 500,
    ) -> None:
        self.message = message
        self.error_code = error_code
        self.internal_detail = internal_detail or message
        self.status_code = status_code
        super().__init__(message)


class ConfigurationError(DocuMindError):
    """Raised when the application configuration is invalid or incomplete."""

    def __init__(
        self,
        message: str,
        error_code: str = "configuration.error",
        internal_detail: Optional[str] = None,
        status_code: int = 500,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class IngestionError(DocuMindError):
    """Raised when a document cannot be loaded, chunked, or indexed."""

    def __init__(
        self,
        message: str,
        error_code: str = "ingestion.error",
        internal_detail: Optional[str] = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class RetrievalError(DocuMindError):
    """Raised when reading from the vector store fails."""

    def __init__(
        self,
        message: str,
        error_code: str = "retrieval.error",
        internal_detail: Optional[str] = None,
        status_code: int = 502,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class ExternalProviderError(DocuMindError):
    """Raised when an external provider (Groq, Tavily, Pinecone) fails."""

    def __init__(
        self,
        message: str,
        error_code: str = "external_provider.error",
        internal_detail: Optional[str] = None,
        status_code: int = 502,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class AuthenticationError(DocuMindError):
    """Raised when caller credentials are missing or invalid."""

    def __init__(
        self,
        message: str,
        error_code: str = "authentication.error",
        internal_detail: Optional[str] = None,
        status_code: int = 401,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class AuthorizationError(DocuMindError):
    """Raised when an authenticated caller is not allowed to perform an action."""

    def __init__(
        self,
        message: str,
        error_code: str = "authorization.error",
        internal_detail: Optional[str] = None,
        status_code: int = 403,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)


class ValidationError(DocuMindError):
    """Raised when request input fails application-level validation."""

    def __init__(
        self,
        message: str,
        error_code: str = "validation.error",
        internal_detail: Optional[str] = None,
        status_code: int = 400,
    ) -> None:
        super().__init__(message, error_code, internal_detail, status_code)
