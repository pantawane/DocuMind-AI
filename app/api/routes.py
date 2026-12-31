import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import ValidationError as ModelValidationError

from app.api.authorization import get_current_membership, require_permission
from app.api.deps import get_authenticated_principal, get_settings_dependency
from app.api.memberships import router as membership_router
from app.api.schemas import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    IngestResponse,
    ProfileResponse,
    ProfileUpdateRequest,
)
from app.auth.permissions import OrganizationContext, Permission
from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import get_settings
from app.core.exceptions import DocuMindError
from app.observability.tracing import error_category_var
from app.services import profiles as profile_service
from app.guardrails.upload_guardrails import (
    ensure_upload_destination_is_new,
    normalize_upload_filename,
    validate_upload_content,
    validate_ingest_access,
)

router = APIRouter(prefix="/api")
router.include_router(membership_router)
settings = get_settings()

logger = logging.getLogger(__name__)


def _validate_ingest_access(x_admin_key: str) -> None:
    validate_ingest_access(x_admin_key, settings)


def _normalize_upload_filename(filename: str | None) -> str:
    return normalize_upload_filename(filename)


def _validate_upload_content(content: bytes) -> None:
    validate_upload_content(content, settings)


def _ensure_upload_destination_is_new(destination: Path) -> None:
    ensure_upload_destination_is_new(destination)


@router.get("/health", response_model=HealthResponse)
def health():
    """Public service status. No authentication or tenant selection is required."""
    current_settings = get_settings_dependency()
    return {"status": "ok", "service": current_settings.app_name}


async def _chat_payload(
    request: Request,
    _context: OrganizationContext = Depends(get_current_membership),
) -> ChatRequest:
    # Read only after authorization. Allow space for escaped Unicode questions.
    media_type = request.headers.get("content-type", "application/json").partition(";")[0].strip().lower()
    if media_type != "application/json" and not (
        media_type.startswith("application/") and media_type.endswith("+json")
    ):
        raise HTTPException(415, "Expected JSON")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 40960:
            raise HTTPException(413, "Chat request too large")
        body.extend(chunk)
    try:
        return ChatRequest.model_validate_json(body)
    except ModelValidationError:
        raise HTTPException(422, "Invalid chat request") from None


_TENANT_HEADERS = [{
    "name": "X-Organization-ID", "in": "header", "required": True,
    "schema": {"type": "string", "format": "uuid"},
}]


@router.post("/chat", response_model=ChatResponse, openapi_extra={
    "parameters": _TENANT_HEADERS,
    "requestBody": {"required": True, "content": {
        "application/json": {"schema": ChatRequest.model_json_schema()},
    }},
})
def chat(
    payload: ChatRequest = Depends(_chat_payload),
) -> ChatResponse:
    """Chat and retrieval over the caller's tenant documents.

    Requires an active membership in the selected organization. Permission-aware
    retrieval is not yet implemented, so the request is rejected before any
    model call, retrieval, upload persistence or legacy audit write. Tenant
    traffic never reaches the shared pilot Pinecone namespace or SQLite audit.
    """
    error_category_var.set("retrieval.not_available")
    logger.error("Chat request failed: retrieval.not_available")
    raise DocuMindError(
        "Permission-aware retrieval is not yet available.",
        error_code="retrieval.not_available",
        status_code=503,
    )


@router.post("/ingest", response_model=IngestResponse, openapi_extra={
    "parameters": _TENANT_HEADERS,
    "requestBody": {"required": True, "content": {
        "multipart/form-data": {"schema": {
            "type": "object", "required": ["file"],
            "properties": {"file": {"type": "string", "format": "binary"}},
        }},
    }},
})
def ingest(
    request: Request,
    _context: OrganizationContext = Depends(require_permission(Permission.CREATE_DOCUMENT)),
) -> IngestResponse:
    """Secure document ingestion.

    Requires an active KB or organization administrator membership in the
    selected organization. Secure ingestion is not yet implemented, so the
    request is rejected before any file is read, persisted, indexed or sent
    to a provider. The legacy administrator upload key is not accepted here
    and cannot bypass production authentication and authorization.
    """
    # File(...) would spool multipart data before auth. While disabled, check
    # the envelope only and never consume the upload, even for admins.
    media = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media != "multipart/form-data" or request.headers.get("content-length") == "0":
        raise HTTPException(422, "Expected multipart file upload")
    error_category_var.set("ingestion.not_available")
    logger.error("Ingest request failed: ingestion.not_available")
    raise DocuMindError(
        "Secure document ingestion is not yet available.",
        error_code="ingestion.not_available",
        status_code=503,
    )


async def _profile_principal(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> AuthenticatedPrincipal:
    """Reject unsupported selectors and bodies instead of ignoring them."""
    if request.query_params:
        raise HTTPException(status_code=422, detail="Profile queries take no parameters")
    if request.method != "PATCH":
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(status_code=422, detail="Request body not allowed")
    return principal


@router.post("/profiles/me", response_model=ProfileResponse)
def provision_my_profile(
    principal: AuthenticatedPrincipal = Depends(_profile_principal),
) -> ProfileResponse:
    """Provision the caller's profile from the verified JWT subject.

    Idempotent: calling again returns the existing profile and never
    reactivates an inactive one. The identity is never caller-supplied.
    """
    profile = profile_service.provision_profile(principal)
    return ProfileResponse.model_validate(profile)


@router.get("/profiles/me", response_model=ProfileResponse)
def get_my_profile(
    principal: AuthenticatedPrincipal = Depends(_profile_principal),
) -> ProfileResponse:
    """Return the caller's own profile."""
    profile = profile_service.get_profile(principal)
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    return ProfileResponse.model_validate(profile)


async def _profile_update(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(_profile_principal),
) -> ProfileUpdateRequest:
    # A normal FastAPI body parameter buffers and parses JSON before auth.
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json" and not (
        media_type.startswith("application/") and media_type.endswith("+json")
    ):
        raise HTTPException(status_code=415, detail="Expected JSON")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(status_code=413, detail="Profile request too large")
        body.extend(chunk)
    try:
        return ProfileUpdateRequest.model_validate_json(body)
    except ModelValidationError:
        raise HTTPException(status_code=422, detail="Invalid profile request") from None


@router.patch(
    "/profiles/me",
    response_model=ProfileResponse,
    openapi_extra={"requestBody": {
        "required": True,
        "content": {"application/json": {"schema": ProfileUpdateRequest.model_json_schema()}},
    }},
)
def update_my_profile(
    payload: ProfileUpdateRequest = Depends(_profile_update),
    principal: AuthenticatedPrincipal = Depends(_profile_principal),
) -> ProfileResponse:
    """Update the caller's own profile. Only the display name may change."""
    profile = profile_service.update_profile(principal, payload.display_name)
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found") from None
    return ProfileResponse.model_validate(profile)
