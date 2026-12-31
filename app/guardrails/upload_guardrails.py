"""Upload validation: admin key, file type, size, duplicate destination.

Extracted from ``app/api/routes.py`` so the ingestion endpoint delegates to a
single-responsibility module. Validation rules and HTTP status codes are
unchanged (503, 401, 413, 400, 409).
"""

from pathlib import Path

from fastapi import HTTPException

from app.services.ingestion import SUPPORTED


def validate_ingest_access(x_admin_key: str, settings) -> None:
    if not settings.admin_api_key:
        raise HTTPException(status_code=503, detail="Document upload is not configured")
    if x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="Invalid admin key")


def normalize_upload_filename(filename: str | None) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in SUPPORTED:
        raise HTTPException(status_code=400, detail=f"Supported: {', '.join(sorted(SUPPORTED))}")
    safe_name = Path((filename or "").replace("\\", "/")).name
    if not safe_name or safe_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="A valid filename is required")
    return safe_name


def validate_upload_content(content: bytes, settings) -> None:
    if len(content) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"Maximum upload size is {settings.max_upload_mb} MB")
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")


def ensure_upload_destination_is_new(destination: Path) -> None:
    if destination.exists():
        raise HTTPException(status_code=409, detail="A file with this name is already uploaded")
