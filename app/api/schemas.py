"""Pydantic request/response models for the DocuMind API.

The response models document the existing endpoint contracts; endpoints keep
returning plain dicts so serialization stays exactly as it was.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=3000)


class ChatResponse(BaseModel):
    answer: str
    source_used: str
    trace: list[str]
    citations: list[dict]
    rewritten_query: str


class IngestResponse(BaseModel):
    message: str
    file: str
    chunks: int
    ids_created: int


class HealthResponse(BaseModel):
    status: str
    service: str


class ProfileResponse(BaseModel):
    """The caller's own profile. No authentication material is exposed."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str | None = None
    active: bool
    created_at: datetime


class ProfileUpdateRequest(BaseModel):
    """Self-service profile update. Only the display name may be changed;

    protected fields (id, active) are rejected if supplied.
    """

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=100)
