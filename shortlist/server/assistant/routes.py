"""Browser-only assistant setup and exact-plan review; never assistant tools."""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request

from shortlist.server.assistant.address import ADDRESS_KEY, URL_ENV, AddressError, normalise_address
from shortlist.server.assistant.changes import ChangeError
from shortlist.server.assistant.review_wording import review_lines
from shortlist.server.auth import BrowserOwner, BrowserOwnerDep, require_browser_owner
from shortlist.server.catalogs.responses import RowTemplateDefinitionOut, SettingDefinitionOut
from shortlist.server.catalogs.settings import get_settings_catalog
from shortlist.server.catalogs.templates import get_template_catalog
from shortlist.server.db.assistant_models import AssistantChange
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.themes.season_catalogue import row_language
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/assistant", tags=["assistant"], dependencies=[Depends(require_browser_owner)])
catalog_router = APIRouter(prefix="/catalogs", tags=["catalogs"], dependencies=[Depends(require_browser_owner)])


class AssistantStatusOut(PassthroughModel):
    """Whether assistants can connect, and where."""

    enabled: bool
    #: Where Shortlist is reached, and the `/mcp` address under it that apps are given.
    address: str | None
    resource: str | None
    #: Apps may sign in through the browser. False at a plain http address, where each needs a key.
    sign_in: bool
    #: `SHORTLIST_MCP_URL` sets the address, so the app can't.
    set_by_container: bool
    configuration_error: str | None


class AssistantAddressIn(StrictRequestModel):
    #: "" turns assistant access off.
    address: str


class ReviewLinesOut(PassthroughModel):
    """The plan in everyday words: what changes, what it may touch, and what happens next."""

    change: list[str]
    access: list[str]
    after: list[str]


class ChangeReviewOut(PassthroughModel):
    """The stored plan the owner is asked to approve."""

    change_id: str
    grant_id: str
    client_id: str
    kind: str
    summary: dict[str, Any]
    requirements: dict[str, Any]
    effects: list[dict[str, Any]]
    lines: ReviewLinesOut
    first_delivery: bool
    content_hash: str
    expires_at: str
    approved: bool
    operation_id: str | None


class ChangeAuthorizationOut(PassthroughModel):
    can_apply: bool
    approved: bool


class ApprovedChangeOut(PassthroughModel):
    change_id: str
    kind: str
    revision: str
    expires_at: str
    summary: dict[str, Any]
    required_capabilities: list[str]
    authorization: ChangeAuthorizationOut
    operation_id: str | None


def _set_by_container() -> bool:
    return bool(os.environ.get(URL_ENV, "").strip())


@catalog_router.get("/settings", response_model=list[SettingDefinitionOut])
def settings_catalog() -> list[dict]:
    return [item.model_dump(mode="json") for item in get_settings_catalog()]


@catalog_router.get("/templates", response_model=list[RowTemplateDefinitionOut])
def template_catalog(request: Request) -> list[dict]:
    with request.app.state.sessions() as session:
        language = row_language(session)
    return [item.model_dump(mode="json") for item in get_template_catalog(language)]


@router.get("/status", response_model=AssistantStatusOut)
def status(request: Request) -> dict:
    runtime = getattr(request.app.state, "assistant_auth", None)
    return {
        "enabled": runtime is not None,
        "address": runtime.oauth.resource.removesuffix("/mcp") if runtime else None,
        "resource": runtime.oauth.resource if runtime else None,
        "sign_in": runtime is not None and runtime.oauth.allows_sign_in,
        "set_by_container": _set_by_container(),
        "configuration_error": getattr(request.app.state, "assistant_configuration_error", None),
    }


@router.put("/address", response_model=AssistantStatusOut)
async def save_address(body: AssistantAddressIn, request: Request, owner: BrowserOwnerDep) -> dict:
    """Turn assistant access on at this address, move it, or turn it off. It takes effect at once."""
    state = request.app.state
    if _set_by_container():
        raise HTTPException(
            status_code=409,
            detail=f"{URL_ENV} in the container settings sets this address. Change or remove it there.",
        )
    try:
        address = normalise_address(body.address, base_path=state.base_path) if body.address.strip() else ""
    except AddressError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    def save() -> None:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            before = store.get(ADDRESS_KEY, "")
            if before == address:
                return
            store.set_in_transaction(ADDRESS_KEY, address)
            add_audit(
                session,
                "assistant.address",
                "info",
                before=before,
                after=address,
                actor=actor_of({"account_id": owner.account_id}, request),
            )
            session.commit()

    await asyncio.to_thread(save)
    await state.assistant_access.reload()
    return status(request)


@router.get("/changes/{change_id}", response_model=ChangeReviewOut)
def review_change(
    change_id: str, request: Request, owner: Annotated[BrowserOwner, Depends(require_browser_owner)]
) -> dict:
    with request.app.state.sessions() as session:
        change = session.get(AssistantChange, change_id)
        if change is None or change.owner_account_id != owner.account_id:
            raise HTTPException(status_code=404, detail="change not found")
        from shortlist.server.db.models import iso_utc

        return {
            "change_id": change.id,
            "grant_id": change.grant_id,
            "client_id": change.client_id,
            "kind": change.kind,
            "summary": change.summary,
            "requirements": change.requirements,
            "effects": change.effects,
            "lines": review_lines(session, change.summary, change.requirements, change.effects),
            "first_delivery": bool((change.summary.get("future_effects") or {}).get("first_delivery")),
            "content_hash": change.content_hash,
            "expires_at": iso_utc(change.expires_at),
            "approved": change.approved_by is not None,
            "operation_id": change.operation_id,
        }


@router.post("/changes/{change_id}/approve", response_model=ApprovedChangeOut)
def approve_change(
    change_id: str, request: Request, owner: Annotated[BrowserOwner, Depends(require_browser_owner)]
) -> dict:
    service = getattr(request.app.state, "assistant_changes", None)
    if service is None:
        raise HTTPException(status_code=404, detail="assistant access is disabled")
    try:
        return service.approve(change_id, owner_account_id=owner.account_id)
    except ChangeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
