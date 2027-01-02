import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from core.db_integrity import raise_if_check_violation
from core.reason_codes import DomainError, ReasonCode
from sqlalchemy.orm import Session
from datetime import date, datetime, timezone
from database import get_db, new_uuid, validity_day
from models.users import User
from models.mandates import Mandate
from models.clients import Client
from models.wealth import WealthPosition, Cashflow, Goal, PlanningAssumption, WealthInflow
from schemas.wealth import (
    WealthPositionCreate, WealthPositionUpdate, WealthPositionResponse,
    CashflowCreate, CashflowUpdate, CashflowResponse,
    GoalCreate, GoalUpdate, GoalOrderUpdate, GoalResponse, GoalRevisionDecisionCreate,
    PlanningAssumptionCreate, PlanningAssumptionResponse,
    WealthInflowCreate, WealthInflowUpdate, WealthInflowResponse,
    MaxPensionSpendingRequest, MaxPensionSpendingResponse,
    FinancialCoverageAttestationCreate,
    allocation_total_is_100,
    depot_allocation_message,
    normalized_allocation,
)
from services.auth import get_client_for_user_or_404, get_current_user, get_mandate_for_user_or_404, require_advisor
from services.audit import log
from services.advisory_report_cache import displayed_goal_rows, invalidate_mandate as invalidate_advisory_cache
from services.cashflow_timeline import SUPPORTED_FREQUENCIES, normalize_frequency, normalize_nature
from services.data_classification import enforce_data_classification
from core.property_gate import (  # K1 Property-Gate
    DISABLED_HINT as PROPERTY_GATE_HINT,
    MIXED_HINT as MORTGAGE_MIXED_HINT,
    disabled_features as property_disabled_features,
    mixed_mortgage_rejected,
)
from services.goal_lifecycle_transitions import (
    invalidate_goal_achievability_evidence,
)
from services.calendar_horizon import calendar_years_until
from services.wealth_position_semantics import (
    WealthPositionSemanticsError,
    adjusted_derived_target,  # H-299 P3
    is_direct_real_estate_position,
    require_goal_horizon_in_range,
    require_known_currency,
    require_plausible_property_expected_return,
    require_supported_mortgage_amortization,
    require_supported_position_assignment,
    require_valid_changed_inputs,
)

router = APIRouter(tags=["Vermögen & Ziele"])


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def require_property_write_allowed(position_type, values: dict) -> None:
    """K1 Property-Gate: 409 statt stillem Ignorieren (core.property_gate)."""
    features = property_disabled_features(position_type, values)
    if features:
        raise DomainError(ReasonCode.PROPERTY_ADVANCED_FEATURE_DISABLED, PROPERTY_GATE_HINT,
                          extra={"features": features})


def require_mortgage_type_allowed(position_type, new_type, current_type=None) -> None:
    """K1 PROP-2: "Gemischt" nur noch als unveraenderter Altbestand."""
    if mixed_mortgage_rejected(position_type, new_type, current_type):
        raise DomainError(ReasonCode.MORTGAGE_TYPE_MIXED_REJECTED, MORTGAGE_MIXED_HINT, http_status=422)


def _validate_position_projection_or_422(
    position_type,
    assignment,
    amortization_rappen=0,
    amortization_type=None,
    asset_expected_return_bps=None,
) -> None:
    try:
        require_supported_position_assignment(position_type, assignment)
        require_supported_mortgage_amortization(
            position_type,
            amortization_rappen,
            amortization_type,
        )
        require_plausible_property_expected_return(
            position_type, asset_expected_return_bps,
        )
    except WealthPositionSemanticsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _require_known_currency_or_422(db: Session, currency) -> None:
    """H285-15: nur von Ares gefuehrte Waehrungen (ISO-Waehrung der
    Rundungstabelle oder aktuell erfasster Kurs; ein blosser Ersatzkurs genuegt
    nicht, siehe require_known_currency). Beim Anlegen immer, beim Update nur
    bei geaenderter Waehrung (_require_valid_changed_inputs_or_422)."""
    try:
        require_known_currency(db, currency)
    except WealthPositionSemanticsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _require_valid_changed_inputs_or_422(db: Session, existing, updates: dict, kind: str) -> None:
    """H285-15 (Auflage 15.12.): Eingaberegeln beim Update nur fuer Felder, die
    sich gegenueber der gespeicherten Zeile aendern -- die Maske sendet immer
    alle Felder; ein unveraenderter Altwert sperrt nicht."""
    try:
        require_valid_changed_inputs(db, existing, updates, kind=kind)
    except WealthPositionSemanticsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _normalize_cashflow_date(value) -> str | None:
    """C10.3: Normalisiert YYYY-MM nach YYYY-MM-01, erlaubt YYYY-MM-DD,
    leeren String -> None. Alles andere -> 422."""
    raw = str(value or "").strip()
    if not raw:
        return None
    # YYYY-MM (Monat-Praezision) -> ersten Tag des Monats
    if len(raw) == 7 and raw[4:5] == "-" and raw[:4].isdigit() and raw[5:7].isdigit():
        candidate = raw + "-01"
    else:
        candidate = raw[:10]
    try:
        date.fromisoformat(candidate)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422,
            detail=f"Ungueltiges Datumsformat: {value!r} (erwartet YYYY-MM-DD oder YYYY-MM)",
        )
    return candidate


def _normalize_cashflow_timing_precision(value) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    mapping = {
        "day": "day",
        "date": "day",
        "exact": "day",
        "month": "month",
        "monat": "month",
        "monatjahr": "month",
    }
    return mapping.get(raw)


def _normalize_cashflow_payload(data: dict, existing: Cashflow | None = None) -> dict:
    payload = dict(data)
    frequency = normalize_frequency(payload.get("frequency", getattr(existing, "frequency", None)))
    if frequency not in SUPPORTED_FREQUENCIES:
        raise HTTPException(status_code=422, detail="Ungültige Cashflow-Frequenz")
    nature = normalize_nature(payload.get("nature", getattr(existing, "nature", None)), frequency)
    valid_from = _normalize_cashflow_date(payload.get("valid_from", getattr(existing, "valid_from", None)))
    valid_until = _normalize_cashflow_date(payload.get("valid_until", getattr(existing, "valid_until", None)))
    timing_precision = _normalize_cashflow_timing_precision(payload.get("timing_precision", getattr(existing, "timing_precision", None)))
    amount_rappen = payload.get("amount_rappen", getattr(existing, "amount_rappen", None))
    gross_amount_rappen = payload.get("gross_amount_rappen", getattr(existing, "gross_amount_rappen", None))
    tax_amount_rappen = payload.get("tax_amount_rappen", getattr(existing, "tax_amount_rappen", None))

    amount_rappen = int(amount_rappen or 0)
    gross_amount_rappen = None if gross_amount_rappen in (None, "") else int(gross_amount_rappen)
    tax_amount_rappen = None if tax_amount_rappen in (None, "") else int(tax_amount_rappen)

    if gross_amount_rappen is not None and gross_amount_rappen < 0:
        raise HTTPException(status_code=422, detail="Bruttobetrag darf nicht negativ sein")
    if tax_amount_rappen is not None and tax_amount_rappen < 0:
        raise HTTPException(status_code=422, detail="Kapitalbezugssteuer darf nicht negativ sein")
    if gross_amount_rappen is not None and gross_amount_rappen < amount_rappen:
        raise HTTPException(status_code=422, detail="Bruttobetrag darf nicht kleiner als der Nettozufluss sein")
    if gross_amount_rappen is not None and tax_amount_rappen is not None and tax_amount_rappen > gross_amount_rappen:
        raise HTTPException(status_code=422, detail="Kapitalbezugssteuer darf nicht grösser als der Bruttobetrag sein")
    # WITHDRAWAL-AMOUNT-001: Wenn Brutto- UND Steuerbetrag BEIDE explizit gesetzt sind,
    # wird dieses Paar dem Berater/Kunden als geprüfter Steuernachweis präsentiert --
    # tatsächlich simuliert/projiziert wird aber ausschliesslich amount_rappen
    # (services/cashflow_timeline.py liest gross_/tax_amount_rappen nie). Ein
    # arithmetisch inkonsistentes Tripel würde also einen validierten Steuerbetrag für
    # Geld vorgaukeln, das im Modell gar nicht abgezogen wird. Deshalb hier hart
    # erzwingen: amount_rappen == gross_amount_rappen - tax_amount_rappen (Rappen sind
    # bereits Integer, keine Rundungsambiguität). Ist nur EINES der beiden Felder
    # gesetzt, bleibt es (wie bisher) ein reiner Hinweiswert ohne vollen Abgleich -- das
    # Schema behandelt ein fehlendes tax_amount_rappen als "nicht angegeben" (None), nicht
    # als 0, daher wird hier keine implizite Nullsteuer unterstellt.
    # Code-Review-Nachtrag (2026-09): bei einem partiellen Update fallen nicht
    # gesendete Felder auf den bestehenden DB-Wert zurueck (siehe payload.get(...,
    # getattr(existing, ...)) oben). Eine bereits gespeicherte, unter der alten
    # (laxeren) Validierung entstandene inkonsistente Kombination wuerde diese
    # Pruefung sonst bei JEDEM kuenftigen Update auslösen -- selbst bei einem
    # Update, das nur "label" aendert und Gross/Steuer gar nicht beruehrt. Die
    # Reconciliation gilt deshalb nur, wenn die AKTUELLE Anfrage tatsaechlich
    # mindestens eines der beiden Belegfelder setzt.
    if (
        ("gross_amount_rappen" in data or "tax_amount_rappen" in data)
        and gross_amount_rappen is not None
        and tax_amount_rappen is not None
        and gross_amount_rappen - tax_amount_rappen != amount_rappen
    ):
        raise HTTPException(
            status_code=422,
            detail="Bruttobetrag minus Kapitalbezugssteuer muss dem Nettozufluss (amount_rappen) entsprechen",
        )

    if frequency == "einmalig" or nature == "einmalig":
        nature = "einmalig"
        timing_precision = timing_precision or "day"
        if timing_precision not in {"day", "month"}:
            raise HTTPException(status_code=422, detail="Ungültige Zeitpräzision für einmaligen Cashflow")
        if not valid_from and valid_until:
            valid_from = valid_until
        if not valid_from:
            raise HTTPException(status_code=422, detail="Einmalige Cashflows benoetigen ein Datum")
        valid_until = valid_from
    elif valid_from and valid_until and valid_until < valid_from:
        raise HTTPException(status_code=422, detail="Enddatum darf nicht vor dem Startdatum liegen")
    else:
        timing_precision = None

    payload["frequency"] = frequency
    payload["nature"] = nature
    payload["valid_from"] = valid_from
    payload["valid_until"] = valid_until
    payload["timing_precision"] = timing_precision
    payload["amount_rappen"] = amount_rappen
    payload["gross_amount_rappen"] = gross_amount_rappen
    payload["tax_amount_rappen"] = tax_amount_rappen
    return payload


def _normalize_goal_date(value) -> str | None:
    raw = str(value or "").strip()[:10]
    return raw or None


def _parse_goal_date(value) -> date | None:
    raw = _normalize_goal_date(value)
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail="Ungültiges Datumsformat im Ziel")


def _goal_horizon_from_date(
    target: date | None, *, as_of: date | None = None
) -> int | None:
    """Anzahl Jahres-Buckets bis zum Zieldatum, kanonische Konvention.

    ADR-1a (Owner-Entscheid 2026-10-11): hier stand die Tage-Ceiling-Formel
    ``max(1, (delta_days + 364) // 365)``. Die zaehlt jedes ueberschrittene
    Schaltjahr mit und liefert deshalb an exakten Jahrestagen einen Horizont,
    der ein Jahr zu lang ist.

    Gemessen ueber 4 Stichtage x 30 Jahre runde Jahrestage: **97 % falsch,
    immer +1 Jahr**. Ueber zufaellige Zieldaten sind es nur 1.1 % -- aber
    Berater tippen keine Zufallsdaten ein, sondern "Ziel in N Jahren", und
    genau das ergibt einen exakten Jahrestag. Die niedrige Zufallsquote hat
    die praktische Wirkung verdeckt.

    ``calendar_years_until`` ist die kanonische Konvention: ein exakter
    N-Jahres-Jahrestag ergibt N, der Folgetag N+1 (Kalenderanniversar wie bei
    AHV/BVG-Altersgrenzen, nicht ein Tage-Mittelwert).

    ``as_of`` ist vorbereitet fuer ADR-1b (expliziter, persistierter
    Bewertungsstichtag); ohne Angabe gilt wie bisher der heutige Tag.
    """
    if not target:
        return None
    return max(1, calendar_years_until(target, as_of=as_of))


def _goal_type_key(value) -> str:
    raw = str(value or "").strip().lower().replace(" ", "_")
    return (
        raw.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("Ã¤", "ae")
        .replace("Ã¶", "oe")
        .replace("Ã¼", "ue")
    )


def _goal_hardness_key(value) -> str:
    raw = str(value or "").strip().lower()
    return (
        raw.replace("ä", "ae")
        .replace("ö", "oe")
        .replace("ü", "ue")
        .replace("Ã¤", "ae")
        .replace("Ã¶", "oe")
        .replace("Ã¼", "ue")
    )


def _goal_effective(payload: dict, existing: Goal | None, field: str):
    if field in payload:
        return payload.get(field)
    return getattr(existing, field, None) if existing is not None else None


def _goal_int_or_none(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Ungültiger Zahlenwert im Ziel")


def _validate_goal_payload_semantics(payload: dict, existing: Goal | None = None) -> None:
    """Zieltyp-spezifische Feldisolierung und fachliche Guardrails.

    GoalCreate validiert bereits viele Fälle. Diese zentrale Prüfung schützt
    zusätzlich partielle Updates, damit alte Betragsfelder nicht unbemerkt in
    einen neuen Zieltyp hineinragen.
    """
    goal_type = _goal_type_key(_goal_effective(payload, existing, "goal_type"))
    if goal_type not in {
        "kapitalerhalt",
        "vermoegensziel",
        "einmalige_ausgabe",
        "wiederkehrende_ausgabe",
        "pensionsausgabe",
        "renditeziel",
        "maximierung",
    }:
        raise HTTPException(status_code=422, detail="Unbekannter Zieltyp")

    horizon_years = _goal_int_or_none(_goal_effective(payload, existing, "horizon_years"))
    if horizon_years is not None and horizon_years < 1:
        raise HTTPException(status_code=422, detail="Zeithorizont muss mindestens 1 Jahr betragen")

    target_amount = _goal_int_or_none(_goal_effective(payload, existing, "target_amount_rappen"))
    target_wealth = _goal_int_or_none(_goal_effective(payload, existing, "target_wealth_rappen"))
    target_return = _goal_int_or_none(_goal_effective(payload, existing, "target_return_bps"))
    hardness = _goal_hardness_key(_goal_effective(payload, existing, "hardness") or "Primär")

    if goal_type == "renditeziel":
        if hardness == "hart":
            raise HTTPException(
                status_code=422,
                detail=(
                    "Renditeziel darf nicht als 'hart' definiert werden. "
                    "Echte Bedarfsziele (Entnahme/Mindestvermögen) sind hart."
                ),
            )
        if target_return is None or target_return <= 0:
            raise HTTPException(status_code=422, detail="Renditeziel benötigt eine positive Zielrendite")
        if target_amount is not None or target_wealth is not None:
            raise HTTPException(status_code=422, detail="Renditeziel darf keinen Zielbetrag oder Zielvermögen tragen")
    elif goal_type in {"einmalige_ausgabe", "wiederkehrende_ausgabe", "pensionsausgabe"}:
        if target_amount is None or target_amount <= 0:
            raise HTTPException(status_code=422, detail="Cashflow-Ziel benötigt einen positiven Zielbetrag")
        if target_return is not None or target_wealth is not None:
            raise HTTPException(status_code=422, detail="Cashflow-Ziel darf keine Zielrendite oder Zielvermögen tragen")
    elif goal_type in {"kapitalerhalt", "vermoegensziel"}:
        if target_wealth is None or target_wealth <= 0:
            raise HTTPException(status_code=422, detail="Vermögensziel benötigt ein positives Zielvermögen")
        if target_return is not None or target_amount is not None:
            raise HTTPException(status_code=422, detail="Vermögensziel darf keine Zielrendite oder Cashflow-Zielbetrag tragen")
    elif goal_type == "maximierung":
        if target_return is not None or target_amount is not None or target_wealth is not None:
            raise HTTPException(status_code=422, detail="Maximierung darf keinen fixen Zielwert tragen")


def _validate_complete_goal_state(payload: dict, existing: Goal | None = None) -> None:
    """Apply the same complete domain contract as Generate/Reload."""
    from services.goal_semantics import GoalInputError, validate_goal_model_input

    field_names = (
        "goal_family", "goal_type", "label", "rank", "weight_bps", "goal_scope",
        "value_mode", "target_amount_rappen", "target_wealth_rappen",
        "target_return_bps", "success_probability_min_x100", "start_date",
        "horizon_years", "target_date", "is_ongoing", "frequency",
        "hardness", "probability_pct", "pension_pillar",
    )
    complete = {
        field: payload.get(field, getattr(existing, field, None))
        for field in field_names
    }
    try:
        validate_goal_model_input(complete)
    except GoalInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _normalize_goal_payload(data: dict, existing: Goal | None = None) -> dict:
    payload = dict(data)
    goal_type = payload.get("goal_type", getattr(existing, "goal_type", None))
    start_date = _normalize_goal_date(payload.get("start_date", getattr(existing, "start_date", None)))
    target_date = _normalize_goal_date(payload.get("target_date", getattr(existing, "target_date", None)))
    parsed_start = _parse_goal_date(start_date)
    parsed_target = _parse_goal_date(target_date)
    if parsed_start and parsed_target and parsed_target < parsed_start:
        raise HTTPException(status_code=422, detail="Zieldatum darf nicht vor dem Startdatum liegen")
    # GOAL-PAST-DATE-UI-001: target_date ist bei Zielen immer ein zukuenftiger
    # Faelligkeits-/Bewertungsanker, anders als cf.valid_until bei Cashflows.
    # Scope bewusst auf diesen Create/Update-Pfad begrenzt (nicht auf
    # services.goal_semantics.validate_goal_model_input, das auch von
    # _validate_active_goal_inputs() fuer JEDES bereits bestehende aktive Ziel
    # bei jeder Allocation-Berechnung erneut durchlaufen wird): ein bereits
    # ueberfaelliges Ziel eines anderen Mandats soll dadurch nicht die
    # Allokationsberechnung dieses Mandats blockieren (siehe
    # GOAL-PAST-DATE-LIFECYCLE-001 im Audit vom 2026-10-03 -- der volle
    # Lifecycle-Vertrag ist separat, dies ist nur die Dateneingabe-Sperre).
    if parsed_target and parsed_target < date.today():
        raise HTTPException(status_code=422, detail="Zieldatum darf nicht in der Vergangenheit liegen")

    if goal_type == "Einmalige_Ausgabe":
        payload["frequency"] = None
        payload["is_ongoing"] = False
        if not start_date and target_date:
            start_date = target_date
        if not target_date and start_date:
            target_date = start_date
    elif goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe"):
        raw_frequency = payload.get(
            "frequency",
            getattr(existing, "frequency", None),
        )
        normalized_frequency = normalize_frequency(raw_frequency)
        if (
            normalized_frequency not in SUPPORTED_FREQUENCIES
            or normalized_frequency == "einmalig"
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Wiederkehrende und Pensions-Ziele benoetigen eine "
                    "unterstuetzte wiederkehrende Frequenz."
                ),
            )
        payload["frequency"] = normalized_frequency
        payload["is_ongoing"] = bool(payload.get("is_ongoing", getattr(existing, "is_ongoing", True)))
    else:
        payload["frequency"] = None
        payload["is_ongoing"] = False

    derived_horizon = None
    if parsed_target:
        derived_horizon = _goal_horizon_from_date(parsed_target)
    elif parsed_start and goal_type in ("Einmalige_Ausgabe", "Wiederkehrende_Ausgabe", "Pensionsausgabe"):
        derived_horizon = _goal_horizon_from_date(parsed_start)

    raw_horizon = payload.get("horizon_years", getattr(existing, "horizon_years", None))
    payload["horizon_years"] = int(raw_horizon) if raw_horizon not in (None, "") else derived_horizon
    # A default horizon is a creation convenience, not permission to erase a
    # persisted target's explicit timing through a partial update. Updates
    # are validated against their complete merged state below.
    # GOAL-RECURRING-EDITOR-CONTRACT-001: wiederkehrende und Pensionsziele
    # bekommen KEINEN Default-Horizont. Ein Strom ohne Start-, End- und
    # Horizont-Anker ist unvollstaendig und muss abgelehnt werden, statt still
    # zehn Jahre zugewiesen zu bekommen.
    is_stream = goal_type in ("Wiederkehrende_Ausgabe", "Pensionsausgabe")
    if payload["horizon_years"] is None and existing is None and not is_stream:
        payload["horizon_years"] = 10
    # GOAL-RECURRING-EDITOR-CONTRACT-001: "laufend" und ein festes Enddatum
    # schliessen sich aus (genau eine Endsemantik). Geprueft wird der
    # zusammengefuehrte Zustand, damit auch ein Teil-Update den Widerspruch
    # nicht herstellen kann.
    if is_stream and payload["is_ongoing"] and target_date:
        raise HTTPException(
            status_code=422,
            detail=(
                "Ein laufendes wiederkehrendes Ziel darf kein Enddatum haben; "
                "entweder laufend ohne Enddatum oder endlich mit Enddatum."
            ),
        )
    # H285-15: ein aus dem Zieldatum abgeleiteter Horizont ueber 100 Jahre
    # scheiterte erst am DB-CHECK (generische Datenbankmeldung). Nur geprueft,
    # wenn sich der Horizont mit diesem Schreibvorgang aendert.
    if payload["horizon_years"] != getattr(existing, "horizon_years", None):
        try:
            require_goal_horizon_in_range(payload["horizon_years"])
        except WealthPositionSemanticsError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload["start_date"] = start_date
    payload["target_date"] = target_date
    _validate_goal_payload_semantics(payload, existing)
    _validate_complete_goal_state(payload, existing)
    return payload


def _get_mandate_or_404(mandate_id: str, db: Session, current_user: User) -> Mandate:
    return get_mandate_for_user_or_404(mandate_id, db, current_user)


def _invalidate_advisory_cache_for_client(client_id: str, db: Session) -> None:
    """Kontrollrunde 2026-09-21 (Advisory-Report-Cache-Audit): WealthPosition/
    Cashflow/WealthInflow haengen an client_id, nicht mandate_id -- ein Client
    kann mehrere Mandate haben, deren Advisory-Reports alle auf demselben
    Gesamtvermoegen basieren (siehe Fachlogik-Notiz Gesamtvermoegens-Allokation).
    Der Cache (services.advisory_report_cache) ist pro (mandate_id,
    advisor_id) geschluesselt -- ohne diesen Aufruf blieb er bis zu
    aggregator_cache_ttl_seconds (Default 60s) auf dem Stand VOR der
    Vermoegens-/Cashflow-Aenderung stehen, fuer JEDES Mandat des Clients."""
    mandate_ids = [
        row[0] for row in
        db.query(Mandate.id).filter(Mandate.client_id == client_id).all()
    ]
    for mandate_id in mandate_ids:
        invalidate_advisory_cache(mandate_id)


def _invalidate_achievement_scores_for_mandate(
    mandate_id: str,
    db: Session,
) -> int:
    """Sprint 2026-06-08 Fix B: Achievability-Scores nach Goal-Edit auf NULL.

    Wenn ein Goal hinzugefuegt/geaendert/geloescht wird, sind die persistierten
    `achievement_score`-Werte aller Goals dieses Mandats potenziell veraltet:
    - Ein neues Goal aendert die Konkurrenz um Reserve-/Wachstums-Kapazitaet
    - Geaendertes Goal-Target aendert die Shortfall-Berechnung
    - Sogar geloeschte Goals beeinflussen die Achievability anderer Goals

    Methodisch sauber: NULL setzen statt veralteten Score zeigen. UI rendert
    dann "—" mit dem bestehenden "Strategie neu berechnen"-Banner statt
    falscher Prozent-Werte (Trust-Foundation).

    Wir aendern KEINE Allocation (Strategietreue: SAA = Risikoprofil-bound,
    ADR-003 anti-market-timing). Nur die persistierten Achievability-Anzeigen
    werden invalidiert.

    Returns: Anzahl der Goals deren Score auf NULL gesetzt wurde.
    """
    updated = db.query(Goal).filter(
        Goal.mandate_id == mandate_id,
        Goal.is_active == 1,
        Goal.deleted_at.is_(None),
        Goal.achievement_score.isnot(None),
    ).update(
        {Goal.achievement_score: None},
        synchronize_session=False,
    )

    # GOAL-PAST-DATE-LIFECYCLE-001 / ADR-3 (2026-10-12): die PERSISTIERTE
    # Allokations-Evidenz wird mit invalidiert -- in DIESER Transaktion.
    #
    # Vorher wurde ausschliesslich `Goal.achievement_score` genullt.
    # `TargetAllocation.goal_achievability_json` blieb stehen und wurde dem
    # UI weiter ausgeliefert, obwohl es gegen den ALTEN Zielzustand
    # gerechnet war. Der `input_snapshot_hash` enthaelt das Zieldatum und
    # erzeugte dadurch ein generisches Drift-Banner -- aber die veraltete
    # Zahl PRO ZIEL stand unveraendert daneben. Ein Hinweis neben einer
    # falschen Zahl ist kein Ersatz dafuer, die Zahl zu entfernen.
    #
    # Nur `is_current = 1`: aeltere Versionen sind der Audit-Trail und
    # duerfen nicht angefasst werden. Ihre Evidenz war zum Zeitpunkt ihres
    # Laufs korrekt, und genau das soll sie bezeugen.
    #
    # Dasselbe Prinzip wie oben (siehe Docstring): NULL setzen statt eine
    # veraltete Zahl zeigen. Die Allokation selbst bleibt unangetastet
    # (Strategietreue, ADR-003).
    invalidate_goal_achievability_evidence(db, mandate_id)

    return int(updated or 0)


def _resolve_goal_rank_conflict(
    mandate_id: str,
    requested_rank: int,
    db: Session,
    existing_id: str | None = None,
) -> int:
    """Sprint 2026-06-06 Fix: Bei Goal-Rank-Conflict auto-shift auf naechsten freien Rang.

    Hintergrund: Frontend mapped Haerte → Rang (Hart=1, Primaer=2, Opp=3). Mit der
    naiv-eindeutigen Rang-Pruefung konnte der Berater max 3 Goals erfassen (eines pro
    Haerte). Beim 4. Goal kam 409. Das war ein UX-Blocker.

    Loesung: Rang ist KEINE Haerte-Klassifikation (das ist `hardness`), sondern reine
    UI-Sortier-Hilfe. Wenn der gewuenschte Rang belegt ist, vergibt das Backend
    `max(existing_rank) + 1` (append-at-end). Die Haerte bleibt im `hardness`-Feld
    semantisch korrekt — nur die visuelle Sortier-Position aendert sich.

    Args:
        mandate_id: Mandate fuer den Scope
        requested_rank: Vom Frontend gewuenschter Rang
        db: SQLAlchemy Session
        existing_id: Beim Edit der ID des Goals selbst (damit es nicht mit sich
            kollidiert)

    Returns:
        Den final zu nutzenden Rang. Gleich requested_rank falls frei. Bei
        Konflikt: fuer ein NEUES Ziel max(other_ranks) + 1 (anhaengen), fuer
        ein BESTEHENDES Ziel dessen bisheriger Rang.

    GOAL-RANK-HARDNESS-ROUNDTRIP-001 (2026-10-25): ``rank`` ist die
    kanonische Prioritaet (Owner-Entscheid 10a), nicht nur Sortierhilfe. Ein
    Update, dessen Wunschrang belegt ist, schob das Ziel bisher ans Ende
    (Rang 2 -> 4, Default-Gewicht 5000 -> 1250 bps) -- eine automatische
    Herabstufung durch einen No-op-Edit. Jetzt behaelt das Ziel seinen Rang;
    Umsortieren laeuft ausschliesslich ueber die atomare Reihenfolge
    (``PUT /mandates/{id}/goals/order``).
    """
    query = db.query(Goal).filter(
        Goal.mandate_id == mandate_id,
        Goal.rank == requested_rank,
        Goal.is_active == 1,
        Goal.deleted_at.is_(None),
    )
    if existing_id is not None:
        query = query.filter(Goal.id != existing_id)
    if not query.first():
        return int(requested_rank)
    if existing_id is not None:
        current = db.query(Goal.rank).filter(
            Goal.id == existing_id, Goal.mandate_id == mandate_id,
        ).scalar()
        if current is not None:
            return int(current)
    # Conflict (neues Ziel): finde max benutzten Rang und vergebe max+1.
    max_query = db.query(func.max(Goal.rank)).filter(
        Goal.mandate_id == mandate_id,
        Goal.is_active == 1,
        Goal.deleted_at.is_(None),
    )
    if existing_id is not None:
        max_query = max_query.filter(Goal.id != existing_id)
    max_rank = max_query.scalar()
    return int(max_rank or 0) + 1


# KN-B / N-917-01: ohne Wortgrenzen -- deutsche Komposita ("Hypothekar-
# amortisation", "Amortisationszahlung (Hypothek)", "Hypothekartilgung") haben
# keine interne Wortgrenze. Wirkt nur bei aktiver Hypothek des Kunden.
_AMORTIZATION_LABEL_RE = re.compile(r"tilgung|amorti[sz]", re.IGNORECASE)
# Hypothekarzins auch als "Hypozins", "Schuldzins (Eigenheim)", "Eigenheimzins";
# nicht "Mietzins", "Sparzins", "Zinsertrag Sparkonto".
_MORTGAGE_INTEREST_CONTEXT = ("hypo", "schuldzins", "eigenheim")
# Mieteinnahmen werden von derive_wealth_cashflows() JEDER aktiven Immobilie
# mit Wert > 0 automatisch als "Mieteinnahmen: {label}"-Income hinzugefuegt.
_RENTAL_INCOME_LABEL_RE = re.compile(r"\bmiet\w*", re.IGNORECASE)


def _is_amortization_label(label) -> bool:
    if not label:
        return False
    return bool(_AMORTIZATION_LABEL_RE.search(str(label)))


def _is_mortgage_interest_label(label) -> bool:
    """PROPERTY-FLOW-DUPLICATION-001 (Audit 2026-09-14): Hypothekarzins wird
    von derive_wealth_cashflows() JEDER aktiven Hypothek automatisch als
    "Hypothekarzins: {label}"-Expense hinzugefuegt -- ein manueller Zins-
    Cashflow addiert sich daher genauso doppelt wie Tilgung. Verlangt
    "hypothek" UND "zins" gemeinsam als Substrings (kein Regex-Wortgrenzen-
    Check -- "Hypothekarzins" ist im Deutschen EIN zusammengesetztes Wort ohne
    interne Wortgrenze vor "zins"), damit generische Liquiditaets-/Sparkonto-
    Zinslabels ("Sparzins", "Zins Sparkonto") NICHT betroffen sind -- dort ist
    ein manueller Zins-Cashflow weiterhin normal und gewuenscht."""
    if not label:
        return False
    normalized = str(label).lower()
    return "zins" in normalized and any(term in normalized for term in _MORTGAGE_INTEREST_CONTEXT)


def _is_rental_income_label(label) -> bool:
    if not label:
        return False
    return bool(_RENTAL_INCOME_LABEL_RE.search(str(label)))


def _has_active_mortgage_liability(client_id: str, db: Session) -> bool:
    return db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.assignment == "Verbindlichkeit",
        WealthPosition.position_type == "Hypothek",
        WealthPosition.is_active == 1,
        WealthPosition.deleted_at.is_(None),
    ).first() is not None


def _has_active_rental_property(client_id: str, db: Session) -> bool:
    return db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.position_type == "Immobilien",
        WealthPosition.current_value_rappen > 0,
        WealthPosition.is_active == 1,
        WealthPosition.deleted_at.is_(None),
    ).first() is not None


def _validate_no_mortgage_amortization_double_count(
    client_id: str, payload: dict, db: Session, existing: Cashflow | None = None,
) -> None:
    """B3 + PROPERTY-FLOW-DUPLICATION-001: Hypothek-Tilgung, Hypothekarzins
    und Mieteinnahmen duerfen nicht manuell als Cashflow erfasst werden, wenn
    fuer denselben Kunden bereits eine aktive Hypothek bzw. Immobilie
    existiert, aus der derive_wealth_cashflows() denselben Flow automatisch
    ableitet.

    Bilanziell ist Tilgung eine Reklassifikation (Vermoegen sinkt, Liability
    sinkt um denselben Betrag) - kein Aufwand. Zins und Miete sind echte
    Cashflows, aber bereits vollstaendig ueber die Position abgeleitet; ein
    zusaetzlicher manueller Eintrag verdoppelt sie. Wenn doppelt erfasst,
    sinkt/steigt das Vermoegen scheinbar doppelt -> falsche Reserve, falsche
    Asset-Allokation, falsche Zielerreichung.

    Bewusst NICHT umgesetzt (voller Fixvertrag des Audits): stabiler Flow-
    Provenienz-Key, DB-Eindeutigkeit, linkgenaue (statt clientweite) Pruefung,
    Migration bestehender Dubletten. Dieselbe clientweite "existiert
    ueberhaupt eine aktive Hypothek/Immobilie"-Heuristik wie der bisherige
    B3-Amortisations-Guard, nur symmetrisch auf Zins/Miete erweitert.

    Quellen: Swiss GAAP FER 16 §28-32, ASIP Standard 2.3, OR 957a.
    """
    if existing is not None and adjusted_derived_target(getattr(existing, "id", None)):
        # H-299 P3: uebernommener automatischer Posten -- der abgeleitete
        # Vorschlag entfaellt, solange diese Zeile besteht; keine Dublette.
        return
    cashflow_type = payload.get("cashflow_type")
    if cashflow_type is None and existing is not None:
        cashflow_type = existing.cashflow_type
    label = payload.get("label")
    if label is None and existing is not None:
        label = existing.label
    effective_type = str(cashflow_type or "")

    if effective_type == "Expense":
        if _is_amortization_label(label) and _has_active_mortgage_liability(client_id, db):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Hypothek-Tilgung darf nicht als Cashflow erfasst werden. "
                    "Tilgung ist bilanziell eine Reklassifikation (Vermoegen und Liability "
                    "sinken um denselben Betrag), kein Aufwand. Die Tilgung wird ueber die "
                    "Liability-Position verfolgt und automatisch abgeleitet."
                ),
            )
        if _is_mortgage_interest_label(label) and _has_active_mortgage_liability(client_id, db):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Hypothekarzins darf nicht zusaetzlich manuell als Cashflow erfasst "
                    "werden, solange eine aktive Hypothek fuer diesen Kunden existiert. "
                    "Der Zins wird automatisch aus der Hypothek-Position abgeleitet -- ein "
                    "zusaetzlicher manueller Eintrag wuerde ihn doppelt zaehlen."
                ),
            )
    elif effective_type == "Income":
        if _is_rental_income_label(label) and _has_active_rental_property(client_id, db):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Mieteinnahmen duerfen nicht zusaetzlich manuell als Cashflow erfasst "
                    "werden, solange eine aktive Immobilie mit Wert > 0 fuer diesen Kunden "
                    "existiert. Die Miete wird automatisch aus der Immobilien-Position "
                    "abgeleitet -- ein zusaetzlicher manueller Eintrag wuerde sie doppelt "
                    "zaehlen."
                ),
            )


def _validate_no_manual_flow_duplicated_by_new_position(
    client_id: str, position_type, assignment, current_value_rappen, db: Session,
) -> None:
    """PROPERTY-FLOW-DUPLICATION-001: Gegenrichtung zu
    _validate_no_mortgage_amortization_double_count(). Ein manueller Tilgungs-,
    Zins- oder Miet-Cashflow konnte bisher akzeptiert werden, BEVOR die
    zugehoerige Hypothek/Immobilie angelegt wurde; danach begann
    derive_wealth_cashflows() denselben Flow zusaetzlich abzuleiten, ohne dass
    beim Anlegen der Position geprueft wurde. Audit-Repro: zuerst manueller
    Tilgungsflow (10'000), dann Hypothek angelegt -> 20'000 statt 10'000."""
    if (
        str(position_type or "") == "Hypothek"
        and str(assignment or "") == "Verbindlichkeit"
    ):
        conflicting = db.query(Cashflow).filter(
            Cashflow.client_id == client_id,
            Cashflow.cashflow_type == "Expense",
            Cashflow.is_active == 1,
            Cashflow.deleted_at.is_(None),
        ).all()
        for cf in conflicting:
            if adjusted_derived_target(cf.id):
                continue  # H-299 P3: uebernommener Posten einer anderen Position
            if _is_amortization_label(cf.label):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Es existiert bereits ein manueller Tilgungs-Cashflow "
                        f"({cf.label!r}). Diese Hypothek wuerde denselben Flow zusaetzlich "
                        "automatisch ableiten und doppelt zaehlen. Bitte den manuellen "
                        "Cashflow zuerst entfernen."
                    ),
                )
            if _is_mortgage_interest_label(cf.label):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Es existiert bereits ein manueller Hypothekarzins-Cashflow "
                        f"({cf.label!r}). Diese Hypothek wuerde denselben Flow zusaetzlich "
                        "automatisch ableiten und doppelt zaehlen. Bitte den manuellen "
                        "Cashflow zuerst entfernen."
                    ),
                )
    elif (
        str(position_type or "") == "Immobilien"
        and int(current_value_rappen or 0) > 0
    ):
        conflicting = db.query(Cashflow).filter(
            Cashflow.client_id == client_id,
            Cashflow.cashflow_type == "Income",
            Cashflow.is_active == 1,
            Cashflow.deleted_at.is_(None),
        ).all()
        for cf in conflicting:
            if adjusted_derived_target(cf.id):
                continue  # H-299 P3: uebernommener Posten einer anderen Position
            if _is_rental_income_label(cf.label):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Es existiert bereits ein manueller Mietertrags-Cashflow "
                        f"({cf.label!r}). Diese Immobilie wuerde denselben Flow zusaetzlich "
                        "automatisch ableiten und doppelt zaehlen. Bitte den manuellen "
                        "Cashflow zuerst entfernen."
                    ),
                )


def _derives_rent(position_type, current_value_rappen, rental_income_rappen, is_active=1) -> bool:
    """Exakt die Bedingung, unter der derive_wealth_cashflows() Miete ableitet."""
    return (
        str(position_type or "") == "Immobilien"
        and int(is_active if is_active is not None else 1) == 1
        and int(current_value_rappen or 0) > 0
        and int(rental_income_rappen or 0) > 0
    )


def _validate_no_manual_flow_duplicated_by_position_update(
    client_id: str, wp: WealthPosition, updates: dict, db: Session,
) -> None:
    """K1 / PROP-5 (Dok. 116): der Duplikat-Schutz galt nur beim Anlegen einer
    Position. Eine Aenderung, die eine abgeleitete Miete NEU entstehen laesst
    (Wert 0 -> > 0, Miete 0 -> > 0, Reaktivierung), wird gegen bestehende
    manuelle Mietertrags-Cashflows geprueft wie der Create-Pfad. Hypothekar-
    Cashflows leitet das Property-Gate nicht ab; dort entsteht keine Dublette."""
    before = _derives_rent(
        wp.position_type, wp.current_value_rappen, wp.property_rental_income_rappen, wp.is_active,
    )
    after = _derives_rent(
        wp.position_type,
        updates.get("current_value_rappen", wp.current_value_rappen),
        updates.get("property_rental_income_rappen", wp.property_rental_income_rappen),
        updates.get("is_active", wp.is_active),
    )
    if before or not after:
        return
    _validate_no_manual_flow_duplicated_by_new_position(
        client_id, wp.position_type, wp.assignment,
        updates.get("current_value_rappen", wp.current_value_rappen), db,
    )


def _validate_mortgage_link(client_id: str, data: dict, db: Session) -> None:
    linked_property_id = data.get("mortgage_linked_property_id")
    if not linked_property_id:
        return
    linked_property = db.query(WealthPosition).filter(
        WealthPosition.id == linked_property_id,
        WealthPosition.client_id == client_id,
        WealthPosition.position_type == "Immobilien",
        WealthPosition.is_active == 1,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if not linked_property:
        raise HTTPException(
            status_code=422,
            detail="Verknüpfte Immobilie muss eine aktive Immobilien-Position desselben Kunden sein",
        )


def _active_mortgages_linked_to_property(
    property_id: str, client_id: str, db: Session,
) -> list[WealthPosition]:
    return db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.position_type == "Hypothek",
        WealthPosition.mortgage_linked_property_id == property_id,
        WealthPosition.is_active == 1,
        WealthPosition.deleted_at.is_(None),
    ).all()


def _block_if_property_has_active_linked_mortgages(
    wp: WealthPosition, client_id: str, db: Session,
) -> None:
    """MORTGAGE-LINK-001: ein Write-time-Guard (_validate_mortgage_link) allein
    verhindert keinen Orphan -- eine gueltig verknuepfte Immobilie kann
    anschliessend soft-deleted oder deaktiviert werden, waehrend die Hypothek
    aktiv bleibt und weiter auf die nicht mehr existente/aktive Immobilie
    zeigt. Symmetrischer Guard: Deactivate/Delete einer Immobilie mit noch
    aktiv verknuepfter Hypothek wird abgelehnt, statt still einen Orphan-Link
    entstehen zu lassen."""
    if not is_direct_real_estate_position(wp.position_type):
        return
    linked = _active_mortgages_linked_to_property(wp.id, client_id, db)
    if linked:
        labels = ", ".join(sorted({str(m.label or m.id) for m in linked}))
        raise HTTPException(
            status_code=422,
            detail=(
                "Immobilie kann nicht deaktiviert/gelöscht werden: noch aktiv "
                f"verknüpfte Hypothek(en) vorhanden ({labels}). Bitte zuerst die "
                "Hypothek(en) umverknüpfen, deaktivieren oder löschen."
            ),
        )


def _validate_goal_link(client_id: str, data: dict, db: Session) -> None:
    """PENSION-POSITION-001 Option A (2026-09-15): Goal.linked_position_id war
    bislang ein blankes Optional[str] ohne jede Validierung -- konnte auf eine
    geloeschte, inaktive oder sogar fremde-Kunden-Position zeigen, ohne dass
    das beim Speichern je auffiel. Spiegelt exakt _validate_mortgage_link()
    oben: existiert, aktiv, gleicher Kunde -> sonst 422 statt stillem Datenmuell."""
    linked_position_id = data.get("linked_position_id")
    if not linked_position_id:
        return
    linked_position = db.query(WealthPosition).filter(
        WealthPosition.id == linked_position_id,
        WealthPosition.client_id == client_id,
        WealthPosition.is_active == 1,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if not linked_position:
        raise HTTPException(
            status_code=422,
            detail="Verknüpfte Vermögensposition muss eine aktive Position desselben Kunden sein",
        )


def _validate_inflow_position_link(client_id: str, linked_position_id, db: Session) -> None:
    """VORSORGE-TRANSFER-001 (2026-10-18): ein Zufluss darf nur auf eine
    aktive, externe Vorsorge-Position ("Anderes Vermögen") desselben Kunden
    verweisen -- nur dort ist er eine Umbuchung innerhalb des Gesamtvermoegens.
    Eine Beratungsvermoegens-Position wuerde im Beratungspfad selbst doppelt
    zaehlen; jede andere Position ist kein Vorsorgebezug."""
    if not linked_position_id:
        return
    from services.portfolio_engine_pension_positions import is_external_pension_position

    position = db.query(WealthPosition).filter(
        WealthPosition.id == linked_position_id,
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if position is None or not is_external_pension_position(position):
        raise HTTPException(
            status_code=422,
            detail=(
                "Verknüpfte Position muss eine aktive Vorsorge-Position "
                "(Anderes Vermögen) desselben Kunden sein."
            ),
        )


# ── PENSION-TRANSFER-LEDGER-001 (2026-10-19): Transfer-Guards ──────────────────
# Ein verknuepfter Zufluss IST der (einmalige) Vollbezug seiner Vorsorge-Quelle.
# Der Link wird deshalb in BEIDE Richtungen geschuetzt: die Quelle kann nicht
# deaktiviert/geloescht/umtypisiert werden, solange ein aktiver Link besteht
# (422 wie der Hypotheken-Guard, sonst wuerde der Zufluss still zu neuem
# Vermoegen), und je Quelle gibt
# es hoechstens einen aktiven Link (422; DB-Partial-Unique-Index als Backstop).


def _active_inflows_linked_to_position(
    position_id: str, client_id: str, db: Session, *, exclude_inflow_id: str | None = None,
) -> list:
    query = db.query(WealthInflow).filter(
        WealthInflow.linked_position_id == position_id,
        WealthInflow.client_id == client_id,
        WealthInflow.is_active == 1,
        WealthInflow.deleted_at.is_(None),
    )
    if exclude_inflow_id:
        query = query.filter(WealthInflow.id != exclude_inflow_id)
    return query.all()


def _block_if_pension_source_has_active_transfer(
    wp: WealthPosition, client_id: str, db: Session, *, updates: dict | None = None,
) -> None:
    """updates=None -> Loeschen. Sonst blockieren Deaktivieren und jede
    Aenderung, nach der die Position keine aktive externe Vorsorge mehr ist.
    Wert, Satz, Steuer, Label bleiben editierbar (fliessen in den Ledger)."""
    from types import SimpleNamespace

    from services.pension_transfer_ledger import REASON_SOURCE_LINKED
    from services.portfolio_engine_pension_positions import is_external_pension_position

    linked = _active_inflows_linked_to_position(wp.id, client_id, db)
    if not linked:
        return
    if updates is not None:
        deactivating = "is_active" in updates and not updates["is_active"]
        merged = SimpleNamespace(
            position_type=updates.get("position_type", wp.position_type),
            assignment=updates.get("assignment", wp.assignment),
            is_active=1,
            deleted_at=None,
        )
        if not deactivating and is_external_pension_position(merged):
            return
        action = "deaktiviert" if deactivating else "umklassifiziert"
    else:
        action = "gelöscht"
    labels = ", ".join(sorted({f"'{i.label or i.id}' ({i.expected_year})" for i in linked}))
    raise HTTPException(
        status_code=422,
        detail={
            "reason_code": REASON_SOURCE_LINKED,
            "message": (
                f"Vorsorge-Position kann nicht {action} werden: sie ist mit dem "
                f"Kapitalbezug {labels} verknüpft. Bitte zuerst diesen Vermögenszufluss "
                "löschen, deaktivieren oder die Verknüpfung entfernen."
            ),
        },
    )


def _already_linked_detail() -> dict:
    from services.pension_transfer_ledger import REASON_SOURCE_ALREADY_LINKED

    return {
        "reason_code": REASON_SOURCE_ALREADY_LINKED,
        "message": (
            "Diese Vorsorge-Position ist bereits mit einem aktiven Kapitalbezug "
            "verknüpft. Ein Vollbezug wird genau einmal gebucht – bitte den "
            "bestehenden Zufluss bearbeiten statt einen zweiten zu verknüpfen."
        ),
    }


def _block_if_pension_source_already_linked(
    client_id: str, linked_position_id, db: Session, *, exclude_inflow_id: str | None = None,
) -> None:
    if not linked_position_id:
        return
    if _active_inflows_linked_to_position(
        linked_position_id, client_id, db, exclude_inflow_id=exclude_inflow_id,
    ):
        raise HTTPException(status_code=422, detail=_already_linked_detail())


def _commit_inflow_or_422(db: Session) -> None:
    """Concurrency-Backstop: verletzt ein paralleler Write den partiellen
    Unique-Index, wird das als derselbe fachliche 422 gemeldet (kein 500)."""
    from services.pension_transfer_ledger import ACTIVE_LINK_INDEX_NAME

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        message = str(getattr(exc, "orig", exc))
        if ACTIVE_LINK_INDEX_NAME in message or "wealth_inflows.linked_position_id" in message:
            raise HTTPException(status_code=422, detail=_already_linked_detail()) from exc
        raise


# ── Wealth Positions ───────────────────────────────────────────────────────────

@router.get("/clients/{client_id}/wealth-positions", response_model=list[WealthPositionResponse])
def list_wealth_positions(
    client_id: str,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """C10.1: Standardmaessig nur aktive Positionen. include_inactive=true
    fuer Admin-/Audit-Sicht."""
    get_client_for_user_or_404(client_id, db, current_user)
    query = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None)
    )
    if not include_inactive:
        query = query.filter(WealthPosition.is_active == 1)
    return query.order_by(WealthPosition.assignment, WealthPosition.position_type).all()


@router.post("/clients/{client_id}/wealth-positions",
             response_model=WealthPositionResponse, status_code=201)
def create_wealth_position(
    client_id: str,
    body: WealthPositionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    data = body.model_dump()
    enforce_data_classification(data.pop("data_classification", None))
    _validate_position_projection_or_422(
        data.get("position_type"),
        data.get("assignment"),
        data.get("mortgage_amortization_rappen"),
        data.get("mortgage_amortization_type"),
        data.get("asset_expected_return_bps"),
    )
    require_property_write_allowed(data.get("position_type"), data)
    require_mortgage_type_allowed(data.get("position_type"), data.get("mortgage_type"))
    client = get_client_for_user_or_404(client_id, db, current_user)
    _require_known_currency_or_422(db, data.get("currency"))
    now = _now()
    # Convert booleans to integers for SQLite
    for bool_field in ("pension_wef_possible", "is_available_for_goal_funding"):
        if bool_field in data and data[bool_field] is not None:
            data[bool_field] = 1 if data[bool_field] else 0
    _validate_mortgage_link(client_id, data, db)
    _validate_no_manual_flow_duplicated_by_new_position(
        client_id,
        data.get("position_type"),
        data.get("assignment"),
        data.get("current_value_rappen"),
        db,
    )
    wp = WealthPosition(
        id=new_uuid(), client_id=client_id,
        is_active=1, created_at=now, updated_at=now,
        **data
    )
    db.add(wp)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_positions", record_id=wp.id, action="CREATE",
        client_id=client_id)
    db.commit()
    db.refresh(wp)
    _invalidate_advisory_cache_for_client(client_id, db)
    return wp


_ALLOC_FIELDS = (
    "alloc_equities_bps", "alloc_bonds_bps", "alloc_real_estate_bps",
    "alloc_liquidity_bps", "alloc_alternatives_bps",
)


@router.put("/clients/{client_id}/wealth-positions/{wp_id}",
            response_model=WealthPositionResponse)
def update_wealth_position(
    client_id: str, wp_id: str,
    body: WealthPositionUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    updates = body.model_dump(exclude_unset=True)
    enforce_data_classification(updates.pop("data_classification", None))
    get_client_for_user_or_404(client_id, db, current_user)
    wp = db.query(WealthPosition).filter(
        WealthPosition.id == wp_id,
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None)
    ).first()
    if not wp:
        raise HTTPException(status_code=404, detail="Vermögensposition nicht gefunden")
    _require_valid_changed_inputs_or_422(db, wp, updates, "position")
    _validate_position_projection_or_422(
        wp.position_type,
        updates.get("assignment", wp.assignment),
        updates.get(
            "mortgage_amortization_rappen",
            wp.mortgage_amortization_rappen,
        ),
        updates.get(
            "mortgage_amortization_type",
            wp.mortgage_amortization_type,
        ),
        updates.get(
            "asset_expected_return_bps",
            wp.asset_expected_return_bps,
        ),
    )
    # N-913-05: gegen den zusammengefuehrten Zustand pruefen (z. B. Vehikelwechsel
    # zur Police bei gesetztem Goal-Funding-Flag), nicht nur gegen die gesendeten Felder.
    merged_gate_fields = ("is_available_for_goal_funding", "goal_funding_method", "asset_expected_return_bps",
                          "pension_vehicle")
    require_property_write_allowed(
        wp.position_type, {f: updates.get(f, getattr(wp, f, None)) for f in merged_gate_fields},
    )
    if "mortgage_type" in updates:
        require_mortgage_type_allowed(wp.position_type, updates["mortgage_type"], wp.mortgage_type)
    # C10.2: exclude_unset erlaubt explizites Null-Setzen ("clear"). exclude_none
    # haette ein None-Update verschluckt und keine Felder gecleared.
    # C10.2: Wenn alloc_*-Felder im Update sind, muss die GEMERGTE Verteilung
    # eine konsistente Summe ergeben (entweder alle 0 = Default-Mix wird genutzt
    # oder Summe = 10000). Partial-Updates duerfen keine 7000-Summe erzeugen.
    if any(f in updates for f in _ALLOC_FIELDS):
        merged = {f: int(updates.get(f, getattr(wp, f, 0)) or 0) for f in _ALLOC_FIELDS}
        total = sum(merged.values())
        # VORSORGE-EXPOSURE-001: auch Vorsorge darf eine Aufteilung tragen.
        if wp.position_type not in ("Depot", "Vorsorge") and total != 0:
            raise HTTPException(
                status_code=422,
                detail=(
                    "alloc_*-Felder sind ausschliesslich für Depot- und "
                    "Vorsorge-Positionen zulässig."
                ),
            )
        # KN3-B / E2E3-08: ein Depot braucht immer eine vollstaendige Aufteilung
        # (keine angenommene Aufteilung); Vorsorge darf weiter "alle 0" tragen.
        # KN4-B / N-917R3-08: gleiche Toleranz wie die Oberflaeche (100.0 % nach
        # Rundung auf 0.1 %); der Rundungsrest wird auf exakt 10'000 bps normiert.
        if wp.position_type == "Depot" and not allocation_total_is_100(total):
            raise HTTPException(status_code=422, detail=depot_allocation_message(total))
        if total != 0 and not allocation_total_is_100(total):
            raise HTTPException(
                status_code=422,
                detail=(
                    "Die Aufteilung muss zusammen 100 % ergeben oder ganz leer bleiben "
                    f"(erfasst: {total / 100:g} %)."
                ),
            )
        if total:
            updates.update(normalized_allocation(merged))
    _validate_mortgage_link(client_id, updates, db)
    if (
        "is_active" in updates
        and not updates["is_active"]
        and int(getattr(wp, "is_active", 1) or 0) == 1
    ):
        _block_if_property_has_active_linked_mortgages(wp, client_id, db)
    _block_if_pension_source_has_active_transfer(wp, client_id, db, updates=updates)
    _validate_no_manual_flow_duplicated_by_position_update(client_id, wp, updates, db)
    if (
        "is_active" in updates
        and not updates["is_active"]
        and int(getattr(wp, "is_active", 1) or 0) == 1
    ):
        _retire_adjusted_cashflows_of_position(client_id, wp_id, db, current_user)
    for field, value in updates.items():
        if isinstance(value, bool):
            value = 1 if value else 0
        setattr(wp, field, value)
    # C10.2: updated_at darf nach Update nicht stale bleiben.
    wp.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_positions", record_id=wp_id, action="UPDATE",
        client_id=client_id)
    db.commit()
    db.refresh(wp)
    _invalidate_advisory_cache_for_client(client_id, db)
    return wp


@router.delete("/clients/{client_id}/wealth-positions/{wp_id}", status_code=204)
def delete_wealth_position(
    client_id: str, wp_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    get_client_for_user_or_404(client_id, db, current_user)
    wp = db.query(WealthPosition).filter(
        WealthPosition.id == wp_id,
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None)
    ).first()
    if not wp:
        raise HTTPException(status_code=404, detail="Vermögensposition nicht gefunden")
    _block_if_property_has_active_linked_mortgages(wp, client_id, db)
    _block_if_pension_source_has_active_transfer(wp, client_id, db)
    wp.deleted_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_positions", record_id=wp_id, action="DELETE",
        client_id=client_id)
    _retire_adjusted_cashflows_of_position(client_id, wp_id, db, current_user)
    db.commit()
    _invalidate_advisory_cache_for_client(client_id, db)


# ── Cashflows ──────────────────────────────────────────────────────────────────

def _active_adjusted_rows(client_id: str, db: Session) -> list[Cashflow]:
    return db.query(Cashflow).filter(
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None),
        Cashflow.is_active == 1,
        Cashflow.id.like("auto.%"),
    ).all()


def _retire_adjusted_cashflows_of_position(client_id: str, wp_id: str, db: Session, current_user: User) -> None:
    """H-299 P3: faellt die Quellposition weg (geloescht/deaktiviert), endet auch
    die uebernommene Zeile -- sonst liefe z. B. die Miete eines verkauften
    Hauses still weiter. Im Audit-Log als eigene Loeschung sichtbar."""
    now = _now()
    for cf in _active_adjusted_rows(client_id, db):
        target = adjusted_derived_target(cf.id) or ""
        if target.split(":")[-1] != str(wp_id):
            continue
        cf.deleted_at = now
        cf.is_active = 0
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="cashflows", record_id=cf.id, action="DELETE",
            client_id=client_id)




@router.get("/clients/{client_id}/cashflows", response_model=list[CashflowResponse])
def list_cashflows(
    client_id: str,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """C10.1: Standardmaessig nur aktive Cashflows. include_inactive=true
    fuer Admin-/Audit-Sicht."""
    get_client_for_user_or_404(client_id, db, current_user)
    query = db.query(Cashflow).filter(
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None)
    )
    if not include_inactive:
        query = query.filter(Cashflow.is_active == 1)
    return query.order_by(Cashflow.cashflow_type, Cashflow.label).all()


@router.post("/clients/{client_id}/cashflows",
             response_model=CashflowResponse, status_code=201)
def create_cashflow(
    client_id: str,
    body: CashflowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    payload = body.model_dump()
    enforce_data_classification(payload.pop("data_classification", None))
    client = get_client_for_user_or_404(client_id, db, current_user)
    _require_known_currency_or_422(db, payload.get("currency"))
    now = _now()
    data = _normalize_cashflow_payload(payload)
    _validate_no_mortgage_amortization_double_count(client_id, data, db)
    cf = Cashflow(
        id=new_uuid(), client_id=client_id,
        is_active=1, created_at=now, updated_at=now,
        is_inflation_linked=1 if data.get("is_inflation_linked") else 0,
        **{k: v for k, v in data.items() if k != "is_inflation_linked"}
    )
    db.add(cf)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="cashflows", record_id=cf.id, action="CREATE",
        client_id=client_id)
    db.commit()
    db.refresh(cf)
    _invalidate_advisory_cache_for_client(client_id, db)
    return cf


@router.delete("/clients/{client_id}/cashflows/{cf_id}", status_code=204)
def delete_cashflow(
    client_id: str, cf_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    get_client_for_user_or_404(client_id, db, current_user)
    cf = db.query(Cashflow).filter(
        Cashflow.id == cf_id,
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None)
    ).first()
    if not cf:
        raise HTTPException(status_code=404, detail="Cashflow nicht gefunden")
    cf.deleted_at = _now()
    cf.is_active = 0
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="cashflows", record_id=cf_id, action="DELETE",
        client_id=client_id)
    db.commit()
    _invalidate_advisory_cache_for_client(client_id, db)


@router.put("/clients/{client_id}/cashflows/{cf_id}", response_model=CashflowResponse)
def update_cashflow(
    client_id: str, cf_id: str,
    body: CashflowUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    updates = body.model_dump(exclude_unset=True)
    enforce_data_classification(updates.pop("data_classification", None))
    get_client_for_user_or_404(client_id, db, current_user)
    cf = db.query(Cashflow).filter(
        Cashflow.id == cf_id,
        Cashflow.client_id == client_id,
        Cashflow.deleted_at.is_(None)
    ).first()
    if not cf:
        raise HTTPException(status_code=404, detail="Cashflow nicht gefunden")
    _require_valid_changed_inputs_or_422(db, cf, updates, "cashflow")
    updates = _normalize_cashflow_payload(updates, cf)
    _validate_no_mortgage_amortization_double_count(client_id, updates, db, existing=cf)
    for field, value in updates.items():
        if isinstance(value, bool):
            value = 1 if value else 0
        setattr(cf, field, value)
    cf.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="cashflows", record_id=cf_id, action="UPDATE",
        client_id=client_id)
    db.commit()
    db.refresh(cf)
    _invalidate_advisory_cache_for_client(client_id, db)
    return cf


# ── Goals ──────────────────────────────────────────────────────────────────────

@router.get("/mandates/{mandate_id}/goals", response_model=list[GoalResponse])
def list_goals(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    return db.query(Goal).filter(
        Goal.mandate_id == mandate_id,
        Goal.deleted_at.is_(None),
        Goal.is_active == 1
    ).order_by(Goal.rank).all()


@router.post("/mandates/{mandate_id}/goals", response_model=GoalResponse, status_code=201)
def create_goal(
    mandate_id: str,
    body: GoalCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    payload = body.model_dump()
    enforce_data_classification(payload.pop("data_classification", None))
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    data = _normalize_goal_payload(payload)
    _validate_goal_link(mandate.client_id, data, db)
    # Sprint 2026-06-06 Fix: Rang-Konflikt auto-aufloesen statt 409. Hintergrund:
    # Frontend mapped Haerte->Rang naiv (Hart=1, Primaer=2, Opp=3), so dass max
    # 3 Goals erfassbar waren. Loesung: bei Conflict auto-shift auf max+1.
    data["rank"] = _resolve_goal_rank_conflict(mandate_id, int(data["rank"]), db)
    now = _now()
    goal = Goal(
        id=new_uuid(),
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        is_active=1,
        is_ongoing=1 if data.get("is_ongoing") else 0,
        created_at=now,
        updated_at=now,
        **{k: v for k, v in data.items() if k not in ("is_ongoing",)}
    )
    db.add(goal)
    # Sprint 2026-06-08 Fix B: Achievability-Scores anderer Goals invalidieren —
    # neues Goal aendert die Reserve-/Wachstums-Konkurrenz.
    _invalidate_achievement_scores_for_mandate(mandate_id, db)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="goals", record_id=goal.id, action="CREATE",
        mandate_id=mandate_id, client_id=mandate.client_id)
    db.commit()
    db.refresh(goal)
    invalidate_advisory_cache(mandate_id)
    return goal


@router.put("/mandates/{mandate_id}/goals/order", response_model=list[GoalResponse])
def reorder_goals(
    mandate_id: str,
    body: GoalOrderUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    """Schreibt die vollstaendige Ziel-Reihenfolge atomar (ADR-10c).

    Muss VOR ``/goals/{goal_id}`` registriert sein, sonst faengt die
    Einzelziel-Route den Pfad ``order`` ab.
    """
    from sqlalchemy.exc import OperationalError

    from services.goal_reorder import (
        GOAL_ORDER_CHANGED_DETAIL,
        GoalOrderConflictError,
        GoalOrderError,
        acquire_goal_order_write_lock,
        is_goal_order_lock_conflict,
        is_goal_rank_unique_violation,
        resolve_goal_order,
    )

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # N-868-2: Sperre VOR dem Lesen, damit die expected_goal_ids-Pruefung
    # (CAS) und das Schreiben denselben, nicht mehr aenderbaren Stand sehen.
    try:
        acquire_goal_order_write_lock(db)
    except OperationalError as exc:
        db.rollback()
        if "locked" in str(getattr(exc, "orig", exc)).lower():
            raise HTTPException(status_code=409, detail=GOAL_ORDER_CHANGED_DETAIL) from exc
        raise
    try:
        goals = (
            db.query(Goal)
            .filter(
                Goal.mandate_id == mandate_id,
                Goal.deleted_at.is_(None),
                Goal.is_active == 1,
            )
            # H-868-D1: feste Sperrreihenfolge (PG FOR UPDATE), sonst koennen
            # zwei Reorders Zeilensperren gegenlaeufig nehmen -> Deadlock.
            .order_by(Goal.id)
            .with_for_update()
            .populate_existing()
            .all()
        )
    except OperationalError as exc:
        # H-868-D1: PG-Deadlock/Lock-Timeout entsteht beim SELECT, nicht in
        # acquire_goal_order_write_lock -> ebenfalls 409 statt 500.
        db.rollback()
        if is_goal_order_lock_conflict(exc):
            raise HTTPException(status_code=409, detail=GOAL_ORDER_CHANGED_DETAIL) from exc
        raise
    try:
        new_ranks = resolve_goal_order(goals, body.goal_ids, body.expected_goal_ids)
    except GoalOrderConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoalOrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        changed = _write_goal_ranks(db, goals, new_ranks, mandate, current_user)
    except IntegrityError as exc:
        # N-868-2, Restfall ohne Sperre (z.B. bereits laufende Transaktion):
        # ein paralleler Reorder hat dazwischen committet. Kein 500, kein
        # Teilstand -- der Client laedt neu und sortiert erneut.
        db.rollback()
        if is_goal_rank_unique_violation(exc):
            raise HTTPException(status_code=409, detail=GOAL_ORDER_CHANGED_DETAIL) from exc
        raise
    except OperationalError as exc:
        db.rollback()
        if is_goal_order_lock_conflict(exc):
            raise HTTPException(status_code=409, detail=GOAL_ORDER_CHANGED_DETAIL) from exc
        raise
    if changed:
        invalidate_advisory_cache(mandate_id)
    return sorted(goals, key=lambda g: int(g.rank))


def _write_goal_ranks(db: Session, goals, new_ranks: dict, mandate, current_user) -> bool:
    """Schreibt die neuen Raenge in zwei Phasen und committet."""
    mandate_id = mandate.id
    now = _now()
    moved = [goal for goal in goals if int(goal.rank or 0) != new_ranks[str(goal.id)]]
    changed = bool(moved)
    if moved:
        # N-865-1: Der partielle Unique-Index ux_goals_rank_active (Rohschema,
        # Desktop/SQLite) wird nach JEDER Zeile geprueft. Ein direktes
        # zeilenweises Umschreiben kollidierte beim ersten Tausch mit dem noch
        # unveraenderten Nachbarn -> IntegrityError -> 500. Deshalb zwei
        # Phasen in derselben Transaktion:
        #   1) verschobene Ziele auf Zwischenraenge OBERHALB aller belegten
        #      Raenge (CHECK rank >= 1 verbietet negative Werte), flush;
        #   2) Zielraenge setzen. Unverschobene Ziele halten bereits ihren
        #      Zielrang, die Zwischenraenge sind paarweise verschieden.
        # Der Audit protokolliert nur den Endzustand (ein UPDATE je Ziel).
        offset = max([int(goal.rank or 0) for goal in goals] + [len(goals)])
        for goal in moved:
            goal.rank = offset + new_ranks[str(goal.id)]
        db.flush()
        for goal in moved:
            goal.rank = new_ranks[str(goal.id)]
            goal.updated_at = now
            log(db, user_id=current_user.id, user_name=current_user.full_name,
                table_name="goals", record_id=goal.id, action="UPDATE",
                mandate_id=mandate_id, client_id=mandate.client_id)
    if changed:
        _invalidate_achievement_scores_for_mandate(mandate_id, db)
    db.commit()
    return changed


GOAL_RANK_ADJUSTED_NOTICE = (
    "Priorität angepasst – der frühere Rang ist inzwischen belegt, das Ziel "
    "steht jetzt am Ende. Bitte Reihenfolge prüfen und Strategie neu berechnen."
)
# H-868-D2: Reaktivierung mit ausdruecklichem, aber belegtem Wunschrang; das
# Ziel behaelt seinen frueheren (freien) Rang.
GOAL_RANK_REQUEST_NOT_APPLIED_NOTICE = (
    "Gewünschte Priorität nicht übernommen – der gewünschte Rang ist belegt, "
    "das Ziel behält seinen früheren Rang. Reihenfolge bitte über „Reihenfolge "
    "festlegen“ ändern und Strategie neu berechnen."
)


@router.put("/mandates/{mandate_id}/goals/{goal_id}", response_model=GoalResponse)
def update_goal(
    mandate_id: str, goal_id: str,
    body: GoalUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    updates = body.model_dump(exclude_unset=True)
    enforce_data_classification(updates.pop("data_classification", None))
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    goal = db.query(Goal).filter(
        Goal.id == goal_id,
        Goal.mandate_id == mandate_id,
        Goal.deleted_at.is_(None)
    ).first()
    if not goal:
        raise HTTPException(status_code=404, detail="Ziel nicht gefunden")
    _require_valid_changed_inputs_or_422(db, goal, updates, "goal")
    updates = _normalize_goal_payload(updates, goal)
    _validate_goal_link(mandate.client_id, updates, db)
    new_rank = updates.get("rank")
    requested_rank = int(new_rank) if new_rank is not None else None
    if new_rank is not None and int(new_rank) != int(goal.rank or 0):
        # Sprint 2026-06-06 Fix: Rang-Konflikt beim Update auto-aufloesen statt 409.
        updates["rank"] = _resolve_goal_rank_conflict(
            mandate_id, int(new_rank), db, existing_id=goal_id,
        )
    rank_adjustment: tuple[int, int] | None = None
    rank_notice = GOAL_RANK_ADJUSTED_NOTICE
    previous_rank = int(goal.rank or 0)
    if updates.get("is_active") and not int(goal.is_active or 0):
        # N-865-1 (Geschwister-Pfad): Ein reaktiviertes Ziel tritt wieder
        # unter ux_goals_rank_active. Belegt inzwischen ein aktives Ziel
        # seinen Rang, wuerde der Commit am Index scheitern (500).
        # N-868-3 (Entscheid Owner-Vertretung): frueherer Rang frei -> das
        # Ziel behaelt ihn; belegt -> ans Ende, aber NICHT still: Response
        # und Audit nennen alten und neuen Rang, weil der Rang die
        # Prioritaet (Gewicht, Hauptziel) bestimmt. Das Ziel selbst ist noch
        # inaktiv und zaehlt in der Belegt-Pruefung nicht.
        wanted = int(updates.get("rank") or goal.rank or 1)
        updates["rank"] = _resolve_goal_rank_conflict(mandate_id, wanted, db)
        if int(updates["rank"]) != wanted:
            rank_adjustment = (requested_rank or wanted, int(updates["rank"]))
        elif requested_rank is not None and requested_rank != int(updates["rank"]):
            # H-868-D2: Der ausdrueckliche Wunschrang war belegt, der fruehere
            # Rang ist frei. Kein Hochstufen per Edit (GOAL-RANK-HARDNESS-
            # ROUNDTRIP-001), aber der verworfene Wunsch wird nicht still
            # uebergangen: Response-Hinweis und Rang-Audit (Wunsch -> Ergebnis).
            rank_adjustment = (requested_rank, int(updates["rank"]))
            rank_notice = GOAL_RANK_REQUEST_NOT_APPLIED_NOTICE
    for field, value in updates.items():
        if isinstance(value, bool):
            value = 1 if value else 0
        setattr(goal, field, value)
    # Sprint 2026-06-08 Fix B: Achievability invalidieren — Goal-Target-Aenderung
    # macht alle gespeicherten Scores potenziell stale.
    _invalidate_achievement_scores_for_mandate(mandate_id, db)
    # N-873-02: Das unveraenderliche Audit haelt nur tatsaechliche Werte fest:
    # "rank" = bisheriger -> neuer Rang (nur bei echtem Wechsel). Ein
    # verworfener Wunschrang (H-868-D2) ist ein eigener Eintrag
    # "rank_requested", nie ein angeblicher Altwert.
    final_rank = int(updates.get("rank", previous_rank) or 0)
    rank_audit = (
        {"field_name": "rank", "old_value": str(previous_rank), "new_value": str(final_rank)}
        if rank_adjustment and final_rank != previous_rank else {}
    )
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="goals", record_id=goal_id, action="UPDATE",
        mandate_id=mandate_id, client_id=mandate.client_id, **rank_audit)
    if rank_adjustment and requested_rank is not None and requested_rank != final_rank:
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="goals", record_id=goal_id, action="UPDATE",
            mandate_id=mandate_id, client_id=mandate.client_id,
            field_name="rank_requested", old_value=None, new_value=str(requested_rank))
    db.commit()
    db.refresh(goal)
    invalidate_advisory_cache(mandate_id)
    if rank_adjustment:
        return GoalResponse.model_validate(goal).model_copy(update={
            "rank_adjusted_from": rank_adjustment[0],
            "rank_adjusted_to": rank_adjustment[1],
            "rank_adjustment_notice": rank_notice,
        })
    return goal


@router.delete("/mandates/{mandate_id}/goals/{goal_id}", status_code=204)
def delete_goal(
    mandate_id: str, goal_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    goal = db.query(Goal).filter(
        Goal.id == goal_id,
        Goal.mandate_id == mandate_id,
        Goal.deleted_at.is_(None)
    ).first()
    if not goal:
        raise HTTPException(status_code=404, detail="Ziel nicht gefunden")
    goal.deleted_at = _now()
    goal.is_active = 0
    # Sprint 2026-06-08 Fix B: Achievability invalidieren — geloeschtes Goal
    # aendert Reserve-/Wachstums-Konkurrenz der verbleibenden Goals.
    _invalidate_achievement_scores_for_mandate(mandate_id, db)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="goals", record_id=goal_id, action="DELETE",
        mandate_id=mandate_id, client_id=mandate.client_id)
    db.commit()
    invalidate_advisory_cache(mandate_id)


# ── Goal Revision Decisions (GOAL-REVISION-DECISION-001) ─────────────────────

def _active_goal_or_404(mandate_id: str, goal_id: str, db: Session) -> Goal:
    goal = db.query(Goal).filter(
        Goal.id == goal_id,
        Goal.mandate_id == mandate_id,
        Goal.deleted_at.is_(None),
        Goal.is_active == 1,
    ).first()
    if not goal:
        raise HTTPException(status_code=404, detail="Ziel nicht gefunden")
    return goal


@router.get("/mandates/{mandate_id}/goals/{goal_id}/revision-decisions")
def list_goal_revision_decisions(
    mandate_id: str, goal_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Append-only Historie der Herabstufungs-Entscheidungen eines Ziels,
    juengste zuerst, je mit Gueltigkeit gegen den AKTUELLEN Zielstand."""
    from models.wealth import GoalRevisionDecision
    from services.goal_revision_decision import goal_revision_view

    _get_mandate_or_404(mandate_id, db, current_user)
    goal = _active_goal_or_404(mandate_id, goal_id, db)
    rows = (
        db.query(GoalRevisionDecision)
        .filter(GoalRevisionDecision.goal_id == goal.id)
        .order_by(GoalRevisionDecision.sequence_no.desc())
        .all()
    )
    return [goal_revision_view(goal, row, db) for row in rows]


@router.post("/mandates/{mandate_id}/goals/{goal_id}/revision-decisions", status_code=201)
def create_goal_revision_decision(
    mandate_id: str, goal_id: str,
    body: GoalRevisionDecisionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    """Ziel als nachrangiges Wunschziel einstufen (GoalRevisionDecisionV1).

    Die Engine schlaegt das nur vor (lokal keine zulaessige Allokation mit
    ausreichender Sicherheit gefunden); wirksam wird es erst mit dieser
    expliziten, begruendeten Berater-Entscheidung. Fail-closed vor jeder
    Mutation: Begruendungsqualitaet (422), Engine-Evidenz der aktuellen
    Strategie zum aktuellen Zielstand mit Vorschlag (409), keine bereits
    wirksame Decision (409)."""
    import json

    from models.allocation import TargetAllocation
    from services.goal_revision_decision import (
        GoalRevisionError,
        decision_snapshot,
        goal_revision_view,
        record_goal_revision_decision,
    )

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    goal = _active_goal_or_404(mandate_id, goal_id, db)
    allocation = (
        db.query(TargetAllocation)
        .filter(TargetAllocation.mandate_id == mandate_id, TargetAllocation.is_current == 1)
        .order_by(TargetAllocation.version.desc())
        .first()
    )
    try:
        decision = record_goal_revision_decision(
            db, goal=goal, mandate=mandate, allocation=allocation,
            actor_id=current_user.id, reason=body.reason, new_uuid=new_uuid,
            displayed_rows=displayed_goal_rows(db, mandate) if allocation is not None else None,  # mcq4 (N7)
        )
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="goal_revision_decisions", record_id=decision.id, action="CREATE",
            field_name="goal_revision", old_value=str(decision.previous_hardness),
            new_value=json.dumps(decision_snapshot(decision), sort_keys=True, ensure_ascii=False),
            mandate_id=mandate_id, client_id=mandate.client_id)
        # Die Ziel-Konkurrenz aendert sich -> gespeicherte Scores veraltet.
        _invalidate_achievement_scores_for_mandate(mandate_id, db)
        db.commit()
    except GoalRevisionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason_code": exc.reason_code, "message": str(exc)},
        ) from exc
    except IntegrityError as exc:
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "concurrent_decision",
                "message": "Parallel wurde bereits eine Entscheidung erfasst. Bitte neu laden.",
            },
        ) from exc
    invalidate_advisory_cache(mandate_id)
    return goal_revision_view(goal, decision, db)


# ── Planning Assumptions ───────────────────────────────────────────────────────

@router.get("/mandates/{mandate_id}/planning-assumptions/current",
            response_model=PlanningAssumptionResponse)
def get_planning_assumptions(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    pa = db.query(PlanningAssumption).filter(
        PlanningAssumption.mandate_id == mandate_id,
        PlanningAssumption.is_current == 1,
        PlanningAssumption.deleted_at.is_(None)
    ).first()
    if not pa:
        raise HTTPException(status_code=404, detail="Keine Planungsannahmen gefunden")
    return pa


@router.get("/mandates/{mandate_id}/planning-assumptions")
def get_planning_assumptions_ui(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    _get_mandate_or_404(mandate_id, db, current_user)
    pa = db.query(PlanningAssumption).filter(
        PlanningAssumption.mandate_id == mandate_id,
        PlanningAssumption.is_current == 1,
        PlanningAssumption.deleted_at.is_(None)
    ).order_by(PlanningAssumption.version.desc()).first()
    if not pa:
        return {"inflation_assumption_bps": None}
    return {
        "id": pa.id,
        "inflation_assumption_bps": pa.inflation_assumption_bps,
        "retirement_age_primary": pa.retirement_age_primary,
        "retirement_age_partner": pa.retirement_age_partner,
        "life_expectancy_primary": pa.life_expectancy_primary,
        "life_expectancy_partner": pa.life_expectancy_partner,
        "notes": pa.notes,
    }


@router.put("/mandates/{mandate_id}/planning-assumptions")
def upsert_planning_assumptions(
    mandate_id: str,
    body: PlanningAssumptionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    now = _now()
    today = validity_day()
    payload = body.model_dump(exclude_unset=True)
    # sec-f4 (2026-08-02): Phase-0-Gate fehlte fuer Planning-Assumptions -- analog
    # create_wealth_inflow/update_wealth_inflow nachgezogen (PlanningAssumption-
    # Model hat keine data_classification-Spalte, Feld dient nur der Enforcement).
    enforce_data_classification(payload.pop("data_classification", None))
    # 2026-07-25 (Generalaudit, Wave 13): with_for_update() ergaenzt -- fehlte
    # hier, obwohl der Sibling-Endpoint create_planning_assumptions (unten)
    # denselben Anchor-Lookup bereits korrekt lockt (Race-Hardening, analog
    # profiling.py). Zwei nahezu gleichzeitige PUT-Requests (Doppelklick/
    # Retry) haetten zwei is_current=1-Versionen erzeugen koennen.
    existing = db.query(PlanningAssumption).filter(
        PlanningAssumption.mandate_id == mandate_id,
        PlanningAssumption.is_current == 1,
        PlanningAssumption.deleted_at.is_(None)
    ).with_for_update().order_by(PlanningAssumption.version.desc()).first()
    if existing:
        # rp-ueberarbeitung: Upsert legt eine NEUE Version an (versioning), nicht
        # eine UPDATE in-place. Felder die im neuen Body nicht gesetzt sind,
        # werden aus der vorigen Version uebernommen.
        full: dict = {}
        for field_name in PlanningAssumptionCreate.model_fields:
            # sec-f4 (2026-08-02): data_classification ist ein reines Enforcement-
            # Feld ohne Spalten-Pendant auf dem PlanningAssumption-Model -- oben
            # bereits aus payload gepoppt, hier ebenfalls auslassen, sonst wuerde
            # PlanningAssumption(**full) mit einem unbekannten Kwarg fehlschlagen.
            if field_name == "data_classification":
                continue
            full[field_name] = getattr(existing, field_name, None)
        full.update(payload)
        prev_id = existing.id
        prev_version = int(existing.version or 0)
        existing.is_current = 0
        existing.valid_to = today
        pa = PlanningAssumption(
            id=new_uuid(),
            mandate_id=mandate_id,
            client_id=mandate.client_id,
            version=prev_version + 1,
            is_current=1,
            valid_from=today,
            supersedes_id=prev_id,
            created_at=now,
            updated_at=now,
            **full,
        )
        db.add(pa)
        log(db, user_id=current_user.id, user_name=current_user.full_name,
            table_name="planning_assumptions", record_id=pa.id, action="CREATE",
            mandate_id=mandate_id, client_id=mandate.client_id)
        db.commit()
        invalidate_advisory_cache(mandate_id)
        return {"ok": True, "inflation_assumption_bps": pa.inflation_assumption_bps}

    pa = PlanningAssumption(
        id=new_uuid(),
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        version=1,
        is_current=1,
        valid_from=today,
        created_at=now,
        updated_at=now,
        **payload,
    )
    db.add(pa)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="planning_assumptions", record_id=pa.id, action="CREATE",
        mandate_id=mandate_id, client_id=mandate.client_id)
    db.commit()
    invalidate_advisory_cache(mandate_id)
    return {"ok": True, "inflation_assumption_bps": pa.inflation_assumption_bps}


@router.post("/mandates/{mandate_id}/planning-assumptions",
             response_model=PlanningAssumptionResponse, status_code=201)
def create_planning_assumptions(
    mandate_id: str,
    body: PlanningAssumptionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor)
):
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    now = _now()
    today = validity_day()
    data = body.model_dump()
    # sec-f4 (2026-08-02): Phase-0-Gate fehlte fuer Planning-Assumptions -- analog
    # create_wealth_inflow nachgezogen (PlanningAssumption-Model hat keine
    # data_classification-Spalte, Feld dient nur der Enforcement).
    enforce_data_classification(data.pop("data_classification", None))
    # Supersede previous (Race-Hardening, siehe profiling.py).
    prev = db.query(PlanningAssumption).filter(
        PlanningAssumption.mandate_id == mandate_id,
        PlanningAssumption.is_current == 1,
        PlanningAssumption.deleted_at.is_(None)
    ).with_for_update().first()
    prev_version = 0
    prev_id = None
    if prev:
        prev.is_current = 0
        prev.valid_to = today
        prev_id = prev.id
        prev_version = prev.version
    pa = PlanningAssumption(
        id=new_uuid(),
        mandate_id=mandate_id,
        client_id=mandate.client_id,
        version=prev_version + 1,
        is_current=1,
        valid_from=today,
        supersedes_id=prev_id,
        created_at=now,
        updated_at=now,
        **data
    )
    db.add(pa)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="planning_assumptions", record_id=pa.id, action="CREATE",
        mandate_id=mandate_id, client_id=mandate.client_id)
    db.commit()
    db.refresh(pa)
    invalidate_advisory_cache(mandate_id)
    return pa


# ─────────────────────────────────────────────────────────────────────────────
# Sprint A1 (2026-05-06): WealthInflow CRUD
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/clients/{client_id}/wealth-inflows", response_model=list[WealthInflowResponse])
def list_wealth_inflows(
    client_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    get_client_for_user_or_404(client_id, db, current_user)
    return db.query(WealthInflow).filter(
        WealthInflow.client_id == client_id,
        WealthInflow.deleted_at.is_(None),
    ).order_by(WealthInflow.expected_year.asc(), WealthInflow.created_at.asc()).all()


@router.post("/clients/{client_id}/wealth-inflows",
             response_model=WealthInflowResponse, status_code=201)
def create_wealth_inflow(
    client_id: str,
    body: WealthInflowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    data = body.model_dump()
    # rls-3 (2026-07-23): Phase-0-Gate fehlte fuer Wealth-Inflows -- analog zu
    # create_cashflow/create_goal/create_wealth_position nachgezogen
    # (WealthInflow-Model hat keine data_classification-Spalte, Feld dient nur
    # der Enforcement).
    enforce_data_classification(data.pop("data_classification", None))
    client = get_client_for_user_or_404(client_id, db, current_user)
    if body.mandate_id:
        # Ownership alone is insufficient: a mandate of another owned client
        # would make the inflow disappear from both clients' engine queries.
        inflow_mandate = get_mandate_for_user_or_404(
            body.mandate_id,
            db,
            current_user,
        )
        if str(inflow_mandate.client_id) != str(client_id):
            raise HTTPException(
                status_code=422,
                detail="Mandat und Vermoegenszufluss muessen zum selben Client gehoeren.",
            )
    _validate_inflow_position_link(client_id, body.linked_position_id, db)
    _block_if_pension_source_already_linked(client_id, body.linked_position_id, db)
    now = _now()
    inflow = WealthInflow(
        id=new_uuid(),
        client_id=client_id,
        created_at=now,
        updated_at=now,
        **data,
    )
    db.add(inflow)
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_inflows", record_id=inflow.id, action="CREATE",
        client_id=client_id, mandate_id=body.mandate_id)
    _commit_inflow_or_422(db)
    db.refresh(inflow)
    _invalidate_advisory_cache_for_client(client_id, db)
    return inflow


@router.put("/wealth-inflows/{inflow_id}", response_model=WealthInflowResponse)
def update_wealth_inflow(
    inflow_id: str,
    body: WealthInflowUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    inflow = db.query(WealthInflow).filter(
        WealthInflow.id == inflow_id,
        WealthInflow.deleted_at.is_(None),
    ).first()
    if not inflow:
        raise HTTPException(status_code=404, detail="Vermögenszufluss nicht gefunden")
    # Ownership via client
    get_client_for_user_or_404(inflow.client_id, db, current_user)
    payload = body.model_dump(exclude_unset=True)
    # rls-3 (2026-07-23): Phase-0-Gate analog update_cashflow/update_goal/
    # update_wealth_position.
    enforce_data_classification(payload.pop("data_classification", None))
    # Validate the complete post-update state. A partial PATCH-like PUT must
    # not be able to turn a valid one-time inflow into an incomplete recurring
    # row that the projection would otherwise silently omit.
    merged_state = {
        field: payload.get(field, getattr(inflow, field, None))
        for field in WealthInflowCreate.model_fields
        if field != "data_classification"
    }
    try:
        WealthInflowCreate.model_validate(merged_state)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # PENSION-TRANSFER-LEDGER-001: der Link wird am GEMERGTEN Zustand
    # geprueft -- auch Reaktivieren eines alten Links und Re-Link eines
    # anderen Zuflusses duerfen keinen zweiten aktiven Bezug erzeugen.
    merged_link = merged_state.get("linked_position_id")
    merged_active = int(payload.get("is_active", inflow.is_active) or 0) == 1
    # TENANT-ISOLATION-NEW-TABLES-001 (2026-10-21): ein NEU gesetzter Link wird
    # immer geprueft, auch auf einem (dabei) inaktiven Zufluss -- sonst liess
    # sich per is_active=0 eine fremde (auch tenant-fremde) Position-ID
    # ungeprueft persistieren. Ein unveraenderter Alt-Link blockiert dagegen
    # keine Edits eines inaktiven Zuflusses.
    new_link = payload.get("linked_position_id")
    if new_link and new_link != inflow.linked_position_id:
        _validate_inflow_position_link(inflow.client_id, new_link, db)
    if merged_link and merged_active:
        _validate_inflow_position_link(inflow.client_id, merged_link, db)
        _block_if_pension_source_already_linked(
            inflow.client_id, merged_link, db, exclude_inflow_id=inflow.id,
        )
    if "certainty" in payload and payload["certainty"] is None:
        payload["certainty"] = "sicher"  # INFLOW-CERTAINTY-001: null = sicher
    for key, value in payload.items():
        setattr(inflow, key, value)
    inflow.updated_at = _now()
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_inflows", record_id=inflow.id, action="UPDATE",
        client_id=inflow.client_id, mandate_id=inflow.mandate_id)
    _commit_inflow_or_422(db)
    db.refresh(inflow)
    _invalidate_advisory_cache_for_client(inflow.client_id, db)
    return inflow


@router.delete("/wealth-inflows/{inflow_id}", status_code=204)
def delete_wealth_inflow(
    inflow_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    inflow = db.query(WealthInflow).filter(
        WealthInflow.id == inflow_id,
        WealthInflow.deleted_at.is_(None),
    ).first()
    if not inflow:
        raise HTTPException(status_code=404, detail="Vermögenszufluss nicht gefunden")
    get_client_for_user_or_404(inflow.client_id, db, current_user)
    inflow.deleted_at = _now()
    inflow.is_active = 0
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="wealth_inflows", record_id=inflow.id, action="DELETE",
        client_id=inflow.client_id, mandate_id=inflow.mandate_id)
    inflow_client_id = inflow.client_id
    db.commit()
    _invalidate_advisory_cache_for_client(inflow_client_id, db)


# ─────────────────────────────────────────────────────────────────────────────
# Sprint A2 (2026-05-06): Max-Pension-Spending Rechner
# Advisory-Methodik-Pattern: invertierte Frage — "wieviel kannst du im Ruhestand
# ausgeben?" Berater erfasst Vermögen + Vorsorge → System rechnet Annuitaet.
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/mandates/{mandate_id}/goals/calculate-max-pension-spending",
             response_model=MaxPensionSpendingResponse)
def calculate_max_pension_spending(
    mandate_id: str,
    body: MaxPensionSpendingRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    import math
    from services.portfolio_engine import (
        ensure_runtime_reference_data, _load_allocation_inputs,
        _baseline_target_bands, _house_matrix_or_default, _risk_score_bucket,
        _current_target_allocation_or_none,
        _build_sub_allocations, _enrich_sub_allocations_with_risk,
        _building_block_risky_map, _expected_metrics, _normalize_preferences,
        _current_planning_inflation_bps, _goal_inflation_series_bps,
        require_strategy_ready_assessment,
    )
    from services.portfolio_engine_house_matrix import (
        allocation_basis_note,
        approved_or_baseline_targets,
    )
    from jurisdictions.resolve import resolve_pack
    from services.return_moments import arithmetic_moments_to_log_parameters

    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    jurisdiction = resolve_pack(mandate).code
    try:
        policy, cma = ensure_runtime_reference_data(
            db,
            current_user.id,
            jurisdiction=jurisdiction,
            tenant_id=getattr(mandate, "tenant_id", None),
        )
        assessment = require_strategy_ready_assessment(db, mandate.id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    inputs = _load_allocation_inputs(db, mandate, simulation_prefs={}, cma=cma)
    advisory_wealth_rappen = int(inputs["advisory_wealth_rappen"] or 0)
    if advisory_wealth_rappen <= 0:
        raise HTTPException(
            status_code=409,
            detail="Beratungsvermögen muss > 0 CHF sein für die Max-Spending-Berechnung.",
        )

    score_bucket = _risk_score_bucket(assessment)
    house_matrix = _house_matrix_or_default(db, policy, score_bucket)
    prefs = _normalize_preferences(None)
    # RETIREMENT-ALLOCATION-BASIS-001: hier stand
    #     targets, _, _ = _baseline_target_bands(house_matrix, policy)
    # also die ROHE Hausmatrix-Bandbreite des Risiko-Buckets. Die tatsaechlich
    # genehmigte Soll-Allokation des Mandats wurde nie geladen -- die
    # ausgewiesene maximale Rentenentnahme gehoerte damit zu einer Allokation,
    # die so nie beschlossen wurde. Die rohen Werte waren zusaetzlich nicht in
    # ihre eigenen Bandbreiten projiziert (AB-MODEL-001).
    current_allocation = _current_target_allocation_or_none(db, mandate.id)
    targets, allocation_basis_id = approved_or_baseline_targets(
        current_allocation, house_matrix, policy
    )
    risky_map = _building_block_risky_map(
        db,
        policy.id,
        getattr(mandate, "investment_universe", None),
        jurisdiction,
    )
    sub_allocations = _build_sub_allocations(
        targets,
        prefs,
        jurisdiction=jurisdiction,
        db=db,
    )
    sub_allocations, _, _ = _enrich_sub_allocations_with_risk(sub_allocations, risky_map)
    metrics = _expected_metrics(targets, cma, sub_allocations)
    expected_return_bps = int(metrics.get("expected_return_bps") or 0)
    expected_vol_bps = int(metrics.get("expected_volatility_bps") or 0)

    inflation_bps = _current_planning_inflation_bps(db, mandate)
    if inflation_bps is None:
        # Fallback aus CMA inflation_path_json (Mittelwert ueber 10J)
        from datetime import date
        infl_series = _goal_inflation_series_bps(cma, 10, date.today().year, planning_inflation_bps=None)
        inflation_bps = int(round(sum(infl_series) / max(1, len(infl_series))))

    # Arithmetic CMA mean and simple-return volatility are mapped jointly to
    # the matching lognormal location and scale.
    mu = expected_return_bps / 10000.0
    sigma = expected_vol_bps / 10000.0
    inflation = (inflation_bps or 0) / 10000.0
    log_location, _log_scale = arithmetic_moments_to_log_parameters(mu, sigma)
    nominal_geometric_return = math.exp(log_location) - 1.0
    real_return = (1.0 + nominal_geometric_return) / (1.0 + inflation) - 1.0
    real_return_bps = int(round(real_return * 10000))

    years_in_retirement = max(1, int(body.life_expectancy_year - body.retirement_year))

    # Annuitaeten-Formel (real): W = wealth * r / (1 - (1+r)^-n)
    # bei r ≈ 0: linear: W = wealth / n
    if abs(real_return) < 1e-6:
        annual_real_chf_rappen = int(round(advisory_wealth_rappen / years_in_retirement))
    else:
        denom = 1.0 - (1.0 + real_return) ** (-years_in_retirement)
        annual_real_chf_rappen = int(round(advisory_wealth_rappen * real_return / denom))

    # Safety-Margin (default 0% — Berater entscheidet pro Kundengespraech)
    safety_factor = 1.0 - (body.safety_margin_pct / 100.0)
    annual_real_chf_rappen = max(0, int(round(annual_real_chf_rappen * safety_factor)))
    monthly_real_chf_rappen = annual_real_chf_rappen // 12

    # Bei value_mode=nominal: real annuity hochrechnen mit erwarteter Inflation
    # zum Zeitpunkt retirement_year (mittlere Position der Auszahlungsperiode)
    annual_chf_rappen_out = annual_real_chf_rappen
    monthly_chf_rappen_out = monthly_real_chf_rappen
    if body.value_mode == "nominal":
        # Praktisch: ein Berater der "nominal" wählt will heute-Wert. Inflation
        # mid-period: 0.5 * years_in_retirement
        infl_factor = (1.0 + inflation) ** (years_in_retirement / 2.0)
        annual_chf_rappen_out = int(round(annual_real_chf_rappen * infl_factor))
        monthly_chf_rappen_out = annual_chf_rappen_out // 12

    reasoning = [
        # RETIREMENT-ALLOCATION-BASIS-001: auf welcher Allokation die Zahl
        # steht, gehoert in die Begruendung -- die Entnahmezahl ist ohne
        # diese Angabe nicht nachvollziehbar.
        allocation_basis_note(allocation_basis_id),
        # AA-UX-FORMAT-001: Tausendertrennung gerades Apostroph (wie PDFs).
        f"Beratungsvermögen heute: CHF {advisory_wealth_rappen / 100:,.0f}".replace(",", "'"),
        f"Modell-Medianrendite (CMA-momententreu): {nominal_geometric_return * 100:.2f}% p.a. nominal",
        f"Erwartete Inflation: {inflation * 100:.2f}% p.a.",
        f"Realer Erwartungswert: {real_return * 100:.2f}% p.a.",
        f"Auszahlungsperiode: {years_in_retirement} Jahre ({body.retirement_year}–{body.life_expectancy_year})",
        f"Annuität ({body.value_mode}): CHF {annual_chf_rappen_out / 100:,.0f}/Jahr ≈ CHF {monthly_chf_rappen_out / 100:,.0f}/Monat".replace(",", "'"),
    ]
    if body.safety_margin_pct:
        reasoning.append(f"Sicherheits-Discount: {body.safety_margin_pct}% — Hedge gegen Sequence-of-Returns-Risiko.")
    reasoning.append(
        "Hinweis: Annuitäts-Berechnung mit erwarteter Rendite. Phase-7 wird MC-basiertes "
        "Sustainable-Withdrawal-Rate (P10/P50) anbieten — die hier ist deterministisch."
    )

    return {
        "max_monthly_chf_rappen": monthly_chf_rappen_out,
        "max_annual_chf_rappen": annual_chf_rappen_out,
        "retirement_year": body.retirement_year,
        "life_expectancy_year": body.life_expectancy_year,
        "years_in_retirement": years_in_retirement,
        "value_mode": body.value_mode,
        "expected_return_bps": expected_return_bps,
        "expected_volatility_bps": expected_vol_bps,
        "real_return_bps": real_return_bps,
        "inflation_bps": int(inflation_bps or 0),
        "advisory_wealth_rappen": advisory_wealth_rappen,
        "safety_margin_pct": body.safety_margin_pct,
        "reasoning": reasoning,
    }


# ---------------------------------------------------------------------------
# RISK-CAPACITY-PLAUSIBILITY-001 Restbefund A (Codex-Closure-Review PR #653):
# FinancialCoverageAttestationV1 -- Vollstaendigkeits-Bestaetigung der
# erfassten Finanzdaten. Append-only: jede Bestaetigung ist eine neue Zeile,
# die neueste gilt; Cashflow-Aenderungen invalidieren sie automatisch.
# ---------------------------------------------------------------------------

@router.get("/mandates/{mandate_id}/financial-coverage-attestation")
def get_financial_coverage_attestation(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from services.financial_coverage_attestation import resolve_attestation

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    return resolve_attestation(db, mandate)


@router.post("/mandates/{mandate_id}/financial-coverage-attestations", status_code=201)
def create_financial_coverage_attestation(
    mandate_id: str,
    body: FinancialCoverageAttestationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    import json as _json

    from services.financial_coverage_attestation import (
        attestation_snapshot,
        create_attestation,
        resolve_attestation,
    )
    from services.pii_vault import PiiVaultError

    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    try:
        row = create_attestation(
            db, mandate, actor=current_user,
            household_persons=body.household_persons,
            income_complete=body.income_complete,
            expenses_complete=body.expenses_complete,
            obligations_complete=body.obligations_complete,
            irregular_expenses_reviewed=body.irregular_expenses_reviewed,
            as_of_date=body.as_of_date,
            source=body.source,
            note=body.note,
        )
    except PiiVaultError as exc:
        # DSG-geloeschter Kunde: Namen/Notiz nicht versiegelbar -> nichts schreiben.
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    log(db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="financial_coverage_attestations", record_id=row.id, action="CREATE",
        field_name="financial_coverage_attestation",
        new_value=_json.dumps(attestation_snapshot(row), ensure_ascii=False, sort_keys=True),
        mandate_id=mandate.id, client_id=mandate.client_id)
    db.commit()
    _invalidate_advisory_cache_for_client(mandate.client_id, db)
    return resolve_attestation(db, mandate)
