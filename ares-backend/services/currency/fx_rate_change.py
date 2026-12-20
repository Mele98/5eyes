"""H285-10: Aenderung firmenweiter Wechselkurse -- wer, wie weit, mit wem.

Ein Kurs in ``fx_rates`` wirkt auf alle Kunden (kein ``tenant_id``). Im Audit
H285-10 setzte ein einzelner Berater USD 0.88 -> 0.44 (HTTP 200); das
Beratungsvermoegen eines Kunden fiel dadurch um CHF 88'000 und alle
Strategien mit USD wurden veraltet.

Regeln (``PUT /fx-rates``):

* Einen Kurs **aendern** (neuer Wert, erster belegter Kurs anstelle des
  Ersatzkurses) darf nur der Firmen-Admin (Mehrfirmenbetrieb: der
  Plattformbetrieb). Dem Portfolio Management bleiben Wechselkurse in jeder
  Betriebsart gesperrt (Codex H-287 B9: strengere Matrix der Masterliste bis
  zum schriftlichen Owner-Entscheid; ``require_fx_rate_writer_role``). Ein Berater darf einen
  bestehenden Kurs nur mit unveraendertem Wert UND unveraenderter Quelle als
  geprueft bestaetigen (Frist erneuern, K2 E2E-04), sonst
  ``FX_RATE_CHANGE_ADMIN_ONLY`` (403).
* Weicht der neue Kurs um mehr als ``FX_PLAUSIBILITY_BAND_BPS`` (10 %) von
  IRGENDEINEM Massstab ab, ist er nur als Vier-Augen-Entscheid
  ``fx_rate_change`` (services.dual_control) moeglich: Antrag eines Admins,
  Freigabe durch einen zweiten. Der direkte Aufruf antwortet
  ``FX_RATE_DUAL_CONTROL_REQUIRED`` (409). Massstab sind die aktuelle Zeile
  und alle belegten Kurse der Waehrung, die in den letzten
  ``FX_REFERENCE_WINDOW_DAYS`` (30) Tagen gegolten haben -- so laesst sich
  die Grenze nicht in Schritten von je hoechstens 10 % umgehen (Auflage der
  unabhaengigen Abnahme 15.12.2026). Ohne Zeile gibt es keinen Massstab.
* Die Aktion ``fx_rate_change`` hat einen eingebauten Standard (Rolle
  ``admin``, Antrag 24 h gueltig), wenn die Installationsregel
  ``governance.dual_control_policy`` sie nicht nennt; alle anderen
  Vier-Augen-Aktionen bleiben ohne Regel gesperrt. Die Selbstfreigabe bleibt
  gesperrt: eine Firma mit nur einem Admin-Konto braucht fuer Spruenge ueber
  10 % ein zweites Admin-Konto einer zweiten Person.
* Jede Aenderung bleibt im zentralen Audit-Log mit altem und neuem Wert und
  der handelnden Person; beim Vier-Augen-Entscheid mit Antrag-ID und
  antragstellender Person.

* Waehrungssperre (Codex H-287, B6): jede Aenderung liest ihren Vorgaenger
  und ihre Massstaebe erst NACH ``lock_currency`` und schreibt unter
  derselben Sperre; die Freigabe eines Antrags vergleicht den gesperrten
  Vorgaenger erneut mit dem Kurs zum Antragszeitpunkt. Niemand aendert oder
  genehmigt auf einem ueberholten Bezugsstand -- auch nicht beim Ersteintrag,
  wo es noch keine Zeile fuer ``FOR UPDATE`` gibt.

Im Mehrfirmenbetrieb (strikte Mandantentrennung) pflegt der Plattformbetrieb
die globalen Kurse; der Vier-Augen-Entscheid ist
mandantengebunden (Firmen-Admins) und deshalb dort fuer globale Kurse
gesperrt -- eine grosse Aenderung ist im Mehrfirmenbetrieb so nicht moeglich
(offener Owner-Entscheid, siehe PR H285-10).
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta, datetime, timezone

from sqlalchemy import or_, text
from sqlalchemy.orm import Session

from config import settings
from core.reason_codes import DomainError, ReasonCode
from database import new_uuid
from models.fx_rate import FXRate
from models.users import User
from services import dual_control
from services.advisory_report_cache import clear_all as clear_advisory_report_cache
from services.audit import log
from services.auth import _effective_strict_tenant_isolation
from services.currency.fx_rates import (
    LEGACY_RATE_STEP,
    MAX_RATE_E10,
    canonical_rate_fields,
    is_substitute_source,
    legacy_rate_x10000,
    rate_e10,
    rate_e10_text,
    row_rate_e10,
)
from services.tenant_context import grant_global_reference_write

# Plausibilitaetsgrenze in Basispunkten (1000 = 10 %) relativ zum letzten Kurs.
FX_PLAUSIBILITY_BAND_BPS = 1000
# Massstab-Fenster: alle belegten Kurse, die in den letzten 30 Tagen galten.
FX_REFERENCE_WINDOW_DAYS = 30
FX_RATE_CHANGE_ACTION = "fx_rate_change"
# Eingebauter Standard der Vier-Augen-Regel fuer diese eine Aktion, falls die
# Installationsregel sie nicht nennt (Owner-Entscheid 15.12.2026).
FX_RATE_CHANGE_DEFAULT_ROLES = frozenset({"admin"})
FX_RATE_CHANGE_DEFAULT_TTL_SECONDS = 24 * 3600
SECOND_ADMIN_HINT = (
    "Die eigene Freigabe ist gesperrt. Gibt es in Ihrer Firma nur ein Admin-Konto, legen Sie zuerst unter "
    "Administration › Benutzer & Zugriff › Neuer Benutzer ein zweites Admin-Konto für eine zweite Person an."
)
_CURRENCY = re.compile(r"[A-Z]{3}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _fmt(scaled: int | None) -> str:
    # K-25b: alle Kurse hier sind exakte Ganzzahlen x10^10 (mind. vier Dezimalen im Text).
    return "–" if scaled is None else rate_e10_text(scaled)


def reference_rates_e10(db: Session, currency: str, now: str) -> list[int]:
    """Massstaebe der Plausibilitaetsgrenze (exakt x10^10, K-25b), aktueller Kurs zuerst.

    * die aktuelle(n) DB-Zeile(n) der Waehrung (wie bisher, jede Quelle);
    * dazu alle BELEGTEN frueheren Kurse, die in den letzten
      ``FX_REFERENCE_WINDOW_DAYS`` Tagen noch galten (``valid_until`` im
      Fenster). Eine fruehere Zeile mit Ersatzquelle ist kein belegter Kurs
      und kein Massstab (N-909-01), ebenso wenig der Ersatzkurs ohne Zeile.

    Ohne Kurs im Fenster bleibt damit die aktuelle Zeile der Massstab; ohne
    Zeile gibt es keinen (der erste belegte Kurs wird nur von einem Admin
    erfasst und auditiert). Das Fenster rechnet tagesgenau (ganzer erster
    Tag zaehlt mit).

    Ein freigegebener Vier-Augen-Entscheid ``fx_rate_change`` setzt den
    Massstab neu: Kurse, die er abgeloest hat (``valid_until`` <= Zeitpunkt
    der Freigabe), zaehlen nicht mehr -- zwei Personen haben das neue Niveau
    bestaetigt. Sonst braeuchte nach einer freigegebenen Korrektur (z. B.
    Tippfehler 8.8 statt 0.88) jede weitere Aenderung 30 Tage lang erneut
    einen Vier-Augen-Entscheid."""
    cutoff_day = (date.fromisoformat(str(now)[:10]) - timedelta(days=FX_REFERENCE_WINDOW_DAYS)).isoformat()
    reset_at = dual_control.latest_approved_at(db, FX_RATE_CHANGE_ACTION, _subject_ref(currency))
    rows = (db.query(FXRate)
            .filter(FXRate.currency == currency,
                    or_(FXRate.is_current == 1, FXRate.valid_until.is_(None), FXRate.valid_until >= cutoff_day))
            .order_by(FXRate.is_current.desc(), FXRate.valid_from.desc()).all())
    references: list[int] = []
    for row in rows:
        if not row.is_current and (is_substitute_source(row.source)
                                   or (reset_at and row.valid_until and str(row.valid_until) <= str(reset_at))):
            continue
        value = row_rate_e10(row)  # K-25b: der eine Leser; ungueltige Zeile = kein Massstab
        if value and value not in references:
            references.append(value)
    return references


def lock_currency(db: Session, currency: str) -> None:
    """Bestaendige Sperre je Waehrung bis zum Ende der Transaktion.

    Zwischen dem Lesen des Vorgaengers (Massstab, Antragsbindung) und dem
    Schreiben darf kein zweiter Schreiber dieselbe Waehrung aendern. Eine
    Zeilensperre (``FOR UPDATE``) reicht dafuer nicht: beim Ersteintrag gibt
    es keine Zeile, und unter PostgreSQL sieht ein Wartender nach der Freigabe
    der Zeilensperre die inzwischen abgeloeste Zeile nicht mehr als aktuell
    (leeres Ergebnis = vermeintlicher Ersteintrag ohne Massstab).

    * PostgreSQL: ``pg_advisory_xact_lock`` auf den Schluessel der Waehrung;
      die naechste Anweisung liest den dann festgeschriebenen Stand.
    * SQLite: eine Schreibanweisung ohne Treffer eroeffnet die
      Schreibtransaktion der Datenbank (ein Schreiber je Datei); ein zweiter
      Schreiber wartet (busy_timeout) und liest danach den neuen Stand.

    Mehrere Waehrungen immer in sortierter Reihenfolge sperren."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": _subject_ref(currency)})
    else:
        db.execute(text("UPDATE fx_rates SET updated_at = updated_at WHERE 1 = 0"))


def _state_changed(currency: str) -> DomainError:
    return DomainError(
        ReasonCode.DUAL_CONTROL_STATE_CHANGED,
        f"{currency}: Der Kurs hat sich seit dem Antrag geändert. Der Antrag passt nicht mehr zum "
        "aktuellen Stand; bitte neu beantragen.", http_status=409, extra={"currency": currency})


def _subject_ref(currency: str) -> str:
    return f"fx_rate:{currency}"


def exceeds_band(reference: int | None, scaled: int) -> bool:
    """Mehr als ``FX_PLAUSIBILITY_BAND_BPS`` Abweichung (exakt, ganzzahlig)."""
    if not reference:
        return False
    return abs(int(scaled) - int(reference)) * 10_000 > FX_PLAUSIBILITY_BAND_BPS * int(reference)


def band_violation(references: list[int], scaled: int) -> int | None:
    """Der Massstab mit der groessten Abweichung ueber der Grenze, sonst None."""
    over = [ref for ref in references if exceeds_band(ref, scaled)]
    if not over:
        return None
    return max(over, key=lambda ref: abs(int(scaled) - ref) / ref)


def deviation_percent_text(reference: int, scaled: int) -> str:
    return f"{abs(int(scaled) - int(reference)) * 100 / int(reference):.1f}".replace(".", ",")


def advisor_change_error(currency: str) -> DomainError:
    return DomainError(
        ReasonCode.FX_RATE_CHANGE_ADMIN_ONLY,
        f"{currency}: Wechselkurse wirken firmenweit auf alle Kunden und werden nur von einem "
        "Firmen-Admin geändert. Als Beraterin oder Berater können Sie einen bestehenden Kurs nur "
        "unverändert (gleicher Wert, gleiche Quelle) als geprüft bestätigen. Bitte wenden Sie sich an "
        "Ihren Admin.",
        http_status=403, extra={"currency": currency},
    )


def large_change_error(currency: str, reference: int, scaled: int, *, current: int | None = None) -> DomainError:
    """``reference``: der verletzte Massstab; ``current``: der aktuelle Kurs
    (weicht er ab, nennt die Meldung den frueheren Kurs als Massstab)."""
    band = FX_PLAUSIBILITY_BAND_BPS // 100
    measure = (f"vom letzten Kurs {_fmt(reference)}" if current is None or int(current) == int(reference)
               else f"vom belegten Kurs {_fmt(reference)} der letzten {FX_REFERENCE_WINDOW_DAYS} Tage")
    return DomainError(
        ReasonCode.FX_RATE_DUAL_CONTROL_REQUIRED,
        f"{currency}: Der neue Kurs {_fmt(scaled)} weicht um {deviation_percent_text(reference, scaled)} % "
        f"{measure} ab (Plausibilitätsgrenze {band} %). Eine so grosse Änderung "
        "braucht einen Vier-Augen-Entscheid: Administration › Vier-Augen › «Wechselkurs ändern» "
        f"beantragen; ein zweiter Admin gibt frei. {SECOND_ADMIN_HINT}",
        http_status=409,
        extra={"currency": currency, "previous_rate": _fmt(reference), "rate": _fmt(scaled),
               "band_percent": band, "reference_window_days": FX_REFERENCE_WINDOW_DAYS,
               "dual_control_action": FX_RATE_CHANGE_ACTION},
    )


def apply_fx_rate_plan(db: Session, plan, *, user_id: str, user_name: str | None,
                       ip_address: str | None, now: str, via_request: str | None = None) -> set[str]:
    """Schreibt geplante Kurse (Versionierung + zentraler Audit-Log).

    ``plan``: Folge von ``(ccy, source, scaled, notes, confirm_current,
    old_rows, unchanged)``; ``scaled`` ist der exakte Kurs x10^10 (K-25b).
    Committet nicht."""
    affected: set[str] = set()
    for ccy, source, scaled, notes, confirm_current, old_rows, unchanged in plan:
        old_rate_display = None
        for old in old_rows:
            old_e10 = row_rate_e10(old)
            old_rate_display = _fmt(old_e10) if old_e10 is not None else None
            old.is_current = 0
            old.valid_until = now
            old.updated_at = now
        row = FXRate(
            id=new_uuid(), currency=ccy, rate_x10000=legacy_rate_x10000(scaled), rate_e10=scaled,
            valid_from=now, valid_until=None,
            is_current=1, source=source, notes=notes, created_at=now, updated_at=now,
            created_by=str(user_id or ""),
        )
        db.add(row)
        affected.add(ccy)
        # 2026-07-24 (Generalaudit): FX-Rate-Aenderungen wirken global auf
        # ALLE Tenants (kein tenant_id auf FXRate) -> zentraler AuditLog.
        # CCX-P3-FX (N-909-11): eine Bestaetigung ohne Kursaenderung ist ein
        # eigener, auditierter Vorgang (APPROVE), keine stille Neubeobachtung.
        confirmed_only = unchanged and confirm_current
        new_value = (f"{_fmt(scaled)} geprueft ({source}, {now[:10]})" if confirm_current else _fmt(scaled))
        if via_request:
            new_value += f" (Vier-Augen {via_request})"
        log(
            db, user_id=user_id, user_name=user_name, table_name="fx_rates", record_id=row.id,
            action="APPROVE" if confirmed_only else "UPSERT", field_name=ccy,
            old_value=old_rate_display, new_value=new_value, ip_address=ip_address,
        )
    return affected


# --- Vier-Augen-Aktion ``fx_rate_change`` -------------------------------------------

def _refuse_in_multi_firm() -> None:
    if _effective_strict_tenant_isolation(settings):
        raise DomainError(
            ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE,
            "Im Mehrfirmenbetrieb pflegt der Plattformbetrieb die globalen "
            "Wechselkurse; ein Vier-Augen-Entscheid einer Firma ist dafür nicht zulässig.",
            http_status=403,
        )


def _invalid(message: str) -> DomainError:
    return DomainError(ReasonCode.API_BODY_INVALID, message, http_status=422)


def _parse_rate(value: object, currency: str) -> int:
    if isinstance(value, bool):
        raise _invalid("rate muss eine Zahl sein.")
    try:
        number = float(value)  # Zahl oder Zahl als Text aus der Maske
    except (TypeError, ValueError):
        raise _invalid("rate muss eine Zahl sein.") from None
    if not math.isfinite(number) or number <= 0 or number > 1000:
        raise _invalid("rate muss eine positive Zahl bis 1000 sein.")
    try:
        scaled = rate_e10(number, currency)
    except ValueError:
        raise _invalid("rate hat mehr als zehn Dezimalen.") from None
    if not 1 <= scaled <= MAX_RATE_E10:
        raise _invalid("rate liegt ausserhalb des gültigen Bereichs.")
    return scaled


def _canonical_e10(payload: dict, prefix: str = "") -> int | None:
    """Exakter Kurs x10^10 aus der kanonischen Form (``canonical_rate_fields``):
    ``rate_e10`` ist massgebend und muss zum gerundeten ``rate_x10000`` passen."""
    legacy, precise = payload.get(prefix + "rate_x10000"), payload.get(prefix + "rate_e10")
    if prefix and legacy is None and precise is None:
        return None
    for value in (legacy, precise):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise _invalid("rate liegt ausserhalb des gültigen Bereichs.")
    scaled = precise if precise is not None else (legacy * LEGACY_RATE_STEP if legacy is not None else 0)
    if not 1 <= scaled <= MAX_RATE_E10 or legacy != legacy_rate_x10000(scaled):
        raise _invalid("rate liegt ausserhalb des gültigen Bereichs.")
    return scaled


def _current_rows(db: Session, currency: str, *, row_lock: bool) -> list[FXRate]:
    """Aktuelle Zeile(n) unter der Waehrungssperre, frisch aus der Datenbank.

    ``row_lock``: zusaetzlich ``FOR UPDATE`` (nur beim Schreiben; das reine
    Vorbereiten eines Antrags hat noch kein globales Schreibrecht)."""
    lock_currency(db, currency)
    query = db.query(FXRate).filter(FXRate.currency == currency, FXRate.is_current == 1).populate_existing()
    return (query.with_for_update() if row_lock else query).all()


def _prepare_fx_rate_change(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    _refuse_in_multi_firm()
    # Antrag: {currency, rate, source?, notes?}; bei der Freigabe prueft
    # dual_control die gespeicherte kanonische Form erneut (rate_x10000 und
    # der Kurs zum Antragszeitpunkt previous_rate_x10000; K-25b: ein feinerer
    # Kurs traegt zusaetzlich den exakten Wert rate_e10 / previous_rate_e10).
    canonical_form = "rate_x10000" in params
    allowed = ({"currency", "rate_x10000", "rate_e10", "source", "notes",
                "previous_rate_x10000", "previous_rate_e10"} if canonical_form
               else {"currency", "rate", "source", "notes"})
    if set(params) - allowed:
        raise _invalid("Erwartet: currency, rate, optional source und notes.")
    currency = str(params.get("currency") or "").upper().strip()
    if not _CURRENCY.fullmatch(currency) or currency == "CHF":
        raise _invalid("currency muss ein dreistelliger Währungscode ausser CHF sein.")
    if canonical_form:
        scaled = _canonical_e10(params)
    else:
        scaled = _parse_rate(params.get("rate"), currency)
    source = str(params.get("source") or "").strip() or "Manual"
    if is_substitute_source(source):
        raise _invalid("Ein Ersatzkurs (Quelle Default) ist kein belegter Kurs.")
    notes = params.get("notes")
    notes = None if notes in (None, "") else str(notes).strip()[:500]
    # B6: schon der Antrag und die erneute Pruefung bei der Freigabe lesen
    # unter der Waehrungssperre (bei der Freigabe haelt sie bis zum Schreiben).
    rows = _current_rows(db, currency, row_lock=False)
    if len(rows) > 1:
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          f"{currency}: mehrere aktuelle Kurszeilen.", http_status=409)
    previous = row_rate_e10(rows[0]) if rows else None
    if previous == scaled:
        raise _invalid(f"{currency}: Der Kurs ist unverändert; eine Bestätigung braucht keinen Vier-Augen-Entscheid.")
    canonical = {"currency": currency, **canonical_rate_fields(scaled), "source": source, "notes": notes,
                 "previous_rate_x10000": None if previous is None else legacy_rate_x10000(previous)}
    if previous is not None and previous % LEGACY_RATE_STEP:
        canonical["previous_rate_e10"] = previous
    return _subject_ref(currency), canonical


def _execute_fx_rate_change(db: Session, request, payload: dict) -> dict:
    grant_global_reference_write(db)
    currency = payload["currency"]
    # B6: Vorgaenger NACH Erwerb der Sperre erneut mit dem Kurs zum
    # Antragszeitpunkt vergleichen (auch Ersteintrag: None == keine Zeile) und
    # unter derselben Sperre verbuchen.
    old_rows = _current_rows(db, currency, row_lock=True)
    # Integration #1027 x #1067 (K-25b): exakter Vergleich x10^10, nicht auf vier Dezimalen.
    locked_previous = row_rate_e10(old_rows[0]) if len(old_rows) == 1 else None
    if len(old_rows) > 1 or locked_previous != _canonical_e10(payload, "previous_"):
        raise _state_changed(currency)
    approver = db.query(User).filter(User.id == request.decided_by_user_id).one_or_none()
    scaled = _canonical_e10(payload)
    plan = [(currency, payload["source"], scaled, payload["notes"], False, old_rows, False)]
    apply_fx_rate_plan(
        db, plan, user_id=request.decided_by_user_id,
        user_name=getattr(approver, "full_name", None) or getattr(approver, "username", None),
        # Zeitpunkt der Freigabe: die abgeloeste Zeile endet exakt dort und
        # zaehlt danach nicht mehr als Massstab (reference_rates_e10).
        ip_address=None, now=request.decided_at or _now_iso(),
        via_request=f"{request.id}, beantragt von {request.requested_by_user_id}",
    )
    db.flush()
    # CCX-P3-FX (N-909-05): Kurse sind global -> gecachte Berichte neu berechnen.
    clear_advisory_report_cache()
    return {"currency": currency, "rate": _fmt(scaled),
            "previous_rate": _fmt(_canonical_e10(payload, "previous_"))}


dual_control.register_action(dual_control.ActionSpec(
    name=FX_RATE_CHANGE_ACTION, prepare=_prepare_fx_rate_change, execute=_execute_fx_rate_change,
    default_roles=FX_RATE_CHANGE_DEFAULT_ROLES, default_ttl_seconds=FX_RATE_CHANGE_DEFAULT_TTL_SECONDS,
    same_person_hint=SECOND_ADMIN_HINT))
