import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from database import new_uuid
from models.allocation import TargetAllocation
from models.mandates import Mandate
from models.profiling import RiskAssessment, current_investment_preference
from core import sustainability_preference as _sustainability
from core.band_rule import BAND_ABOVE, BAND_BELOW, band_status
from core.goal_metric_contract import goal_status_display
from models.review import AdvisoryLog, RecommendationPosition, RecommendationRun, ReviewTrigger
from price_updater import summarize_price_quality
from schemas.review import (
    ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES,
    normalize_trigger_frequency,
    trigger_frequency_months,
)
from services.portfolio_engine import (
    StaleAllocationInputError,
    _current_risk_assessment_or_none,
    _current_target_allocation_or_none,
    _build_bucket_response,
    _norm_text,
    _summarize_positions,
    _validate_active_wealth_position_semantics,
    assessment_overridden_after_allocation,
    build_target_payload_from_allocation,
    ensure_runtime_reference_data,
)
from jurisdictions.resolve import resolve_pack
# A1205b: Pruefwert und typisierter 409 aus einer Quelle (Re-Export fuer Aufrufer).
from services.system_review_inputs import (  # noqa: F401 - SystemReviewInputsChanged: Re-Export
    SystemReviewInputsChanged,
    active_wealth_positions,
    system_review_input_version,
    zurich_calendar_day,
)


SYSTEM_TRIGGER_REVIEW = "Jahres-Review (System)"
SYSTEM_TRIGGER_DRIFT = "Bandbreitenverletzung (System)"
SYSTEM_TRIGGER_GOALS = "Zielerreichung gefaehrdet (System)"
# N-888-04 (Dok. 106): Ueberpruefung der Nachhaltigkeitspraeferenz faellig
# (Hauspolitik je Tenant). Nur ausgeloest bei Faelligkeit; nie Sperre.
SYSTEM_TRIGGER_SUSTAINABILITY = "Nachhaltigkeitspraeferenz pruefen (System)"
SYSTEM_TRIGGER_MARKET_DATA = "Marktdaten veraltet (System)"

# P5c Fixrunde 1 / N-933-01 (CTO): Nur "erreichbar" und "knapp" sind eine
# Entwarnung. "nicht erreichbar" und jeder nicht bewertbare Zustand (nicht
# bewertbar, nicht beurteilbar, ausserhalb Horizont, Altbewertung, leer oder
# unbekannt) brauchen Aufmerksamkeit -- Unwissen ist keine Entwarnung.
GOAL_STATUS_ALL_CLEAR = frozenset({"erreichbar", "knapp"})
GOAL_TRIGGER_NOTE = (
    "Mindestens ein Ziel ist laut Zielanalyse nicht erreichbar oder nicht bewertbar."
)
GOAL_TRIGGER_RESOLVED_NOTE = (
    "Systempruefung: alle Ziele laut Zielanalyse bewertbar, keines nicht erreichbar."
)


def goal_attention_items(goal_analysis) -> list[dict]:
    """Ziele mit M-3-Status "nicht_erreichbar" oder nicht bewertbar.
    Leer nur, wenn jedes Ziel laut M-3 erreichbar oder knapp ist."""
    return [
        goal for goal in (goal_analysis or [])
        if str(goal.get("status") or "") not in GOAL_STATUS_ALL_CLEAR
    ]


def _goal_attention_value(goal: dict) -> str:
    label = goal.get("label")
    pct = goal.get("success_probability_pct")
    if str(goal.get("status") or "") == "nicht_erreichbar" and pct is not None:
        return f"{label}: {int(pct)}%"
    word = goal.get("status_label") or goal_status_display(goal.get("status"))["status_label"]
    return f"{label}: {word}"


class ReviewAnchorDataError(ValueError):
    """REVIEW-STATE-001 (Codex-Audit 2026-08-27): wird geworfen, wenn der
    naechste Jahresreview-Termin NICHT verlaesslich bestimmt werden kann
    (fehlendes/ungueltiges Ankerdatum, mehrere gleichrangige Anker). Callers
    (routers/allocation.py, routers/review.py) muessen dies fail-closed auf
    409 mappen -- NIE mehr stillschweigend auf `today` zurueckfallen."""


def _build_current_drift_buckets(
    db: Session,
    mandate: Mandate,
    allocation: TargetAllocation,
) -> list[dict]:
    """Build live bucket weights without recalculating strategy analytics."""
    from services.currency.fx_rates import FXRateSource

    positions = active_wealth_positions(db, mandate.client_id)
    _validate_active_wealth_position_semantics(positions)
    advisory_positions = [
        position
        for position in positions
        if _norm_text(getattr(position, "assignment", None))
        == "Beratungsvermoegen"
    ]
    fx_source = FXRateSource.from_db_strict_for_model(db, tenant_id=getattr(mandate, "tenant_id", None))  # CCX-P3-FX N-909-01
    target_currency = str(
        getattr(mandate, "base_currency", "CHF") or "CHF"
    ).upper().strip()
    summary = _summarize_positions(
        advisory_positions,
        fx_source=fx_source,
        target_currency=target_currency,
    )
    # KN4-B / E2E4-02: Ist und Soll auf derselben Basis -- die Reserve ausserhalb
    # der Strategie (Stand der Berechnung) wird wie im Payload getrennt.
    reserve = max(0, int(getattr(allocation, "external_reserve_at_generation_rappen", 0) or 0))
    return _build_bucket_response(
        allocation,
        summary.amounts_rappen,
        summary.total_rappen,
        target_total_rappen=max(0, int(summary.total_rappen or 0) - reserve),
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def review_today() -> str:
    """Stichtag der Review-Engine: Zuercher Kalendertag der einen Uhr ``_now()``
    (A1205c N3). Vorher ``date.today()`` = Tag des Hosts; das Server-Image
    laeuft in UTC und rechnete zwischen 00:00 und 01:00 (Sommer 02:00) Zuercher
    Zeit mit dem Vortag. Derselbe Helfer wie das Beratungsprotokoll
    (``services.advisory_log_service.zurich_calendar_day``)."""
    return zurich_calendar_day(_now())


def _parse_iso_date(value: str | None) -> date:
    """Strict ISO-date parser.

    REVIEW-STATE-001 (Codex-Audit 2026-08-27): dieser Helper fiel bisher bei
    JEDEM ungueltigen oder fehlenden Wert stillschweigend auf `date.today()`
    zurueck -- ein beschaedigter Review-Anker (oder sogar ein kaputtes
    `mandate.opened_at`) erzeugte dadurch eine plausibel wirkende, aber
    fachlich falsche neue Frist. Wirft jetzt `ReviewAnchorDataError`
    (fail-closed) statt zu raten. Nur die zwei kontrollierten Aufrufer in
    diesem Modul (ein bereits validierter Review-Anker, bzw. `_now()[:10]`
    aus `routers/review.py::resolve_trigger`) rufen dies je auf -- beide
    liefern immer ein echtes Datum.
    """
    raw = str(value or "").strip()[:10]
    if raw:
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    raise ReviewAnchorDataError(f"Ungueltiges oder fehlendes Datum: {value!r}")


def _add_months(value: str | None, months: int) -> str:
    base = _parse_iso_date(value)
    month_index = base.month - 1 + months
    year = base.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return date(year, month, day).isoformat()


def _format_bps(bps: int) -> str:
    return f"{bps / 100:.1f}%"



def band_drifts(drift_source) -> list[dict]:
    """Bandverletzungen fuer den Markt-Trigger. KN3-B Nachtrag 2 (CTO): 0/0 ist
    Obergrenze 0 (core/band_rule.py); nur eine fehlende Bandangabe ist "nicht
    bewertbar" (kein Trigger, aber auch kein "im Band")."""
    drifts = []
    for bucket in drift_source or []:
        # KN4-B / N-917R3-05: fehlendes Ist ist "nicht bewertbar", nie 0 %.
        status = band_status(bucket.get("current_weight_bps"), bucket.get("band_min_bps"), bucket.get("band_max_bps"))
        current_weight = int(bucket.get("current_weight_bps") or 0)
        if status == BAND_BELOW:
            min_weight = int(bucket.get("band_min_bps"))
            drifts.append(
                {
                    "label": bucket.get("asset_class") or "Allokation",
                    "breach_bps": min_weight - current_weight,
                    "detail": f"{bucket.get('asset_class')}: {_format_bps(current_weight)} unter Minimum {_format_bps(min_weight)}",
                }
            )
        elif status == BAND_ABOVE:
            max_weight = int(bucket.get("band_max_bps"))
            drifts.append(
                {
                    "label": bucket.get("asset_class") or "Allokation",
                    "breach_bps": current_weight - max_weight,
                    "detail": f"{bucket.get('asset_class')}: {_format_bps(current_weight)} ueber Maximum {_format_bps(max_weight)}",
                }
            )
    return drifts

def _get_system_trigger(
    db: Session,
    mandate_id: str,
    trigger_type: str,
    trigger_name: str,
) -> ReviewTrigger | None:
    return db.query(ReviewTrigger).filter(
        ReviewTrigger.mandate_id == mandate_id,
        ReviewTrigger.trigger_type == trigger_type,
        ReviewTrigger.trigger_name == trigger_name,
        ReviewTrigger.is_system == 1,
        ReviewTrigger.deleted_at.is_(None),
    ).first()


def _get_or_create_system_trigger(
    db: Session,
    mandate_id: str,
    trigger_type: str,
    trigger_name: str,
    now: str,
) -> ReviewTrigger:
    trigger = _get_system_trigger(db, mandate_id, trigger_type, trigger_name)
    if trigger:
        return trigger
    trigger = ReviewTrigger(
        id=new_uuid(),
        mandate_id=mandate_id,
        trigger_type=trigger_type,
        trigger_name=trigger_name,
        status="Aktiv",
        calendar_exported=0,
        is_system=1,
        created_at=now,
        updated_at=now,
    )
    db.add(trigger)
    db.flush()
    return trigger


def _resolve_system_trigger(
    db: Session,
    mandate_id: str,
    trigger_type: str,
    trigger_name: str,
    now: str,
    note: str,
) -> None:
    trigger = _get_system_trigger(db, mandate_id, trigger_type, trigger_name)
    if not trigger:
        return
    trigger.status = "Erledigt"
    trigger.triggered_value = None
    trigger.triggered_notes = note
    trigger.next_due_at = None if trigger_type != "Zeit" else trigger.next_due_at
    trigger.updated_at = now


def _refresh_sustainability_trigger(db: Session, mandate: Mandate, *, now: str, today) -> None:
    """N-888-04: Ereignis-Trigger, solange die Ueberpruefung der
    Nachhaltigkeitspraeferenz faellig ist; danach aufgeloest."""
    row = current_investment_preference(db, mandate.id)
    due_on = getattr(row, "review_due_on", None)
    if row is not None and _sustainability.review_status(due_on, str(today)) == _sustainability.REVIEW_DUE:
        trigger = _get_or_create_system_trigger(
            db=db, mandate_id=mandate.id, trigger_type="Ereignis",
            trigger_name=SYSTEM_TRIGGER_SUSTAINABILITY, now=now,
        )
        trigger.status = "Ausgelöst"
        trigger.next_due_at = today
        trigger.triggered_at = now
        trigger.triggered_value = f"Überprüfung fällig seit {_sustainability.format_date_ch(due_on)}"
        trigger.triggered_notes = _sustainability.review_due_text(due_on)
        trigger.updated_at = now
        return
    _resolve_system_trigger(
        db=db, mandate_id=mandate.id, trigger_type="Ereignis",
        trigger_name=SYSTEM_TRIGGER_SUSTAINABILITY, now=now,
        note="Systempruefung: Nachhaltigkeitspraeferenz erfasst und nicht faellig.",
    )


def _strategy_inputs_outdated(allocation, assessment, policy) -> bool:
    """H-215: True, wenn die Engine die Soll-Allokation als veraltet sperrt
    (Snapshot-Anker Hauspolitik/Risikoprofil oder spaeteres Override) -- nur
    fuer Allokationen mit Kontext-Ankern (``context_artifacts_required``)."""
    if int(getattr(allocation, "context_artifacts_required", 0) or 0) != 1:
        return False
    return (
        str(getattr(allocation, "policy_id", "") or "") != str(getattr(policy, "id", "") or "")
        or str(getattr(allocation, "based_on_assessment_id", "") or "") != str(getattr(assessment, "id", "") or "")
        or bool(assessment_overridden_after_allocation(allocation, assessment))
    )


@dataclass(frozen=True)
class SystemReviewInputVersion:
    """C-H372-03: Stand vor der Berechnung. ``input_version`` ist der
    Inhalts-Pruefwert ueber ALLE Eingaben der Rechenphase (A1205b B1:
    ``services/system_review_inputs.py``, Katalog der Beratungs-Frische plus
    begruendete Zusatzquellen; kein Zeitstempel-Vergleich). ``today`` ist
    der Stichtag der Rechnung (ein Tageswechsel macht sie veraltet).
    ``trigger_generations`` listet jeden System-Trigger des Mandats mit
    Generation und Loeschstand; ein fehlender Trigger, den ein anderer Vorgang
    inzwischen angelegt hat, ist eine Abweichung.

    A1205c N2: ``mandate_generation`` ist der Aenderungszaehler des Mandats
    (``mandates.input_generation``, nur vom Frische-Hook erhoeht). Er macht
    auch einen zurueckgesetzten Zwischenstand sichtbar (ABA: 150 -> 600 ->
    150), den der reine Inhalts-Pruefwert nicht sieht. Grenze: am Hook vorbei
    (Roh-SQL einer zweiten Verbindung, Kurse/FX/Firmeneinstellungen ohne
    Katalogeintrag) zaehlt nur der Inhalts-Pruefwert. A1205e A2: Referenzdaten
    (CMA, Policy, Hausmatrix, Bausteine) erreichen ein Mandat nur ueber die
    Abhaengigkeitskanten eines SEALED/DRAFT-Beratungsentscheids; eine Aenderung
    ohne Beratungsentscheid erhoeht den Zaehler nicht (auch nicht ueber das ORM),
    dort gilt ebenfalls nur der Inhalts-Pruefwert."""

    input_version: str
    trigger_generations: tuple
    today: str = ""
    mandate_generation: int = -1


def capture_system_review_inputs(db: Session, mandate: Mandate) -> SystemReviewInputVersion:
    """C-H372-03: Eingangsversion, Stichtag und Trigger-Generationen lesen.

    Direkt aus der Datenbank (Core-Abfragen, nicht aus dem Identity-Map der
    Session: ``expire_on_commit=False`` haelt sonst alte Objekte). Ueber alle
    Zeilen inkl. geloeschter, damit auch Loeschen und Wiederherstellen zaehlen."""
    triggers = ReviewTrigger.__table__
    generations = tuple(
        tuple(row) for row in db.execute(
            select(triggers.c.id, triggers.c.trigger_type, triggers.c.trigger_name,
                   triggers.c.generation, triggers.c.deleted_at)
            .where(triggers.c.mandate_id == mandate.id, triggers.c.is_system == 1)
            .order_by(triggers.c.id)
        ).all()
    )
    mandates = Mandate.__table__
    mandate_generation = db.execute(
        select(func.coalesce(mandates.c.input_generation, 0)).where(mandates.c.id == mandate.id)
    ).scalar()
    return SystemReviewInputVersion(
        input_version=system_review_input_version(db, mandate), trigger_generations=generations,
        today=review_today(), mandate_generation=int(mandate_generation if mandate_generation is not None else -1),
    )


def _lock_system_review_write(db: Session, mandate: Mandate) -> None:
    """C-H372-03: kurze Schreibtransaktion VOR dem Vergleich oeffnen.

    SQLite: ein leeres UPDATE beginnt die Schreibtransaktion und nimmt die
    Schreibsperre (wartet ``busy_timeout``); danach kann kein anderer Vorgang
    abschliessen, die folgenden Lesungen sehen den neuesten Stand.

    PostgreSQL: Zeilensperre auf das Mandat (``FOR UPDATE``: zwei
    Schreibphasen desselben Mandats laufen nacheinander; Kind-INSERTs mit
    Mandats-FK warten) UND auf jeden Trigger des Mandats (A1205b B2). «Intervall
    aendern» und «Erledigen» sperren nur die Trigger-Zeile; ohne diese Sperre
    las der Vergleich die alte Generation, und das spaetere UPDATE ueberschrieb
    den inzwischen festgeschriebenen Stand (verlorenes Update). Mit der Sperre
    wartet der Vergleich auf deren Commit und sieht die neue Generation.
    Gewaehlt statt ``version_id_col``: die Generation wird von Massen-UPDATEs
    und vom ORM-Ereignis gesetzt; ein Mapper-Versionszaehler wuerde jeden
    Schreiber (Resolve, Intervall, Soft-Delete) auf ``StaleDataError`` umstellen.
    Reihenfolge immer Mandat -> Trigger (keine Verklemmung zweier Pruefungen).
    Die Berechnung selbst laeuft nie unter dieser Sperre."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("UPDATE review_triggers SET generation = generation WHERE 1 = 0"))
        return
    mandates = Mandate.__table__
    db.execute(select(mandates.c.id).where(mandates.c.id == mandate.id).with_for_update())
    triggers = ReviewTrigger.__table__
    db.execute(select(triggers.c.id).where(triggers.c.mandate_id == mandate.id)
               .order_by(triggers.c.id).with_for_update())


@dataclass
class SystemReviewRefreshPlan:
    """R5 sqlock (PK-33): Ergebnis der Lese- und Rechenphase der Systempruefung.

    Enthaelt nur berechnete Werte, keine ORM-Trigger. Die Schreibphase
    (``apply_system_review_refresh``) liest die Trigger frisch und schreibt
    in einem kurzen Schritt; die lange Drift-/Zielanalyse (Monte Carlo, beim
    ersten Besuch bis ~50 s) haelt so nie die Schreibsperre."""

    now: str
    today: str
    review_anchor: str
    engine_checked: bool = False
    drifts: list = field(default_factory=list)
    live_rebalancing: bool = False
    endangered_goals: list | None = None
    price_quality: dict | None = None
    #: C-H372-03: Stand vor der Berechnung; ohne Stand schreibt die
    #: Schreibphase nichts (fail-closed).
    inputs: SystemReviewInputVersion | None = None


def refresh_system_review_triggers(
    db: Session,
    mandate: Mandate,
    user_id: str,
    allocation_payload: dict | None = None,
) -> list[ReviewTrigger]:
    """Systempruefung in einem Zug (erst lesen/rechnen, dann schreiben).

    Der Endpunkt ``triggers/system-refresh`` nutzt die beiden Phasen einzeln
    und schliesst dazwischen ab (siehe ``prepare_system_review_refresh``)."""
    for _attempt in range(SYSTEM_REVIEW_REFRESH_ATTEMPTS - 1):
        plan = prepare_system_review_refresh(db, mandate, user_id, allocation_payload=allocation_payload)
        try:
            return apply_system_review_refresh(db, mandate, plan)
        except SystemReviewInputsChanged:
            continue  # veraltete Pruefung verworfen, gezielt neu angefordert
    plan = prepare_system_review_refresh(db, mandate, user_id, allocation_payload=allocation_payload)
    return apply_system_review_refresh(db, mandate, plan)


#: C-H372-03: so oft wird eine veraltete Pruefung hoechstens neu angefordert.
SYSTEM_REVIEW_REFRESH_ATTEMPTS = 3


def prepare_system_review_refresh(
    db: Session,
    mandate: Mandate,
    user_id: str,
    allocation_payload: dict | None = None,
    *,
    reference_data_ready=None,
) -> SystemReviewRefreshPlan:
    """R5 sqlock (PK-33): Lese- und Rechenphase -- schreibt keinen Trigger.

    Vorher legte die Systempruefung beim ersten Besuch zuerst den
    Jahresreview-Trigger an (INSERT + flush = SQLite-Schreibsperre) und
    rechnete DANACH die Drift-/Zielanalyse; die Sperre blieb bis zum Commit
    offen, parallele Speichervorgaenge endeten nach ``busy_timeout`` mit 500.
    Jetzt wird hier nur gelesen und gerechnet. ``reference_data_ready``
    (optional) laeuft nach dem Bereitstellen der Referenzdaten und vor der
    Berechnung: der Endpunkt schliesst dort einen allfaelligen Seed (nur
    Entwicklung/Selbsttest, nie Produktion) in einer kurzen Transaktion ab."""
    # C-H372-03: Eingangsversion und Trigger-Generationen ZUERST erfassen,
    # vor jeder fachlichen Lesung -- eine spaetere Aenderung macht die
    # Pruefung damit hoechstens veraltet (neu anfordern), nie still gueltig.
    inputs = capture_system_review_inputs(db, mandate)
    now = _now()
    today = review_today()

    # REVIEW-STATE-001 (Codex-Audit 2026-08-27): vorher suchte diese Abfrage
    # ausschliesslich nach den rein internen Legacy-Strings
    # "Beratungsprotokoll"/"Anlageberatung" -- Werte, die im oeffentlichen
    # AdvisoryEntryType (schemas/review.py) NIE vorkommen. Ein über die API
    # erfasster echter "Jahresreview" konnte den Termin dadurch NIE ankern
    # und die Engine fiel immer auf mandate.opened_at zurueck. Jetzt gegen
    # dieselbe oeffentliche Taxonomie geprueft, die auch das Schema nutzt --
    # UND nur gegen den jeweils aktuellen Versionskopf (superseded_by_id IS
    # NULL), damit ein durch ein Update ueberholter Eintrag nicht mehr zaehlt.
    anchor_candidates = (
        db.query(AdvisoryLog)
        .filter(
            AdvisoryLog.mandate_id == mandate.id,
            AdvisoryLog.entry_type.in_(ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES),
            AdvisoryLog.superseded_by_id.is_(None),
        )
        .order_by(AdvisoryLog.entry_date.desc(), AdvisoryLog.created_at.desc())
        .all()
    )
    if anchor_candidates:
        latest_anchor = anchor_candidates[0]
        # Zwei (oder mehr) gleichrangige Abschlussanker duerfen NICHT per
        # Datenbankreihenfolge (".first()") stillschweigend aufgeloest
        # werden -- das ist explizit Teil des Fixvertrags.
        tied = [
            candidate for candidate in anchor_candidates
            if candidate.entry_date == latest_anchor.entry_date
            and candidate.created_at == latest_anchor.created_at
        ]
        if len(tied) > 1:
            raise ReviewAnchorDataError(
                f"Mandat {mandate.id}: {len(tied)} gleichrangige "
                f"Review-Anker am {latest_anchor.entry_date!r} -- "
                "Ambiguitaet muss manuell aufgeloest werden."
            )
        review_anchor = latest_anchor.entry_date
        if not review_anchor:
            raise ReviewAnchorDataError(
                f"Mandat {mandate.id}: Review-Anker {latest_anchor.id} "
                f"(entry_type={latest_anchor.entry_type!r}) hat kein entry_date."
            )
        # Fail-closed statt stillem today()-Fallback bei kaputtem Datum.
        _parse_iso_date(review_anchor)
    else:
        # Noch kein qualifizierender Review-Abschluss dokumentiert -- das
        # Mandatseroeffnungsdatum ist dann ein legitimer Erst-Anker (ein
        # echtes, unveraendertes Fachdatum, KEIN "today()"-Rateversuch).
        review_anchor = mandate.opened_at
        if not review_anchor:
            raise ReviewAnchorDataError(
                f"Mandat {mandate.id} hat weder einen Review-Anker noch ein "
                "opened_at -- Jahresreview-Frist kann nicht berechnet werden."
            )
        _parse_iso_date(review_anchor)

    assessment = _current_risk_assessment_or_none(db, mandate.id)
    allocation = _current_target_allocation_or_none(db, mandate.id)

    # H-215 (Funktions-Sweep: HTTP 500 auf triggers/system-refresh): ist die
    # Soll-Allokation gegenueber Risikoprofil/Hauspolitik veraltet, sperrt
    # build_target_payload_from_allocation mit ValueError. Drift gegen veraltete
    # Ziele ist bedeutungslos -- Drift- und Zielpruefung entfallen bis zur
    # Neuberechnung; bestehende Trigger bleiben unveraendert (Unwissen ist keine
    # Entwarnung). Dieselben Anker wie die Engine (modern_context).
    strategy_outdated = False
    policy = cma = None
    if assessment and allocation and allocation_payload is None:
        policy, cma = ensure_runtime_reference_data(
            db,
            user_id,
            jurisdiction=resolve_pack(mandate).code,
            tenant_id=getattr(mandate, "tenant_id", None),
        )
        strategy_outdated = _strategy_inputs_outdated(allocation, assessment, policy)
        if reference_data_ready is not None:
            # R5 sqlock: ein allfaelliger Referenzdaten-Seed wird VOR der
            # langen Berechnung abgeschlossen (eigene kurze Transaktion).
            reference_data_ready()

    if assessment and allocation and not strategy_outdated:
        payload = allocation_payload
        goal_analysis_trusted = payload is not None
        if payload is None:
            try:
                payload = build_target_payload_from_allocation(
                    db=db,
                    mandate=mandate,
                    allocation=allocation,
                    policy=policy,
                    cma=cma,
                    assessment=assessment,
                    preferences=None,
                )
                goal_analysis_trusted = True
            except StaleAllocationInputError:
                # Changed holdings are exactly what drift monitoring observes.
                # Keep the strategy/reload gate strict, calculate only current
                # bucket weights here, and never publish stale goal analytics.
                payload = {
                    "buckets": _build_current_drift_buckets(
                        db,
                        mandate,
                        allocation,
                    )
                }
                goal_analysis_trusted = False

        live_rebalancing = payload.get("live_rebalancing") or {}
        drift_source = live_rebalancing.get("bucket_drifts") or payload.get("buckets", [])
        # P5c Fixrunde 1 / N-933-01 (CTO): Zielerreichung gilt als gefaehrdet,
        # wenn ein Ziel laut Zielanalyse (M-3) "nicht erreichbar" ODER nicht
        # bewertbar ist -- Unwissen ist keine Entwarnung. Aufgeloest wird der
        # Trigger nur, wenn alle Ziele bewertbar sind und keines nicht
        # erreichbar ist. Keine Ampel 70/45.
        endangered_goals = goal_attention_items(payload.get("goal_analysis", []))
        if not goal_analysis_trusted:
            endangered_goals = None
        engine_plan = {
            "engine_checked": True,
            "drifts": band_drifts(drift_source),
            "live_rebalancing": bool(live_rebalancing),
            "endangered_goals": endangered_goals,
        }
    else:
        engine_plan = {}

    recommendation_runs = db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate.id
    ).order_by(RecommendationRun.created_at.desc()).all()
    current_run = next((item for item in recommendation_runs if item.result_status == "Final"), None) or (recommendation_runs[0] if recommendation_runs else None)
    recommendation_product_ids = []
    if current_run:
        recommendation_product_ids = [
            row[0]
            for row in db.query(RecommendationPosition.product_id).filter(
                RecommendationPosition.run_id == current_run.id
            ).all()
            if row[0]
        ]
    return SystemReviewRefreshPlan(
        now=now,
        today=today,
        review_anchor=review_anchor,
        price_quality=(
            summarize_price_quality(db, recommendation_product_ids) if recommendation_product_ids else None
        ),
        inputs=inputs,
        **engine_plan,
    )


def apply_system_review_refresh(
    db: Session,
    mandate: Mandate,
    plan: SystemReviewRefreshPlan,
) -> list[ReviewTrigger]:
    """R5 sqlock: Schreibphase -- nur kurze Trigger-Schreibschritte.

    Liest jeden System-Trigger frisch (die Rechenphase laedt keinen) und
    setzt ihn aus dem Plan; ein waehrend der Berechnung geaendertes
    Intervall bleibt erhalten (kein verlorenes Update).

    C-H372-03: Zuerst wird die Schreibtransaktion geoeffnet und atomar
    verglichen, ob Eingangsversion und Trigger-Generationen noch dem Stand vor
    der Berechnung entsprechen (auch: kein Trigger inzwischen angelegt). Bei
    Abweichung wird nichts geschrieben und nichts aufgeloest
    (``SystemReviewInputsChanged``)."""
    _lock_system_review_write(db, mandate)
    # Der Stichtag steckt in ``inputs.today`` (Tageswechsel = Abweichung).
    if plan.inputs is None or capture_system_review_inputs(db, mandate) != plan.inputs:
        raise SystemReviewInputsChanged(
            f"Mandat {mandate.id}: Eingaben oder System-Trigger seit der Berechnung geaendert."
        )
    now = plan.now
    today = plan.today
    review_anchor = plan.review_anchor

    review_trigger = _get_or_create_system_trigger(
        db=db,
        mandate_id=mandate.id,
        trigger_type="Zeit",
        trigger_name=SYSTEM_TRIGGER_REVIEW,
        now=now,
    )
    # REVIEW-STATE-004 (Kontrollrunde 2026-09-24): zwei Bugs behoben, die
    # zusammen einen echten Compliance-Desync erzeugten:
    #
    # 1) `frequency` wurde HIER bei JEDEM Refresh (u.a. bei jeder Allokations-
    #    Neuberechnung, routers/allocation.py) hart auf "jährlich"
    #    zurückgesetzt -- ein vom Berater bewusst gewähltes kürzeres Intervall
    #    (z.B. "halbjährlich" bei erhöhtem Risiko, siehe
    #    PUT .../triggers/{id}/frequency) ging beim nächsten Refresh
    #    kommentarlos wieder verloren. Jetzt: ein bereits gesetztes, gültiges
    #    Intervall bleibt bestehen; nur ein neuer/leerer Trigger bekommt den
    #    Default "jährlich".
    #
    # 2) `next_due_at` wurde HIER bedingungslos aus dem Advisory-Log-Anker neu
    #    berechnet -- auch dann, wenn ein Berater den Trigger zuvor bereits
    #    über PUT .../resolve korrekt (mit Audit-Trail: resolved_by/
    #    resolved_at/resolution_decision) vorgezogen hatte, aber (noch) kein
    #    passender Jahresreview-Anker im Advisory-Log dokumentiert war (z.B.
    #    weil der frei formulierte Protokoll-Titel nicht als "Jahresreview"
    #    erkannt wurde). Der naechste Refresh warf die Faelligkeit dann
    #    stillschweigend zurueck auf das alte, ueberfaellige Datum, obwohl
    #    resolved_at/resolution_decision weiterhin "aufgeloest" anzeigten --
    #    ein live reproduzierter, widerspruechlicher Zustand. Jetzt: der
    #    Anker-basierte Wert darf die Faelligkeit nur noch nach VORNE
    #    korrigieren (ein neuer/spaeterer dokumentierter Review-Abschluss
    #    gewinnt immer), nie zurueck hinter eine bereits dokumentierte
    #    Resolve-Entscheidung.
    canonical_frequency = normalize_trigger_frequency(review_trigger.frequency)
    if canonical_frequency is None:
        canonical_frequency = "jährlich"
    months = trigger_frequency_months(canonical_frequency) or 12
    review_trigger.frequency = canonical_frequency
    review_trigger.threshold_bps = None
    anchor_based_due_at = _add_months(review_anchor, months)
    # A1205c V1: «nur nach vorne» gilt fuer die dokumentierte Resolve-
    # Entscheidung, nicht fuer die zuletzt gespeicherte Faelligkeit. Vorher
    # blieb jede spaetere gespeicherte Faelligkeit stehen -- auch die des
    # ALTEN Intervalls: jaehrlich (faellig 2028-01-02) -> halbjaehrlich ergab
    # weiter 2028-01-02 statt 2027-07-02 (REVIEW-STATE-004 wirkungslos bis zum
    # naechsten «Erledigen»). Jetzt: Resolve-Basis (vorherige Faelligkeit bzw.
    # Zuercher Tag des Resolve) plus das AKTUELLE Intervall, dieselbe Regel wie
    # ``routers/review.py::resolve_trigger``; ein spaeterer Anker gewinnt.
    if review_trigger.resolved_at:
        resolve_base = review_trigger.previous_next_due_at or zurich_calendar_day(review_trigger.resolved_at)
        try:
            resolve_based_due_at = _add_months(resolve_base, months)
            if _parse_iso_date(resolve_based_due_at) > _parse_iso_date(anchor_based_due_at):
                anchor_based_due_at = resolve_based_due_at
        except ReviewAnchorDataError:
            pass  # beschaedigte Resolve-Basis: der Anker allein gilt (wie bisher)
    review_trigger.next_due_at = anchor_based_due_at
    review_trigger.status = "Aktiv"
    review_trigger.triggered_value = None
    # review_anchor ist an dieser Stelle immer gesetzt und bereits als echtes
    # Datum verifiziert (siehe oben) -- kein bedingter today()-Fallback mehr.
    review_trigger.triggered_notes = (
        f"Letzter dokumentierter Review-Anker: {_parse_iso_date(review_anchor).isoformat()}"
    )
    review_trigger.updated_at = now

    _refresh_sustainability_trigger(db, mandate, now=now, today=today)

    if plan.engine_checked:
        drifts = plan.drifts
        if drifts:
            drift_trigger = _get_or_create_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Markt",
                trigger_name=SYSTEM_TRIGGER_DRIFT,
                now=now,
            )
            drift_trigger.status = "Ausgelöst"
            drift_trigger.threshold_bps = max(item["breach_bps"] for item in drifts)
            drift_trigger.next_due_at = today
            drift_trigger.triggered_at = now
            drift_trigger.triggered_value = "; ".join(item["detail"] for item in drifts[:3])
            drift_trigger.triggered_notes = (
                "Systempruefung erkennt Bandbreitenverletzungen auf Basis der letzten Live-Bewertung des empfohlenen Beratungsportfolios."
                if plan.live_rebalancing else
                "Systempruefung erkennt Bandbreitenverletzungen im Beratungsvermoegen."
            )
            drift_trigger.updated_at = now
        else:
            _resolve_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Markt",
                trigger_name=SYSTEM_TRIGGER_DRIFT,
                now=now,
                note=(
                    "Systempruefung: letzte Live-Bewertung des Beratungsportfolios innerhalb der Bandbreiten."
                    if plan.live_rebalancing else
                    "Systempruefung: aktuelle Advisory-Allokation innerhalb der Bandbreiten."
                ),
            )

        endangered_goals = plan.endangered_goals
        if endangered_goals:
            goal_trigger = _get_or_create_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Ereignis",
                trigger_name=SYSTEM_TRIGGER_GOALS,
                now=now,
            )
            goal_trigger.status = "Ausgelöst"
            goal_trigger.threshold_bps = None
            goal_trigger.next_due_at = today
            goal_trigger.triggered_at = now
            goal_trigger.triggered_value = "; ".join(
                _goal_attention_value(goal) for goal in sorted(  # nicht erreichbar zuerst
                    endangered_goals, key=lambda g: str(g.get("status") or "") != "nicht_erreichbar")[:3]
            )
            goal_trigger.triggered_notes = GOAL_TRIGGER_NOTE
            goal_trigger.updated_at = now
        elif endangered_goals is not None:
            _resolve_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Ereignis",
                trigger_name=SYSTEM_TRIGGER_GOALS,
                now=now,
                note=GOAL_TRIGGER_RESOLVED_NOTE,
            )

    if plan.price_quality is not None:
        quality = plan.price_quality
        stale_count = int(quality.get("stale_products_count") or 0)
        missing_count = int(quality.get("missing_price_count") or 0)
        mapping_gap_count = int(quality.get("mapping_gap_count") or 0)
        if stale_count or missing_count or mapping_gap_count:
            market_trigger = _get_or_create_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Markt",
                trigger_name=SYSTEM_TRIGGER_MARKET_DATA,
                now=now,
            )
            market_trigger.status = "Ausgelöst"
            market_trigger.threshold_bps = None
            market_trigger.next_due_at = today
            market_trigger.triggered_at = now
            market_trigger.triggered_value = (
                f"Fresh {quality.get('fresh_products_count', 0)}/{quality.get('active_products_count', 0)}"
                f"; stale {stale_count}; ohne Preis {missing_count}; ohne Mapping {mapping_gap_count}"
            )
            market_trigger.triggered_notes = (
                f"Empfehlungsuniversum mit Preisqualitaet unter Zielniveau. "
                f"Frisch innerhalb {quality.get('stale_after_days', 5)} Tagen: {quality.get('fresh_coverage_pct', 0)}%."
            )
            market_trigger.updated_at = now
        else:
            _resolve_system_trigger(
                db=db,
                mandate_id=mandate.id,
                trigger_type="Markt",
                trigger_name=SYSTEM_TRIGGER_MARKET_DATA,
                now=now,
                note="Systempruefung: aktuelle Empfehlungsprodukte verfuegen ueber frische Marktdaten.",
            )
    else:
        _resolve_system_trigger(
            db=db,
            mandate_id=mandate.id,
            trigger_type="Markt",
            trigger_name=SYSTEM_TRIGGER_MARKET_DATA,
            now=now,
            note="Systempruefung: aktuell kein aktives Empfehlungsuniversum fuer Marktdaten-Checks vorhanden.",
        )

    db.flush()
    return db.query(ReviewTrigger).filter(
        ReviewTrigger.mandate_id == mandate.id,
        ReviewTrigger.deleted_at.is_(None),
    ).order_by(ReviewTrigger.next_due_at).all()
