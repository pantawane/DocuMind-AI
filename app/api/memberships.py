"""Tenant membership endpoints. No public first-admin or reactivation flow."""

import asyncio
import json
from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.api.authorization import get_current_membership, organization_selector, resource_id
from app.api.deps import require_current_session
from app.auth.permissions import OrganizationContext, Role
from app.auth.tokens import AuthenticatedPrincipal, ensure_fresh
from app.services.memberships import add_member, change_member

router = APIRouter(prefix="/memberships", tags=["memberships"])
SensitivePrincipal = Annotated[AuthenticatedPrincipal, Depends(require_current_session)]


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role


class MemberCreate(RoleChange):
    profile_id: UUID


def _operation(model: type[RoleChange] | None = None) -> dict:
    # Bodies are read after authentication, so FastAPI cannot infer them.
    operation = {"parameters": [{
        "name": "X-Organization-ID", "in": "header", "required": True,
        "schema": {"type": "string", "format": "uuid"},
    }]}
    if model is not None:
        schema = model.model_json_schema()
        schema["properties"]["role"] = schema.pop("$defs")["Role"]
        operation["requestBody"] = {
            "required": True, "content": {"application/json": {"schema": schema}},
        }
    return operation


Payload = TypeVar("Payload", bound=RoleChange)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate membership field")
    return fields


async def _bounded_body(request: Request, limit: int) -> bytearray:
    async def read():
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                if not limit:
                    raise HTTPException(422, "Request body not allowed")
                raise HTTPException(413, "Membership request too large")
            body.extend(chunk)
        return body

    try:
        return await asyncio.wait_for(read(), timeout=5)
    except asyncio.TimeoutError:
        raise HTTPException(408, "Request timed out") from None


async def _body(request: Request, model: type[Payload]) -> Payload:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected JSON")
    body = await _bounded_body(request, 4096)
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        return model.model_validate(data)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Invalid membership request") from None


async def _selection(request: Request, principal: SensitivePrincipal) -> UUID:
    if request.query_params:
        raise HTTPException(422, "Membership queries take no parameters")
    if request.method == "DELETE":
        await _bounded_body(request, 0)
    return organization_selector(request)


Selection = Annotated[UUID, Depends(_selection)]


async def _create_payload(request: Request, selected: Selection) -> MemberCreate:
    return await _body(request, MemberCreate)


async def _role_payload(request: Request, selected: Selection) -> RoleChange:
    return await _body(request, RoleChange)


@router.get("/me", openapi_extra=_operation())
def my_membership(
    response: Response,
    context: Annotated[OrganizationContext, Depends(get_current_membership)],
) -> OrganizationContext:
    response.headers["Cache-Control"] = "private, no-store"
    return context


@router.post("", status_code=201, openapi_extra=_operation(MemberCreate))
def create_membership(
    principal: SensitivePrincipal, selected: Selection,
    payload: Annotated[MemberCreate, Depends(_create_payload)],
) -> dict[str, UUID]:
    ensure_fresh(principal)
    return {"membership_id": add_member(principal, selected, payload.profile_id, payload.role)}


@router.patch("/{membership_id}", status_code=204, openapi_extra=_operation(RoleChange))
def change_role(
    membership_id: str, principal: SensitivePrincipal, selected: Selection,
    payload: Annotated[RoleChange, Depends(_role_payload)],
) -> Response:
    ensure_fresh(principal)
    change_member(principal, selected, resource_id(membership_id), role=payload.role)
    return Response(status_code=204)


@router.delete("/{membership_id}", status_code=204, openapi_extra=_operation())
def remove_membership(membership_id: str, principal: SensitivePrincipal, selected: Selection) -> Response:
    ensure_fresh(principal)
    change_member(principal, selected, resource_id(membership_id), role=None)
    return Response(status_code=204)
