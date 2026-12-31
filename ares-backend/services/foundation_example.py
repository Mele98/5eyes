from __future__ import annotations

import re
from datetime import date, datetime, timezone

from sqlalchemy.orm import Session

from core.customer_terms import customer_term
from core.reason_codes import DomainError, ReasonCode
from database import new_uuid, validity_day
from models.allocation import TargetAllocation
from models.clients import Client, ClientNationality, ClientOptHistory
from models.mandates import Mandate
from models.profiling import ClientKnowledge, RiskAssessment, RiskAssessmentAnswer, SuitabilityCheck
from models.review import (
    AdvisoryLog,
    ConflictOfInterestDisclosure,
    ContractDocument,
    RecommendationPosition,
    RecommendationRun,
    ReviewTrigger,
)
from models.users import User
from models.wealth import Cashflow, Goal, PlanningAssumption, WealthPosition
from services.goal_success_status import goal_items_weighted_success_bps
from services.portfolio_engine import (
    build_recommendation_payload_from_run,
    _tenant_visible_products_query,
    build_target_payload_from_allocation,
    ensure_default_products,
    ensure_demo_product_evidence,
    ensure_hedged_product_variants,
    ensure_runtime_reference_data,
    generate_recommendation_run,
    generate_target_allocation,
)
from services.review_engine import goal_attention_items, refresh_system_review_triggers
from services.risk_scoring import compute_scores


FOUNDATION_CLIENT_NUMBER = "EX-FOUNDATION-01"
FOUNDATION_MANDATE_NUMBER = "MX-FOUNDATION-01"


# K-49 (H-282 §8): die Produktauswahl meldet ein Universum, das die Strategie
# nicht deckt, als ValueError mit der Liste der Sub-Klassen (portfolio_engine,
# "Produktselektion unvollstaendig"). Der Demo-Fall laesst das Universum der
# Firma bewusst unangetastet (kein Reaktivieren, Gate unveraendert, C-COMP-02);
# statt eines 500 kommt eine typisierte 409 mit deutscher Meldung.
_MISSING_SUB_CLASSES = re.compile(
    r"kein passendes Produkt fuer \d+ Sub-Klassen \((?P<items>.+?)\)\. Gesamt-Luecke: (?P<gap>[\d.]+)%"
)


def foundation_example_incomplete_error(exc: ValueError) -> DomainError | None:
    """Typisierte 409 fuer den EINEN bekannten Domaenenfehler dieses Aufbaus:
    die Produktauswahl deckt die Strategie nicht ("Produktselektion
    unvollstaendig", ``portfolio_engine``).

    Codex H-287 (Auflage #1030): jeder andere ``ValueError`` ist ein interner
    Programmfehler (z. B. ``int("abc")``, ein falscher Enum-Wert) und wird
    NICHT als Konfigurationsmangel gemeldet -- dann ``None``, der Aufrufer
    reicht die Ausnahme unveraendert weiter (500, mit Stacktrace im Log)."""
    cause = str(exc)
    match = _MISSING_SUB_CLASSES.search(cause)
    if type(exc) is not ValueError or not cause.startswith("Produktselektion unvollstaendig: ") or not match:
        return None
    missing = (
        "Das Produktuniversum deckt die Strategie des Demo-Falls nicht ab. "
        f"Kein aktives Produkt für: {customer_term(match.group('items'))}; Lücke gesamt {match.group('gap')} %. "
        "Bitte unter Administration › Fondsuniversum die fehlenden Fonds erfassen "
        "oder deaktivierte Fonds wieder aktivieren."
    )
    return DomainError(
        ReasonCode.FOUNDATION_EXAMPLE_INCOMPLETE,
        f"Der Demo-Fall kann nicht geladen werden: {missing}",
        extra={"cause": cause},
    )


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _today() -> str:
    return validity_day()


def _rappen(chf: int | float) -> int:
    return int(round(float(chf) * 100))


def _demo_evidence_approver(db: Session, mandate: Mandate) -> User:
    """Gekennzeichnete, inaktive Demo-Zweitperson (kein Login) fuer die
    Vier-Augen-Freigabe der synthetischen Demo-Nachweise (C-COMP-02)."""
    now, uid = _now(), new_uuid()
    approver = User(
        id=uid, tenant_id=mandate.tenant_id, username=f"demo-evidence-{uid}", password_hash="!",
        full_name="Demo-Zweitfreigabe (synthetisch)", role="compliance_reviewer", is_active=0,
        created_at=now, updated_at=now,
    )
    db.add(approver)
    db.flush()
    return approver


class FoundationExampleOutdated(ValueError):
    """Der vorhandene Demo-Systemfall wurde bearbeitet; seine gespeicherte
    Strategie passt nicht mehr zu den Eingaben."""


def _delete_foundation_example_if_present(db: Session) -> None:
    from services.foundation_purge import purge_foundation_example_data

    purge_foundation_example_data(db)


def _existing_foundation_example(db: Session) -> tuple[Client | None, Mandate | None]:
    client = db.query(Client).filter(
        Client.client_number == FOUNDATION_CLIENT_NUMBER,
        Client.deleted_at.is_(None),
    ).first()
    if not client:
        return None, None
    mandate = db.query(Mandate).filter(
        Mandate.client_id == client.id,
        Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER,
        Mandate.deleted_at.is_(None),
    ).first()
    return client, mandate


def _build_foundation_summary(db: Session, user: User, client: Client, mandate: Mandate) -> dict:
    positions = db.query(WealthPosition).filter(
        WealthPosition.client_id == client.id,
        WealthPosition.deleted_at.is_(None),
    ).all()
    cashflows = db.query(Cashflow).filter(
        Cashflow.client_id == client.id,
        Cashflow.deleted_at.is_(None),
    ).all()
    goals = db.query(Goal).filter(
        Goal.mandate_id == mandate.id,
        Goal.deleted_at.is_(None),
    ).all()
    assessment = db.query(RiskAssessment).filter(
        RiskAssessment.mandate_id == mandate.id,
        RiskAssessment.is_current == 1,
        RiskAssessment.deleted_at.is_(None),
    ).first()
    if not assessment:
        raise ValueError("Foundation Case unvollstaendig: aktuelles Risikoprofil fehlt.")

    policy, cma = ensure_runtime_reference_data(db, user.id)
    allocation = db.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id,
        TargetAllocation.is_current == 1,
        TargetAllocation.deleted_at.is_(None),
    ).first()
    if allocation:
        try:
            allocation_result = build_target_payload_from_allocation(
                db=db,
                mandate=mandate,
                allocation=allocation,
                policy=policy,
                cma=cma,
                assessment=assessment,
                preferences=None,
            )
        except ValueError as exc:
            # K-26 (Kaeuferpruefung H-282): die Engine lehnt eine gespeicherte
            # Strategie mit ValueError ab, wenn sie nicht mehr zu den Eingaben
            # passt (Vermoegen/Cashflows/Ziele geaendert, Risikoprofil
            # uebersteuert). Beim bereits vorhandenen, inzwischen bearbeiteten
            # Demo-Systemfall endete das als 500. Typisiert weiterreichen
            # (gleiche Abbildung wie GET .../target-allocation: 409).
            raise FoundationExampleOutdated(str(exc)) from exc
    else:
        allocation_result = generate_target_allocation(db=db, mandate=mandate, user_id=user.id, preferences=None)
        allocation = allocation_result["target_allocation"]

    recommendation = db.query(RecommendationRun).filter(
        RecommendationRun.mandate_id == mandate.id,
    ).order_by(RecommendationRun.created_at.desc()).first()
    if not recommendation:
        # C-COMP-02: der Demo-Systemfall (nie Produktivinstallation) belegt seine
        # Produkte synthetisch; das Gate selbst bleibt unveraendert.
        ensure_default_products(db, jurisdiction="CH")
        ensure_hedged_product_variants(db)
        ensure_demo_product_evidence(
            db, mandate, _tenant_visible_products_query(db, mandate).all(), actor_id=user.id,
            make_approver=lambda: _demo_evidence_approver(db, mandate),
        )
        recommendation_result = generate_recommendation_run(
            db=db,
            mandate=mandate,
            user_id=user.id,
            preferences=None,
            target_allocation_id=allocation.id,
            depot_bank=mandate.depot_bank,
        )
        recommendation = recommendation_result["run"]
    recommendation_payload = build_recommendation_payload_from_run(
        db=db,
        mandate=mandate,
        run=recommendation,
        user_id=user.id,
        preferences=None,
    )

    triggers = refresh_system_review_triggers(db, mandate, user.id, allocation_payload=allocation_result)
    db.flush()
    goal_analysis = allocation_result.get("goal_analysis") or []
    # GOAL-STATUS-BY-SUCCESS-001: gewichtete Erfolgswahrscheinlichkeit (Zahl, ohne Ampel).
    weighted_success_bps = goal_items_weighted_success_bps(goal_analysis)
    # H-365 N-c1: ganze Prozent aus den treuen bps (einstufig); sichtbar wird
    # ``goal_score_weighted_bps`` ueber die Wahrscheinlichkeitsregel.
    goal_score_weighted_pct = (weighted_success_bps + 50) // 100 if weighted_success_bps is not None else 0
    # P5c Fixrunde 1 / N-933-01: wie der Review-Trigger -- M-3 "nicht_erreichbar"
    # oder nicht bewertbar (Unwissen ist keine Entwarnung); keine Ampel 70/45.
    goal_path_at_risk_count = len(goal_attention_items(goal_analysis))
    monte_carlo = allocation_result.get("monte_carlo") or {}
    mc_target_series = monte_carlo.get("target_p50_series_rappen") or []
    mc_year_labels = monte_carlo.get("year_labels") or []

    return {
        "client_id": client.id,
        "mandate_id": mandate.id,
        "client_name": f"{client.first_name} {client.last_name}",
        "client_number": client.client_number,
        "mandate_number": mandate.mandate_number,
        "risk_profile": assessment.final_profile,
        "risk_score": round((assessment.final_score_x10 or 0) / 10, 1),
        "advisory_wealth_rappen": int(allocation_result["advisory_wealth_rappen"] or 0),
        "total_wealth_rappen": int(allocation_result["total_wealth_rappen"] or 0),
        "annual_net_cashflow_rappen": int(allocation_result["annual_net_cashflow_rappen"] or 0),
        "positions_count": len(positions),
        "cashflows_count": len(cashflows),
        "goals_count": len(goals),
        "review_trigger_count": len(triggers),
        "target_allocation_id": allocation.id,
        "recommendation_run_id": recommendation.id,
        "house_matrix_profile": allocation_result["house_matrix_profile"],
        "projection_years": len(allocation_result["cashflow_projection_series_rappen"]),
        "projection_end_year": int(mc_year_labels[-1]) if mc_year_labels else date.today().year,
        "monte_carlo_simulations": int(monte_carlo.get("simulations") or 0),
        "target_downside_probability_pct": int(monte_carlo.get("target_downside_probability_pct") or 0),
        "target_downside_probability_bps": monte_carlo.get("target_downside_probability_bps"),
        "target_terminal_p50_rappen": int(mc_target_series[-1]) if mc_target_series else 0,
        "goal_score_weighted_pct": goal_score_weighted_pct,
        "goal_score_weighted_bps": weighted_success_bps,
        "goal_path_at_risk_count": goal_path_at_risk_count,
        "market_data_fresh_coverage_pct": int((recommendation_payload.get("market_data_quality") or {}).get("fresh_coverage_pct") or 0),
        "market_data_missing_price_count": int((recommendation_payload.get("market_data_quality") or {}).get("missing_price_count") or 0),
    }


def upsert_foundation_example_case(db: Session, user: User) -> dict:
    try:
        return _upsert_foundation_example_case(db, user)
    except DomainError:
        raise
    except FoundationExampleOutdated:
        # Integration K-26 x K-49: der bearbeitete Demo-Fall (K-26) ist ein eigener
        # Konflikt mit eigener Handlungsanweisung (routers/system.py, 409) und keine
        # fehlende Grundlage; nicht in FOUNDATION_EXAMPLE_INCOMPLETE umdeuten.
        raise
    except ValueError as exc:
        # Nichts vom Demo-Fall bleibt halb angelegt zurueck -- in allen Faellen.
        db.rollback()
        if callable(getattr(exc, "http_detail", None)):
            # Bereits typisierter Fachkonflikt (ReasonCodedConflictError aus
            # services.preference_snapshot, eine ValueError-Unterklasse, z. B.
            # fehlende Themenklassifikation): eigener Code und eigene Meldung
            # bleiben erhalten, 409 wie in den Empfehlungs-Routen. Am Vertrag
            # http_detail() erkannt statt per Import (Fan-out-Ratsche).
            detail = exc.http_detail()
            raise DomainError(str(detail["reason_code"]), str(detail["message"])) from exc
        typed = foundation_example_incomplete_error(exc)
        if typed is None:
            # Kein bekannter Domaenenfehler: interner Fehler bleibt ein
            # interner Fehler (kein "Konfiguration unvollstaendig").
            raise
        raise typed from exc


def _upsert_foundation_example_case(db: Session, user: User) -> dict:
    now = _now()
    today = _today()

    existing_client, existing_mandate = _existing_foundation_example(db)
    if existing_client and existing_mandate:
        existing_positions = db.query(WealthPosition.id).filter(
            WealthPosition.client_id == existing_client.id,
            WealthPosition.deleted_at.is_(None),
        ).count()
        existing_cashflows = db.query(Cashflow.id).filter(
            Cashflow.client_id == existing_client.id,
            Cashflow.deleted_at.is_(None),
        ).count()
        existing_goals = db.query(Goal.id).filter(
            Goal.mandate_id == existing_mandate.id,
            Goal.deleted_at.is_(None),
        ).count()
        existing_assessment = db.query(RiskAssessment.id).filter(
            RiskAssessment.mandate_id == existing_mandate.id,
            RiskAssessment.is_current == 1,
            RiskAssessment.deleted_at.is_(None),
        ).first()
        if existing_positions and existing_cashflows and existing_goals and existing_assessment:
            return _build_foundation_summary(db, user, existing_client, existing_mandate)

    if existing_client:
        _delete_foundation_example_if_present(db)

    client = Client(
        id=new_uuid(),
        client_number=FOUNDATION_CLIENT_NUMBER,
        salutation="Herr",
        first_name="Daniel",
        last_name="Beispiel",
        date_of_birth="1976-09-18",
        country_of_residence="CH",
        canton="ZH",
        civil_status="Verheiratet",
        profession="Unternehmer",
        employer="Beispiel Holding AG",
        language="DE",
        partner_salutation="Frau",
        partner_first_name="Claudia",
        partner_last_name="Beispiel",
        partner_date_of_birth="1978-04-05",
        partner_profession="Rechtsanw\u00e4ltin",
        household_type="Paar",
        client_classification="Privatkunde",
        is_professional_opt_out=0,
        is_qualified_investor=1,
        advisor_id=user.id,
        # Vollaudit H-224: Mandant des Kontos (sonst PG-RLS-Abbruch mit 500); der
        # Demo-Fall ist ausserhalb der Produktion ohnehin nur fuer Firmenkonten.
        tenant_id=getattr(user, "tenant_id", None),
        notes=(
            "Systemischer Foundation Case: Gesamtverm\u00f6gen vs. Beratungsverm\u00f6gen, datierte Cashflows, "
            "Ziele, Risikoprofil und direkt generierbare Allokation."
        ),
        created_at=now,
        updated_at=now,
    )
    db.add(client)
    db.flush()

    db.add(
        ClientNationality(
            id=new_uuid(),
            client_id=client.id,
            country_code="CH",
            is_primary=1,
            created_at=now,
        )
    )
    db.add(
        ClientKnowledge(
            id=new_uuid(),
            client_id=client.id,
            version=1,
            is_current=1,
            valid_from=today,
            knowledge_level="Hoch",
            exp_equities="> 5 Jahre",
            exp_bonds="> 5 Jahre",
            exp_funds="> 5 Jahre",
            exp_derivatives="2\u20135 Jahre",
            exp_alternatives="2\u20135 Jahre",
            exp_structured="2\u20135 Jahre",
            confirmed_at=now,
            confirmed_by=user.id,
            next_review_at="2027-03-31",
            created_at=now,
            updated_at=now,
        )
    )

    mandate = Mandate(
        id=new_uuid(),
        tenant_id=client.tenant_id,
        client_id=client.id,
        mandate_number=FOUNDATION_MANDATE_NUMBER,
        mandate_type="Anlageberatung",
        status="Aktiv",
        base_currency="CHF",
        advisory_language="DE",
        depot_bank="Depotbank (Muster)",
        depot_account_number="MUSTER-DEPOT-0001",
        opened_at=today,
        created_at=now,
        updated_at=now,
    )
    db.add(mandate)
    db.flush()

    db.add(
        PlanningAssumption(
            id=new_uuid(),
            mandate_id=mandate.id,
            client_id=client.id,
            version=1,
            is_current=1,
            valid_from=today,
            retirement_age_primary=63,
            retirement_age_partner=64,
            life_expectancy_primary=92,
            life_expectancy_partner=94,
            inflation_assumption_bps=150,
            # PENSION-INDEXATION-001: dieser Seed-Wert (100 bps) ist bewusst
            # inert-aber-plausibel -- pension_indexation_bps wird von keinem
            # Simulations-/Projektions-/Reporting-Pfad gelesen (s.
            # schemas/wealth.py::PlanningAssumptionCreate.pension_indexation_bps).
            # Er dient nur dazu, dass die Foundation-Fixture ein realistisch
            # befuelltes PlanningAssumption-Objekt zeigt, NICHT dazu, dass er
            # irgendein Foundation-Ergebnis (Cashflows/Zielprojektion/
            # Advisory-vs-Total-Wealth) beeinflusst.
            pension_indexation_bps=100,
            notes="Foundation Case f\u00fcr dated cashflows, Zielprojektion und Advisory-vs-Total-Wealth-Logik.",
            created_at=now,
            updated_at=now,
        )
    )

    property_position = WealthPosition(
        id=new_uuid(),
        tenant_id=client.tenant_id,
        client_id=client.id,
        label="Eigentumswohnung Z\u00fcrichberg",
        position_type="Immobilien",
        assignment="Anderes Verm\u00f6gen",
        current_value_rappen=_rappen(2400000),
        currency="CHF",
        valuation_date=today,
        property_address="Dolderstrasse 88",
        property_zip_city="8032 Zuerich",
        property_usage="Selbstgenutzt",
        property_rental_income_rappen=0,
        is_available_for_goal_funding=0,
        created_at=now,
        updated_at=now,
    )
    db.add(property_position)
    db.flush()

    positions = [
        WealthPosition(
            id=new_uuid(),
            tenant_id=client.tenant_id,
            client_id=client.id,
            label="Beratungsdepot (Muster)",
            position_type="Depot",
            assignment="Beratungsverm\u00f6gen",
            current_value_rappen=_rappen(2250000),
            currency="CHF",
            valuation_date=today,
            depot_bank="Depotbank (Muster)",
            depot_account_number="DEP-FOUNDATION-01",
            alloc_equities_bps=6200,
            alloc_bonds_bps=2400,
            alloc_real_estate_bps=0,
            alloc_liquidity_bps=800,
            alloc_alternatives_bps=600,
            is_available_for_goal_funding=1,
            goal_funding_method="Verkauf",
            notes="Beratungsverm\u00f6gen f\u00fcr die Engine und Produktauswahl.",
            created_at=now,
            updated_at=now,
        ),
        WealthPosition(
            id=new_uuid(),
            tenant_id=client.tenant_id,
            client_id=client.id,
            label="Liquidit\u00e4tsreserve (Muster)",
            position_type="Liquidit\u00e4t",
            assignment="Beratungsverm\u00f6gen",
            current_value_rappen=_rappen(450000),
            currency="CHF",
            valuation_date=today,
            liquidity_instrument="Festgeld",
            liquidity_interest_rate_bps=110,
            liquidity_available_from="2026-06-30",
            is_available_for_goal_funding=1,
            goal_funding_method="Automatisch",
            notes="Reserve f\u00fcr kurzfristige Ziele, Steuer und Rebalancing.",
            created_at=now,
            updated_at=now,
        ),
        property_position,
        WealthPosition(
            id=new_uuid(),
            tenant_id=client.tenant_id,
            client_id=client.id,
            label="Freiz\u00fcgigkeitsdepot",
            position_type="Vorsorge",
            assignment="Anderes Verm\u00f6gen",
            current_value_rappen=_rappen(1650000),
            currency="CHF",
            valuation_date=today,
            pension_type="Freiz\u00fcgigkeit",
            pension_institution="Pensionskasse Beispiel Holding",
            pension_technical_rate_bps=175,
            pension_retirement_age=63,
            pension_payout_form="Gemischt",
            pension_wef_possible=0,
            is_available_for_goal_funding=0,
            notes="Gesamtverm\u00f6gen relevant, aber nicht umschichtbar.",
            created_at=now,
            updated_at=now,
        ),
        WealthPosition(
            id=new_uuid(),
            tenant_id=client.tenant_id,
            client_id=client.id,
            label="S\u00e4ule 3a Bestand",
            position_type="Vorsorge",
            assignment="Anderes Verm\u00f6gen",
            current_value_rappen=_rappen(320000),
            currency="CHF",
            valuation_date=today,
            pension_type="S\u00e4ule 3a",
            pension_institution="Vorsorgestiftung (Muster)",  # N-917-04: kein realer Anbieter
            pension_retirement_age=63,
            pension_payout_form="Kapital",
            pension_wef_possible=1,
            # K1 Property-Gate: Vorsorge ist illiquide -> keine Goal-Funding-Anrechnung.
            is_available_for_goal_funding=0,
            notes="Der k\u00fcnftige Bezug wird zus\u00e4tzlich als datierter Cashflow modelliert.",
            created_at=now,
            updated_at=now,
        ),
        WealthPosition(
            id=new_uuid(),
            tenant_id=client.tenant_id,
            client_id=client.id,
            label="Festhypothek Hauptwohnsitz",
            position_type="Hypothek",
            assignment="Verbindlichkeit",
            current_value_rappen=_rappen(900000),
            currency="CHF",
            valuation_date=today,
            mortgage_bank="Hypothekarbank (Muster)",
            mortgage_type="Festhypothek",
            mortgage_interest_rate_bps=185,
            mortgage_maturity_date="2031-12-31",
            # K1 Property-Gate: keine Amortisationsprojektion; Zins/Amortisation
            # waeren als Ausgaben-Cashflow zu erfassen.
            mortgage_amortization_rappen=0,
            mortgage_amortization_type="Direkt",
            mortgage_linked_property_id=property_position.id,
            notes="Verbindlichkeit mit Immobilien-Verkn\u00fcpfung f\u00fcr die Stammdaten-Logik.",
            created_at=now,
            updated_at=now,
        ),
    ]
    for position in positions:
        if position is property_position:
            continue
        db.add(position)

    cashflows = [
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Income",
            label="Daniel Lohn",
            amount_rappen=_rappen(24000),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until="2032-12-31",
            is_inflation_linked=0,
            notes="Aktiver Unternehmerlohn bis zum geplanten R\u00fcckzug.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Income",
            label="Claudia Einkommen",
            amount_rappen=_rappen(9000),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until="2030-12-31",
            is_inflation_linked=0,
            notes="Teilzeit-Einkommen der Partnerin bis 2030.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Income",
            label="Mietertrag Zweitobjekt",
            amount_rappen=_rappen(4500),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until=None,
            is_inflation_linked=0,
            notes="Laufender Mietertrag ausserhalb des Beratungsverm\u00f6gens.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Income",
            label="3a Kapitalbezug",
            amount_rappen=_rappen(350000),
            currency="CHF",
            frequency="einmalig",
            nature="einmalig",
            valid_from="2028-06-30",
            valid_until="2028-06-30",
            is_inflation_linked=0,
            notes="Einmaliger Zufluss im Jahr 2028.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Expense",
            label="Lebenshaltung",
            amount_rappen=_rappen(14000),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until=None,
            is_inflation_linked=1,
            notes="Haushaltskosten des Paares.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Expense",
            label="Steuern und Versicherungen",
            amount_rappen=_rappen(6000),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until=None,
            is_inflation_linked=0,
            notes="Nicht verhandelbarer Sockelabfluss.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Cashflow(
            id=new_uuid(),
            client_id=client.id,
            cashflow_type="Expense",
            label="Ausbildungsunterst\u00fctzung Tochter",
            amount_rappen=_rappen(3000),
            currency="CHF",
            frequency="monatlich",
            nature="wiederkehrend",
            valid_from="2026-01-01",
            valid_until="2028-12-31",
            is_inflation_linked=0,
            notes="Datiertes Familien-Cashflow-Thema bis Ende 2028.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
    ]
    for cashflow in cashflows:
        db.add(cashflow)

    goals = [
        Goal(
            id=new_uuid(),
            mandate_id=mandate.id,
            client_id=client.id,
            goal_family="Cashflow",
            goal_type="Einmalige_Ausgabe",
            label="Eigenmittel Ferienhaus 2028",
            rank=1,
            weight_bps=10000,
            goal_scope="Gesamtverm\u00f6gen",
            value_mode="nominal",
            target_amount_rappen=_rappen(600000),
            start_date="2028-09-30",
            target_date="2028-09-30",
            horizon_years=2,
            is_ongoing=0,
            frequency=None,
            hardness="Hart",
            notes="Kurzfristiger Liquidit\u00e4tsbedarf, der die Reserve-Logik sichtbar ausl\u00f6st.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Goal(
            id=new_uuid(),
            mandate_id=mandate.id,
            client_id=client.id,
            goal_family="Verm\u00f6gen",
            goal_type="Verm\u00f6gensziel",
            label="Familienverm\u00f6gen 2035",
            rank=2,
            weight_bps=7000,
            goal_scope="Gesamtverm\u00f6gen",
            value_mode="real",
            target_wealth_rappen=_rappen(8500000),
            start_date="2026-01-01",
            target_date="2035-12-31",
            horizon_years=10,
            is_ongoing=0,
            hardness="Prim\u00e4r",
            notes="Langfristiges Verm\u00f6gensziel auf Gesamtverm\u00f6gensbasis.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Goal(
            id=new_uuid(),
            mandate_id=mandate.id,
            client_id=client.id,
            goal_family="Cashflow",
            goal_type="Pensionsausgabe",
            label="Einkommensbr\u00fccke Pension",
            rank=3,
            weight_bps=6000,
            goal_scope="Gesamtverm\u00f6gen",
            value_mode="real",
            target_amount_rappen=_rappen(180000),
            start_date="2033-01-01",
            target_date="2042-12-31",
            horizon_years=7,
            is_ongoing=1,
            frequency="j\u00e4hrlich",
            hardness="Prim\u00e4r",
            notes="Datierter Ausgabenstrom nach dem R\u00fcckzug aus dem Erwerbsleben.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
        Goal(
            id=new_uuid(),
            mandate_id=mandate.id,
            client_id=client.id,
            goal_family="Rendite",
            goal_type="Renditeziel",
            label="Mindestrendite Beratungsverm\u00f6gen",
            rank=4,
            weight_bps=2500,
            goal_scope="Beratungsverm\u00f6gen",
            value_mode="nominal",
            target_return_bps=450,
            start_date="2026-01-01",
            target_date="2035-12-31",
            horizon_years=10,
            is_ongoing=0,
            hardness="Opportunistisch",
            notes="Explizites Renditeziel f\u00fcr die Strategieauswertung.",
            is_active=1,
            created_at=now,
            updated_at=now,
        ),
    ]
    for goal in goals:
        db.add(goal)

    scoring = compute_scores(
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        investment_horizon_label="Mehr als 12 Jahre",
        q_investment_goal_points=3,
        q_risk_preference_points=3,
        q_risk_behavior_points=3,
    )
    assessment = RiskAssessment(
        id=new_uuid(),
        mandate_id=mandate.id,
        version=1,
        is_current=1,
        valid_from=today,
        q_income_points=4,
        q_obligations_points=4,
        q_savings_points=12,
        q_wealth_points=12,
        risk_capacity_total=scoring.risk_capacity_total,
        risk_capacity_profile=scoring.risk_capacity_profile,
        investment_horizon_years=15,
        investment_horizon_label="Mehr als 12 Jahre",
        risk_capacity_score_x10=scoring.risk_capacity_score_x10,
        q_investment_goal_points=3,
        q_risk_preference_points=3,
        q_risk_behavior_points=3,
        risk_willingness_total=scoring.risk_willingness_total,
        risk_willingness_profile=scoring.risk_willingness_profile,
        risk_willingness_score_x10=scoring.risk_willingness_score_x10,
        final_score_x10=scoring.final_score_x10,
        final_profile=scoring.final_profile,
        is_overridden=0,
        knowledge_services_json="{}",
        knowledge_instruments_json="{}",
        income_sources_json='["Berufliche Taetigkeit"]',
        assessed_at=now,
        assessed_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(assessment)
    db.flush()

    answers = [
        ("Kenntnisse & Erfahrungen", 1, "Finanzdienstleistungen: Beratung und Verwaltung", 0),
        ("Kenntnisse & Erfahrungen", 2, "Finanzinstrumente: Anlagefonds und ETFs", 0),
        ("Risikofähigkeit", 3, "CHF 20'000 oder mehr", 4),
        ("Risikofähigkeit", 4, "Herkunft: Berufliche Taetigkeit, Vermoegensanlagen", 0),
        ("Risikofähigkeit", 5, "CHF 5'000 oder weniger", 4),
        ("Risikofähigkeit", 6, "CHF 2'000'000 oder mehr", 12),
        ("Risikofähigkeit", 7, "Mehr als 50 %", 12),
        ("Risikofähigkeit", 8, "Mehr als 12 Jahre - Matrix-Faktor", 0),
        ("Risikobereitschaft", 9, "Das investierte Kapital soll sich stetig vermehren.", 3),
        ("Risikobereitschaft", 10, "Ich strebe eine hoehere Rendite an und bin bereit, dafuer ein erhoehtes Risiko einzugehen.", 3),
        ("Risikobereitschaft", 11, "Ich kann den Verlust voruebergehend akzeptieren und halte an meinen Anlagen fest.", 3),
    ]
    for section, number, label, points in answers:
        db.add(
            RiskAssessmentAnswer(
                id=new_uuid(),
                assessment_id=assessment.id,
                question_number=number,
                question_section=section,
                answer_label=label,
                answer_points=points,
                created_at=now,
            )
        )

    db.flush()

    return _build_foundation_summary(db, user, client, mandate)
