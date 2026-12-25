"""K-04 (H-282 P0): Fremdwaehrungsbestand wird mit exaktem Preis bewertet.

Vorher wurde der umgerechnete Stueckpreis auf ganze Rappen gerundet und erst
dann mit der Stueckzahl multipliziert. Erwartung jeder Zeile von Hand:
Stueckzahl x Preis x Kurs, einmal auf Rappen gerundet.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from services.currency.fx_rates import FXRateSource
from services.portfolio_engine_live_rebalancing import _build_live_rebalancing_entry


def _entry(currency, rate, price_rappen, units_milli, *, market_value_rappen=0, avg_cost=0):
    product = SimpleNamespace(
        id="prod-1", product_name="Musterfonds", asset_class="Aktien",
        sub_asset_class="Aktien Global", currency=currency,
    )
    holding = SimpleNamespace(
        units_milli=units_milli, market_value_rappen=market_value_rappen,
        avg_cost_price_rappen=avg_cost, source="manual", as_of_date="2026-12-01",
        depot_bank=None, custody_account_number=None, notes=None,
    )
    price = SimpleNamespace(price_rappen=price_rappen, price_date="2026-12-10", source="t", fetched_at=None)
    fx = FXRateSource(rates_in_chf={"CHF": 1.0, currency: rate})
    entry, _ = _build_live_rebalancing_entry(
        position=SimpleNamespace(id="pos-1", reference_lookup_mode="direct"),
        product=product, holding=holding, latest_price=price, reference_price=None,
        reference_recalibrated=False, target_amount_rappen=100_000_00,
        target_weight_bps=1000, stale_after_days=5, today=date(2026, 12, 11),
        fx_source=fx, target_currency="CHF",
    )
    return entry


@pytest.mark.parametrize(
    ("currency", "rate", "price_rappen", "units", "expected_rappen"),
    [
        # 1 Mio. Stueck zu USD 1.05, Kurs 0.8812: 925'260.00 (vorher 925'000.00, -260)
        ("USD", 0.8812, 105, 1_000_000, 92_526_000),
        # 400'000 Stueck zu SEK 2.50, Kurs 0.0823: 82'300.00 (vorher 84'000.00, +2.07 %)
        ("SEK", 0.0823, 250, 400_000, 8_230_000),
        # 250'000 Stueck zu EUR 1.23, Kurs 0.9421: 289'695.75
        ("EUR", 0.9421, 123, 250_000, 28_969_575),
    ],
)
def test_foreign_currency_holding_value_is_units_times_price_times_rate(currency, rate, price_rappen, units, expected_rappen):
    entry = _entry(currency, rate, price_rappen, units * 1000)
    assert entry["current_market_value_rappen"] == expected_rappen
    assert entry["fx_converted"] is True


def test_implied_units_from_market_value_use_exact_price():
    # Marktwert CHF 82'300 erfasst, Preis SEK 2.50 x 0.0823 = 0.20575 CHF/Stueck
    # -> 400'000 Stueck (mit gerundetem Preis 0.21 waeren es 391'904.762).
    entry = _entry("SEK", 0.0823, 250, 0, market_value_rappen=8_230_000)
    assert entry["current_units_milli"] == 400_000_000
    assert entry["current_market_value_rappen"] == 8_230_000


def test_displayed_price_stays_rounded_to_rappen():
    entry = _entry("SEK", 0.0823, 250, 400_000_000)
    assert entry["latest_price_rappen"] == 21
