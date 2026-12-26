"""FX-Rates-Endpoints — Wechselkurse zu CHF (firmenweit).

Spec: docs/planning/2026-05-17-sprint-9-multi-currency.md Phase 2

H285-10: Kurse aendert ein Admin (Portfolio Management nie, Codex H-287 B9); der Berater
bestaetigt nur einen bestehenden Kurs unveraendert. Mehr als 10 % Abweichung
vom letzten Kurs nur als Vier-Augen-Entscheid (services/currency/fx_rate_change.py).
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, PrivateAttr, ValidationError, field_validator, model_validator
from sqlalchemy.exc import IntegrityError
from core.db_integrity import raise_if_check_violation
from sqlalchemy.orm import Session

from database import get_db
from models.fx_rate import FXRate
from models.users import User
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer FX-Rate-Aenderungen
# (wirken global auf ALLE Tenants).
from services.auth import extract_client_ip as _extract_client_ip
from services.auth import get_current_user, require_advisor_or_platform_scope_for_global_reference_data, require_firm_staff
from services.auth import require_fx_rate_writer_role
from services.currency.fx_rate_change import (
    advisor_change_error,
    apply_fx_rate_plan,
    band_violation,
    clear_advisory_report_cache,
    large_change_error,
    lock_currency,
    reference_rates_e10,
)
from services.currency.fx_rates import (
    DEFAULT_FX_RATES,
    RATE_E10_SCALE,
    FXRateSource,
    is_substitute_source,
    rate_e10,
    row_rate_e10,
)

router = APIRouter(tags=["FX Rates"])
RATE_E10_DIGITS = 10
assert 10 ** RATE_E10_DIGITS == RATE_E10_SCALE


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# S14-01 (Codex H-287): ein JSON-Zahlentoken wird sonst als float gelesen,
# BEVOR die zehn Dezimalen geprueft werden -- ``0.0056780000000000001`` kam als
# 0.005678 an und wurde angenommen. Darum liest dieses Modul den Rohtext selbst
# und behaelt jede Ziffer des Tokens (``Decimal``); geprueft wird der Wert, der
# gesendet wurde, nicht seine naechste Gleitkommazahl.
_EXACT_DECIMAL_TEXT = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"rate must be a finite number (no NaN/Infinity): {token}")


def _loads_exact(raw: bytes | bytearray | str) -> object:
    """JSON lesen, ohne eine Ziffer eines Zahlentokens zu verlieren."""
    return json.loads(raw, parse_float=Decimal, parse_constant=_reject_json_constant)


class _ExactJsonModel(BaseModel):
    """``model_validate_json`` mit erhaltener Originalpraezision der Zahlen."""

    @classmethod
    def model_validate_json(cls, json_data, *, strict=None, context=None):  # type: ignore[override]
        try:
            data = _loads_exact(json_data)
        except (ValueError, RecursionError) as exc:
            raise ValidationError.from_exception_data(cls.__name__, [{
                "type": "value_error", "loc": (), "input": None,
                "ctx": {"error": ValueError(f"Invalid JSON: {exc}")},
            }]) from exc
        return cls.model_validate(data, strict=strict, context=context)


def _exact_rate(value: object) -> Decimal:
    """Der gesendete Kurs als exakte Dezimalzahl. Erlaubt: JSON-Zahl (ueber
    ``_loads_exact`` als ``Decimal``), Ganzzahl, exakter Dezimaltext
    ("0.005678") oder ein Python-``float`` aus internem Aufruf (dessen
    kuerzeste Darstellung)."""
    if isinstance(value, bool):
        raise ValueError("rate must be a number, not a boolean")
    if isinstance(value, Decimal):
        exact = value
    elif isinstance(value, int):
        exact = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("rate must be a finite number (no NaN/Infinity)")
        exact = Decimal(repr(value))
    elif isinstance(value, str):
        text = value.strip()
        if not _EXACT_DECIMAL_TEXT.fullmatch(text):
            raise ValueError("rate must be a number or an exact decimal string")
        exact = Decimal(text)
    else:
        raise ValueError("rate must be a number or an exact decimal string")
    if not exact.is_finite():
        raise ValueError("rate must be a finite number (no NaN/Infinity)")
    return exact


def _exact_rate_e10(exact: Decimal) -> int:
    if exact <= 0:
        raise ValueError("rate must be > 0")
    # 2026-07-25 (Generalaudit, Wave 13): keine Obergrenze -- ein
    # Tippfehler wirkt global auf ALLE Tenants/Mandate (kein tenant_id
    # auf FXRate). Bounds grosszuegig (kein reales Waehrungspaar liegt
    # annaehernd in dieser Groessenordnung).
    if exact > 1000:
        raise ValueError("rate unplausibel hoch (>1000)")
    # Ziffernweise statt ``exact * 10**10``: die Decimal-Arithmetik rundet auf
    # 28 Stellen und wuerde eine 30. Dezimale wieder still verlieren.
    _sign, digits, exponent = exact.as_tuple()
    shift = int(exponent) + RATE_E10_DIGITS
    if shift >= 0:
        return int("".join(map(str, digits))) * 10 ** shift
    kept, dropped = digits[:shift], digits[shift:]
    if any(dropped):
        raise ValueError(
            "rate hat mehr als zehn Dezimalen; das Speicherformat (x10^10) "
            "wuerde still runden"
        )
    return int("".join(map(str, kept)) or "0")


class FXRateEntry(_ExactJsonModel):
    currency: str
    # rate-to-CHF (1 unit currency = rate CHF). Massgebend ist ``rate_e10``
    # (exakt aus dem gesendeten Wert); ``rate`` ist nur dessen float-Ansicht.
    rate: float
    source: Optional[str] = "Manual"
    notes: Optional[str] = None
    # CCX-P3-FX (N-909-11): ausdrueckliche Bestaetigung "Kurs geprueft" je
    # Zeile. Noetig, um einen unveraenderten Kurs neu zu beobachten (Frist)
    # oder einen Kurs anzunehmen, der exakt dem Ersatzkurs entspricht.
    confirm_current: bool = False
    _rate_e10: int = PrivateAttr(default=0)

    @property
    def rate_e10(self) -> int:
        """Exakter Kurs x10^10, aus dem gesendeten Wert (nie aus dem float)."""
        return self._rate_e10

    @field_validator("confirm_current", mode="before")
    @classmethod
    def _strict_confirm_flag(cls, value: object) -> object:
        if not isinstance(value, bool):
            raise ValueError("confirm_current must be a boolean")
        return value

    # FX-REF-001 (2026-09-04): ``rate: true`` traegt keine Kurs-Semantik;
    # NaN/Infinity und Unlesbares sind eine stabile 422-Domainantwort.
    #
    # K-25b (Kaeuferpruefung H-282): der Kurs wird exakt als Ganzzahl x10^10
    # gespeichert (``fx_rates.rate_e10``). Kein stilles Runden: mehr als zehn
    # Dezimalen sind kein belegter Kurs dieses Speicherformats (422).
    #
    # S14-01: die Pruefung laeuft auf dem gesendeten Wert (mode="wrap", vor
    # jeder float-Koerzion); das Ergebnis haengt als ``rate_e10`` am Eintrag.
    @model_validator(mode="wrap")
    @classmethod
    def _bind_exact_rate(cls, data: object, handler) -> "FXRateEntry":
        if isinstance(data, FXRateEntry):
            return data
        if not isinstance(data, dict) or "rate" not in data:
            return handler(data)  # Standardfehler (Feld fehlt / kein Objekt)
        scaled = _exact_rate_e10(_exact_rate(data["rate"]))
        entry = handler({**data, "rate": scaled / RATE_E10_SCALE})
        entry._rate_e10 = scaled
        if entry.currency.upper().strip() == "CHF" and scaled != RATE_E10_SCALE:
            raise ValueError("CHF rate must be exactly 1.0 (base currency)")
        return entry


class FXRatesPayload(_ExactJsonModel):
    rates: list[FXRateEntry]

    # FX-REF-001: doppelte Waehrungen im selben Batch duerfen nicht still
    # zwei aufeinanderfolgende Rollover-Zyklen in derselben Transaktion
    # ausloesen. Diese Payload-Validierung laeuft VOR dem Endpoint-Body,
    # sodass ein Fehler alle alten Current-Zeilen unveraendert laesst
    # (kanonischer Fix-Vertrag Punkt 3: vollstaendige Batch-Prevalidation
    # vor jeder Mutation).
    @model_validator(mode="after")
    def _reject_duplicate_currencies(self) -> "FXRatesPayload":
        seen: set[str] = set()
        for entry in self.rates:
            ccy = entry.currency.upper().strip()
            if ccy in seen:
                raise ValueError(f"Duplicate currency '{ccy}' in batch")
            seen.add(ccy)
        return self


class FXRateResponse(BaseModel):
    currency: str
    rate: float
    source: str
    valid_from: str
    updated_at: str


@router.get("/fx-rates/current", response_model=list[FXRateResponse])
def list_current_fx_rates(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_firm_staff),  # H-212: Laufzeitdaten nur fuer Firmenpersonal
):
    """Listet alle aktuellen FX-Rates: DB-gepflegte Kurse (is_current=1) je
    Waehrung, ergaenzt um Default-Kurse fuer jede Waehrung, die (noch) keine
    DB-Zeile hat.

    FX-CURRENT-LIST-DEFAULT-DROP-001 (Kontrollrunde 2026-09-24): vorher war
    dies ein reines Entweder-Oder -- sobald AUCH NUR EINE Waehrung eine
    DB-Zeile hatte, verschwanden alle uebrigen (noch nie manuell gepflegten)
    Default-Waehrungen komplett aus der Liste, obwohl fuer sie weiterhin ein
    gueltiger Default-Kurs existiert (und in der tatsaechlichen Konvertierung,
    FXRateSource.from_db_for_model, bereits korrekt als Fallback verwendet
    wird -- nur diese Listen-Ansicht war inkonsistent). Live reproduziert:
    nach dem Setzen NUR einer einzelnen Waehrung zeigte das Beratertool
    fuer alle anderen 12 Default-Waehrungen keinen Kurs mehr an."""
    rows = (
        db.query(FXRate)
        .filter(FXRate.is_current == 1, FXRate.valid_until.is_(None))
        .all()
    )
    now = _now_iso()
    by_currency: dict[str, FXRateResponse] = {
        ccy: FXRateResponse(
            currency=ccy, rate=rate, source="Default",
            valid_from=now, updated_at=now,
        )
        for ccy, rate in DEFAULT_FX_RATES.items()
    }
    for r in rows:
        ccy = str(r.currency)
        value_e10 = row_rate_e10(r)
        if value_e10 is None:
            # K-25b: widerspruechliche/ungueltige Zeile ist kein Kurs -- die
            # Liste zeigt dann den Ersatzkurs (nicht belegt), nie eine Zahl,
            # mit der nicht gerechnet wird.
            continue
        by_currency[ccy] = FXRateResponse(
            currency=ccy,
            rate=value_e10 / RATE_E10_SCALE,
            source=str(r.source or "Manual"),
            valid_from=str(r.valid_from),
            updated_at=str(r.updated_at),
        )
    return [by_currency[ccy] for ccy in sorted(by_currency)]


def _sanitized_validation_detail(exc: ValidationError) -> list[dict]:
    """Build a JSON-safe 422 detail from a pydantic ValidationError.

    FX-REF-001: FastAPI's default request-body validation normally lets
    ``payload: FXRatesPayload`` be parsed and validated automatically, and
    turns a ``ValidationError`` into a 422 via its own generic handler. That
    generic handler echoes the raw offending value back in each error's
    ``input`` field. When the offending value is a non-finite float
    (``rate: NaN`` / ``rate: Infinity`` in the request JSON -- pydantic's
    JSON parser accepts these non-standard tokens the same way Python's
    ``json.loads`` does), Starlette's ``JSONResponse`` renders with
    ``allow_nan=False`` and crashes with an unrelated HTTP 500 while trying
    to serialize the *error response itself* -- reproducing exactly the
    "NaN reaches quantization and answers 500" symptom the audit describes,
    just one layer up. This endpoint therefore parses/validates the body
    itself and returns a minimal, always-JSON-safe detail (loc/msg/type
    only, never the raw offending value) instead of relying on FastAPI's
    generic handler for this one route.
    """
    return [
        {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "Invalid value")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]


# Codex H-287 (B9): Portfolio Management aendert keine Wechselkurse.
@router.put("/fx-rates", response_model=list[FXRateResponse], dependencies=[Depends(require_fx_rate_writer_role)])
async def upsert_fx_rates(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor_or_platform_scope_for_global_reference_data),
):
    """Upsert mehrere FX-Rates. Alte is_current=1 Werte werden auf
    is_current=0 + valid_until=now gesetzt (Versionierung)."""
    # H285-10: einen Kurs aendern darf der Berater nicht (nur unveraendert als
    # geprueft bestaetigen); mehr als 10 % Abweichung von der aktuellen Zeile
    # oder einem belegten Kurs der letzten 30 Tage nur als
    # Vier-Augen-Entscheid ``fx_rate_change`` (services/currency/fx_rate_change.py).
    raw_body = await request.body()
    try:
        payload = FXRatesPayload.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=_sanitized_validation_detail(exc)
        ) from exc
    if not payload.rates:
        raise HTTPException(status_code=400, detail="No rates provided")

    now = _now_iso()

    # CCX-P3-FX (N-909-11): ein Kurs gilt nur als belegt, wenn ihn jemand
    # bewusst erfasst oder bestaetigt hat. Pass 1 entscheidet je Zeile und
    # prueft den ganzen Batch, BEVOR irgendetwas geschrieben wird.
    plan: list[tuple] = []
    # Codex H-287 (B6): Waehrungssperre VOR dem Lesen von Vorgaenger und
    # Massstab, in sortierter Reihenfolge (keine gegenseitige Blockade zweier
    # Sammelaufrufe). Sie haelt bis zum Commit; auch der Ersteintrag ist so
    # serialisiert.
    for locked_ccy in sorted({str(e.currency).upper().strip() for e in payload.rates}):
        if len(locked_ccy) == 3:
            lock_currency(db, locked_ccy)
    for entry in payload.rates:
        ccy = entry.currency.upper().strip()
        if len(ccy) != 3:
            raise HTTPException(
                status_code=422, detail=f"Invalid currency '{entry.currency}'"
            )
        source = str(entry.source or "").strip() or "Manual"
        substitute = is_substitute_source(source)
        scaled = entry.rate_e10  # K-25b/S14-01: exakt x10^10 aus dem gesendeten Wert
        # 2026-07-25 (Generalaudit, Wave 13): with_for_update() -- zwei nahezu
        # gleichzeitige Upserts fuer dieselbe Waehrung duerfen keine zwei
        # is_current=1-Zeilen erzeugen.
        old_rows = db.query(FXRate).filter(
            FXRate.currency == ccy,
            FXRate.is_current == 1,
        ).populate_existing().with_for_update().all()
        current = old_rows[0] if len(old_rows) == 1 else None
        unchanged = (
            current is not None
            and row_rate_e10(current) == scaled
            and str(current.source or "").strip().casefold() == source.casefold()
        )
        # H285-10 (Auflage 15.12.): der Berater darf nur bestaetigen -- gleicher
        # Wert UND gleiche Quelle; jede Abweichung (auch nur die Quelle, z. B.
        # ein belegter Kurs als "Default") ist eine Aenderung. Die
        # Rollenpruefung steht vor jeder fachlichen Pruefung.
        if not unchanged and current_user.role == "advisor":
            raise advisor_change_error(ccy)
        if entry.confirm_current and substitute:
            raise HTTPException(status_code=422, detail=(
                f"{ccy}: ein Ersatzkurs (Quelle Default) kann nicht als geprueft "
                "bestaetigt werden."
            ))
        if unchanged and not entry.confirm_current:
            continue  # No-op: kein neuer Beobachtungszeitpunkt ohne Bestaetigung
        # H285-10: gleicher Wert wie die aktuelle Zeile = Bestaetigung, sonst
        # eine Kursaenderung (auch der erste belegte Kurs statt Ersatzkurs).
        value_unchanged = current is not None and row_rate_e10(current) == scaled
        if unchanged and current_user.role == "advisor":
            source = str(current.source)  # Bestaetigung schreibt die Quelle zeichengleich fort
        default_rate = DEFAULT_FX_RATES.get(ccy)
        if (
            ccy != "CHF" and not substitute and not entry.confirm_current and default_rate is not None
            and rate_e10(default_rate, ccy) == scaled
        ):
            raise HTTPException(status_code=422, detail=(
                f"{ccy}: der Kurs entspricht exakt dem Ersatzkurs. Er wird nur "
                "mit ausdruecklicher Bestaetigung 'Kurs geprueft' "
                "(confirm_current) als belegt angenommen."
            ))
        if not value_unchanged:
            # Massstab: aktuelle Zeile und alle belegten Kurse der letzten
            # 30 Tage (keine Umgehung in Schritten von je <= 10 %).
            violated = band_violation(reference_rates_e10(db, ccy, now), scaled)
            if violated is not None:
                raise large_change_error(
                    ccy, violated, scaled, current=row_rate_e10(current) if current is not None else None)
        plan.append((ccy, source, scaled, entry.notes, entry.confirm_current, old_rows, unchanged))

    apply_fx_rate_plan(
        db, plan, user_id=current_user.id, user_name=current_user.full_name,
        ip_address=_extract_client_ip(request), now=now,
    )

    # FX-REF-001: ``ux_fx_rate_one_current`` (models/fx_rate.py) macht das
    # "hoechstens eine Current-Zeile pro Waehrung"-Invariant jetzt DB-seitig
    # atomar. with_for_update() oben schuetzt den haeufigen Fall (bestehende
    # Zeile wird gesperrt), deckt aber nicht zwei echte parallele
    # Erstwrites fuer eine Waehrung ohne existierende Current-Zeile ab --
    # dort gibt es fuer FOR UPDATE nichts zu sperren. Der Unique-Index faengt
    # genau diesen Fall beim Commit; der Verlierer bekommt einen stabilen
    # 409 statt eines rohen 500 oder zweier effektiver Current-Zeilen.
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail=(
                "Concurrent FX-rate update detected for one of the "
                "requested currencies; please retry."
            ),
        )
    # CCX-P3-FX (N-909-05): Kurse sind global; jeder gecachte Bericht traegt
    # eine FX-Basis -> nach einem Kurswechsel alle Berichte neu berechnen.
    clear_advisory_report_cache()
    return list_current_fx_rates(db=db, current_user=current_user)
