"""H-226 B4a/B5a: versionierte Integrations-API ``/api/v1`` (nur Machine Principals).

* Fehler folgen RFC 9457 (``application/problem+json``): ``type`` ist die
  stabile URN ``urn:ares:problem:<REASON_CODE>``, dazu ``title``, ``status``,
  ``detail``, ``instance`` (Pfad), ``reason_code`` und ``correlation_id``. Nie
  interne Pfade, SQL, Schluessel oder Eingabewerte.
* Schreibbefehle verlangen ``Idempotency-Key`` (services/integration_kernel).
* Lesende Ressourcen tragen ``ETag``; ``If-None-Match`` liefert 304.

B4a: Selbstauskunft. B5a: Fremdzuordnung (``external-references``). B5c:
Kundenstammdaten schreiben (``PATCH /clients/{id}``: Feldhoheit, ``If-Match``,
Sync-Ledger) mit denselben Validierungsregeln wie die Oberflaeche. Scopes
autorisieren nie Freigaben, Signaturen oder Vier-Augen-Entscheide (AC-03):
solche Routen gibt es unter /api/v1 nicht.
"""
from __future__ import annotations

import json
from typing import Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from core.reason_codes import DomainError, ReasonCode
from database import get_db
from config import settings
from services import event_delivery
from services import import_jobs
from models.users import User
from services import dual_control
from services.market_data import daily_series_discard  # noqa: F401 - registriert die Vier-Augen-Aktion (H-328 P2-5)
from services import integration_kernel as kernel
from services.auth import get_current_user, require_admin
# PK-33: Gebuehrenvereinbarung je Mandat (Menschen-Schnittstelle, nicht /api/v1);
# hier gebuendelt wie admin_router, main bindet beide ein.
from routers.mandate_fee_agreements import router as mandate_fee_agreement_router  # noqa: F401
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
                return problem_response(request, exc.http_status, str(exc.reason_code), exc.message, exc.headers,
                                        extra=exc.details or None)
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
        action=lambda: kernel.create_reference(db, principal, _body.model_dump(),
                                               payload_sha256=kernel.canonical_body_sha256(raw),
                                               idempotency_key=(idempotency_key or "").strip()))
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


@router.patch("/clients/{ares_id}")
async def update_client(
    ares_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    if_match: str | None = Header(default=None, alias="If-Match"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:write")),
    db: Session = Depends(get_db),
) -> Response:
    """Kundenstammdaten aendern: nur freigegebene Felder, ``If-Match`` Pflicht."""
    raw = await request.body()
    body_hash = kernel.canonical_body_sha256(raw)
    body = json.loads(raw.decode("utf-8") or "null")
    status, payload, replayed = kernel.run_idempotent(
        db, principal, key=idempotency_key, method="PATCH", path=request.url.path, body=raw,
        precondition=if_match if if_match is not None else "",
        action=lambda: kernel.update_client(db, principal, ares_id, body, if_match=if_match,
                                            payload_sha256=body_hash,
                                            idempotency_key=(idempotency_key or "").strip()))
    resource = {key: value for key, value in payload.items() if key != "ledger_id"}
    headers = {"ETag": kernel.resource_etag(resource)}
    if replayed:
        headers["Idempotent-Replayed"] = "true"
    return JSONResponse(payload, status_code=status, headers=headers)


@router.get("/sync-ledger/{entry_id}")
def read_sync_ledger_entry(
    entry_id: str,
    principal: MachinePrincipal = Depends(require_machine_scope("clients:read")),
    db: Session = Depends(get_db),
) -> Response:
    return JSONResponse(kernel.ledger_payload(kernel.find_ledger_entry(db, principal, entry_id)))


@router.get("/events/signing-keys")
def read_event_signing_keys(
    _principal: MachinePrincipal = Depends(require_machine_scope("events:manage")),
) -> Response:
    """H-226 B7: oeffentliche Schluessel und Toleranzfenster zur Pruefung der
    Webhook-Signaturen (Standard-Webhooks ``v1a``, Ed25519)."""
    if not settings.events_enabled:
        raise DomainError(ReasonCode.WEBHOOK_SIGNATURE_MODE_UNAPPROVED,
                          "Ereigniszustellung ist nicht eingerichtet.", http_status=503)
    return JSONResponse(event_delivery.signing_keys())


# --- H-226 B6: Importauftraege ---------------------------------------------------

async def _bounded_body(request: Request, max_bytes: int) -> bytes:
    """Body hoechstens ``max_bytes`` (AC-15): Content-Length vorab, sonst beim
    Lesen abbrechen -- ein uebergrosser Auftrag landet nie ganz im Speicher."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > max_bytes):
        raise DomainError(ReasonCode.IMPORT_PAYLOAD_TOO_LARGE, "Auftrag ueberschreitet die Groessengrenze.",
                          http_status=413)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise DomainError(ReasonCode.IMPORT_PAYLOAD_TOO_LARGE, "Auftrag ueberschreitet die Groessengrenze.",
                              http_status=413)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/imports", status_code=201)
async def create_import(
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:write")),
    db: Session = Depends(get_db),
) -> Response:
    """Importauftrag anlegen: Staging und Vorschau, keine Fachwirkung."""
    max_bytes, _max_records, _retention = import_jobs.limits()
    import_jobs.check_transport(request.headers.get("content-type"), request.headers.get("content-encoding"))
    raw = await _bounded_body(request, max_bytes)
    body_hash = kernel.canonical_body_sha256(raw)
    status, payload, replayed = kernel.run_idempotent(
        db, principal, key=idempotency_key, method="POST", path=request.url.path, body=raw,
        action=lambda: import_jobs.stage(db, principal, raw, payload_sha256=body_hash))
    return JSONResponse(payload, status_code=status, headers={"Idempotent-Replayed": "true"} if replayed else None)


@router.get("/imports/{job_id}")
def read_import(
    job_id: str,
    principal: MachinePrincipal = Depends(require_machine_scope("clients:write")),
    db: Session = Depends(get_db),
) -> Response:
    return JSONResponse(import_jobs.job_payload(db, import_jobs.find_job(db, principal, job_id)))


@router.post("/imports/{job_id}/apply")
async def apply_import(
    job_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: MachinePrincipal = Depends(require_machine_scope("clients:write")),
    db: Session = Depends(get_db),
) -> Response:
    """Uebernahme: jeder Satz wird unter Zeilensperre erneut geprueft."""
    import_jobs.limits()
    raw = await request.body()
    status, payload, replayed = kernel.run_idempotent(
        db, principal, key=idempotency_key, method="POST", path=request.url.path, body=raw or b"{}",
        action=lambda: import_jobs.apply(db, principal, job_id, idempotency_key=(idempotency_key or "").strip()))
    return JSONResponse(payload, status_code=status, headers={"Idempotent-Replayed": "true"} if replayed else None)


# --- Vier-Augen-Entscheide (C-H260-01) --------------------------------------------
# Menschen (angemeldet ueber den Identitaetsdienst des Instituts), nicht Machine
# Principals: Antrag und Entscheid sind zwei getrennte Anfragen zweier
# verschiedener Personen. Kein Parameter benennt einen Akteur -- es zaehlt nur
# das angemeldete Konto.
# Vorgelagerte Rollensperre (Arbeitsbereich ``sec-dual-control``: Firmen-Admin);
# die Instituts-Regel kann die zugelassenen Rollen je Aktion nur weiter einengen.
admin_router = APIRouter(prefix="/admin/dual-control", tags=["Vier-Augen"], dependencies=[Depends(require_admin)])


class DualControlCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    params: dict


@admin_router.get("/requests")
def list_dual_control_requests(status: str | None = None, user: User = Depends(get_current_user),
                               db: Session = Depends(get_db)) -> dict:
    return {"items": [dual_control.request_out(r) for r in dual_control.list_requests(db, user, status)]}


@admin_router.post("/requests", status_code=201)
def create_dual_control_request(body: DualControlCreate, user: User = Depends(get_current_user),
                                db: Session = Depends(get_db)) -> dict:
    request = dual_control.create_request(db, user, body.action, body.params)
    db.commit()
    return dual_control.request_out(request)


@admin_router.post("/requests/{request_id}/approve")
def approve_dual_control_request(request_id: str, user: User = Depends(get_current_user),
                                 db: Session = Depends(get_db)) -> dict:
    request, result = dual_control.approve_request(db, user, request_id)
    db.commit()
    return {**dual_control.request_out(request), "result": result}


@admin_router.post("/requests/{request_id}/reject")
def reject_dual_control_request(request_id: str, user: User = Depends(get_current_user),
                                db: Session = Depends(get_db)) -> dict:
    request = dual_control.reject_request(db, user, request_id)
    db.commit()
    return dual_control.request_out(request)
