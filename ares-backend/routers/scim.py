"""H-226 B3b: SCIM-2.0-Endpunkte ``/scim/v2`` (nur Machine Principals mit Scope
``identities:provision``). Fachlogik und Grenzen: ``services/scim_provisioning``."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from database import get_db
from services import scim_provisioning as scim
from services.machine_auth import MachinePrincipal, require_machine_scope

router = APIRouter(prefix="/scim/v2", tags=["scim"])
_provision = require_machine_scope("identities:provision")
MEDIA = "application/scim+json"


def _respond(call, status: int = 200) -> Response:
    try:
        return JSONResponse(call(), status_code=status, media_type=MEDIA)
    except scim.ScimError as exc:
        return JSONResponse(exc.body(), status_code=exc.http_status, media_type=MEDIA)


@router.get("/ServiceProviderConfig")
def scim_service_provider_config(principal: MachinePrincipal = Depends(_provision)) -> Response:
    return _respond(lambda: (scim.require_scim_tenant(principal), scim.service_provider_config())[1])


@router.get("/Users")
def scim_list_users(filter: str | None = None, principal: MachinePrincipal = Depends(_provision),  # noqa: A002
                    db: Session = Depends(get_db)) -> Response:
    return _respond(lambda: scim.list_users(db, principal, filter))


@router.get("/Users/{user_id}")
def scim_get_user(user_id: str, principal: MachinePrincipal = Depends(_provision),
                  db: Session = Depends(get_db)) -> Response:
    return _respond(lambda: scim.get_user(db, principal, user_id))


@router.post("/Users")
def scim_create_user(body: dict[str, Any] = Body(...), principal: MachinePrincipal = Depends(_provision),
                     db: Session = Depends(get_db)) -> Response:
    return _respond(lambda: scim.create_user(db, principal, body), status=201)


@router.patch("/Users/{user_id}")
def scim_patch_user(user_id: str, body: dict[str, Any] = Body(...),
                    principal: MachinePrincipal = Depends(_provision), db: Session = Depends(get_db)) -> Response:
    return _respond(lambda: scim.patch_user(db, principal, user_id, body))


@router.delete("/Users/{user_id}")
def scim_delete_user(user_id: str, principal: MachinePrincipal = Depends(_provision),
                     db: Session = Depends(get_db)) -> Response:
    try:
        scim.delete_user(db, principal, user_id)
    except scim.ScimError as exc:
        return JSONResponse(exc.body(), status_code=exc.http_status, media_type=MEDIA)
    return Response(status_code=204)
