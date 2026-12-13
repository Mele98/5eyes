"""K-02 (H-282): die Handelsliste investiert die Liquiditaetsreserve nicht.

Befund: Depot 700'000, Konto 300'000, Anzahlung 250'000 in 2 Jahren -- die
Handelsliste kaufte fuer 295'200, weil die Produkte ihr Gewicht auf Depot +
Konto bezogen und das Konto als SOLL 0 fuehrte. Die Gewichte des Laufs gelten
aber fuer die investierbare Basis (Beratungsvermoegen - Reserve).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from schemas.portfolio_handoff import PortfolioHandoffResponse  # noqa: E402
from test_handoff_new_product_zero_holding import _create, _entry, _patch, _payload  # noqa: E402
from test_handoff_preview_parity_and_cash import _add_cash, _assert_parity, _preview  # noqa: E402
from test_portfolio_handoff import _seed_mandate_and_run, advisor_user, session_factory  # noqa: E402,F401
from tests.ccx_p4_publication_support import assume_published_allocation  # noqa: E402,F401

pytestmark = pytest.mark.usefixtures("assume_published_allocation")

# Lauf auf CHF 7'700 investierbar (Beratungsvermoegen 10'000, Reserve 2'300):
# A 50 %, B 30 %, C 20 %. Depot heute 7'000 genau in diesen Gewichten.
_DEPOT = [_entry("A", 5000, 385_000, 350_000), _entry("B", 3000, 231_000, 210_000), _entry("C", 2000, 154_000, 140_000)]


def _with_reserve(entries, *, advisory: int, investable: int) -> dict:
    payload = _payload(entries, investable_rappen=investable)
    payload["advisory_wealth_rappen"] = advisory
    return payload


def _rows(handoff) -> dict:
    return {t.get("product_id") or t.get("wealth_position_id") or t["product_name"]: t
            for t in json.loads(handoff.trade_list_snapshot_json)}


def test_cash_keeps_the_reserve_and_products_use_the_investable_basis(session_factory, advisor_user, monkeypatch):
    _seed_mandate_and_run(session_factory, advisor_user)
    _add_cash(session_factory, value=300_000)
    _patch(monkeypatch, _with_reserve(_DEPOT, advisory=1_000_000, investable=770_000))

    with session_factory() as session:
        handoff = _create(session, advisor_user)
        PortfolioHandoffResponse.model_validate(handoff)

    rows = _rows(handoff)
    assert handoff.live_total_value_rappen == 1_000_000
    # Vorher: A 500'000 / B 300'000 / C 200'000 -> Kaeufe 300'000, Konto auf 0.
    assert {k: rows[k]["target_amount_rappen"] for k in "ABC"} == {"A": 385_000, "B": 231_000, "C": 154_000}
    assert sum(rows[k]["rebalance_amount_rappen"] for k in "ABC") == 70_000
    cash = rows["wp-cash"]
    assert cash["target_amount_rappen"] == 230_000
    assert cash["rebalance_amount_rappen"] == -70_000
    assert cash["rebalance_action_code"] == "SELL"
    for row in rows.values():
        assert row["current_market_value_rappen"] + row["rebalance_amount_rappen"] == row["target_amount_rappen"]
    assert sum(r["rebalance_amount_rappen"] for r in rows.values()) == 0


def test_reserve_inside_the_depot_is_raised_as_its_own_row(session_factory, advisor_user, monkeypatch):
    """Kein Konto: die Reserve steckt im Depot und muss frei werden -- auch im
    frueheren Kurzweg 'alles gehalten' (unveraenderte Live-Zeilen)."""
    _seed_mandate_and_run(session_factory, advisor_user)
    depot = [_entry("A", 5000, 400_000, 500_000), _entry("B", 3000, 240_000, 300_000),
             _entry("C", 2000, 160_000, 200_000)]
    _patch(monkeypatch, _with_reserve(depot, advisory=1_000_000, investable=800_000))

    with session_factory() as session:
        handoff = _create(session, advisor_user)
        PortfolioHandoffResponse.model_validate(handoff)

    rows = _rows(handoff)
    assert {k: rows[k]["rebalance_amount_rappen"] for k in "ABC"} == {"A": -100_000, "B": -60_000, "C": -40_000}
    reserve = rows["Liquiditätsreserve CHF"]
    assert reserve["holding_origin"] == "advisory_cash"
    assert (reserve["current_market_value_rappen"], reserve["target_amount_rappen"]) == (0, 200_000)
    assert reserve["rebalance_action_code"] == "BUY"
    assert sum(r["rebalance_amount_rappen"] for r in rows.values()) == 0


def test_without_reserve_nothing_changes(session_factory, advisor_user, monkeypatch):
    """Beratungsvermoegen = investierbar: dieselben Zeilen wie bisher (Konto SOLL 0)."""
    _seed_mandate_and_run(session_factory, advisor_user)
    _add_cash(session_factory, value=300_000)
    _patch(monkeypatch, _with_reserve(_DEPOT, advisory=1_000_000, investable=1_000_000))

    with session_factory() as session:
        handoff = _create(session, advisor_user)

    rows = _rows(handoff)
    assert rows["wp-cash"]["target_amount_rappen"] == 0
    assert {k: rows[k]["target_amount_rappen"] for k in "ABC"} == {"A": 500_000, "B": 300_000, "C": 200_000}


def test_preview_equals_snapshot_with_reserve(session_factory, advisor_user, monkeypatch):
    _seed_mandate_and_run(session_factory, advisor_user)
    _add_cash(session_factory, value=300_000)
    _patch(monkeypatch, _with_reserve(_DEPOT, advisory=1_000_000, investable=770_000))

    with session_factory() as session:
        preview = _preview(session, advisor_user)
    with session_factory() as session:
        handoff = _create(session, advisor_user)
    _assert_parity(preview, handoff)


# -- C-H283-K02-01 (Codex): unbelegte Reserve sperrt statt still 0 --------------

@pytest.mark.parametrize(("payload", "code"), [
    ({"advisory_wealth_rappen": 100_000_000}, "HANDOFF_RESERVE_BASIS_MISSING"),
    ({"investable_advisory_wealth_rappen": 75_000_000}, "HANDOFF_RESERVE_BASIS_MISSING"),
    ({}, "HANDOFF_RESERVE_BASIS_MISSING"),
    ({"advisory_wealth_rappen": 50_000_000, "investable_advisory_wealth_rappen": 75_000_000}, "HANDOFF_RESERVE_BASIS_INVALID"),
    ({"advisory_wealth_rappen": -1, "investable_advisory_wealth_rappen": -1}, "HANDOFF_RESERVE_BASIS_INVALID"),
])
def test_unproven_reserve_basis_blocks_instead_of_reserve_zero(payload, code):
    from services.portfolio_handoff import HandoffReserveBasisError, _strategy_reserve_rappen

    with pytest.raises(HandoffReserveBasisError, match=code) as exc:
        _strategy_reserve_rappen(payload)
    assert exc.value.reason_code == code


def test_proven_reserve_basis_still_yields_the_reserve():
    from services.portfolio_handoff import _strategy_reserve_rappen

    assert _strategy_reserve_rappen({"advisory_wealth_rappen": 1_000_000, "investable_advisory_wealth_rappen": 770_000}) == 230_000
    assert _strategy_reserve_rappen({"advisory_wealth_rappen": 1_000_000, "investable_advisory_wealth_rappen": 1_000_000}) == 0


@pytest.mark.parametrize("missing", ["advisory_wealth_rappen", "investable_advisory_wealth_rappen"])
def test_preview_and_creation_refuse_with_typed_409(session_factory, advisor_user, monkeypatch, missing):
    _seed_mandate_and_run(session_factory, advisor_user)
    _add_cash(session_factory, value=300_000)
    payload = _with_reserve(_DEPOT, advisory=1_000_000, investable=770_000)
    payload.pop(missing)
    _patch(monkeypatch, payload)

    with session_factory() as session:
        with pytest.raises(Exception) as previewed:
            _preview(session, advisor_user)
    assert getattr(previewed.value, "status_code", None) == 409, previewed.value
    assert previewed.value.detail["reason_code"] == "HANDOFF_RESERVE_BASIS_MISSING"
    with session_factory() as session:
        with pytest.raises(Exception) as created:
            _create(session, advisor_user)
    detail = getattr(created.value, "detail", None)
    assert getattr(created.value, "status_code", None) == 409, created.value
    assert detail["reason_code"] == "HANDOFF_RESERVE_BASIS_MISSING"
    with session_factory() as session:
        from models.portfolio_handoff import PortfolioHandoff
        assert session.query(PortfolioHandoff).count() == 0
