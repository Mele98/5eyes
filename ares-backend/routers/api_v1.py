"""H-226 B4a/B5a: versionierte Integrations-API ``/api/v1`` (nur Machine Principals).

* Fehler folgen RFC 9457 (``application/problem+json``): ``type`` ist die
  stabile URN ``urn:ares:problem:<REASON_CODE>``, dazu ``title``, ``status``,
  ``detail``, ``instance`` (Pfad), ``reason_code`` und ``correlation_id``. Nie
  interne Pfade, SQL, Schluessel oder Eingabewerte.
* Schreibbefehle verlangen ``Idempotency-Key`` (services/integration_kernel).
* Lesende Ressourcen tragen ``ETag``; ``If-None-Match`` liefert 304.

B4a: Selbstauskunft. B5a: Fremdzuordnung (``external-references``). Fachliche
Befehle folgen und rufen dieselben Fachservices wie die Oberflaeche auf.
"""
from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from core.reason_codes import DomainError
from database import get_db
from services import integration_kernel as kernel
from services.machine_auth import MachinePrincipal, machine_principal, require_machine_scope

PROBLEM_MEDIA = "application/problem+json"
_TITLES = {400: "Ungueltige Anfrage", 401: "Nicht angemeldet", 403: "Nicht erlaubt", 404: "Nicht gefunden",
           409: "Konflikt", 422: "Nicht verarbeitbar", 429: "Zu viele Anfragen", 503: "Nicht verfuegbar"}


def problem_response(request: Request, status: int, reason_code: str, detail: str,
                     headers: dict | None = None, extra: dict | None = None) -> JSONResponse:
    body = {"type": f"urn:ares:problem:{reason_code}", "title": _TITLES.get(status, "Fehler"), "status": status,
            "detail": detail, "instance": request.url.path, "reason_code": reason_code,
            "correlation_id": getattr(request.state, "request_id", None)}
    body.update(extra or {})
    return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA, headers=headers)


class ProblemRoute(APIRoute):
    """Alle Fehler unter /api/v1 als RFC-9457-Problem (inkl. Anmeldung/Scopes)."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def _handler(request: Request) -> Response:
            try:
                return await handler(request)
            except DomainError as exc:
                return problem_response(request, exc.http_status, str(exc.reason_code), exc.message, exc.headers)
            except RequestValidationError as exc:
                fields = [{"field": ".".join(str(p) for p in error.get("loc", ())), "error": error.get("type")}
                          for error in exc.errors()]
                return problem_response(request, 422, "API_BODY_INVALID", "Anfrage verletzt das Schema.",
                                        extra={"errors": fields})
            except HTTPException as exc:
                code = exc.detail.get("reason_code") if isinstance(exc.detail, dict) else None
                return problem_response(request, exc.status_code, str(code or f"HTTP_{exc.status_code}"),
                                        _TITLES.get(exc.status_code, "Fehler"), exc.headers)

        return _handler


router = APIRouter(prefix="/api/v1", tags=["integration"], route_class=ProblemRoute)


class MachinePrincipalOut(BaseModel):
    kind: str
    client_id: str
    tenant_id: str
    scopes: list[str]


class ExternalReferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_type: str
    external_id: str
    ares_id: str


class ExternalReferenceOut(BaseModel):
    object_type: str
    external_id: str
    ares_id: str
    source: str
    created_at: str


@router.get("/principal", response_model=MachinePrincipalOut)
def read_principal(principal: MachinePrincipal = Depends(machine_principal)) -> MachinePrincipalOut:
    return MachinePrincipalOut(kind=principal.kind, client_id=principal.client_id,
                               tenant_id=principal.tenant_id, scopes=sorted(principal.scopes))


@router.post("/external-references", response_model=ExternalReferenceOut, status_code=201)
async def create_external_reference(
    request: Request,
    _body: ExternalReferenceIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:write")),
    db: Session = Depends(get_db),
) -> Response:
    raw = await request.body()
    status, payload, replayed = kernel.run_idempotent(
        db, principal, key=idempotency_key, method="POST", path=request.url.path, body=raw,
        action=lambda: kernel.create_reference(db, principal, _body.model_dump()))
    headers = {"ETag": kernel.resource_etag(payload)}
    if replayed:
        headers["Idempotent-Replayed"] = "true"
    return JSONResponse(payload, status_code=status, headers=headers)


@router.get("/external-references/{object_type}/{external_id}", response_model=ExternalReferenceOut)
def read_external_reference(
    object_type: str,
    external_id: str,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:read")),
    db: Session = Depends(get_db),
) -> Response:
    payload = kernel.reference_payload(kernel.find_reference(db, principal, object_type, external_id))
    etag = kernel.resource_etag(payload)
    if if_none_match and etag in [tag.strip() for tag in if_none_match.split(",")]:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(payload, headers={"ETag": etag})


@router.get("/clients/{ares_id}")
def read_client(
    ares_id: str,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:read")),
    db: Session = Depends(get_db),
) -> Response:
    payload = kernel.export_client(db, principal, ares_id)
    etag = kernel.resource_etag(payload)
    if if_none_match and etag in [tag.strip() for tag in if_none_match.split(",")]:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(payload, headers={"ETag": etag})


@router.get("/clients/by-external-id/{external_id}")
def read_client_by_external_id(
    external_id: str,
    principal: MachinePrincipal = Depends(require_machine_scope("clients:read")),
    db: Session = Depends(get_db),
) -> Response:
    reference = kernel.find_reference(db, principal, "client", external_id)
    payload = kernel.export_client(db, principal, reference.ares_object_id)
    return JSONResponse(payload, headers={"ETag": kernel.resource_etag(payload)})
