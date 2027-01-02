"""Tests für services/advisory_report.py — Advisory-Report-Aggregator.

Deckt die stabile 15-Seiten-Struktur ab:
- Sektion 1: Cover
- Sektion 2: Disclaimer
- Sektion 3: Inhaltsverzeichnis
- Sektion 4: Ausgangslage (Kundeninformation, Wealth-Summary, Key Metrics)
- Sektionen 5-15: Positionen bis Weiteres Vorgehen
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

from tests.brand_digest_support import assert_no_legacy_brand  # noqa: E402

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, users, wealth,
)
import models.client_login  # noqa: F401
import models.fx_rate  # noqa: F401
import models.protocol_bausteine  # noqa: F401
import models.tenant  # noqa: F401  (Sprint T1)
configure_mappers()

from models.allocation import HouseMatrix, OptimizerPolicy, TargetAllocation
from models.clients import Client
from models.mandates import Mandate
from models.profiling import RiskAssessment, RiskAssessmentAnswer, SuitabilityCheck
from models.review import (
    Product,
    RecommendationPosition,
    RecommendationRun,
)
from models.users import User
from models.wealth import Cashflow, Goal, WealthPosition
from services.advisory_report import compute_advisory_report
from services.portfolio_engine import ensure_runtime_reference_data
from tests.risk_fixture_helpers import derive_current_risk_fields


from tests.stress_fx_helpers import CHF_BOND_UNBACKED_SCENARIOS, seed_flat_stress_fx  # noqa: E402  (H-306 Rest 1)


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'advisory_report.db'}",
        connect_args={"check_same_thread": False},
    )
    SF = sessionmaker(
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        bind=engine,
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield SF
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


_NOW = "2026-05-24T15:00:00.000Z"


def _seed_minimal_mandate(
    s,
    *,
    advisor_name: str = "Anna Beispiel",
    client_first: str = "Hans",
    client_last: str = "Muster",
    country: str = "CH",
) -> tuple[Mandate, Client, User]:
    """Seedet die kleinste valide Mandat-Konstellation für Cover+Ausgangslage."""
    advisor = User(
        id=str(uuid.uuid4()),
        username=f"adv-{uuid.uuid4().hex[:6]}",
        password_hash="h",
        full_name=advisor_name,
        role="advisor",
        is_active=1,
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(advisor)
    client = Client(
        id=str(uuid.uuid4()),
        client_number=f"C-{uuid.uuid4().hex[:6]}",
        first_name=client_first,
        last_name=client_last,
        advisor_id=advisor.id,
        country_of_residence=country,
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(client)
    mandate = Mandate(
        id=str(uuid.uuid4()),
        client_id=client.id,
        mandate_number=f"M-{uuid.uuid4().hex[:6]}",
        mandate_type="Anlageberatung",
        opened_at=_NOW,
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(mandate)
    s.flush()
    return mandate, client, advisor


# ---------------------------------------------------------------------------
# Entry-Point: schema_version + Top-Level-Keys
# ---------------------------------------------------------------------------

def test_compute_returns_expected_top_level_structure(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["schema_version"] == 2
    assert report["mandate_id"] == mandate.id
    assert report["generated_at"].endswith("Z")
    expected_order = [
        "schema_version", "mandate_id", "generated_at",
        # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): immer verfuegbares
        # Top-Level-Feld fuer FX-korrekte Betrags-Beschriftung im PDF.
        "mandate_currency",
        # Bugfix 2026-09-27 (PROVISORIK-WARNBANNER-JSON-001): ebenfalls
        # immer verfuegbares Top-Level-Feld, siehe PROTECTED_REPORT_SECTIONS.
        "provisional_data_warning",
        # TAX-01 (Audit-Finding, 2026-10-07): ebenfalls immer verfuegbares
        # Top-Level-Feld, siehe PROTECTED_REPORT_SECTIONS.
        "tax_domicile_mismatch_warning",
        # MC-CONTEXT-001 (Codex-Closure-Review PR #652): EIN Gate-Entscheid
        # fuer alle Projektionskanaele, siehe PROTECTED_REPORT_SECTIONS.
        "projection_gate",
        "cover", "disclaimer", "inhaltsverzeichnis", "ausgangslage",
        "positionen", "pruefpunkte", "erkenntnisse",
        "asset_allocation", "risikowaehrungen", "branchen",
        "goal_based_investing", "risikoprofilierung", "building_blocks",
        "statement_pm", "weiteres_vorgehen",
        # U-FINMA-2.2: additive Sektion 16
        "beratungsprotokoll",
        # U-70: additive Sektion 17
        "stress_replay",
        # U-68: additive Sektion 18
        "conflict_disclosures",
        # Kostenausweis Ex-ante (FIDLEG Art. 8/9)
        "cost_disclosure",
        # U-66: additive Sektion 19
        "suitability_compliance",
        # U-73+U-74: additive Sektion 20
        "methodology_models",
        # U-69: additive Sektion 21
        "recommendation_methodology",
        # U-22: additive Sektion 22
        "mandate_lock_status",
        # U-21: additive Sektion 23
        "liquidity_cascade",
        # Roadmap #61: additive Sektion 28 (Reserve-Erklaerbarkeit)
        "reserve_explainability",
        # U-94: additive Sektion 24
        "optimizer_run_history",
        # U-97: additive Sektion 25
        "performance_attribution",
        # Sprint C2-Wiring (2026-06-08): Engine-Configuration fuer Compliance-Block
        "engine_configuration",
        # U-71: additive Sektion 26 (re-architektiert 2026-06-09 von Sektion 18)
        "ab_backtest",
        # U-FINMA-3: additive Sektion 27 (re-architektiert 2026-06-09 von Sektion 17)
        "suitability_summary",
    ]
    assert list(report.keys()) == expected_order


# ---------------------------------------------------------------------------
# 2026-07-27 (HUD-Konfiguration): Mandate.hidden_report_sections filtert
# Top-Level-Sektionen aus dem Aggregator-Payload -- additiv, NULL/leer lässt
# den Payload unveraendert (Backwards-Compat fuer alle Bestandsmandate).
# ---------------------------------------------------------------------------

def test_hidden_report_sections_removes_listed_keys(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = json.dumps(["stress_replay", "branchen"])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "stress_replay" not in report
    assert "branchen" not in report
    # Andere Sektionen bleiben unberuehrt.
    assert "ausgangslage" in report
    assert "schema_version" in report


def test_hidden_report_sections_cannot_hide_protected_sections(session_factory):
    """2026-07-27: cover/disclaimer/cost_disclosure/suitability_*/
    beratungsprotokoll sind FIDLEG-Pflichtbestandteile bzw. steuern die
    PDF-Seiten-Chrome (cover) -- lassen sich NIE ausblenden, selbst wenn
    explizit gelistet."""
    from services.advisory_report import PROTECTED_REPORT_SECTIONS

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = json.dumps(sorted(PROTECTED_REPORT_SECTIONS))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    for key in PROTECTED_REPORT_SECTIONS:
        assert key in report, f"{key} sollte sich nicht ausblenden lassen"


def test_hidden_report_sections_mixed_protected_and_hideable(session_factory):
    """Ein Mix aus geschuetzten + hideable Keys: nur die hideable werden
    tatsaechlich entfernt, die geschuetzten bleiben trotz Listung erhalten."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = json.dumps(["cover", "stress_replay"])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "cover" in report  # geschuetzt, trotz Listung nicht entfernt
    assert "stress_replay" not in report  # hideable, wird entfernt


def test_hidden_report_sections_none_leaves_payload_unchanged(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        assert mandate.hidden_report_sections is None
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "cover" in report
    assert "disclaimer" in report


def test_hidden_report_sections_empty_list_leaves_payload_unchanged(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = json.dumps([])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "cover" in report


def test_hidden_report_sections_malformed_json_leaves_payload_unchanged(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = "{not valid json"
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "cover" in report


def test_hidden_report_sections_unknown_key_is_a_noop(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.hidden_report_sections = json.dumps(["does_not_exist"])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert "cover" in report
    assert "schema_version" in report


def test_compute_raises_when_mandate_has_no_client_id(session_factory):
    """Defensiv: Mandat ohne client_id → klarer ValueError, kein silent."""
    with session_factory() as s:
        # Direktes Konstrukt eines Mandats ohne client_id (illegal, aber
        # robust gegen Datenfehler getestet)
        bad_mandate = Mandate(
            id="bad-mandate",
            client_id=None,
            mandate_number="BAD",
            mandate_type="Anlageberatung",
            opened_at=_NOW,
            created_at=_NOW,
            updated_at=_NOW,
        )
        with pytest.raises(ValueError, match="client_id"):
            compute_advisory_report(s, bad_mandate)


# ---------------------------------------------------------------------------
# Sektion 1: Cover
# ---------------------------------------------------------------------------

def test_cover_uses_advisor_full_name_and_client_name(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(
            s, advisor_name="Anna Beispiel", client_first="Hans", client_last="Muster"
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    cover = report["cover"]
    assert cover["title"] == "Strategische Portfolioanalyse"
    assert cover["subtitle"] == "Persönlicher Beratungsbericht"  # R-00d (CIO 24.12.)
    assert cover["client_name"] == "Hans Muster"
    assert cover["advisor_name"] == "Anna Beispiel"
    assert cover["mandate_number"].startswith("M-")
    assert len(cover["report_date"]) == 10  # YYYY-MM-DD


def test_cover_handles_missing_advisor_with_dash(session_factory):
    with session_factory() as s:
        mandate, client, _adv = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=None)
    assert report["cover"]["advisor_name"] == "—"


# ---------------------------------------------------------------------------
# Sektion 3: Inhaltsverzeichnis
# ---------------------------------------------------------------------------

def test_inhaltsverzeichnis_follows_current_pdf_section_order(session_factory):
    """TOC folgt der aktuellen PDF-Reihenfolge inkl. additiver Sektionen.
    U-13 (2026-06-02) + Aggregator-Sprint #163."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    kapitel = report["inhaltsverzeichnis"]["kapitel"]
    assert len(kapitel) == 20
    assert [k["nr"] for k in kapitel] == list(range(1, 21))
    assert [k["title"] for k in kapitel] == [
        "Rechtliche Hinweise",
        "Inhaltsverzeichnis",
        "Ausgangslage",
        "Übersicht Ihrer Positionen",
        "Was wir im Depotcheck prüfen",
        "Erkenntnisse aus dem Depotcheck",
        "Asset Allocation",
        "Risikowährungen",
        "Diversifikation Branchen",
        "Zielbasierte Optimierung",
        "Risikoprofilierung",
        "Building Blocks / iSAA",
        "Statement aus dem Portfoliomanagement",
        "Weiteres Vorgehen",
        "Beratungsprotokoll",
        "Historische Stress-Szenarien",
        "Szenariovergleich (Erwartungswerte)",
        "Ex-ante Kostenausweis",
        "Compliance-Audit",
        "Unterschrift",
    ]


# ---------------------------------------------------------------------------
# Sektion 4: Ausgangslage
# ---------------------------------------------------------------------------

def test_ausgangslage_client_info_uses_fallbacks(session_factory):
    """Wenn weder Risikoprofil noch Anlageziel am Mandat gepflegt sind,
    liefert die Sektion „—" statt zu crashen (UI-Render-Stabilität)."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s, country="CH")
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    info = report["ausgangslage"]["client_info"]
    assert info["steuerdomizil"] == "CH"
    assert info["referenzwaehrung"] == "CHF"
    assert info["risikoprofil"] in ("—", "")  # kein Assessment → Fallback
    assert info["anlageziel"] == "—"


def test_ausgangslage_wealth_summary_aggregates_positions(session_factory):
    """WealthPositions werden korrekt nach Kategorie aggregiert:
    gesamtvermoegen = Σ aller; beratungsvermoegen filtert auf
    assignment=Beratungsvermögen; immobilien/vorsorge nach position_type."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        # 3 Positionen: Depot (Beratungsv.), Liegenschaft, Pensionskasse
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Depot UBS", position_type="Depot",
            assignment="Beratungsvermögen",
            current_value_rappen=500_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Liegenschaft Zürich", position_type="Immobilie",
            assignment="Eigenvermögen",
            current_value_rappen=1_200_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="PK-Guthaben", position_type="Pensionskasse",
            assignment="Vorsorge",
            current_value_rappen=300_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ws = report["ausgangslage"]["wealth_summary"]
    assert ws["gesamtvermoegen_rappen"] == 2_000_000_00
    assert ws["beratungsvermoegen_rappen"] == 500_000_00
    assert ws["immobilien_rappen"] == 1_200_000_00
    assert ws["vorsorge_rappen"] == 300_000_00
    assert ws["kredite_rappen"] == 0


def test_ausgangslage_wealth_summary_nets_mortgage_liability(session_factory):
    """LIABILITY-PUBLICATION-001: eine gueltige (schema-valide, nichtnegative)
    Hypothek darf nicht gleichzeitig als positives Vermoegen gezaehlt UND als
    Kredit ausgelassen werden. Immobilie CHF 1'000'000 + Hypothek CHF 800'000
    (assignment='Verbindlichkeit', current_value_rappen > 0, wie es die
    Schema-Validierung fuer JEDE Position verlangt) muss Nettovermoegen
    CHF 200'000 und Kredite CHF 800'000 ergeben -- nicht CHF 1'800'000
    Gesamtvermoegen bei gleichzeitig CHF 0 Krediten."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Liegenschaft Zürich", position_type="Immobilie",
            assignment="Anderes Vermögen",
            current_value_rappen=1_000_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Hypothek Zürich", position_type="Hypothek",
            assignment="Verbindlichkeit",
            current_value_rappen=800_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ws = report["ausgangslage"]["wealth_summary"]
    assert ws["kredite_rappen"] == 800_000_00
    assert ws["immobilien_rappen"] == 1_000_000_00
    assert ws["gesamtvermoegen_rappen"] == 200_000_00
    # Brutto-/Liability-/Netto-Identitaet: Netto + Kredite == Bruttoaktiven
    assert ws["gesamtvermoegen_rappen"] + ws["kredite_rappen"] == 1_000_000_00


def test_ausgangslage_wealth_summary_multiple_assets_and_liabilities(session_factory):
    """Mehrere Aktiven und Verbindlichkeiten gemeinsam: jede Verbindlichkeit
    reduziert das Nettovermoegen und zaehlt zu Krediten, unabhaengig von
    Positionstyp-Label oder Erfassungsreihenfolge."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Depot UBS", position_type="Depot",
            assignment="Beratungsvermögen",
            current_value_rappen=500_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Privatkredit", position_type="Darlehen",
            assignment="Verbindlichkeit",
            current_value_rappen=50_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client.id,
            label="Hypothek", position_type="Hypothek",
            assignment="Verbindlichkeit",
            current_value_rappen=300_000_00, currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ws = report["ausgangslage"]["wealth_summary"]
    assert ws["kredite_rappen"] == 350_000_00
    assert ws["gesamtvermoegen_rappen"] == 150_000_00
    assert ws["beratungsvermoegen_rappen"] == 500_000_00


def test_ausgangslage_cashflows_and_goals_listed(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.add(Cashflow(
            id=str(uuid.uuid4()), client_id=client.id, label="Lohn",
            cashflow_type="Income", amount_rappen=120_000_00,
            currency="CHF", frequency="jährlich",
            nature="wiederkehrend",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(Goal(
            id=str(uuid.uuid4()), mandate_id=mandate.id, client_id=client.id,
            goal_family="Vermoegen", goal_type="Vermoegensziel",
            label="Hauskauf 2032", rank=1, weight_bps=5000,
            goal_scope="Beratungsvermögen", value_mode="real",
            target_wealth_rappen=800_000_00, frequency="einmalig",
            target_date="2032-06-01", is_ongoing=0, hardness="Primaer",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ws = report["ausgangslage"]["wealth_summary"]
    assert len(ws["cashflows"]) == 1
    assert ws["cashflows"][0]["label"] == "Lohn"
    assert ws["cashflows"][0]["amount_rappen"] == 120_000_00
    assert len(ws["ziele"]) == 1
    assert ws["ziele"][0]["label"] == "Hauskauf 2032"
    assert ws["ziele"][0]["hardness"] == "Primaer"


def test_ausgangslage_key_metrics_all_none_without_target_allocation(session_factory):
    """Wenn das Mandat noch keine TargetAllocation hat, sollen alle 6
    Key-Metric-Karten None liefern (UI zeigt „—"), ohne zu crashen."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    km = report["ausgangslage"]["key_metrics"]
    assert km == {
        "risky_fraction_bps": None,
        "zielerreichung_bps": None,
        "exp_vol_bps": None,
        "exp_return_bps": None,
        "max_drawdown_bps": None,
        "var_95_bps": None,
        # H-318c P1-4: Plan-Solvenz steht neben der gewichteten Zielerreichung.
        "plan_solvency_bps": None,
        # mcq4 (N5): exakte Wahrscheinlichkeiten als Quelle der Anzeige.
        "zielerreichung_probability": None,
        "plan_solvency_probability": None,
    }


# ---------------------------------------------------------------------------
# Sektion 2: Disclaimer
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Helpers für Sektionen 4-6
# ---------------------------------------------------------------------------

def _make_optimizer_policy(s, advisor_id: str) -> OptimizerPolicy:
    pol = OptimizerPolicy(
        id=str(uuid.uuid4()),
        policy_name=f"pol-{uuid.uuid4().hex[:4]}",
        version=1, is_current=1,
        valid_from=_NOW, optimizer_engine="goal_based_v1",
        created_by=advisor_id, created_at=_NOW, updated_at=_NOW,
    )
    s.add(pol)
    s.flush()
    return pol


def _ensure_current_assessment_anchor(s, *, mandate_id: str, advisor_id: str) -> None:
    """MC-CONTEXT-001 (Codex-Closure-Review PR #652): Projektionen einer
    Soll-Allokation (Key-Metrics, Zielerreichung, Stress, Soll-Sektionen)
    erscheinen nur mit eindeutig aktuellem Risikoprofil -- ohne ist der
    Report-Gate ``blocked``. Tests, die die Projektionswerte selbst pruefen,
    seeden deshalb ein aktuelles Risikoprofil (falls noch keines existiert)."""
    exists = s.query(RiskAssessment).filter(
        RiskAssessment.mandate_id == mandate_id,
        RiskAssessment.is_current == 1,
        RiskAssessment.deleted_at.is_(None),
    ).first()
    if exists is None:
        _make_strategy_ready_assessment(s, mandate_id=mandate_id, advisor_id=advisor_id)
        s.flush()


def _make_strategy_ready_assessment(s, *, mandate_id: str, advisor_id: str) -> None:
    aid = str(uuid.uuid4())
    risk_fields = derive_current_risk_fields(
        q_income_points=2,
        q_obligations_points=3,
        q_savings_points=8,
        q_wealth_points=8,
        investment_horizon_label="Mehr als 12 Jahre",
        q_investment_goal_points=3,
        q_risk_preference_points=4,
        q_risk_behavior_points=3,
    )
    s.add(RiskAssessment(
        id=aid, mandate_id=mandate_id, version=1, is_current=1,
        valid_from=_NOW,
        **risk_fields,
        is_overridden=0,
        knowledge_services_json="{}",
        knowledge_instruments_json="{}",
        income_sources_json='["Berufliche Taetigkeit"]',
        assessed_at=_NOW,
        assessed_by=advisor_id,
        created_at=_NOW,
        updated_at=_NOW,
    ))
    for q, label, points in [
        (1, "Finanzdienstleistungen: Beratung und Verwaltung", 0),
        (2, "Finanzinstrumente: Anlagefonds und ETFs", 0),
        (3, "CHF 12'000 bis 20'000", 3),
        (4, "Herkunft: Berufliche Taetigkeit", 0),
        (5, "CHF 3'000 bis 5'000", 3),
        (6, "CHF 1'000'000 bis 2'000'000", 9),
        (7, "25 bis 50 %", 9),
        (8, "Mehr als 12 Jahre - Matrix-Faktor", 0),
        (9, "Das investierte Kapital soll sich stetig vermehren.", 3),
        (
            10,
            "Ich strebe eine hoehere Rendite an und bin bereit, "
            "dafuer ein erhoehtes Risiko einzugehen.",
            3,
        ),
        (
            11,
            "Ich kann den Verlust voruebergehend akzeptieren und halte "
            "an meinen Anlagen fest.",
            3,
        ),
    ]:
        s.add(RiskAssessmentAnswer(
            id=str(uuid.uuid4()),
            assessment_id=aid,
            question_number=q,
            question_section="Risikoprofil",
            answer_label=label,
            answer_points=points,
            created_at=_NOW,
        ))


def _clone_policy_with_equity_shift(
    s, *, base_policy: OptimizerPolicy, advisor_id: str, shift_bps: int = 1000
) -> OptimizerPolicy:
    new_policy = OptimizerPolicy(
        id=str(uuid.uuid4()),
        policy_name=f"Vergleich-{uuid.uuid4().hex[:4]}",
        version=1,
        is_current=0,
        valid_from="2026-01-01",
        optimizer_engine=base_policy.optimizer_engine,
        max_real_estate_bps=base_policy.max_real_estate_bps,
        max_alternatives_bps=base_policy.max_alternatives_bps,
        min_liquidity_bps=base_policy.min_liquidity_bps,
        fee_model_json=base_policy.fee_model_json,
        notes="A/B-Test-Policy",
        created_by=advisor_id,
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(new_policy)
    rows = s.query(HouseMatrix).filter(HouseMatrix.policy_id == base_policy.id).all()
    for row in rows:
        shift = min(
            shift_bps,
            max(0, row.equity_max_bps - row.equity_target_bps),
            max(0, row.bonds_target_bps - row.bonds_min_bps),
        )
        s.add(HouseMatrix(
            id=str(uuid.uuid4()),
            policy_id=new_policy.id,
            score_from=row.score_from,
            score_to=row.score_to,
            profile_name=row.profile_name,
            liq_min_bps=row.liq_min_bps,
            liq_target_bps=row.liq_target_bps,
            liq_max_bps=row.liq_max_bps,
            bonds_min_bps=row.bonds_min_bps,
            bonds_target_bps=row.bonds_target_bps - shift,
            bonds_max_bps=row.bonds_max_bps,
            equity_min_bps=row.equity_min_bps,
            equity_target_bps=row.equity_target_bps + shift,
            equity_max_bps=row.equity_max_bps,
            real_estate_min_bps=row.real_estate_min_bps,
            real_estate_target_bps=row.real_estate_target_bps,
            real_estate_max_bps=row.real_estate_max_bps,
            alt_min_bps=row.alt_min_bps,
            alt_target_bps=row.alt_target_bps,
            alt_max_bps=row.alt_max_bps,
            equity_minimum_bps=row.equity_minimum_bps,
            max_risky_fraction_bps=row.max_risky_fraction_bps,
            is_active=1,
            created_at=_NOW,
            updated_at=_NOW,
        ))
    s.flush()
    return new_policy


def _make_rec_run_with_position(
    s, *, mandate_id: str, client_id: str, advisor_id: str,
    target_amount_rappen: int,
    asset_class: str = "Aktien",
    sub_asset_class: str = "Aktien Schweiz",
    product_name: str = "Test-ETF",
    isin: str = "CH0000000001",
    currency: str = "CHF",
    ter_bps: int = 25,
    current_amount_rappen: int | None = None,
    sector_exposure_json: str | None = None,
    run: RecommendationRun | None = None,
) -> tuple[RecommendationRun, Product]:
    if run is None:
        pol = _make_optimizer_policy(s, advisor_id)
        run = RecommendationRun(
            id=str(uuid.uuid4()),
            mandate_id=mandate_id, client_id=client_id,
            policy_id=pol.id, run_type="Standard", result_status="Draft",
            created_by=advisor_id, created_at=_NOW, updated_at=_NOW,
        )
        s.add(run)
    prod = Product(
        id=str(uuid.uuid4()), isin=isin, product_name=product_name,
        product_type="ETF", asset_class=asset_class,
        sub_asset_class=sub_asset_class, currency=currency,
        ter_bps=ter_bps, sector_exposure_json=sector_exposure_json,
        created_at=_NOW, updated_at=_NOW,
    )
    s.add(prod)
    s.flush()
    pos = RecommendationPosition(
        id=str(uuid.uuid4()), run_id=run.id, product_id=prod.id,
        target_weight_bps=10000,
        target_amount_rappen=target_amount_rappen,
        current_amount_rappen=current_amount_rappen,
        created_at=_NOW, updated_at=_NOW,
    )
    s.add(pos)
    s.flush()
    return run, prod


def _bind_run_to_current_ta(s, run: RecommendationRun, *, mandate_id: str, advisor_id: str) -> TargetAllocation:
    """PDF-RUN-RESOLVER-001: der Berater-/PDF-Pfad des Reports zeigt nur noch
    einen Run, der an die AKTUELLE TargetAllocation gebunden ist (dieselbe
    Regel wie das Portfolio-PDF). Tests, die Positionen sehen wollen, binden
    ihren Run deshalb explizit -- an die vorhandene aktuelle TA oder an eine
    neue, die die (singleton) OptimizerPolicy des Runs wiederverwendet."""
    ta = (
        s.query(TargetAllocation)
        .filter(TargetAllocation.mandate_id == mandate_id, TargetAllocation.is_current == 1)
        .first()
    )
    if ta is None:
        ta = TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mandate_id,
            version=1, is_current=1,
            target_equities_bps=5500, target_bonds_bps=2500,
            target_real_estate_bps=1000, target_alternatives_bps=500,
            target_liquidity_bps=500,
            band_equities_min_bps=5000, band_equities_max_bps=6000,
            band_bonds_min_bps=2000, band_bonds_max_bps=3000,
            band_real_estate_min_bps=500, band_real_estate_max_bps=1500,
            band_alternatives_min_bps=0, band_alternatives_max_bps=1000,
            band_liquidity_min_bps=0, band_liquidity_max_bps=1000,
            policy_id=run.policy_id, set_by=advisor_id, set_at=_NOW,
            created_at=_NOW, updated_at=_NOW,
        )
        s.add(ta)
        s.flush()
    run.target_allocation_id = ta.id
    s.flush()
    _ensure_current_assessment_anchor(s, mandate_id=mandate_id, advisor_id=advisor_id)
    return ta


# ---------------------------------------------------------------------------
# Sektion 5: Positionen (SOLL aus RecommendationRun)
# ---------------------------------------------------------------------------

def test_positionen_returns_5_empty_groups_when_no_recommendation_run(session_factory):
    """Konsistente UI-Struktur: 5 Anlageklassen immer vorhanden, auch leer."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    pos = report["positionen"]
    assert pos["has_recommendation_run"] is False
    assert pos["total_rappen"] == 0
    assert len(pos["groups"]) == 5
    assert [g["key"] for g in pos["groups"]] == [
        "liquidity", "bonds", "equities", "real_estate", "alternatives"
    ]
    assert all(g["positions"] == [] for g in pos["groups"])
    assert "Empfehlung" in pos["hinweis"]


def test_positionen_aggregates_recommendation_positions_with_shares(session_factory):
    """RecommendationPositions werden korrekt nach Bucket gruppiert + Anteils-bps."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        run, _p = _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            target_amount_rappen=600_000_00,
            asset_class="Aktien", product_name="Aktien-ETF Global",
            isin="CH9999990001", currency="USD", ter_bps=18,
        )
        _bind_run_to_current_ta(s, run, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    pos = report["positionen"]
    assert pos["has_recommendation_run"] is True
    assert pos["total_rappen"] == 600_000_00
    eq_group = next(g for g in pos["groups"] if g["key"] == "equities")
    assert len(eq_group["positions"]) == 1
    assert eq_group["share_bps"] == 10000
    pos0 = eq_group["positions"][0]
    assert pos0["product_name"] == "Aktien-ETF Global"
    assert pos0["isin"] == "CH9999990001"
    assert pos0["currency"] == "USD"
    assert pos0["ter_bps"] == 18
    assert pos0["share_bps"] == 10000


# ---------------------------------------------------------------------------
# REP-002 (Codex-Audit 2026-08-25): client_facing gating der RecommendationRun-
# Auswahl -- Kundenportal darf nie einen Draft/Superseded-Run oder einen Final-
# Run einer ueberholten TargetAllocation zeigen.
# ---------------------------------------------------------------------------

def test_client_facing_hides_draft_run(session_factory):
    """Ohne client_facing (Berater/PDF/React) bleibt der Draft-Run sichtbar --
    MIT client_facing=True (Kundenportal) gilt er als nicht vorhanden."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        run, _p = _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=100_000_00,
        )  # result_status="Draft" per Default in _make_rec_run_with_position
        _bind_run_to_current_ta(s, run, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        advisor_view = compute_advisory_report(s, mandate, advisor=advisor)
        client_view = compute_advisory_report(s, mandate, advisor=advisor, client_facing=True)
    assert advisor_view["positionen"]["has_recommendation_run"] is True
    assert client_view["positionen"]["has_recommendation_run"] is False


def test_client_facing_shows_final_run_without_ta_binding(session_factory):
    """Ein Final-Run ohne target_allocation_id (Altbestand) bleibt fuer den
    Kunden sichtbar -- keine Bindung heisst nicht automatisch 'ungueltig'."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        pol = _make_optimizer_policy(s, advisor.id)
        run = RecommendationRun(
            id=str(uuid.uuid4()), mandate_id=mandate.id, client_id=client.id,
            policy_id=pol.id, run_type="Standard", result_status="Final",
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        )
        s.add(run)
        s.flush()
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=250_000_00, run=run,
        )
        s.commit()
        client_view = compute_advisory_report(s, mandate, advisor=advisor, client_facing=True)
    assert client_view["positionen"]["has_recommendation_run"] is True
    assert client_view["positionen"]["total_rappen"] == 250_000_00


def test_client_facing_hides_final_run_bound_to_stale_ta(session_factory):
    """Ein Final-Run, der an eine INZWISCHEN NICHT MEHR aktuelle
    TargetAllocation gebunden ist, darf im Kundenportal nicht mehr auftauchen
    -- selbst wenn er der neueste RecommendationRun des Mandats ist."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        stale_ta = _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id)
        stale_run = RecommendationRun(
            id=str(uuid.uuid4()), mandate_id=mandate.id, client_id=client.id,
            policy_id=stale_ta.policy_id, run_type="Standard", result_status="Final",
            target_allocation_id=stale_ta.id,
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        )
        s.add(stale_run)
        s.flush()
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=100_000_00, run=stale_run,
        )
        # Neue aktuelle TA ersetzt die alte -- der Final-Run bleibt an die
        # ALTE TA gebunden (typisch nach einer Neuallokation). OptimizerPolicy
        # ist global-singleton (nur eine is_current=1-Zeile) -- die alte muss
        # deaktiviert werden, bevor _make_ta_with_goals eine neue erzeugt.
        stale_ta.is_current = 0
        old_policy = s.query(OptimizerPolicy).filter(
            OptimizerPolicy.id == stale_ta.policy_id
        ).first()
        old_policy.is_current = 0
        new_ta = _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        advisor_view = compute_advisory_report(s, mandate, advisor=advisor)
        client_view = compute_advisory_report(s, mandate, advisor=advisor, client_facing=True)
    # PDF-RUN-RESOLVER-001: auch der Berater-/PDF-Pfad zeigt keinen Run einer
    # ueberholten Allokation mehr (vorher: neuester Run, egal welche TA).
    assert advisor_view["positionen"]["has_recommendation_run"] is False
    # Kundenportal: der einzige Run ist final, aber an eine ueberholte TA
    # gebunden -- gilt fuer den Kunden als "keine Empfehlung vorhanden".
    assert client_view["positionen"]["has_recommendation_run"] is False


def test_client_facing_shows_final_run_bound_to_current_ta(session_factory):
    """Ein Final-Run, der an die AKTUELLE TargetAllocation gebunden ist, bleibt
    fuer den Kunden sichtbar."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        current_ta = _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id)
        run = RecommendationRun(
            id=str(uuid.uuid4()), mandate_id=mandate.id, client_id=client.id,
            policy_id=current_ta.policy_id, run_type="Standard", result_status="Final",
            target_allocation_id=current_ta.id,
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        )
        s.add(run)
        s.flush()
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=333_000_00, run=run,
        )
        s.commit()
        client_view = compute_advisory_report(s, mandate, advisor=advisor, client_facing=True)
    assert client_view["positionen"]["has_recommendation_run"] is True
    assert client_view["positionen"]["total_rappen"] == 333_000_00


# ---------------------------------------------------------------------------
# Sektion 6: Prüfpunkte (statisch)
# ---------------------------------------------------------------------------

def test_pruefpunkte_returns_10_blocks_with_stable_keys(session_factory):
    """Spec §5 verlangt 10 Blöcke mit stabilen Keys (UI/PDF referenzieren)."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    bloecke = report["pruefpunkte"]["bloecke"]
    assert len(bloecke) == 10
    expected_keys = {
        "diversifikation", "waehrungsrisiken", "konzentrationsrisiken",
        "branchenrisiken", "home_bias", "liquiditaetsquote",
        "strategische_aa", "gebuehrenstruktur", "zielkompatibilitaet",
        "risiko_passung",
    }
    assert {b["key"] for b in bloecke} == expected_keys
    # Branding-Disziplin: keine Dritt-Marken in den statischen Beschreibungen
    full = " ".join(b["beschreibung"] for b in bloecke).lower()
    for term in ("ubs", "pictet", "julius bär", "swiss life"):
        assert term not in full
    assert_no_legacy_brand(full, "Pruefpunkt-Beschreibungen")


# ---------------------------------------------------------------------------
# Sektion 7: Erkenntnisse (Ampel-Logik)
# ---------------------------------------------------------------------------

def test_erkenntnisse_yields_10_checks_with_required_fields(session_factory):
    """10 Prüfpunkte gemäss Spec §6 (Stand U-98 2026-06-05: +Waehrungsabsicherung),
    jede mit pruefpunkt/bewertung/beurteilung/handlungsempfehlung."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    checks = report["erkenntnisse"]["checks"]
    assert len(checks) == 10
    for c in checks:
        assert set(c.keys()) == {
            "pruefpunkt", "bewertung", "beurteilung", "handlungsempfehlung"
        }
        assert c["bewertung"] in (
            "gruen", "gelb", "rot", "nicht_beurteilbar"
        )


def test_erkenntnisse_risikoprofil_rot_without_assessment(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    risk_check = next(
        c for c in report["erkenntnisse"]["checks"]
        if c["pruefpunkt"] == "Risikoprofil"
    )
    assert risk_check["bewertung"] == "rot"
    assert "kein Risikoprofil" in risk_check["beurteilung"]


def test_erkenntnisse_risikoprofil_gruen_with_recent_assessment(session_factory):
    # "Aktuell" misst der Produktcode als Alter gegen ``date.today()``
    # (Grenze 365 Tage). Mit dem festen ``_NOW`` (2026-05-24) kippte der Test
    # ab 2027-05-25 auf "gelb" -- das Profil muss relativ zu heute frisch sein.
    from datetime import date, timedelta

    recent = (date.today() - timedelta(days=30)).isoformat() + "T15:00:00.000Z"
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.add(RiskAssessment(
            id=str(uuid.uuid4()), mandate_id=mandate.id,
            version=1, is_current=1, valid_from=recent,
            q_income_points=3, q_obligations_points=3,
            q_savings_points=3, q_wealth_points=3,
            risk_capacity_total=12,
            risk_capacity_profile="Wachstumsorientiert",
            investment_horizon_years=15,
            investment_horizon_label="Langfristig",
            risk_capacity_score_x10=80,
            q_investment_goal_points=3,
            q_risk_preference_points=3,
            q_risk_behavior_points=3,
            risk_willingness_total=9,
            risk_willingness_profile="Ausgewogen",
            risk_willingness_score_x10=60,
            final_score_x10=70,
            final_profile="Ausgewogen",
            assessed_at=recent, assessed_by=advisor.id,
            created_at=recent, updated_at=recent,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    risk_check = next(
        c for c in report["erkenntnisse"]["checks"]
        if c["pruefpunkt"] == "Risikoprofil"
    )
    assert risk_check["bewertung"] == "gruen"


def test_erkenntnisse_zielkompatibilitaet_nicht_beurteilbar_without_ta(session_factory):
    """Ohne TargetAllocation kann Zielkompatibilität nicht bewertet werden."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ziel_check = next(
        c for c in report["erkenntnisse"]["checks"]
        if c["pruefpunkt"] == "Zielkompatibilität"
    )
    assert ziel_check["bewertung"] == "nicht_beurteilbar"
    assert "Anlagestrategie" in ziel_check["handlungsempfehlung"]


# ---------------------------------------------------------------------------
# Sektion 8: Asset Allocation
# ---------------------------------------------------------------------------

def test_asset_allocation_returns_5_buckets_in_stable_order(session_factory):
    """Reihenfolge gemäss Spec §7: Liquidität→Obligationen→Aktien→Immobilien→
    Alternative Anlagen. Auch ohne Daten muss UI konsistent rendern."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    aa = report["asset_allocation"]
    labels = [it["label"] for it in aa["items"]]
    assert labels == [
        "Liquidität", "Obligationen", "Aktien",
        "Immobilien", "Alternative Anlagen",
    ]
    # Ohne Daten: alle Werte 0, Default-Anmerkung neutral
    assert all(it["ist_bps"] == 0 for it in aa["items"])
    assert all(it["soll_bps"] == 0 for it in aa["items"])
    assert "Toleranzbänder" in aa["anmerkungen"] or "Toleranzband" in aa["anmerkungen"]


def test_asset_allocation_carries_drift_and_band_info(session_factory):
    """Wenn TA + Positionen vorhanden: ist_bps/soll_bps/drift_bps/
    band_min_bps/band_max_bps/in_band sind alle gesetzt."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            target_amount_rappen=1_000_000_00,
            # KN4-B / E2E4-04: mit erfasstem Bestand -- ein aus dem Zielbetrag
            # abgeleitetes IST wird nie als IST gedruckt.
            current_amount_rappen=1_000_000_00,
            asset_class="Aktien",
        )
        # Die Recommendation hat bereits eine globale Current-Policy erzeugt.
        # Fuer die neue TargetAllocation deshalb einen echten Policy-Rollover
        # abbilden: zuerst den bisherigen Anker schliessen und flushen, danach
        # erst den neuen Current-Anker einfuegen.
        current_policy = s.query(OptimizerPolicy).filter(
            OptimizerPolicy.is_current == 1,
        ).one()
        current_policy.is_current = 0
        current_policy.valid_to = _NOW
        current_policy.updated_at = _NOW
        s.flush()

        # TargetAllocation pflegen (für Bucket-Band-Info)
        pol2 = OptimizerPolicy(
            id=str(uuid.uuid4()),
            policy_name=f"pol2-{uuid.uuid4().hex[:4]}",
            version=1, is_current=1, valid_from=_NOW,
            optimizer_engine="goal_based_v1",
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        )
        s.add(pol2)
        s.flush()
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mandate.id,
            version=1, is_current=1,
            target_equities_bps=6000, target_bonds_bps=2500,
            target_real_estate_bps=500, target_alternatives_bps=500,
            target_liquidity_bps=500,
            band_equities_min_bps=5500, band_equities_max_bps=6500,
            band_bonds_min_bps=2000, band_bonds_max_bps=3000,
            band_real_estate_min_bps=0, band_real_estate_max_bps=1000,
            band_alternatives_min_bps=0, band_alternatives_max_bps=1000,
            band_liquidity_min_bps=0, band_liquidity_max_bps=1000,
            policy_id=pol2.id, set_by=advisor.id, set_at=_NOW,
            created_at=_NOW, updated_at=_NOW,
        ))
        _ensure_current_assessment_anchor(s, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    aa = report["asset_allocation"]
    eq = next(it for it in aa["items"] if it["label"] == "Aktien")
    assert eq["soll_bps"] == 6000
    # IST = 100% Aktien (1 Position) — drift kommt aus depot_check
    assert eq["ist_bps"] > 0
    assert eq["drift_bps"] == eq["ist_bps"] - eq["soll_bps"]
    assert eq["band_min_bps"] == 5500
    assert eq["band_max_bps"] == 6500


def test_ist_basiert_auf_soll_flag_when_current_amounts_missing(session_factory):
    """Wenn alle current_amount_rappen fehlen, markiert der Report den
    Datenstand als SOLL-basiert in allen Drift-Sektionen."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        run, _p = _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            target_amount_rappen=1_000_000_00,
            current_amount_rappen=None,
        )
        _bind_run_to_current_ta(s, run, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["asset_allocation"]["ist_basiert_auf_soll"] is True
    assert report["risikowaehrungen"]["ist_basiert_auf_soll"] is True
    assert report["branchen"]["ist_basiert_auf_soll"] is True


def test_ist_basiert_auf_soll_false_when_current_amount_exists(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            target_amount_rappen=1_000_000_00,
            current_amount_rappen=900_000_00,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["asset_allocation"]["ist_basiert_auf_soll"] is False
    assert report["risikowaehrungen"]["ist_basiert_auf_soll"] is False
    assert report["branchen"]["ist_basiert_auf_soll"] is False


# ---------------------------------------------------------------------------
# Sektion 9: Risikowährungen
# ---------------------------------------------------------------------------

def test_risikowaehrungen_returns_7_buckets_in_stable_order(session_factory):
    """7 Kategorien: CHF/USD/EUR/GBP/JPY/EM FX/Andere."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    fx = report["risikowaehrungen"]
    labels = [it["label"] for it in fx["items"]]
    assert labels == ["CHF", "USD", "EUR", "GBP", "JPY", "EM FX", "Andere"]


def test_risikowaehrungen_em_fx_buckets_emerging_market_currencies(session_factory):
    """Schwellenländer-Codes (BRL, INR, CNY, ...) landen im 'EM FX'-Bucket,
    nicht in 'Andere'."""
    from services.advisory_report import _aggregate_fx_into_display_buckets
    raw = {
        "CHF": 4000, "USD": 3000, "EUR": 1000,
        "BRL": 500, "INR": 300, "CNY": 700,
        "AUD": 500,  # AUD = Andere (nicht EM)
    }
    out = _aggregate_fx_into_display_buckets(raw)
    assert out["CHF"] == 4000
    assert out["USD"] == 3000
    assert out["EUR"] == 1000
    assert out["EM FX"] == 1500  # 500+300+700
    assert out["Andere"] == 500  # AUD


# ---------------------------------------------------------------------------
# Sektion 10: Branchen (GICS)
# ---------------------------------------------------------------------------

def test_branchen_returns_11_gics_sectors_in_stable_order(session_factory):
    """11 GICS-Sektoren in stabiler Reihenfolge (IT zuerst, dann Financials...).
    Nicht-GICS-Sektoren landen in 'Übrige' nur wenn > 0."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    br = report["branchen"]
    labels = [it["label"] for it in br["items"]]
    # Mind. 11 Sektoren, in stabiler Reihenfolge (H-306 rest2: deutsche Anzeigenamen)
    assert labels[0] == "Informationstechnologie"
    assert labels[1] == "Finanzwesen"
    assert "Immobilien" in labels
    # Ohne Daten: keine "Übrige"-Kategorie (suppressed wenn 0)
    assert "Übrige" not in labels


def test_branchen_only_aggregates_equity_positions(session_factory):
    """Bond-/Cash-/Immobilien-Positionen dürfen die GICS-Sektorverteilung
    nicht mehr als 'Übrige' verwässern."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        run, _eq = _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            asset_class="Aktien",
            target_amount_rappen=1_000_000_00,
            current_amount_rappen=1_000_000_00,
            sector_exposure_json=json.dumps({"Information Technology": 10000}),
        )
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            asset_class="Obligationen",
            product_name="Bond Fund",
            isin="CH0000000002",
            target_amount_rappen=9_000_000_00,
            current_amount_rappen=9_000_000_00,
            sector_exposure_json=json.dumps({"Financials": 10000}),
            run=run,
        )
        _bind_run_to_current_ta(s, run, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    br = report["branchen"]
    it = next(item for item in br["items"] if item["label"] == "Informationstechnologie")
    financials = next(item for item in br["items"] if item["label"] == "Finanzwesen")
    assert br["anteil_aktien_bps"] == 1000
    assert "10.0 %" in br["hinweis"]  # H-326: gemeinsamer Formatter (half-up, Abstand vor %)
    assert it["ist_bps"] == 10000
    assert financials["ist_bps"] == 0
    assert "Übrige" not in [item["label"] for item in br["items"]]


def test_branchen_returns_zero_when_no_equity(session_factory):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id,
            advisor_id=advisor.id,
            asset_class="Obligationen",
            target_amount_rappen=1_000_000_00,
            current_amount_rappen=1_000_000_00,
            sector_exposure_json=json.dumps({"Financials": 10000}),
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    br = report["branchen"]
    assert br["anteil_aktien_bps"] == 0
    assert all(item["ist_bps"] == 0 for item in br["items"])
    assert "keine Aktien-Positionen" in br["hinweis"]


def _make_ta_with_goals(
    s, *, mandate_id: str, advisor_id: str,
    goal_achievability_json: str | None = None,
    risky_fraction_bps: int = 6000,
    risk_budget_bps: int = 8000,
) -> TargetAllocation:
    pol = _make_optimizer_policy(s, advisor_id)
    ta = TargetAllocation(
        id=str(uuid.uuid4()), mandate_id=mandate_id,
        version=1, is_current=1,
        target_equities_bps=5500, target_bonds_bps=2500,
        target_real_estate_bps=1000, target_alternatives_bps=500,
        target_liquidity_bps=500,
        band_equities_min_bps=5000, band_equities_max_bps=6000,
        band_bonds_min_bps=2000, band_bonds_max_bps=3000,
        band_real_estate_min_bps=500, band_real_estate_max_bps=1500,
        band_alternatives_min_bps=0, band_alternatives_max_bps=1000,
        band_liquidity_min_bps=0, band_liquidity_max_bps=1000,
        risky_fraction_bps=risky_fraction_bps,
        risk_budget_bps_at_generation=risk_budget_bps,
        goal_achievability_json=goal_achievability_json,
        policy_id=pol.id, set_by=advisor_id, set_at=_NOW,
        created_at=_NOW, updated_at=_NOW,
    )
    s.add(ta)
    s.flush()
    _ensure_current_assessment_anchor(s, mandate_id=mandate_id, advisor_id=advisor_id)
    return ta


# ---------------------------------------------------------------------------
# Sektion 11: Goal-Based Investing
# ---------------------------------------------------------------------------

def test_goal_based_investing_empty_without_ta(session_factory):
    """Ohne TA: leere Goal-Liste, achievement_score=None (nicht verfuegbar,
    MC-CONTEXT-001 PR #663), MC-Paths-Flag gesetzt."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    gbi = report["goal_based_investing"]
    assert gbi["goals"] == []
    assert gbi["goal_achievement_score_bps"] is None
    assert gbi["monte_carlo_paths"]["data_pending"] is True


def test_stress_replay_pending_without_target_allocation(session_factory):
    """Ohne aktuelle TA bleibt die neue Report-Sektion fail-soft."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    sr = report["stress_replay"]
    assert sr["data_pending"] is True
    assert sr["scenarios"] == []
    assert "Target-Allocation" in sr["note"]


def test_stress_replay_returns_foundation_scenarios_from_current_ta(session_factory):
    """Mit aktueller TA liefert der Aggregator die 5 U-P13 Stress-Szenarien."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id)
        seed_flat_stress_fx(s)  # H-306 Rest 1: Kurse des Stresszeitraums
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    sr = report["stress_replay"]
    assert sr["data_pending"] is False
    assert sr["weights_bps"]["equities"] == 5500
    # d1chf2 (H-354 P2-D): CHF-Mandat mit Obligationen -> nur Szenarien mit
    # Schweizer Anleihenreihe; d1chf3 (B-1): 2008/09 und Covid mit der
    # Modellreihe, 2000-2002 und 1973/74 mit Grund, ohne Zahl.
    assert [scenario["id"] for scenario in sr["scenarios"]] == ["global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"]
    assert {u["id"]: u["reason_code"] for u in sr["unavailable_scenarios"]} == {
        sid: "STRESS_REFERENCE_SERIES_MISSING" for sid in CHF_BOND_UNBACKED_SCENARIOS}
    assert any("Dotcom" in u["label"] for u in sr["unavailable_scenarios"])
    first = sr["scenarios"][0]
    assert {
        "id", "label", "period", "cumulative_return_bps",
        "max_drawdown_bps", "recovery_months", "annual_breakdown",
    } <= set(first)


def test_stress_replay_fail_soft_when_service_raises(session_factory, monkeypatch):
    """Ein Stress-Service-Fehler darf den Advisory-Report nicht abbrechen."""
    from services import backtest_stress

    def _boom(db, mandate):
        raise RuntimeError("boom")

    monkeypatch.setattr(backtest_stress, "compute_stress_replays", _boom)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    sr = report["stress_replay"]
    assert sr["data_pending"] is True
    assert sr["scenarios"] == []
    assert "boom" in sr["note"]


def test_ab_backtest_pending_without_second_policy(session_factory):
    """Mit nur einer Policy bleibt der A/B-Abschnitt sichtbar, aber pending."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_strategy_ready_assessment(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
        )
        ensure_runtime_reference_data(s, advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    ab = report["ab_backtest"]
    assert ab["data_pending"] is True
    assert ab["policy_a"] is None
    assert ab["policy_b"]["is_current"] is True
    assert "zweites Strategiemodell" in ab["note"]


def test_ab_backtest_returns_policy_diff_from_current_and_comparison_policy(session_factory):
    """Wenn zwei Policies existieren, nutzt der Report den echten A/B-Service."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_strategy_ready_assessment(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
        )
        ensure_runtime_reference_data(s, advisor.id)
        current = s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
        _clone_policy_with_equity_shift(s, base_policy=current, advisor_id=advisor.id)
        seed_flat_stress_fx(s)  # H-306 Rest 1: Kurse des Stresszeitraums
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    ab = report["ab_backtest"]
    assert ab["data_pending"] is False
    assert ab["policy_a"]["is_current"] is False
    assert ab["policy_b"]["is_current"] is True
    assert len(ab["buckets_diff"]) == 5
    assert [row["id"] for row in ab["stress_diff"]] == ["global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"]  # d1chf3: CHF mit Obligationen
    assert sum(row["a_bps"] for row in ab["buckets_diff"]) == 10000
    assert sum(row["b_bps"] for row in ab["buckets_diff"]) == 10000
    assert any(row["delta_bps"] != 0 for row in ab["buckets_diff"])
    assert "delta_expected_return_bps" in ab["risk_metrics_diff"]


def test_ab_backtest_fail_soft_when_service_raises(session_factory, monkeypatch):
    """Ein A/B-Service-Fehler darf den Advisory-Report nicht abbrechen."""
    from services import backtest_ab

    def _boom(db, mandate, policy_a_id, policy_b_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(backtest_ab, "run_ab_backtest", _boom)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_strategy_ready_assessment(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
        )
        ensure_runtime_reference_data(s, advisor.id)
        current = s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
        _clone_policy_with_equity_shift(s, base_policy=current, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    ab = report["ab_backtest"]
    assert ab["data_pending"] is True
    assert ab["buckets_diff"] == []
    assert "boom" in ab["note"]


def test_goal_based_investing_returns_data_pending_goals_without_achievability(session_factory):
    """Wenn Goals existieren, aber noch keine stochastic Achievability
    persistiert ist, darf die UI nicht fälschlich 0 Goals sehen."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        goal_id = str(uuid.uuid4())
        s.add(Goal(
            id=goal_id, mandate_id=mandate.id, client_id=client.id,
            goal_family="Vermoegen", goal_type="Vermoegensziel",
            label="Pension", rank=1, weight_bps=5000,
            goal_scope="Beratungsvermögen", value_mode="real",
            target_wealth_rappen=1_200_000_00, frequency="einmalig",
            target_date="2035-12-31", is_ongoing=0, hardness="Hart",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        _make_ta_with_goals(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
            goal_achievability_json=None,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)

    gbi = report["goal_based_investing"]
    assert len(gbi["goals"]) == 1
    assert gbi["goals"][0]["label"] == "Pension"
    assert gbi["goals"][0]["probability_bps"] is None
    # P5c / N-930-01: ohne M-3 "nicht bewertbar" (fail-closed) statt "data_pending".
    assert gbi["goals"][0]["status"] == "nicht_bewertbar"
    assert gbi["goals"][0]["status_label"] == "nicht bewertbar"
    assert gbi["goal_achievement_score_bps"] is None


def test_goal_based_investing_aggregates_persisted_achievability(session_factory, monkeypatch):
    """Bei vorhandener TA mit goal_achievability_json wird die Liste
    geparst und ein gewichteter Achievement-Score berechnet."""
    import json
    _fan_present(monkeypatch)
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        goal_id_1 = str(uuid.uuid4())
        s.add(Goal(
            id=goal_id_1, mandate_id=mandate.id, client_id=client.id,
            goal_family="Vermoegen", goal_type="Vermoegensziel",
            label="Hauskauf", rank=1, weight_bps=6000,
            goal_scope="Beratungsvermögen", value_mode="real",
            target_wealth_rappen=500_000_00, frequency="einmalig",
            target_date="2032-06-01", is_ongoing=0, hardness="Hart",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        json_payload = json.dumps([
            {"goal_id": goal_id_1, "label": "Hauskauf",
             "probability": 0.85, "status": "erreichbar", "hardness": "Hart",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
            goal_achievability_json=json_payload,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    gbi = report["goal_based_investing"]
    assert len(gbi["goals"]) == 1
    g0 = gbi["goals"][0]
    assert g0["label"] == "Hauskauf"
    # H-399 D6 (CIO): Zeile ohne Zertifikat (kein tau) zeigt keine Optimierer-Zahl
    # (vorher 8500 neben Simulationszahlen) und zaehlt nicht im Score.
    assert g0["probability_bps"] is None
    assert gbi["goal_achievement_score_bps"] is None
    # P5c / N-930-01: Zeile ohne Validierungsanker = keine zertifizierte M-3-
    # Kennzahl -> "nicht bewertbar", nie der gespeicherte Optimierer-Status.
    assert g0["status"] == "nicht_bewertbar"
    assert g0["target_amount_rappen"] == 500_000_00


# ---------------------------------------------------------------------------
# Sektion 12: Risikoprofilierung
# ---------------------------------------------------------------------------

def test_risikoprofilierung_returns_defaults_without_assessment(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    rp = report["risikoprofilierung"]
    assert rp["final_profile"] == "—"
    assert rp["final_score_x10"] is None
    assert rp["is_overridden"] is False
    assert len(rp["questions"]) == 8  # 7 Spec + Marktverlust-Frage


def test_risikoprofilierung_with_assessment_returns_real_scores(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.add(RiskAssessment(
            id=str(uuid.uuid4()), mandate_id=mandate.id,
            version=1, is_current=1, valid_from=_NOW,
            q_income_points=3, q_obligations_points=2,
            q_savings_points=3, q_wealth_points=4,
            risk_capacity_total=12,
            risk_capacity_profile="Wachstumsorientiert",
            investment_horizon_years=15,
            investment_horizon_label="Langfristig",
            risk_capacity_score_x10=80,
            q_investment_goal_points=4,
            q_risk_preference_points=3,
            q_risk_behavior_points=2,
            risk_willingness_total=9,
            risk_willingness_profile="Ausgewogen",
            risk_willingness_score_x10=60,
            final_score_x10=70,
            final_profile="Wachstumsorientiert",
            assessed_at=_NOW, assessed_by=advisor.id,
            created_at=_NOW, updated_at=_NOW,
        ))
        _make_ta_with_goals(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
            risky_fraction_bps=7500,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    rp = report["risikoprofilierung"]
    assert rp["risk_capacity_score_x10"] == 80
    assert rp["risk_willingness_score_x10"] == 60
    assert rp["final_score_x10"] == 70
    assert rp["final_profile"] == "Wachstumsorientiert"
    assert rp["risky_fraction_bps"] == 7500
    # Default-Fragen mit echten Punkten
    income_q = next(q for q in rp["questions"] if q["key"] == "einkommen")
    assert income_q["points"] == 3


# ---------------------------------------------------------------------------
# Sektion 13: Building Blocks / iSAA
# ---------------------------------------------------------------------------

def test_building_blocks_returns_5_blocks_zero_without_ta(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    bb = report["building_blocks"]
    assert len(bb["blocks"]) == 5
    assert all(b["target_bps"] == 0 for b in bb["blocks"])
    assert bb["constraints"] == []
    assert "iSAA" in bb["methodologie"] or "Strategic-Asset-Allocation" in bb["methodologie"]


def test_building_blocks_reads_target_bps_from_ta(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_ta_with_goals(
            s, mandate_id=mandate.id, advisor_id=advisor.id,
            risk_budget_bps=8500,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    bb = report["building_blocks"]
    eq = next(b for b in bb["blocks"] if b["key"] == "equities")
    assert eq["target_bps"] == 5500
    assert eq["band_min_bps"] == 5000
    assert eq["band_max_bps"] == 6000
    # Risk-Budget-Constraint kommt mit
    risk_constraint = next(
        c for c in bb["constraints"] if c["key"] == "max_risky_fraction"
    )
    assert risk_constraint["value_bps"] == 8500


# ---------------------------------------------------------------------------
# Sektion 14: Statement aus dem Portfoliomanagement
# ---------------------------------------------------------------------------

def test_statement_pm_returns_7_principles_with_stable_keys(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    principles = report["statement_pm"]["principles"]
    assert len(principles) == 7
    keys = {p["key"] for p in principles}
    assert keys == {
        "langfristigkeit", "diversifikation", "disziplin", "markt_timing",
        "waehrungsabsicherung", "effiziente_maerkte", "verhaltensfehler",
    }
    # Branding-Compliance: keine Dritt-Marken, keine Renditeversprechen
    full = " ".join(p["body"] for p in principles).lower()
    for term in ("ubs", "pictet", "swiss life", "garantiert", "garantie"):
        assert term not in full
    assert_no_legacy_brand(full, "Statement-PM-Prinzipien")


# ---------------------------------------------------------------------------
# Sektion 15: Weiteres Vorgehen
# ---------------------------------------------------------------------------

def test_weiteres_vorgehen_returns_placeholders(session_factory):
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    wv = report["weiteres_vorgehen"]
    assert "Berater" in wv["block_optimierungen"]
    assert "Berater" in wv["block_zielstrategie"]
    assert wv["offene_fragen"] == []
    assert wv["naechster_termin"] is None
    assert wv["todos"] == []
    assert wv["dokumente"] == []


# ---------------------------------------------------------------------------
# Endpoint-Smoketest
# ---------------------------------------------------------------------------

def test_endpoint_returns_full_report_structure(session_factory):
    """GET /mandates/{id}/advisory-report liefert das volle 15-Sektionen-JSON."""
    from types import SimpleNamespace
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from services.auth import get_current_user

    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        mid = mandate.id
        advisor_id = advisor.id

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    current = SimpleNamespace(
        id=advisor_id, full_name="Test Advisor",
        email="adv@test.local", role="advisor",
    )
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: current
    try:
        with TestClient(app) as client:
            response = client.get(f"/mandates/{mid}/advisory-report")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    data = response.json()
    expected = [
        "schema_version", "mandate_id", "generated_at",
        "mandate_currency",
        # Bugfix 2026-09-27 (PROVISORIK-WARNBANNER-JSON-001): ebenfalls
        # immer verfuegbares Top-Level-Feld, siehe PROTECTED_REPORT_SECTIONS.
        "provisional_data_warning",
        # TAX-01 (Audit-Finding, 2026-10-07): ebenfalls immer verfuegbares
        # Top-Level-Feld, siehe PROTECTED_REPORT_SECTIONS.
        "tax_domicile_mismatch_warning",
        # MC-CONTEXT-001 (Codex-Closure-Review PR #652): EIN Gate-Entscheid
        # fuer alle Projektionskanaele, siehe PROTECTED_REPORT_SECTIONS.
        "projection_gate",
        "cover", "disclaimer", "inhaltsverzeichnis", "ausgangslage",
        "positionen", "pruefpunkte", "erkenntnisse",
        "asset_allocation", "risikowaehrungen", "branchen",
        "goal_based_investing", "risikoprofilierung", "building_blocks",
        "statement_pm", "weiteres_vorgehen",
        # U-FINMA-2.2: additive Sektion 16
        "beratungsprotokoll",
        # U-70: additive Sektion 17
        "stress_replay",
        # U-68: additive Sektion 18
        "conflict_disclosures",
        # Kostenausweis Ex-ante (FIDLEG Art. 8/9)
        "cost_disclosure",
        # U-66: additive Sektion 19
        "suitability_compliance",
        # U-73+U-74: additive Sektion 20
        "methodology_models",
        # U-69: additive Sektion 21
        "recommendation_methodology",
        # U-22: additive Sektion 22
        "mandate_lock_status",
        # U-21: additive Sektion 23
        "liquidity_cascade",
        # Roadmap #61: additive Sektion 28 (Reserve-Erklaerbarkeit)
        "reserve_explainability",
        # U-94: additive Sektion 24
        "optimizer_run_history",
        # U-97: additive Sektion 25
        "performance_attribution",
        # Sprint C2-Wiring (2026-06-08): Engine-Configuration fuer Compliance-Block
        "engine_configuration",
        # U-71: additive Sektion 26 (re-architektiert 2026-06-09 von Sektion 18)
        "ab_backtest",
        # U-FINMA-3: additive Sektion 27 (re-architektiert 2026-06-09 von Sektion 17)
        "suitability_summary",
        # C-890-01 Nachtrag 4 (N-897-12): Entwurfshinweis ohne KYC-Bestaetigung
        # (nur der React-Bericht/Kundenportal, additiv am Ende).
        "kyc_draft_notice",
        # CCX-P4: Publikationsstatus der Soll-Allokation und Entwurfshinweis
        # (React-Bericht, additiv am Ende).
        "allocation_publication",
        "allocation_draft_notice",
    ]
    assert list(data.keys()) == expected
    assert data["allocation_publication"]["status"] == "DRAFT"
    assert data["allocation_draft_notice"] == "Entwurf – Soll-Allokation nicht publiziert"
    assert data["schema_version"] == 2
    assert data["mandate_id"] == mid


# ---------------------------------------------------------------------------
# Sektion 2: Disclaimer (bleibt unverändert)
# ---------------------------------------------------------------------------

def test_disclaimer_contains_finma_required_clauses(session_factory):
    """FINMA-Disclaimer muss alle Pflichthinweise enthalten:
    - keine Anlageempfehlung
    - keine Garantie
    - vergangene Performance ≠ Zukunft
    - Modell-Risiken (Monte-Carlo)
    - keine Steuer-/Rechtsberatung
    - keine automatische Umsetzung
    - Vertraulichkeit
    """
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    hinweise = report["disclaimer"]["hinweise"]
    full_text = " ".join(hinweise).lower()
    # Pflicht-Phrasen prüfen
    assert "keine anlageempfehlung" in full_text
    assert "keine garantie" in full_text
    assert "vergangene performance" in full_text
    assert "monte-carlo" in full_text
    assert "modell-risiken" in full_text or "modell-risiko" in full_text
    assert "steuer" in full_text and "rechts" in full_text
    assert "vertraulich" in full_text
    assert "keine automatische transaktion" in full_text
    # FINMA-Branding-Compliance: KEINE Dritt-Marken im Disclaimer
    forbidden = ["ubs", "pictet", "julius bär", "ppc metrics", "swiss life"]
    for term in forbidden:
        assert term not in full_text, f"Verbotene Marke '{term}' im Disclaimer"
    assert_no_legacy_brand(full_text, "Disclaimer")


# ---------------------------------------------------------------------------
# Sprint U-P30: Ausgangslage-Felder aus existierenden Daten ableiten
# ---------------------------------------------------------------------------

def test_ausgangslage_derives_age_from_date_of_birth(session_factory):
    """`client.date_of_birth` (ISO YYYY-MM-DD) → erwartetes Alter."""
    from datetime import date

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        # 1976-09-18 → erwartetes Alter abhängig vom heutigen Datum
        client.date_of_birth = "1976-09-18"
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    age = report["ausgangslage"]["client_info"]["alter"]
    today = date.today()
    birth = date(1976, 9, 18)
    expected = today.year - birth.year - (
        (today.month, today.day) < (birth.month, birth.day)
    )
    assert age == expected
    assert age >= 49  # sanity-check: in 2026 sind das 49 oder 50


def test_ausgangslage_returns_zero_when_dob_missing_or_invalid(session_factory):
    """Robust gegen leeres / kaputtes Format → 0."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        client.date_of_birth = None
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["alter"] == 0

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        client.date_of_birth = "not-a-date"
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["alter"] == 0


def test_ausgangslage_derives_horizon_from_retirement_year(session_factory):
    """`mandate.retirement_year` minus aktuelles Jahr → Horizont."""
    from datetime import date

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = date.today().year + 15
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["anlagehorizont_jahre"] == 15


def test_ausgangslage_horizon_falls_back_to_life_expectancy(session_factory):
    """Ohne `retirement_year` → `life_expectancy_year` greift."""
    from datetime import date

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = None
        mandate.life_expectancy_year = date.today().year + 30
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["anlagehorizont_jahre"] == 30


def _engine_horizon(s, mandate):
    from services.portfolio_engine_mc_simulation import _simulation_horizon_derivation
    from models.wealth import Goal

    goals = s.query(Goal).filter(Goal.mandate_id == mandate.id, Goal.deleted_at.is_(None)).all()
    return int(_simulation_horizon_derivation(goals, mandate)["years"])


def test_ausgangslage_horizon_without_retirement_uses_engine_horizon(session_factory):
    """K-41 (H-282): ohne `retirement_year` und `life_expectancy_year` zeigte der
    Report erfundene 10 Jahre. Jetzt derselbe Prognosehorizont wie Solver und
    Zielanalyse."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = None
        mandate.life_expectancy_year = None
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
        expected = _engine_horizon(s, mandate)
    assert report["ausgangslage"]["client_info"]["anlagehorizont_jahre"] == expected


def test_k41_horizon_follows_dated_goal_not_invented_ten_years(session_factory):
    """K-41 (H-282 §8): ohne Pensionierungsjahr zeigte der Report 10 Jahre,
    obwohl das Ziel 29 Jahre in der Zukunft liegt (Stammdaten: 29)."""
    from datetime import date

    from models.wealth import Goal

    target_year = date.today().year + 29
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = None
        mandate.life_expectancy_year = None
        s.add(Goal(
            id=str(uuid.uuid4()), mandate_id=mandate.id, client_id=client.id,
            goal_family="Vermoegen", goal_type="Vermoegensziel",
            label="Ziel in 29 Jahren", rank=1, weight_bps=5000,
            goal_scope="Beratungsvermögen", value_mode="real",
            target_wealth_rappen=800_000_00, frequency="einmalig",
            target_date=f"{target_year}-06-01", is_ongoing=0, hardness="Primaer",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
        expected = _engine_horizon(s, mandate)
    horizon = report["ausgangslage"]["client_info"]["anlagehorizont_jahre"]
    assert expected >= 29
    assert horizon == expected


def test_ausgangslage_horizon_derives_from_planning_assumption(session_factory):
    """Regression nach Live-Smoke 2026-05-28: Foundation-Mandat seedet
    `PlanningAssumption.retirement_age_primary=63`, aber NICHT
    `mandate.retirement_year`. Ohne PlanningAssumption-Fallback griff
    der Default 10. Daniel 49 + Pension 63 → Horizont muss 14 sein.
    """
    from datetime import date

    from models.wealth import PlanningAssumption

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = None
        mandate.life_expectancy_year = None
        # Kunde 49 Jahre alt (geboren in einem Jahr das current_year - 49 ist)
        today_year = date.today().year
        birth_year = today_year - 49
        client.date_of_birth = f"{birth_year}-09-18"
        s.add(
            PlanningAssumption(
                id=str(uuid.uuid4()),
                mandate_id=mandate.id,
                client_id=client.id,
                version=1,
                is_current=1,
                valid_from=_NOW[:10],
                retirement_age_primary=63,
                retirement_age_partner=64,
                life_expectancy_primary=92,
                life_expectancy_partner=94,
                inflation_assumption_bps=150,
                pension_indexation_bps=100,
                created_at=_NOW,
                updated_at=_NOW,
            )
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    # Pension bei 63, Kunde 49 → Horizont 14 Jahre
    horizon = report["ausgangslage"]["client_info"]["anlagehorizont_jahre"]
    assert horizon == 14, (
        f"Erwartet 14 Jahre (Pension 63 - Alter 49), gefunden {horizon}"
    )


def test_ausgangslage_horizon_planning_assumption_ignored_without_dob(session_factory):
    """Edge-Case: PlanningAssumption ohne Geburtsdatum → kein Ableitungspfad,
    fällt auf den Prognosehorizont der Engine zurück (K-41)."""
    from models.wealth import PlanningAssumption

    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        mandate.retirement_year = None
        mandate.life_expectancy_year = None
        client.date_of_birth = None
        s.add(
            PlanningAssumption(
                id=str(uuid.uuid4()),
                mandate_id=mandate.id,
                client_id=client.id,
                version=1,
                is_current=1,
                valid_from=_NOW[:10],
                retirement_age_primary=63,
                retirement_age_partner=64,
                life_expectancy_primary=92,
                life_expectancy_partner=94,
                inflation_assumption_bps=150,
                pension_indexation_bps=100,
                created_at=_NOW,
                updated_at=_NOW,
            )
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
        expected = _engine_horizon(s, mandate)
    assert report["ausgangslage"]["client_info"]["anlagehorizont_jahre"] == expected


def test_ausgangslage_derives_primary_goal_label_from_lowest_rank(session_factory):
    """Wichtigstes Goal = niedrigster `rank`."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.add_all([
            Goal(
                id=str(uuid.uuid4()),
                mandate_id=mandate.id,
                client_id=client.id,
                goal_family="Vermögen",
                goal_type="Pension",
                label="Frühpension mit 60",
                rank=1,
                is_active=1,
                created_at=_NOW,
                updated_at=_NOW,
            ),
            Goal(
                id=str(uuid.uuid4()),
                mandate_id=mandate.id,
                client_id=client.id,
                goal_family="Liquidität",
                goal_type="Sparziel",
                label="Haus-Umbau in 5 J",
                rank=2,
                is_active=1,
                created_at=_NOW,
                updated_at=_NOW,
            ),
        ])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert (
        report["ausgangslage"]["client_info"]["anlageziel"]
        == "Frühpension mit 60"
    )


def test_ausgangslage_primary_goal_falls_back_to_dash_when_no_goals(session_factory):
    """Ohne Goals → '—'."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["anlageziel"] == "—"


def test_ausgangslage_derives_liquidity_need_from_expense_cashflows(session_factory):
    """6 Monate Ausgaben → liquiditaetsbedarf_rappen."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.add_all([
            Cashflow(
                id=str(uuid.uuid4()),
                client_id=client.id,
                cashflow_type="Expense",
                label="Lebenshaltung",
                amount_rappen=10_000_00,   # CHF 10'000 monatlich
                frequency="monatlich",
                is_active=1,
                created_at=_NOW,
                updated_at=_NOW,
            ),
            Cashflow(
                id=str(uuid.uuid4()),
                client_id=client.id,
                cashflow_type="Expense",
                label="Krankenkasse-Sondervorlage",
                amount_rappen=12_000_00,   # CHF 12'000 jährlich
                frequency="jährlich",
                is_active=1,
                created_at=_NOW,
                updated_at=_NOW,
            ),
            # Income wird ignoriert:
            Cashflow(
                id=str(uuid.uuid4()),
                client_id=client.id,
                cashflow_type="Income",
                label="Salär",
                amount_rappen=15_000_00,
                frequency="monatlich",
                is_active=1,
                created_at=_NOW,
                updated_at=_NOW,
            ),
        ])
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    # Jahresausgaben = 10000*12 + 12000 = 132'000 CHF = 13'200'000 Rappen
    # 6 Monate = 6'600'000 Rappen
    assert (
        report["ausgangslage"]["client_info"]["liquiditaetsbedarf_rappen"]
        == 6_600_000
    )


def test_ausgangslage_liquidity_need_is_zero_when_no_cashflows(session_factory):
    """Ohne Cashflows → 0 (Frontend zeigt 'noch nicht erfasst')."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["client_info"]["liquiditaetsbedarf_rappen"] == 0


# ---------------------------------------------------------------------------
# Sprint U-P28 PR B: MandateReportNotes-Aggregator-Integration
# ---------------------------------------------------------------------------

def _seed_report_notes(s, mandate_id: str, advisor_id: str, **fields):
    """Helper: legt eine MandateReportNotes-Zeile mit beliebigen Feldern an."""
    from models.review import MandateReportNotes

    notes = MandateReportNotes(
        id=str(uuid.uuid4()),
        mandate_id=mandate_id,
        last_edited_by=advisor_id,
        last_edited_at=_NOW,
        created_at=_NOW,
        updated_at=_NOW,
        **fields,
    )
    s.add(notes)
    return notes


def test_override_aa_anmerkungen_replaces_auto_text(session_factory):
    """`aa_anmerkungen` aus Notes überschreibt den Auto-Drift-Text."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_report_notes(
            s, mandate.id, advisor.id,
            aa_anmerkungen="Berater-Text: SAA stabil, kein Handlungsbedarf.",
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert (
        report["asset_allocation"]["anmerkungen"]
        == "Berater-Text: SAA stabil, kein Handlungsbedarf."
    )


def test_no_notes_row_keeps_auto_defaults_unchanged(session_factory):
    """Kein Notes-Eintrag → Aggregator verhält sich wie vor U-P28
    (Backwards-Compat-Garantie)."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    # Auto-Defaults sind nicht-leere Strings + leere Listen
    aa = report["asset_allocation"]
    wae = report["risikowaehrungen"]
    br = report["branchen"]
    wv = report["weiteres_vorgehen"]

    assert isinstance(aa["anmerkungen"], str) and aa["anmerkungen"]
    assert isinstance(wae["erklaerung"], str) and wae["erklaerung"]
    assert isinstance(br["analyse"], str) and br["analyse"]
    assert wv["block_optimierungen"].startswith("(Vom Berater zu ergänzen")
    assert wv["block_zielstrategie"].startswith("(Vom Berater zu ergänzen")
    assert wv["offene_fragen"] == []
    assert wv["todos"] == []
    assert wv["dokumente"] == []
    assert wv["naechster_termin"] is None


def test_empty_or_whitespace_override_falls_back_to_auto_default(session_factory):
    """Leere oder Nur-Whitespace-Overrides triggern den Default — der
    Berater soll mit '' explizit löschen können, ohne dass leere Strings
    den Auto-Text verschlucken."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_report_notes(
            s, mandate.id, advisor.id,
            aa_anmerkungen="",
            waehrungen_erklaerung="   ",
            branchen_analyse=None,
            vorgehen_block_optimierungen="",
            vorgehen_block_zielstrategie="\n  ",
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    # Alle 4 müssen den Auto-Default zeigen (= nicht-leer, nicht-whitespace)
    assert report["asset_allocation"]["anmerkungen"].strip()
    assert report["risikowaehrungen"]["erklaerung"].strip()
    assert report["branchen"]["analyse"].strip()
    assert (
        report["weiteres_vorgehen"]["block_optimierungen"]
        .startswith("(Vom Berater zu ergänzen")
    )
    assert (
        report["weiteres_vorgehen"]["block_zielstrategie"]
        .startswith("(Vom Berater zu ergänzen")
    )


def test_weiteres_vorgehen_json_lists_and_termin_are_mapped(session_factory):
    """Die 3 JSON-Listen-Felder + naechster_termin werden korrekt
    materialisiert. Kaputtes JSON darf nicht crashen."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_report_notes(
            s, mandate.id, advisor.id,
            vorgehen_offene_fragen_json=json.dumps(
                ["BVG-Einkauf prüfen?", "Pillar 3a-Limit erreicht?"]
            ),
            vorgehen_todos_json=json.dumps(
                ["Vorsorgeauftrag aufsetzen", "Risikoabsicherung überprüfen"]
            ),
            vorgehen_dokumente_json="kaputtes-json {",  # corrupted
            vorgehen_naechster_termin="2026-08-15",
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    wv = report["weiteres_vorgehen"]
    assert wv["offene_fragen"] == [
        "BVG-Einkauf prüfen?", "Pillar 3a-Limit erreicht?",
    ]
    assert wv["todos"] == [
        "Vorsorgeauftrag aufsetzen", "Risikoabsicherung überprüfen",
    ]
    # Kaputtes JSON → leere Liste, kein Crash
    assert wv["dokumente"] == []
    assert wv["naechster_termin"] == "2026-08-15"


def test_audit_anchor_not_leaked_to_aggregator_output(session_factory):
    """`last_edited_by` und `last_edited_at` aus Notes dürfen NICHT in der
    Aggregator-Antwort auftauchen — die sind für den GET /report-notes-
    Endpoint da, nicht für die JSON-Struktur des Reports."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_report_notes(
            s, mandate.id, advisor.id,
            aa_anmerkungen="X",
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    raw = json.dumps(report)
    assert "last_edited_by" not in raw
    assert "last_edited_at" not in raw
    # advisor.id darf vorkommen (im Cover advisor-Block), aber nicht als
    # last_edited_by-Wert im AssetAllocation-Output. Reicht: kein
    # "last_edited"-Key irgendwo in der Sektion.
    assert "last_edited" not in json.dumps(report["asset_allocation"])
    assert "last_edited" not in json.dumps(report["weiteres_vorgehen"])


# ---------------------------------------------------------------------------
# Sektion 17: Suitability-Summary (Sprint U-FINMA-3, Roadmap-Punkt 3)
# ---------------------------------------------------------------------------

def _seed_suitability_check(
    s,
    *,
    mandate_id: str,
    client_id: str,
    advisor_id: str,
    result: str = "passed",
    result_notes: str = "Eignung gegeben.",
    missing_information: list[str] | None = None,
    proceeded_despite: bool = False,
    warning_delivered: bool = False,
    advisory_log_id: str | None = None,
    risk_assessment_id: str | None = None,
    duty_type: str = "suitability",
) -> SuitabilityCheck:
    check = SuitabilityCheck(
        id=str(uuid.uuid4()),
        mandate_id=mandate_id,
        client_id=client_id,
        recommendation_run_id=None,
        advisory_log_id=advisory_log_id,
        duty_type=duty_type,
        knowledge_assessment_id=None,
        risk_assessment_id=risk_assessment_id,
        result=result,
        result_notes=result_notes,
        missing_information_json=(
            json.dumps(missing_information) if missing_information else None
        ),
        client_proceeding_despite=1 if proceeded_despite else 0,
        warning_delivered=1 if warning_delivered else 0,
        warning_delivered_at="2026-05-20T10:00:00Z" if warning_delivered else None,
        client_acknowledged=1 if proceeded_despite else 0,
        client_acknowledged_at=(
            "2026-05-20T10:05:00Z" if proceeded_despite else None
        ),
        document_id=None,
        checked_by=advisor_id,
        checked_at="2026-05-22T14:30:00Z",
        created_at="2026-05-22T14:30:00Z",
        updated_at="2026-05-22T14:30:00Z",
    )
    s.add(check)
    s.flush()
    return check


def test_suitability_summary_no_check_returns_stable_empty_schema(session_factory):
    """Ohne SuitabilityCheck: has_check=False, alle Felder leer / Defaults.

    Stabiles Schema ist Pflicht — die Sub-App muss `data.suitability_summary`
    ohne None-Guards rendern koennen.
    """
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ss = report["suitability_summary"]
    assert ss["has_check"] is False
    assert ss["check_id"] is None
    assert ss["performed_at"] is None
    assert ss["result"] is None
    assert ss["missing_information"] == []
    assert ss["client_proceeded_despite"] is False
    assert ss["warning_delivered"] is False
    assert ss["client_acknowledged"] is False
    assert ss["checked_by_name"] == "—"
    assert ss["linked_log_present"] is False
    # Referenzen-Block immer vorhanden, alle Werte None
    assert set(ss["references"].keys()) == {
        "risk_assessment_id",
        "knowledge_assessment_id",
        "advisory_log_id",
        "recommendation_run_id",
        "document_id",
    }
    assert all(v is None for v in ss["references"].values())


def test_suitability_summary_passed_check_exposes_advisor_and_references(
    session_factory,
):
    """Passed-Check: result+notes propagieren, Berater-Name aufgeloest,
    RiskAssessment-Referenz im references-Block sichtbar."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        ra = RiskAssessment(
            id=str(uuid.uuid4()), mandate_id=mandate.id,
            version=1, is_current=1, valid_from=_NOW,
            q_income_points=3, q_obligations_points=2,
            q_savings_points=3, q_wealth_points=3,
            risk_capacity_total=11,
            risk_capacity_profile="Wachstumsorientiert",
            investment_horizon_years=15,
            investment_horizon_label="Langfristig",
            risk_capacity_score_x10=75,
            q_investment_goal_points=4,
            q_risk_preference_points=3,
            q_risk_behavior_points=2,
            risk_willingness_total=9,
            risk_willingness_profile="Ausgewogen",
            risk_willingness_score_x10=60,
            final_score_x10=68,
            final_profile="Ausgewogen",
            assessed_at=_NOW, assessed_by=advisor.id,
            created_at=_NOW, updated_at=_NOW,
        )
        s.add(ra)
        s.flush()
        _seed_suitability_check(
            s,
            mandate_id=mandate.id,
            client_id=client.id,
            advisor_id=advisor.id,
            result="passed",
            result_notes="Anlagestrategie passt zu Risikoprofil und Horizont.",
            risk_assessment_id=ra.id,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ss = report["suitability_summary"]
    assert ss["has_check"] is True
    assert ss["result"] == "passed"
    assert ss["result_notes"].startswith("Anlagestrategie passt")
    assert ss["duty_type"] == "suitability"
    assert ss["checked_by_name"] == "Anna Beispiel"
    assert ss["performed_at"] == "2026-05-22T14:30:00Z"
    assert ss["references"]["risk_assessment_id"] == ra.id
    assert ss["missing_information"] == []
    assert ss["client_proceeded_despite"] is False
    assert ss["warning_delivered"] is False
    assert ss["linked_log_present"] is False


def test_suitability_summary_mismatch_without_override_lists_missing_info(
    session_factory,
):
    """Mismatch ohne Override: result=mismatch, missing_information befuellt,
    proceeded_despite=False, warning_delivered=False — d.h. Berater hat
    Mismatch erkannt aber Kunde wurde NICHT weitergefuehrt.
    """
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_suitability_check(
            s,
            mandate_id=mandate.id,
            client_id=client.id,
            advisor_id=advisor.id,
            result="mismatch",
            result_notes="Risikobereitschaft niedriger als Strategie.",
            missing_information=[
                "Aktualisierter Anlagehorizont fehlt",
                "Liquiditaetsbedarf nicht dokumentiert",
            ],
            proceeded_despite=False,
            warning_delivered=False,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ss = report["suitability_summary"]
    assert ss["has_check"] is True
    assert ss["result"] == "mismatch"
    assert ss["missing_information"] == [
        "Aktualisierter Anlagehorizont fehlt",
        "Liquiditaetsbedarf nicht dokumentiert",
    ]
    assert ss["client_proceeded_despite"] is False
    assert ss["warning_delivered"] is False
    assert ss["client_acknowledged"] is False
    assert ss["warning_delivered_at"] is None


def test_suitability_summary_mismatch_with_override_tracks_warning_workflow(
    session_factory,
):
    """Mismatch mit Override (FIDLEG Art. 12): Kunde trotz Hinweis
    weitergefuehrt → proceeded_despite=True, warning_delivered=True mit
    Timestamp, client_acknowledged=True mit Timestamp.

    Diese Konstellation ist die FINMA-pflichtige Audit-Spur.
    """
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _seed_suitability_check(
            s,
            mandate_id=mandate.id,
            client_id=client.id,
            advisor_id=advisor.id,
            result="mismatch",
            result_notes="Kunde wuenscht offensivere Strategie als Profil zulaesst.",
            proceeded_despite=True,
            warning_delivered=True,
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    ss = report["suitability_summary"]
    assert ss["result"] == "mismatch"
    assert ss["client_proceeded_despite"] is True
    assert ss["warning_delivered"] is True
    assert ss["warning_delivered_at"] == "2026-05-20T10:00:00Z"
    assert ss["client_acknowledged"] is True
    assert ss["client_acknowledged_at"] == "2026-05-20T10:05:00Z"
    assert ss["checked_by_name"] == "Anna Beispiel"


# ---------------------------------------------------------------------------
# Audit-Fixes AR-1 / AR-2 / AR-3
# ---------------------------------------------------------------------------

def _ziel_check(report):
    return next(
        c for c in report["erkenntnisse"]["checks"]
        if c["pruefpunkt"] == "Zielkompatibilität"
    )


def _fan_present(monkeypatch, plan=None, goal_summaries=None):
    """mcq3 (B1/B6): ohne Faecher (Fixture ohne CMA-Anker) ist die Zieltabelle
    fail-closed -- diese Tests pruefen die Logik MIT Prognose: Faecher vorhanden;
    ``plan`` = Plan-Solvenz derselben Pfade (Zaehler/Nenner, Ziel-IDs).
    mcq4 (N8): keine Phantom-Ziel-ID mehr. Ohne ``goal_summaries`` hat die
    Simulation keine Zielmessung (ein Zustand, den das Produkt erzeugt); die
    Fixture-Zeilen sind nicht zertifiziert (ohne tau/M-3) und bleiben
    unveraendert. Zertifizierte Zeilen ohne Messung waeren «nicht bewertbar» (N3)."""
    import services.advisory_report as ar

    mc = {"goal_summaries": list(goal_summaries or []), "target_plan_solvency": plan or {}}
    monkeypatch.setattr(ar, "_report_strategy_monte_carlo", lambda db, mandate: mc)


def _as_certified_m3(monkeypatch):
    """P5c: die Fixture-Zeilen haben keinen Validierungsanker; fuer die AR-1-
    Logik gelten sie hier als bereits kanonische M-3-Zeilen (Status unveraendert)."""
    import services.advisory_report as ar

    monkeypatch.setattr(ar, "canonical_goal_rows", lambda rows, ta: [dict(r) for r in rows])


def test_p5c_uncertified_goal_rows_are_not_assessable_not_green(session_factory):
    """P5c / N-930-01: ohne zertifizierte M-3-Kennzahl weder rot noch gruen."""
    import json
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Rente", "probability": 0.95,
             "status": "erreichbar", "hardness": "primär",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert _ziel_check(report)["bewertung"] == "nicht_beurteilbar"


def _ziel_check_for(session_factory, rows, monkeypatch):
    import json
    _fan_present(monkeypatch)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=json.dumps(rows))
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    return _ziel_check(report)


def _goal_row(goal_id, status, hardness, label="Ziel"):
    return {"goal_id": goal_id, "label": label, "probability": 0.5, "status": status,
            "hardness": hardness, "evaluation_scope": "priority_funded"}


@pytest.mark.parametrize("hardness", ["hart", "primär"])
def test_n933_03a_uncertified_hard_goal_stored_unreachable_stays_rot(session_factory, hardness, monkeypatch):
    """P5c Fixrunde 1 / N-933-03a (CTO): ohne zertifiziertes M-3 gilt die
    vorsichtigste verfuegbare Information -- die gespeicherte Optimierer-Zeile
    meldet das harte/primaere Ziel nicht erreichbar -> rot (vor der Fixrunde:
    nicht_beurteilbar). Gegenprobe: alter Code -> nicht_beurteilbar -> rot."""
    check = _ziel_check_for(session_factory, [_goal_row("g1", "nicht_erreichbar", hardness)], monkeypatch)
    assert check["bewertung"] == "rot", check


@pytest.mark.parametrize("certified", [False, True])
def test_n933_03_soft_unreachable_goal_is_gelb_with_matching_text(session_factory, monkeypatch, certified):
    """N-933-03b: ein weich definiertes Ziel, das (laut M-3 oder gespeicherter
    Zeile) nicht erreichbar ist -> gelb mit passendem Text, nicht «keine
    bewertbare Zielerreichung -- neu berechnen»."""
    if certified:
        _as_certified_m3(monkeypatch)
    check = _ziel_check_for(session_factory, [_goal_row("g1", "nicht_erreichbar", "opportunistisch")], monkeypatch)
    assert check["bewertung"] == "gelb", check
    assert check["beurteilung"] == "1 weich definierte(s) Ziel(e) nicht erreichbar."


@pytest.mark.parametrize("rows,expected,text", [
    # Gespeicherte Entwarnung ohne M-3 ist kein Gruen.
    ([_goal_row("g1", "erreichbar", "primär")], "nicht_beurteilbar",
     "Für 1 Ziel(e) liegt keine bewertbare Zielerreichung vor."),
    # Knappes Ziel neben einem unbekannten -> gelb mit Hinweis auf das unbekannte.
    ([_goal_row("g1", "erreichbar", "primär"), _goal_row("g2", "knapp", "weich")], "gelb",
     "1 Ziel(e) knapp erreichbar. Für 1 weitere(s) Ziel(e) liegt keine bewertbare Zielerreichung vor."),
])
def test_n933_03_only_unknown_goals_stay_not_assessable(session_factory, rows, expected, text, monkeypatch):
    """Nur wenn gar nichts Vorsichtiges bekannt ist -> nicht_beurteilbar."""
    check = _ziel_check_for(session_factory, rows, monkeypatch)
    assert (check["bewertung"], check["beurteilung"]) == (expected, text), check


def test_ar1_primaer_unreachable_goal_flags_rot(session_factory, monkeypatch):
    """AR-1: ein nicht erreichbares PRIMÄRES Ziel (Engine-Display 'primär') muss
    rot flaggen — vorher wurde nur 'hart' erkannt."""
    import json
    _fan_present(monkeypatch)
    _as_certified_m3(monkeypatch)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Rente", "probability": 0.10,
             "status": "nicht_erreichbar", "hardness": "primär",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    check = _ziel_check(report)
    assert check["bewertung"] == "rot"
    assert "primär" in check["beurteilung"]


def test_ar1_hart_unreachable_goal_still_rot(session_factory, monkeypatch):
    """AR-1: 'hart' bleibt rot (keine Regression)."""
    import json
    _fan_present(monkeypatch)
    _as_certified_m3(monkeypatch)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Haus", "probability": 0.05,
             "status": "nicht_erreichbar", "hardness": "hart",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert _ziel_check(report)["bewertung"] == "rot"


def test_ar1_opportunistic_unreachable_not_rot(session_factory):
    """AR-1: ein nicht erreichbares OPPORTUNISTISCHES Ziel ist NICHT bindend -> nicht rot."""
    import json
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Boot", "probability": 0.10,
             "status": "nicht_erreichbar", "hardness": "opportunistisch",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert _ziel_check(report)["bewertung"] != "rot"


def test_ar2_key_metric_zielerreichung_matches_goal_section(session_factory, monkeypatch):
    """AR-2: die Key-Metric-Karte 'Zielerreichung' muss denselben Score zeigen wie
    die Goal-Based-Sektion (vorher hartkodiert None)."""
    import json
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Rente", "probability": 0.72, "tau": 0.5,
             "status": "erreichbar", "hardness": "primär",
             "evaluation_scope": "priority_funded"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        # H-399 D6: nur zertifizierte Zeilen zaehlen; Zahl = Nachbewertung derselben Pfade.
        _as_certified_m3(monkeypatch)
        _fan_present(monkeypatch, goal_summaries=[{"goal_id": "g1", "evaluation_status": "evaluated",
                                                   "success_paths": 14_400, "sample_paths": 20_000}])
        report = compute_advisory_report(s, mandate, advisor=advisor)
    km = report["ausgangslage"]["key_metrics"]
    gbi = report["goal_based_investing"]
    assert km["zielerreichung_bps"] == 7200
    assert km["zielerreichung_bps"] == gbi["goal_achievement_score_bps"]


def test_ar2_key_metric_zielerreichung_none_without_achievability(session_factory):
    """AR-2: TA ohne goal_achievability_json -> Karte bleibt None (kein Fake-Wert)."""
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=None)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert report["ausgangslage"]["key_metrics"]["zielerreichung_bps"] is None


def test_ar3_unmapped_asset_class_goes_to_sonstige_group(session_factory):
    """AR-3: eine Position mit nicht gemappter Anlageklasse landet in einer sichtbaren
    'Sonstige'-Gruppe statt still in Alternatives."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        run, _p = _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=100_000_00, asset_class="Aktien",
            product_name="Equity-ETF", isin="CH0000000011",
        )
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=50_000_00, asset_class="Krypto-Sondervermögen",
            product_name="Mystery-Fund", isin="CH0000000012", run=run,
        )
        _bind_run_to_current_ta(s, run, mandate_id=mandate.id, advisor_id=advisor.id)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    groups = {g["key"]: g for g in report["positionen"]["groups"]}
    assert "unknown" in groups, "Sonstige-Gruppe muss erscheinen"
    sonstige = groups["unknown"]
    assert sonstige["label"] == "Sonstige / nicht zugeordnet"
    assert sonstige["total_rappen"] == 50_000_00
    # Alternatives bleibt unberührt (kein Fehl-Inflate)
    assert groups["alternatives"]["total_rappen"] == 0
    assert groups["equities"]["total_rappen"] == 100_000_00


def test_ar3_all_mapped_keeps_five_groups(session_factory):
    """AR-3: ohne unmapped Position bleibt es bei genau 5 Gruppen (keine Regression)."""
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        _make_rec_run_with_position(
            s, mandate_id=mandate.id, client_id=client.id, advisor_id=advisor.id,
            target_amount_rappen=100_000_00, asset_class="Aktien",
        )
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    assert len(report["positionen"]["groups"]) == 5


# ---------------------------------------------------------------------------
# GOAL-ACHIEVABILITY-ATTRIBUTION-001 (2026-10-14): Plan-Solvenz einmal,
# Zielzeilen nach Prioritaet, Altbewertungen ohne Ampel
# ---------------------------------------------------------------------------


def _scoped_payload(goal_id: str) -> str:
    import json
    return json.dumps([
        {"goal_id": goal_id, "label": "Hauskauf", "probability": 0.9, "tau": 0.5,  # H-399 D6: zertifiziert
         "status": "erreichbar", "hardness": "Hart",
         "evaluation_scope": "priority_funded", "funding_rank": 1,
         "failure_event_id": "liquiditaetsengpass-jahr-3"},
        {"goal_id": None, "label": "Plan-Solvenz (alle Ziele gemeinsam)",
         "target_kind": "joint_plan", "probability": 0.41, "tau": 0.5,  # mcq4 (N8): wie die Optimierer-Zeile
         "status": "nicht_erreichbar", "hardness": None,
         "evaluation_scope": "joint_plan", "goal_ids": [goal_id, "other"],
         "failure_event_id": "liquiditaetsengpass-jahr-3"},
    ])


def test_goal_section_separates_plan_solvency_from_goal_rows(session_factory, monkeypatch):
    with session_factory() as s:
        mandate, client, advisor = _seed_minimal_mandate(s)
        goal_id = str(uuid.uuid4())
        s.add(Goal(
            id=goal_id, mandate_id=mandate.id, client_id=client.id,
            goal_family="Vermoegen", goal_type="Vermoegensziel",
            label="Hauskauf", rank=1, weight_bps=6000,
            goal_scope="Beratungsvermögen", value_mode="real",
            target_wealth_rappen=500_000_00, frequency="einmalig",
            target_date="2032-06-01", is_ongoing=0, hardness="Hart",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=_scoped_payload(goal_id))
        s.commit()
        # mcq4 (N8): Plan-Solvenz der Simulation (860/2'000 = 0.43) ungleich der
        # Optimierer-Zeile (0.41) -- sonst ueberlebt «Plan bleibt Optimierer».
        # H-399 D6: die Zielzeile zaehlt nur zertifiziert, gemessen an denselben Pfaden (1'800 / 2'000).
        _as_certified_m3(monkeypatch)
        _fan_present(monkeypatch, {"success_paths": 860, "sample_paths": 2000, "goal_ids": [goal_id, "other"]},
                     goal_summaries=[{"goal_id": goal_id, "evaluation_status": "evaluated",
                                      "success_paths": 1_800, "sample_paths": 2_000}])
        report = compute_advisory_report(s, mandate, advisor=advisor)
    gbi = report["goal_based_investing"]
    # Die Planzeile ist KEIN Ziel.
    assert [g["goal_id"] for g in gbi["goals"]] == [goal_id]
    goal = gbi["goals"][0]
    assert goal["evaluation_scope"] == "priority_funded"
    assert goal["funding_rank"] == 1
    assert goal["failure_event_id"] == "liquiditaetsengpass-jahr-3"
    assert goal["probability_bps"] == 9000
    plan = gbi["plan_solvency"]
    assert plan == {
        "label": "Plan-Solvenz (alle Ziele gemeinsam)",
        "evaluation_scope": "joint_plan",
        "probability_bps": 4300,
        "probability": 0.43,
        "status": "nicht_erreichbar",
        "goal_count": 2,
        "failure_event_id": "liquiditaetsengpass-jahr-3",
    }
    # Der Score mittelt nur Zielzeilen, nicht den Planwert.
    assert gbi["goal_achievement_score_bps"] == 9000


def test_legacy_rows_without_scope_are_quarantined_in_the_report(session_factory, monkeypatch):
    import json
    _fan_present(monkeypatch)
    with session_factory() as s:
        mandate, _c, advisor = _seed_minimal_mandate(s)
        payload = json.dumps([
            {"goal_id": "g1", "label": "Rente", "probability": 0.10,
             "status": "nicht_erreichbar", "hardness": "hart"},
        ])
        _make_ta_with_goals(s, mandate_id=mandate.id, advisor_id=advisor.id,
                            goal_achievability_json=payload)
        s.commit()
        report = compute_advisory_report(s, mandate, advisor=advisor)
    # Kein rotes Urteil und kein Score aus einem gemeinsamen Altwert.
    check = _ziel_check(report)
    assert check["bewertung"] == "nicht_beurteilbar"
    assert "Altbewertung" in check["beurteilung"]
    assert report["ausgangslage"]["key_metrics"]["zielerreichung_bps"] is None
    gbi = report["goal_based_investing"]
    assert gbi["goals"][0]["evaluation_scope"] == "legacy_aggregate_unknown"
    assert gbi["plan_solvency"] is None
