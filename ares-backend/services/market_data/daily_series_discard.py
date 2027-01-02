"""H-328 P2-5 (Pruefer A1177): gespeicherte Tagesreihe gezielt verwerfen --
nur als Vier-Augen-Entscheid, mit Audit-Eintrag.

Der Backfill ersetzt eine Tagesreihe nur, wenn der neue Abruf das gespeicherte
Fenster abdeckt (``reload_incomplete``, services/market_data/
asset_class_price_backfill.py). Beginnt ein Altbestand frueher als die heutige
Quelle, bliebe die Reihe sonst dauerhaft gesperrt (Basis unbekannt). Der Weg
dafuer ist bewusst zweistufig und nachvollziehbar:

1. Antrag ``daily_price_series_discard`` eines Admins (``POST
   /admin/dual-control/requests``) mit ``{"asset_class", "source", "reason"}``.
   Der Antrag haelt den Stand der Reihe fest (Zeilen, erster und letzter Tag).
2. Freigabe durch eine zweite Person (``.../approve``): die Reihe wird
   geloescht, wenn sie noch genau diesen Stand hat (sonst
   ``DUAL_CONTROL_STATE_CHANGED``); Audit-Eintrag mit altem Stand, Grund,
   Antrag und beiden Personen.
3. Danach den Backfill normal ausfuehren: die Reihe wird neu angelegt
   («inserted»), mit Herkunft und einheitlichem Bereinigungsstand -- auch
   kuerzer als zuvor.

Standard wie ``fx_rate_change``: Rolle ``admin``, Antrag 24 h gueltig, wenn die
Instituts-Regel die Aktion nicht nennt; Selbstfreigabe gesperrt. Tageskurse sind
globale Referenzdaten: im Mehrfirmenbetrieb ist der Entscheid einer Firma nicht
zulaessig (wie bei Wechselkursen).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError, ReasonCode
from models.snapshots import AssetClassPriceHistory
from services import dual_control
from services.audit import log as audit_log
from services.auth import _effective_strict_tenant_isolation
from services.tenant_context import grant_global_reference_write

DAILY_SERIES_DISCARD_ACTION = "daily_price_series_discard"
_ASSET_CLASSES = frozenset({"Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet"})


def _invalid(message: str) -> DomainError:
    return DomainError(ReasonCode.API_BODY_INVALID, message, http_status=422)


def _series_rows(db: Session, asset_class: str, source: str) -> list[AssetClassPriceHistory]:
    return (db.query(AssetClassPriceHistory)
            .filter(AssetClassPriceHistory.asset_class == asset_class,
                    AssetClassPriceHistory.source == source,
                    AssetClassPriceHistory.sub_asset_class.is_(None))
            .order_by(AssetClassPriceHistory.price_date)
            .all())


def _state(rows: list[AssetClassPriceHistory]) -> dict:
    return {"rows": len(rows), "first": rows[0].price_date if rows else None,
            "last": rows[-1].price_date if rows else None}


def _prepare(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    if _effective_strict_tenant_isolation(settings):
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE,
                          "Im Mehrfirmenbetrieb pflegt der Plattformbetrieb die globalen Tageskurse; ein "
                          "Vier-Augen-Entscheid einer Firma ist dafür nicht zulässig.", http_status=403)
    if set(params) - {"asset_class", "source", "reason", "rows", "first", "last"}:
        raise _invalid("Erwartet: asset_class, source und reason.")
    asset_class = str(params.get("asset_class") or "").strip()
    source = str(params.get("source") or "").strip()
    reason = str(params.get("reason") or "").strip()[:500]
    if asset_class not in _ASSET_CLASSES:
        raise _invalid(f"asset_class muss eine von {sorted(_ASSET_CLASSES)} sein.")
    if not source:
        raise _invalid("source (Quelle der Tagesreihe, z. B. «backfill:<Symbol>») fehlt.")
    if not reason:
        raise _invalid("reason (Begründung für das Verwerfen) fehlt.")
    state = _state(_series_rows(db, asset_class, source))
    if not state["rows"]:
        raise _invalid(f"Keine gespeicherte Tagesreihe {asset_class} aus {source}.")
    if any(k in params for k in ("rows", "first", "last")) and any(
            params.get(k) != state[k] for k in ("rows", "first", "last")):
        # Freigabe: der Stand zum Antragszeitpunkt muss noch gelten.
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          f"Die Tagesreihe {asset_class} ({source}) hat sich seit dem Antrag geändert.",
                          http_status=409)
    return f"daily-series:{asset_class}|{source}", {"asset_class": asset_class, "source": source,
                                                    "reason": reason, **state}


def _execute(db: Session, request, payload: dict) -> dict:
    grant_global_reference_write(db)
    rows = _series_rows(db, payload["asset_class"], payload["source"])
    state = _state(rows)
    if any(payload.get(k) != state[k] for k in ("rows", "first", "last")):
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          f"Die Tagesreihe {payload['asset_class']} ({payload['source']}) hat sich seit dem "
                          "Antrag geändert.", http_status=409)
    for row in rows:
        db.delete(row)
    audit_log(
        db, user_id=request.decided_by_user_id, user_name=str(request.decided_by_user_id),
        table_name="asset_class_price_history", record_id=f"{payload['asset_class']}|{payload['source']}",
        action="DELETE", field_name="daily_series",
        old_value=f"rows={state['rows']} first={state['first']} last={state['last']}",
        new_value=(f"verworfen (Antrag {request.id}, beantragt von {request.requested_by_user_id}); "
                   f"Grund: {payload['reason']}"),
    )
    db.flush()
    return {"asset_class": payload["asset_class"], "source": payload["source"], "deleted_rows": state["rows"]}


dual_control.register_action(dual_control.ActionSpec(
    name=DAILY_SERIES_DISCARD_ACTION, prepare=_prepare, execute=_execute,
    default_roles=frozenset({"admin"}), default_ttl_seconds=24 * 3600,
    same_person_hint="Die Freigabe braucht ein zweites Admin-Konto einer zweiten Person."))
