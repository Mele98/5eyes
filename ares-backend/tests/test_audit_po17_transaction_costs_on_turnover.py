"""PO-17 (Audit 2026-11) / H-306 AUD-DC-05: Transaktionskosten auf den Umschlag.

PO-17 rechnete den Umschlag aus dem gespeicherten Holding-Marktwert des Laufs
(N-856-3/-9: plus nicht uebernommene Bestaende). H-306 AUD-DC-05 (Codex-Audit
Depotcheck): dieser Wert ist keine Bewertung -- Stueck x Kurs, FX und Titel
ausserhalb der Empfehlung fehlten, der Text behauptete trotzdem "gegenueber
erfasstem Bestand". Koordinator-Entscheid 23.12.: der Kostenausweis bewertet
keinen Bestand mehr; die Umschlagsbasis uebergibt der Aufrufer mit Bewertung
(Depotcheck ``umschlagsbasis``: Summe |Ziel - Bestand| + Verkauf aller uebrigen
bewerteten Titel; nicht uebernommene Bestaende sperren den Depot-Snapshot).
H-310b A1 (Koordinator-Entscheid 24.12.): ohne bewertete Basis KEINE Zahl --
die Schaetzung auf den Zielbetraegen war bei Fremdtitel-Depots bis -49 % zu
tief. Typisiert «Transaktionskosten nicht ausweisbar – Depot zuerst bewerten
(Depotcheck)», Finalisierung gesperrt; «Erstumsetzung» nur mit bestaetigtem
Neugeld. Die Durchstiche der Bewertung stehen in tests/test_h306_dc_rechnung.py
und tests/test_h310b_depotcheck.py.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models.review import Product, RecommendationHolding, RecommendationPosition, RecommendationRun
from services.cost_disclosure import build_cost_disclosure_for_run, calculate_cost_disclosure

NOW = "2026-11-02T00:00:00"


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'po17.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _item(result, key="initial_transaction_costs"):
    return next((i for i in result["cost_items"] if i["key"] == key), None)


_POSITIONS = [{"amount_rappen": 6_000_000, "weight_bps": 6000, "ter_bps": 10},
              {"amount_rappen": 4_000_000, "weight_bps": 4000, "ter_bps": 20}]


def _basis(amount, *, unvalued=False):
    return {"gehandeltes_volumen_rappen": amount, "quelle": "depot_snapshot",
            "stichtag": "2026-12-20", "nicht_bewertet": unvalued}


def test_without_basis_there_is_no_transaction_figure():
    result = calculate_cost_disclosure(advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None)
    assert _item(result) is None
    assert result["transaction_cost_basis"]["status"] == "nicht_ausweisbar"
    assert result["transaction_cost_basis"]["reason_code"] == "turnover_basis_not_valued"
    assert any(w.startswith("Transaktionskosten nicht ausweisbar – Depot zuerst bewerten (Depotcheck).")
               for w in result["warnings"])
    assert not any("Zielbeträge geschätzt" in w for w in result["warnings"])


def test_confirmed_new_money_is_the_initial_implementation():
    result = calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None,
        turnover_basis={"status": "erstumsetzung", "quelle": "kein_depot_erfasst"})
    item = _item(result)
    assert (item["basis_rappen"], item["amount_rappen"]) == (10_000_000, 15_000)
    assert item["label"] == "Transaktionskosten Erstumsetzung"
    assert result["transaction_cost_basis"]["status"] == "erstumsetzung"
    assert result["transaction_cost_basis"]["gehandeltes_volumen_rappen"] == 10_000_000


def test_with_valued_basis_only_the_turnover_is_charged():
    result = calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None,
        turnover_basis=_basis(2_000_000))
    item = _item(result)
    assert item["basis_rappen"] == 2_000_000
    assert item["amount_rappen"] == 3_000
    assert item["label"] == "Transaktionskosten Umsetzung (Umschlag)"
    assert item["basis_label"] == (
        "Gehandeltes Volumen (Käufe und Verkäufe gegenüber dem bewerteten Depot, Stand 20.12.2026)")  # pk69c: TT.MM.JJJJ
    assert result["transaction_cost_basis"] == {
        "status": "bewerteter_bestand", "basisart": "valued", "reason_code": None, "grund": None, "gehandeltes_volumen_rappen": 2_000_000,
        "quelle": "depot_snapshot", "stichtag": "2026-12-20", "inputs_hash": None,
        "recommendation_run_id": None, "nicht_bewertet": False}
    # Produktkosten (TER) bleiben auf dem ganzen Volumen.
    assert _item(result, "product_ter")["basis_rappen"] == 10_000_000


def test_valued_basis_zero_has_no_transaction_item():
    result = calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None, turnover_basis=_basis(0))
    assert _item(result) is None
    assert any("kein Umschlag" in w for w in result["warnings"])


def test_partially_valued_depot_has_no_figure_and_names_the_reason():
    result = calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None,
        turnover_basis=_basis(12_000_000, unvalued=True))
    assert _item(result) is None
    assert result["transaction_cost_basis"]["grund"] == "teilbewertet"
    assert any("Nicht jeder Titel des Depots ist bewertet" in w for w in result["warnings"])


@pytest.mark.parametrize("bad", [None, {}, {"gehandeltes_volumen_rappen": -1},
                                 {"gehandeltes_volumen_rappen": True}, {"gehandeltes_volumen_rappen": "5"},
                                 {"gehandeltes_volumen_rappen": 1.5}, "5"])
def test_unusable_basis_is_no_basis_never_zero(bad):
    result = calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_000, positions=_POSITIONS, fee_model=None, turnover_basis=bad)
    assert _item(result) is None
    assert result["transaction_cost_basis"]["status"] == "nicht_ausweisbar"
    assert result["transaction_cost_basis"]["reason_code"] == "turnover_basis_not_valued"


def test_build_for_run_does_not_treat_the_stored_holding_value_as_valuation(db_session):
    """H-306 AUD-DC-05: der gespeicherte Holding-Marktwert ist keine Bewertung."""
    s = db_session
    mandate = SimpleNamespace(id="po17-m", tenant_id=None, base_currency="CHF", jurisdiction="CH")
    run = RecommendationRun(
        id="po17-run", mandate_id=mandate.id, client_id="c", policy_id="po17-pol", run_type="Optimizer",
        result_status="Draft", fee_assumptions_json='{"transaction_cost_bps": 15}',
        created_by="u", created_at=NOW, updated_at=NOW,
    )
    products = [
        Product(id=f"po17-p{i}", product_name=f"P{i}", provider="x", product_type="ETF",
                asset_class="Aktien", sub_asset_class="Aktien Schweiz", currency="CHF",
                ter_bps=10, is_active=1, created_at=NOW, updated_at=NOW)
        for i in (1, 2)
    ]
    positions = [
        RecommendationPosition(id="po17-pos1", run_id=run.id, product_id="po17-p1",
                               target_weight_bps=6000, target_amount_rappen=6_000_000,
                               created_at=NOW, updated_at=NOW),
        RecommendationPosition(id="po17-pos2", run_id=run.id, product_id="po17-p2",
                               target_weight_bps=4000, target_amount_rappen=4_000_000,
                               created_at=NOW, updated_at=NOW),
    ]
    holdings = [
        RecommendationHolding(id="po17-h1", run_id=run.id, recommendation_position_id="po17-pos1",
                              product_id="po17-p1", market_value_rappen=5_000_000,
                              created_at=NOW, updated_at=NOW),
        # aeltere, ueberholte Holding derselben Position -- darf nicht zaehlen
        RecommendationHolding(id="po17-h1-old", run_id=run.id, recommendation_position_id="po17-pos1",
                              product_id="po17-p1", market_value_rappen=1,
                              created_at=NOW, updated_at="2026-01-01T00:00:00"),
        RecommendationHolding(id="po17-h2", run_id=run.id, recommendation_position_id="po17-pos2",
                              product_id="po17-p2", market_value_rappen=5_000_000,
                              created_at=NOW, updated_at=NOW),
    ]
    s.add(run)
    s.add_all(products)
    s.flush()
    s.add_all(positions)
    s.flush()
    s.add_all(holdings)
    s.flush()
    result = build_cost_disclosure_for_run(s, mandate, run)
    assert _item(result) is None, result  # weder Zielbetraege noch 2'000'000 aus market_value
    assert result["transaction_cost_basis"]["reason_code"] == "turnover_basis_not_valued"
    passed = build_cost_disclosure_for_run(s, mandate, run, turnover_basis=_basis(2_000_000))
    assert _item(passed)["basis_rappen"] == 2_000_000
    assert _item(passed)["amount_rappen"] == 3_000
