"""D1-6 (H-328 P0-2a): REST-Schnittstelle fuer NAV- und Kurshistorien eigener
Fonds, versioniert unter ``/nav-history/v1``. Doku fuer Vermoegensverwalter:
docs/api/nav-import.md.

Menschen-Schnittstelle (Sitzungstoken, H-180-Rollen) -- bewusst NICHT unter
``/api/v1``: dort gilt ausschliesslich der Machine Principal (ADR-016 E3,
``test_machine_routes_are_separate_from_human_routes``). Fehler im ueblichen
Format der Anwendung (``detail.reason_code``, ``detail.message``, beim
abgelehnten Auftrag ``detail.report``). Eingebunden ueber ``routers.api_v1``
wie die Vier-Augen-Endpunkte (ein Modul fuer die versionierten Schnittstellen).

* Angemeldete Personen (Sitzungstoken); der Mandant kommt aus der Anmeldung,
  nie aus dem Auftrag.
* Probelauf, Lesen, Export und Einreichen: nur Firmen-Admin (Rolle ``admin``,
  H-352 P3-8; ``super_admin`` gesperrt); es entsteht ein Vier-Augen-Antrag
  ``nav_history_import``, den eine zweite Person ueber
  ``/admin/dual-control/requests/{id}/approve`` freigibt -- erst dann wird
  geschrieben (alles oder nichts).
* Einreichen verlangt ``Idempotency-Key``; Groessengrenzen je Auftrag (Bytes,
  Werte) und eine Grenze fuer Anfragen je Person und Minute.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.customer_terms import (
    NAV_BASIS_LABELS,
    NAV_COMPLETE_FIELD_LABEL,
    NAV_COMPLETE_OPTIONS,
    NAV_FREQUENCY_LABELS,
)
from core.db_integrity import raise_if_check_violation
from core.reason_codes import DomainError, ReasonCode
from database import get_db
from models.nav_history import FundNavImportBatch, FundNavPoint, FundNavSeries
from models.users import User
from services import nav_history_import as nav
from services.audit import log as audit_log
from services.auth import _resolve_tenant_id_for_user, require_admin

router = APIRouter(prefix="/nav-history/v1", tags=["NAV-Historie eigener Fonds"])


def require_firm_admin(current_user: User = Depends(require_admin)) -> User:
    """H-352 P3-8: NAV-Historien sind Firmendaten. Nur der Firmen-Admin (Rolle
    ``admin``) handelt, im Mandanten seiner Anmeldung. Die Plattformrolle
    ``super_admin`` ist gesperrt: im Mehrfirmenbetrieb liesse ``require_admin``
    sie zu, sie haette aber keinen ausdruecklich gewaehlten Mandanten."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail=nav.message("NAV_FIRM_ADMIN_ONLY"))
    return current_user

_CALENDAR_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["calendar", "reference", "valid_from"],
    "properties": {
        "calendar": {"type": "string", "description": "Handelsplatz (XNYS, XSWX, XLON, XETR) oder "
                     "NAV-CAL:CALENDAR_DAYS bzw. NAV-CAL:<MIC>+DEC31"},
        "reference": {"type": "string", "maxLength": nav.MAX_REFERENCE_LENGTH,
                      "description": "Fundstelle im Fondsvertrag oder Prospekt"},
        "valid_from": {"type": "string", "format": "date"},
    },
}
_ROW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["date", "nav"],
    "properties": {
        "date": {"type": "string", "format": "date", "description": "Bewertungstag JJJJ-MM-TT"},
        "nav": {"type": ["string", "number"], "description": "Dezimal mit Punkt, höchstens 6 Nachkommastellen"},
        "distribution": {"type": ["string", "number", "null"], "description": "Ausschüttung je Anteil (nur PR)"},
        "ex_date": {"type": ["string", "null"], "format": "date",
                    "description": "Ex-Tag der Ausschüttung; leer = Bewertungstag"},
        "jump_reason": {"type": ["string", "null"], "maxLength": nav.MAX_REASON_LENGTH,
                        "description": "Begründung einer Bewegung über der Plausibilitätsschranke"},
    },
}
_METADATA_PROPERTIES = {
    "share_class": {"type": "object", "additionalProperties": False,
                    "properties": {"isin": {"type": ["string", "null"]}, "internal_id": {"type": ["string", "null"]}}},
    "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
    "nav_frequency": {"type": "string", "enum": list(nav.NAV_FREQUENCIES)},
    "return_basis": {"type": "string", "enum": list(nav.NAV_RETURN_BASES)},
    "source": {"type": "string", "maxLength": nav.MAX_SOURCE_LENGTH},
    "distributions_complete": {"type": ["boolean", "null"],
                               "description": "Nur Basis PR: Ausschüttungen im Zeitraum vollständig erfasst (ja/nein). "
                                              "Pflicht, sobald die Reihe Ausschüttungen enthält; ohne «ja» keine "
                                              "Gesamtrendite."},
    "valuation_calendars": {"type": "array", "minItems": 1, "items": _CALENDAR_SCHEMA},
    "mode": {"type": "string", "enum": ["auto", "replace"], "default": "auto"},
}
_METADATA_REQUIRED = ["share_class", "currency", "nav_frequency", "return_basis", "source", "valuation_calendars"]
_BATCH_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": _METADATA_REQUIRED + ["rows"],
    "properties": {**_METADATA_PROPERTIES,
                   "rows": {"type": "array", "minItems": 1, "maxItems": nav.MAX_ROWS, "items": _ROW_SCHEMA}},
}
_JSON_BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": _BATCH_SCHEMA}}}}
_CSV_BODY = {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
    "type": "object", "required": ["metadata", "file"],
    "properties": {"metadata": {"type": "string", "description": "JSON-Objekt mit den Angaben (ohne rows)",
                                "contentMediaType": "application/json"},
                   "file": {"type": "string", "format": "binary",
                            "description": "CSV nach Vorlage: date;nav;distribution;ex_date;jump_reason"}}}}}}}
_IDEMPOTENCY = {"parameters": [{"name": "Idempotency-Key", "in": "header", "required": True,
                                "schema": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,128}$"}}]}


def _tenant(user: User) -> str:
    return _resolve_tenant_id_for_user(user)


def _too_large() -> DomainError:
    return DomainError(ReasonCode.NAV_PAYLOAD_TOO_LARGE,
                       nav.message("NAV_PAYLOAD_TOO_LARGE", max_bytes=nav.MAX_PAYLOAD_BYTES), http_status=413)


async def _bounded_body(request: Request, limit: int) -> bytes:
    """Body hoechstens ``limit`` Bytes: Content-Length vorab, sonst beim Lesen
    abbrechen -- ein uebergrosser Auftrag landet nie ganz im Speicher."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        raise _too_large()
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _too_large()
        chunks.append(chunk)
    return b"".join(chunks)


async def _json_batch(request: Request) -> tuple[nav.ParsedBatch, bytes]:
    raw = await _bounded_body(request, nav.MAX_PAYLOAD_BYTES)
    return nav.parse_batch(nav.loads_json(raw)), raw


async def _csv_batch(request: Request) -> tuple[nav.ParsedBatch, bytes]:
    # Multipart nur mit angegebener Laenge (Grenze vor dem Einlesen).
    declared = request.headers.get("content-length")
    if declared is None or not declared.isdigit() or int(declared) > nav.MAX_PAYLOAD_BYTES + 65_536:
        raise _too_large()
    form = await request.form()
    metadata, upload = form.get("metadata"), form.get("file")
    if not isinstance(metadata, str) or upload is None or isinstance(upload, str):
        raise DomainError(ReasonCode.NAV_BODY_INVALID,
                          nav.message("NAV_BODY_INVALID", detail="Felder metadata (JSON) und file (CSV) angeben."),
                          http_status=422)
    data = await upload.read(nav.MAX_PAYLOAD_BYTES + 1)
    if len(data) > nav.MAX_PAYLOAD_BYTES:
        raise _too_large()
    meta = nav.loads_json(metadata.encode("utf-8"))
    raw = b"metadata\x00" + metadata.encode("utf-8") + b"\x00file\x00" + data
    return nav.parse_csv_batch(meta, data), raw


def _dry_run(db: Session, user: User, batch: nav.ParsedBatch) -> dict:
    return nav.plan_import(db, _tenant(user), batch).report()


@router.get("/template.csv", summary="CSV-Vorlage (Kopfzeile)")
def template(user: User = Depends(require_firm_admin)) -> Response:
    return Response(nav.template_csv(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="nav-vorlage.csv"'})


@router.get("/terms", summary="Bezeichnungen der Auswahlfelder (eine Quelle: customer_terms)")
def terms(user: User = Depends(require_firm_admin)) -> dict:
    """A1184b P2-B: Die Maske fuehrt keine eigenen Kundentexte; Basis, Angabe
    «Ausschuettungen vollstaendig» und Rhythmus kommen von hier."""
    return {
        "return_bases": [[k, NAV_BASIS_LABELS[k]] for k in ("PR", "TR")],
        "distributions_complete_label": NAV_COMPLETE_FIELD_LABEL,
        "distributions_complete": [[v, t] for v, t in NAV_COMPLETE_OPTIONS],
        "frequencies": [[k, NAV_FREQUENCY_LABELS[k]] for k in ("daily", "weekly", "monthly", "quarterly")],
        # Codex H-356: Reihenliste der Maske (Basis und Gesamtrendite) aus derselben Quelle.
        "return_basis_labels": dict(NAV_BASIS_LABELS),
        # A1184c-04: je Grund (``total_return_reason`` der Reihe), derselbe Klartext
        # wie Pruefbericht und Hinweis.
        "total_return_status": nav.total_return_texts(),
        # H-389 (A1210b-07): Bewertungskalender mit dem Klartext aus VENUE_LABELS.
        "calendars": nav.calendar_choices(),
    }


@router.post("/dry-run", summary="Probelauf (JSON): prüfen, nichts schreiben", openapi_extra=_JSON_BODY)
async def dry_run(request: Request, user: User = Depends(require_firm_admin),
                  db: Session = Depends(get_db)) -> dict:
    nav.check_rate_limit(db, user)
    batch, _raw = await _json_batch(request)
    return _dry_run(db, user, batch)


@router.post("/dry-run/csv", summary="Probelauf (CSV): prüfen, nichts schreiben", openapi_extra=_CSV_BODY)
async def dry_run_csv(request: Request, user: User = Depends(require_firm_admin),
                      db: Session = Depends(get_db)) -> dict:
    nav.check_rate_limit(db, user)
    batch, _raw = await _csv_batch(request)
    return _dry_run(db, user, batch)


def _stage(db: Session, user: User, batch: nav.ParsedBatch, raw: bytes, key: str | None) -> Response:
    status, payload, replayed = nav.stage_import(db, user, _tenant(user), batch, idempotency_key=key,
                                                 raw_request=raw)
    try:
        db.commit()
    except IntegrityError as exc:
        # Gleichzeitige Anfrage mit demselben Idempotency-Key: die andere hat
        # gewonnen -> deren Auftrag wiedergeben (oder 409 bei anderem Inhalt).
        # Eine CHECK-Verletzung ist kein Konflikt (zentral 422).
        db.rollback()
        raise_if_check_violation(exc)
        status, payload, replayed = nav.stage_import(db, user, _tenant(user), batch, idempotency_key=key,
                                                     raw_request=raw)
        if not replayed:
            raise
        db.commit()
    return JSONResponse(payload, status_code=status, headers={"Idempotent-Replayed": "true"} if replayed else None)


@router.post("/imports", status_code=201, summary="Einreichen (JSON): Staging und Vier-Augen-Antrag",
             openapi_extra={**_JSON_BODY, **_IDEMPOTENCY})
async def create_import(request: Request, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                                               include_in_schema=False),
                        user: User = Depends(require_firm_admin), db: Session = Depends(get_db)) -> Response:
    nav.check_rate_limit(db, user)
    batch, raw = await _json_batch(request)
    return _stage(db, user, batch, raw, idempotency_key)


@router.post("/imports/csv", status_code=201, summary="Einreichen (CSV): Staging und Vier-Augen-Antrag",
             openapi_extra={**_CSV_BODY, **_IDEMPOTENCY})
async def create_import_csv(request: Request,
                            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                                 include_in_schema=False),
                            user: User = Depends(require_firm_admin), db: Session = Depends(get_db)) -> Response:
    nav.check_rate_limit(db, user)
    batch, raw = await _csv_batch(request)
    return _stage(db, user, batch, raw, idempotency_key)


@router.get("/imports", summary="Importaufträge des Mandanten")
def list_imports(status: str | None = None, user: User = Depends(require_firm_admin),
                 db: Session = Depends(get_db)) -> dict:
    query = db.query(FundNavImportBatch).filter(FundNavImportBatch.tenant_id == _tenant(user))
    items = [nav.batch_out(db, b) for b in
             query.order_by(FundNavImportBatch.submitted_at.desc()).limit(200).all()]
    if status:
        items = [i for i in items if i["status"] == status]
    for item in items:
        item.pop("report", None)
    return {"items": items}


@router.get("/imports/{batch_id}", summary="Importauftrag mit Prüfbericht")
def read_import(batch_id: str, user: User = Depends(require_firm_admin),
                db: Session = Depends(get_db)) -> dict:
    return nav.batch_out(db, nav._batch_for(db, _tenant(user), batch_id))


def _series_out(db: Session, series: FundNavSeries) -> dict:
    # Kennzahlen per Aggregat (nie alle Werte laden).
    count, first, last, distributions = (
        db.query(func.count(FundNavPoint.id), func.min(FundNavPoint.nav_date), func.max(FundNavPoint.nav_date),
                 func.count(FundNavPoint.distribution_micros))
        .filter(FundNavPoint.series_id == series.id, FundNavPoint.tenant_id == series.tenant_id).one())
    return {"id": series.id, "product_id": series.product_id, "version": series.version,
            "state_sha256": series.state_sha256, "points": int(count), "first_date": first, "last_date": last,
            "total_return_admissible": nav.total_return_admissible(series.return_basis, int(distributions or 0),
                                                                 series.distributions_complete),
            "total_return_reason": nav.total_return_reason(series.return_basis, int(distributions or 0),
                                                           series.distributions_complete),
            "updated_at": series.updated_at, "metadata": nav.series_metadata(db, series)}


@router.get("/series", summary="Gespeicherte Reihen des Mandanten")
def list_series(user: User = Depends(require_firm_admin), db: Session = Depends(get_db)) -> dict:
    rows = (db.query(FundNavSeries).filter(FundNavSeries.tenant_id == _tenant(user))
            .order_by(FundNavSeries.updated_at.desc()).limit(500).all())
    return {"items": [_series_out(db, s) for s in rows]}


@router.get("/series/{series_id}", summary="Reihe mit Angaben")
def read_series(series_id: str, user: User = Depends(require_firm_admin),
                db: Session = Depends(get_db)) -> dict:
    return _series_out(db, nav.series_for(db, _tenant(user), series_id))


@router.get("/series/{series_id}/export.csv", summary="Export der Werte (CSV nach Vorlage)")
def export_series(series_id: str, user: User = Depends(require_firm_admin),
                  db: Session = Depends(get_db)) -> Response:
    nav.check_rate_limit(db, user)
    series = nav.series_for(db, _tenant(user), series_id)
    data = nav.export_csv(db, series)
    audit_log(db, user_id=user.id, user_name=user.username, table_name="fund_nav_series", record_id=series.id,
              action="EXPORT", field_name="nav_export", new_value=f"state={series.state_sha256}",
              tenant_id=series.tenant_id)
    db.commit()
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="nav-{series.id}.csv"',
                             "X-Series-State": series.state_sha256})

