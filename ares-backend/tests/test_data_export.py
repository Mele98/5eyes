"""Sprint U-10 — Tests fuer services.data_export.

Strategie
---------
- Realistisches In-Memory-DB-Setup (analog test_advisory_report.py)
- Seedet einen Kunden mit Mandat + Profiling + Wealth-Daten
- Pruefen: Schema-Stabilitaet, Mandantentrennung, Manifest-Counts,
  Legal-Basis-Block.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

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
import models.client_login  # noqa: F401  (Sprint U-36)
import models.fx_rate  # noqa: F401
import models.protocol_bausteine  # noqa: F401  (Bug-#13a)
import models.tenant  # noqa: F401  (Sprint T1 — FK fuer clients.tenant_id)
configure_mappers()

from models.clients import Client, ClientNationality
from models.mandates import Mandate
from models.profiling import RiskAssessment, SuitabilityCheck
from models.users import User
from models.wealth import Cashflow, Goal, WealthPosition
from services.data_export import SCHEMA_VERSION, RETENTION_NOTES, export_client_data


_NOW = "2026-05-30T08:00:00.000Z"


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'export.db'}",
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


def _seed_full_client(s) -> tuple[Client, Mandate, User]:
    advisor = User(
        id=str(uuid.uuid4()),
        username=f"adv-{uuid.uuid4().hex[:6]}",
        password_hash="h",
        full_name="Anna Beraterin",
        role="advisor",
        is_active=1,
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(advisor)
    client = Client(
        id=str(uuid.uuid4()),
        client_number=f"C-{uuid.uuid4().hex[:6]}",
        first_name="Hans",
        last_name="Muster",
        date_of_birth="1976-03-14",
        advisor_id=advisor.id,
        country_of_residence="CH",
        canton="ZH",
        language="DE",
        created_at=_NOW,
        updated_at=_NOW,
    )
    s.add(client)
    s.add(ClientNationality(
        id=str(uuid.uuid4()),
        client_id=client.id,
        country_code="CH",
        is_primary=1,
        created_at=_NOW,
    ))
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
    s.add(WealthPosition(
        id=str(uuid.uuid4()),
        client_id=client.id,
        position_type="Bankkonto",
        label="Hauptkonto",
        current_value_rappen=10_000_000,  # CHF 100'000
        currency="CHF",
        is_active=1,
        assignment="Beratungsvermögen",
        created_at=_NOW,
        updated_at=_NOW,
    ))
    s.add(Cashflow(
        id=str(uuid.uuid4()),
        client_id=client.id,
        cashflow_type="Income",
        label="Lohn",
        amount_rappen=1_500_000,
        frequency="monatlich",
        is_active=1,
        created_at=_NOW,
        updated_at=_NOW,
    ))
    s.add(Goal(
        id=str(uuid.uuid4()),
        mandate_id=mandate.id,
        client_id=client.id,
        goal_family="Vermoegensaufbau",
        goal_type="Vermögensaufbau",
        label="Pension mit 65",
        target_amount_rappen=150_000_000,
        target_date="2041-03-14",
        hardness="Primaer",
        rank=1,
        is_active=1,
        created_at=_NOW,
        updated_at=_NOW,
    ))
    s.add(RiskAssessment(
        id=str(uuid.uuid4()),
        mandate_id=mandate.id,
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
    ))
    s.add(SuitabilityCheck(
        id=str(uuid.uuid4()),
        mandate_id=mandate.id,
        client_id=client.id,
        duty_type="suitability",
        result="passed",
        result_notes="Eignung gegeben.",
        checked_by=advisor.id,
        checked_at=_NOW,
        created_at=_NOW,
        updated_at=_NOW,
    ))
    s.flush()
    return client, mandate, advisor


# ---------------------------------------------------------------------------
# Schema-Stabilitaet
# ---------------------------------------------------------------------------

def test_export_returns_expected_top_level_keys(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    expected_top = {
        "schema_version",
        "exported_at",
        "client_id",
        "client_number",
        "legal_basis",
        "retention_notes",
        "manifest",
        "complete",
        "restricted_sections",  # PRIVACY-001: gesperrte Nachweise
        "section_status",
        "section_errors",
        "sections",
    }
    assert set(payload.keys()) == expected_top
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["exported_at"].endswith("Z")


def test_legal_basis_block_documents_dsg(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    lb = payload["legal_basis"]
    assert "DSG" in lb["primary"]
    assert "Art. 25" in lb["primary"]
    assert "JSON" in lb["format"].upper()
    assert any("FIDLEG" in s for s in lb["supplementary"])
    # H7 C-6: OR 958f statt OR 962 (Rechnungslegungsstandards).
    assert any("OR Art. 958f" in s for s in lb["supplementary"])
    assert not any("962" in s for s in lb["supplementary"])


def test_retention_notes_cover_all_section_tables(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    # client ist Sonder-Sektion (dict, nicht Liste der Tabelle "clients")
    section_keys = set(payload["sections"].keys()) - {"client"}
    # H-224: die Auskunft fuehrt Hinweise auch fuer die Inventar-Sektionen
    # (payload); RETENTION_NOTES selbst bleibt als CH-Paket-Konstante unveraendert.
    retention_keys = set(payload["retention_notes"].keys()) - {"clients"}
    assert set(RETENTION_NOTES) <= set(payload["retention_notes"])
    missing = section_keys - retention_keys
    assert not missing, f"Sektionen ohne Retention-Note: {missing}"


# ---------------------------------------------------------------------------
# Inhalt
# ---------------------------------------------------------------------------

def test_client_section_contains_personal_data(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    cs = payload["sections"]["client"]
    assert cs["first_name"] == "Hans"
    assert cs["last_name"] == "Muster"
    assert cs["date_of_birth"] == "1976-03-14"
    assert cs["country_of_residence"] == "CH"


def test_mandates_section_contains_clients_mandate(session_factory):
    with session_factory() as s:
        client, mandate, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    mandates = payload["sections"]["mandates"]
    assert len(mandates) == 1
    assert mandates[0]["id"] == mandate.id
    assert mandates[0]["client_id"] == client.id


# 2026-07-25 (Generalaudit, Wave 10): custom_override_md ist laut Modell-
# Docstring explizit fuer "Klienten-spezifische Erlaeuterung" gedacht --
# fehlte bisher im DSG-Auskunfts-Export (DSG Art. 25).
def test_protocol_baustein_selection_is_exported(session_factory):
    from models.protocol_bausteine import MandateBausteinSelection, ProtocolBaustein

    with session_factory() as s:
        client, mandate, advisor = _seed_full_client(s)
        baustein = ProtocolBaustein(
            id=str(uuid.uuid4()), advisor_id=advisor.id, title="Risikohinweis",
            content_md="Standardtext", is_active=1, created_at=_NOW, updated_at=_NOW,
        )
        s.add(baustein)
        s.flush()
        selection = MandateBausteinSelection(
            id=str(uuid.uuid4()), mandate_id=mandate.id, baustein_id=baustein.id,
            sort_order=0, custom_override_md="Klientenspezifische Anmerkung XY",
            created_at=_NOW, updated_at=_NOW,
        )
        s.add(selection)
        s.commit()
        payload = export_client_data(s, client.id)

    section = payload["sections"]["protocol_baustein_selections"]
    assert len(section) == 1
    assert section[0]["id"] == selection.id
    assert section[0]["custom_override_md"] == "Klientenspezifische Anmerkung XY"


def test_risk_assessment_and_suitability_are_exported(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    assert len(payload["sections"]["risk_assessments"]) == 1
    assert payload["sections"]["risk_assessments"][0]["final_profile"] == "Ausgewogen"
    assert len(payload["sections"]["suitability_checks"]) == 1
    assert payload["sections"]["suitability_checks"][0]["result"] == "passed"


def test_wealth_and_cashflow_and_goal_are_exported(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    assert len(payload["sections"]["wealth_positions"]) == 1
    assert payload["sections"]["wealth_positions"][0]["current_value_rappen"] == 10_000_000
    assert len(payload["sections"]["cashflows"]) == 1
    assert payload["sections"]["cashflows"][0]["frequency"] == "monatlich"
    assert len(payload["sections"]["goals"]) == 1
    assert payload["sections"]["goals"][0]["label"] == "Pension mit 65"


def test_manifest_counts_match_section_sizes(session_factory):
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    for key, count in payload["manifest"].items():
        section = payload["sections"][key]
        actual = 1 if isinstance(section, dict) else len(section)
        assert actual == count, f"manifest[{key!r}]={count} != actual {actual}"


# ---------------------------------------------------------------------------
# Mandantentrennung
# ---------------------------------------------------------------------------

def test_export_does_not_leak_other_clients_data(session_factory):
    """Wichtiger Datenschutz-Check: Export von Kunde A enthaelt KEINE
    Datensaetze von Kunde B."""
    with session_factory() as s:
        client_a, _, advisor = _seed_full_client(s)
        # Zweiter Kunde mit eigenem Mandat + WealthPosition
        client_b = Client(
            id=str(uuid.uuid4()),
            client_number="C-OTHER",
            first_name="Beat",
            last_name="Beispiel",
            advisor_id=advisor.id,
            country_of_residence="CH",
            created_at=_NOW,
            updated_at=_NOW,
        )
        s.add(client_b)
        mandate_b = Mandate(
            id=str(uuid.uuid4()),
            client_id=client_b.id,
            mandate_number="M-OTHER",
            mandate_type="Anlageberatung",
            opened_at=_NOW,
            created_at=_NOW,
            updated_at=_NOW,
        )
        s.add(mandate_b)
        s.add(WealthPosition(
            id=str(uuid.uuid4()),
            client_id=client_b.id,
            position_type="Bankkonto",
            label="OTHER-CLIENT-DATA",
            current_value_rappen=99_999_999,
            currency="CHF",
            is_active=1,
            created_at=_NOW,
            updated_at=_NOW,
        ))
        s.commit()
        payload = export_client_data(s, client_a.id)

    # Serialisierter Volltext darf NICHTS von Kunde B enthalten
    raw = json.dumps(payload)
    assert "OTHER-CLIENT-DATA" not in raw
    assert "C-OTHER" not in raw
    assert "Beat" not in raw
    assert "Beispiel" not in raw
    assert str(client_b.id) not in raw
    assert str(mandate_b.id) not in raw


# ---------------------------------------------------------------------------
# Robustheit
# ---------------------------------------------------------------------------

def test_export_raises_when_client_missing(session_factory):
    with session_factory() as s:
        with pytest.raises(ValueError, match="nicht gefunden"):
            export_client_data(s, "no-such-client-id")


def test_export_works_for_client_without_mandates(session_factory):
    """Kunde ohne Mandate -> client-Section + leere Listen, kein Crash."""
    with session_factory() as s:
        advisor = User(
            id=str(uuid.uuid4()),
            username="adv",
            password_hash="h",
            full_name="A",
            role="advisor",
            is_active=1,
            created_at=_NOW,
            updated_at=_NOW,
        )
        s.add(advisor)
        client = Client(
            id=str(uuid.uuid4()),
            client_number="C-NEW",
            first_name="Neu",
            last_name="Kunde",
            advisor_id=advisor.id,
            country_of_residence="CH",
            created_at=_NOW,
            updated_at=_NOW,
        )
        s.add(client)
        s.commit()
        payload = export_client_data(s, client.id)

    assert payload["sections"]["client"]["first_name"] == "Neu"
    assert payload["sections"]["mandates"] == []
    assert payload["sections"]["risk_assessments"] == []
    assert payload["sections"]["wealth_positions"] == []
    # Manifest stimmt trotzdem
    assert payload["manifest"]["mandates"] == 0


def test_export_payload_is_json_serializable(session_factory):
    """Alles muss durch json.dumps gehen — kein Datetime, kein Bytes."""
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    # Wirft TypeError wenn nicht serialisierbar
    blob = json.dumps(payload)
    assert len(blob) > 1000


# ---------------------------------------------------------------------------
# PRIV-002 (Codex-Audit 2026-08/09): Sektionsfehler duerfen nicht mehr
# lautlos verschluckt werden -- der Export muss sichtbar "unvollstaendig"
# melden statt faelschlich "vollstaendig erfolgreich" auszusehen.
# ---------------------------------------------------------------------------

def test_export_is_marked_complete_when_all_sections_succeed(session_factory):
    """Regression: ein normaler, voll erfolgreicher Export bleibt unveraendert
    'complete' -- die neuen Felder sind rein additiv und melden keine
    Fehler, wenn keine aufgetreten sind."""
    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = export_client_data(s, client.id)

    assert payload["complete"] is True
    assert payload["section_errors"] == {}
    assert payload["section_status"], "section_status darf nicht leer sein"
    assert all(status == "ok" for status in payload["section_status"].values())
    # Sektionen, die frueher den lautlosen except-Exception-Bug hatten,
    # muessen im Status-Report auftauchen.
    assert payload["section_status"]["wealth_positions"] == "ok"
    assert payload["section_status"]["risk_assessments"] == "ok"
    assert payload["section_status"]["audit_log"] == "ok"
    # Bestehende Felder (sections/manifest) bleiben exakt wie vorher.
    assert len(payload["sections"]["wealth_positions"]) == 1
    assert payload["manifest"]["wealth_positions"] == 1


def test_section_failure_is_reported_not_silently_swallowed(session_factory, monkeypatch):
    """Vorher (Bug): eine Exception in einer Sektions-Query wurde von einem
    breiten `except Exception: return []` verschluckt -- der Export sah
    trotzdem vollstaendig erfolgreich aus (`manifest["wealth_positions"] == 0`
    ist nicht von 'Kunde hat wirklich keine Positionen' unterscheidbar).

    Danach (Fix): der Fehler wird sichtbar (`complete=False`,
    `section_status`, `section_errors`), OHNE dass der Export crasht und
    OHNE dass andere, erfolgreiche Sektionen beeintraechtigt werden."""
    import services.data_export as de

    def _boom(db, client_id):
        raise RuntimeError("simulated DB failure with sensitive internal detail")

    monkeypatch.setattr(de, "_query_wealth_positions", _boom)

    with session_factory() as s:
        client, _, _ = _seed_full_client(s)
        s.commit()
        payload = de.export_client_data(s, client.id)

    # Fehler ist sichtbar, nicht mehr lautlos.
    assert payload["complete"] is False
    assert payload["section_status"]["wealth_positions"] == "error"
    assert "wealth_positions" in payload["section_errors"]

    # Fehlerbeschreibung ist generisch/unbedenklich -- kein Stacktrace,
    # keine rohe Exception-Message im kundenseitigen Export.
    error_text = payload["section_errors"]["wealth_positions"]
    assert "simulated DB failure" not in error_text
    assert "RuntimeError" not in error_text
    assert "sensitive internal detail" not in error_text

    # Resilienz bleibt: Export crasht nicht, betroffene Sektion bleibt als
    # leere Liste wie zuvor (keine Strukturaenderung fuer Konsumenten).
    assert payload["sections"]["wealth_positions"] == []
    assert payload["manifest"]["wealth_positions"] == 0

    # Andere Sektionen sind unbeeintraechtigt.
    assert payload["section_status"]["cashflows"] == "ok"
    assert len(payload["sections"]["cashflows"]) == 1
    assert payload["section_status"]["goals"] == "ok"
    assert len(payload["sections"]["goals"]) == 1
    assert "cashflows" not in payload["section_errors"]


def test_recommendation_holdings_are_exported(session_factory):
    """PRIV-002-Nachfund: `_query_recommendation_holdings` filterte bisher
    auf `RecommendationHolding.mandate_id`, eine Spalte, die auf diesem
    Modell gar nicht existiert (nur `run_id` -> `RecommendationRun.mandate_id`).
    Das warf bei JEDEM Kunden mit Recommendation-Holdings einen
    AttributeError, der vom alten `except Exception: return []` lautlos
    verschluckt wurde -- die Sektion war im DSG-Export faktisch immer leer.
    Jetzt: korrekter Join ueber run_id, Holding taucht im Export auf UND
    die Sektion ist als 'ok' markiert (nicht mehr 'error')."""
    from models.allocation import OptimizerPolicy
    from models.review import Product, RecommendationHolding, RecommendationPosition, RecommendationRun

    with session_factory() as s:
        client, mandate, advisor = _seed_full_client(s)
        policy_id = str(uuid.uuid4())
        prod_id = str(uuid.uuid4())
        run_id = str(uuid.uuid4())
        pos_id = str(uuid.uuid4())
        hold_id = str(uuid.uuid4())
        s.add(OptimizerPolicy(
            id=policy_id, policy_name="Standard", version=1, is_current=1,
            valid_from=_NOW[:10], optimizer_engine="TBI-V1",
            max_real_estate_bps=2000, max_alternatives_bps=1500,
            min_liquidity_bps=200, fee_model_json="{}",
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(Product(
            id=prod_id, product_name="Test ETF", provider="X",
            product_type="ETF", asset_class="Aktien", currency="CHF",
            is_active=1, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(RecommendationRun(
            id=run_id, mandate_id=mandate.id, client_id=client.id,
            policy_id=policy_id, run_type="Optimizer", result_status="Final",
            created_by=advisor.id, created_at=_NOW, updated_at=_NOW,
        ))
        s.add(RecommendationPosition(
            id=pos_id, run_id=run_id, product_id=prod_id,
            target_weight_bps=4000, target_amount_rappen=10_000_000,
            created_at=_NOW, updated_at=_NOW,
        ))
        s.add(RecommendationHolding(
            id=hold_id, run_id=run_id, recommendation_position_id=pos_id,
            product_id=prod_id, units_milli=1000,
            market_value_rappen=10_000_000, source="manual",
            as_of_date=_NOW[:10], created_at=_NOW, updated_at=_NOW,
        ))
        s.commit()
        payload = export_client_data(s, client.id)

    assert payload["section_status"]["recommendation_holdings"] == "ok"
    assert "recommendation_holdings" not in payload["section_errors"]
    holdings = payload["sections"]["recommendation_holdings"]
    assert len(holdings) == 1
    assert holdings[0]["id"] == hold_id
    assert holdings[0]["run_id"] == run_id
    assert payload["complete"] is True
