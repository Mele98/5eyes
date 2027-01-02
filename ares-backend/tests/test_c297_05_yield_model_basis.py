"""Codex H-297 / C297-05: Modellertrag einer Zinssatzreihe ist keine Gesamtrendite.

Befund (#1111): die modellierte ACT/360-Wiederanlage einer Zinssatzreihe
wurde mit ``return_basis = TR`` gespeichert -- dieselbe Klasse wie eine
belegte Gesamtrendite. Zwei verschieden quotierte Quellen (^IRX, USGG3M)
unterschieden sich im Katalog nicht; ein Diskontsatz wurde wie ein
Geldmarktsatz gerechnet (Ertrag d*t statt 1/(1-d*t)-1).

Vertrag:
* eigene Basis ``MODEL_ACCRUAL`` (nie ``TR``; ``is_total_return_basis`` falsch);
* Quotierung je Quelle im Katalog (``yield_quote``): Geldmarktsatz ACT/360
  (1 + r*t) bzw. Diskontsatz ACT/360 (1/(1 - d*t)); nicht belegt -> nichts
  rechnen, typisiert ``YIELD_QUOTE_UNDOCUMENTED``;
* Gegenrechnung Codex: synthetische 90-Tage-Abgrenzung (taegliches Rollen,
  10 % p.a.) 253 bp vs. zum Diskontpreis gehaltenes 90-Tage-Papier 256 bp --
  zwei verschiedene Methoden, beide hier je fuer sich nachgerechnet.
"""
from __future__ import annotations

import sys
from datetime import date as Date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.market_data_fake_support import echo_symbol  # noqa: E402
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base  # noqa: E402
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

from models.snapshots import AssetClassAnnualReturn  # noqa: E402
from services.market_data import sub_asset_backfill as sab  # noqa: E402
from services.market_data.return_provenance import (  # noqa: E402
    RETURN_BASIS_MODEL_ACCRUAL,
    RETURN_BASIS_TR,
    is_total_return_basis,
    normalize_basis,
    resolve_row_provenance,
)
from services.market_data.symbol_catalog import (  # noqa: E402
    SUB_ASSET_CATALOG,
    YIELD_QUOTE_DISCOUNT_ACT360,
    YIELD_QUOTE_MONEY_MARKET_ACT360,
    YIELD_QUOTES,
)


@pytest.fixture(autouse=True)
def _yield_series_test_venue(monkeypatch):
    """D1-12: Zinssatzreihen haben keinen hinterlegten Handelskalender und
    werden produktiv gesperrt (test_d1_12_annual_calendar_year_end). Damit die
    Zinsabgrenzung selbst pruefbar bleibt, fuehren sie hier -- nur im Test --
    den NYSE-Kalender (Jahresenden der Testreihen: 31.12.2004, 30.12.2005)."""
    import dataclasses

    from services.market_data import symbol_catalog as sc

    sub = sc.SUB_ASSET_CATALOG["Liquiditaet_USD"]
    symbols = tuple(dataclasses.replace(ps, trading_venue="XNYS") if ps.is_yield else ps
                    for ps in sub.provider_symbols)
    monkeypatch.setitem(sc.SUB_ASSET_CATALOG, "Liquiditaet_USD",
                        dataclasses.replace(sub, provider_symbols=symbols))


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'c297_05.db'}")
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


class _Prov:
    def __init__(self, name, series):
        self.name = name
        self.series = series

    @echo_symbol  # H-379: Balken tragen das angefragte Symbol
    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=Decimal(v), adjusted_close=None)
                for d, v in self.series.get(symbol, [])]


def _daily(start: Date, end: Date, rate: str):
    return [(start + timedelta(days=i), rate) for i in range((end - start).days + 1)]


def _bps(growth: Decimal) -> int:
    return int(round(float(growth - 1) * 10000))


# -- Gegenrechnung Codex -------------------------------------------------------

def test_held_discount_paper_is_one_over_one_minus_dt_not_dt():
    """Diskontsatz d = 10 %, 90 Tage: Preis 0.975, Ertrag 1/0.975 - 1 = 256 bp
    (nicht d*t = 250 bp); Geldmarktsatz r = 10 %: r*t = 250 bp."""
    assert _bps(sab._holding_growth(Decimal("10"), 90, YIELD_QUOTE_DISCOUNT_ACT360)) == 256
    assert round((1 / (1 - .10 * 90 / 360) - 1) * 10000) == 256
    assert _bps(sab._holding_growth(Decimal("10"), 90, YIELD_QUOTE_MONEY_MARKET_ACT360)) == 250


@pytest.mark.parametrize("quote", [YIELD_QUOTE_MONEY_MARKET_ACT360, YIELD_QUOTE_DISCOUNT_ACT360])
def test_daily_rolled_accrual_is_a_different_method_than_the_held_paper(quote):
    start = Date(2000, 1, 1)
    bars = [SimpleNamespace(date=start + timedelta(days=i), close="10") for i in range(91)]
    rolled, err = sab._yield_accrual_return_bps(bars, bars[0].date, bars[-1].date, quote)
    assert err is None and rolled == 253
    held = _bps(sab._holding_growth(Decimal("10"), 90, YIELD_QUOTE_DISCOUNT_ACT360))
    assert (rolled, held) == (253, 256)  # zwei Methoden, nicht dieselbe Zahl


@pytest.mark.parametrize("quote", [None, "", "BOND_EQUIVALENT", "TR"])
def test_undocumented_quote_is_not_computed(quote):
    start = Date(2000, 1, 1)
    bars = [SimpleNamespace(date=start + timedelta(days=i), close="10") for i in range(91)]
    bps, reason = sab._yield_accrual_return_bps(bars, bars[0].date, bars[-1].date, quote)
    assert bps is None and "Quotierung" in reason
    with pytest.raises(ValueError):
        sab._holding_growth(Decimal("10"), 90, quote)


# -- Basis ---------------------------------------------------------------------

def test_model_accrual_is_its_own_basis_and_never_total_return():
    assert normalize_basis("model_accrual") == RETURN_BASIS_MODEL_ACCRUAL != RETURN_BASIS_TR
    assert not is_total_return_basis(RETURN_BASIS_MODEL_ACCRUAL)


def test_yield_branch_never_stores_tr():
    body = Path(sab.__file__).read_text(encoding="utf-8")
    branch = body.split("source_label += YIELD_ACCRUAL_SOURCE_SUFFIX", 1)[1].split("elif", 1)[0]
    lines = [line.strip() for line in branch.splitlines()]
    assert "return_basis = RETURN_BASIS_MODEL_ACCRUAL" in lines
    assert "return_basis = RETURN_BASIS_TR" not in lines


def test_stored_row_from_discount_series_is_model_accrual(sf):
    series = {"^IRX": _daily(Date(2004, 12, 31), Date(2005, 12, 30), "3.0")}
    with sf() as s:
        sab.backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[_Prov("yfinance", series)]),
                                              from_year=2005, to_year=2005, sub_asset_keys=["Liquiditaet_USD"])
        s.commit()
        (row,) = s.query(AssetClassAnnualReturn).all()
    assert (row.return_currency, row.return_basis) == ("USD", RETURN_BASIS_MODEL_ACCRUAL)
    assert row.source == "backfill:yfinance:^IRX:yield_accrual"
    assert not is_total_return_basis(row.return_basis)
    # taeglich gerollter Diskontsatz 3 % ueber 364 Tage: exp(364*(-ln(1-0.03/360))) - 1
    assert row.return_bps == 308


def test_legacy_row_without_columns_resolves_to_model_accrual():
    row = SimpleNamespace(source="backfill:yfinance:^IRX:yield_accrual", sub_asset_class="Liquiditaet_USD")
    assert resolve_row_provenance(row) == ("USD", RETURN_BASIS_MODEL_ACCRUAL)


def test_row_stored_as_tr_by_the_previous_yield_code_resolves_to_model_accrual():
    """Vorgaengerstand 90a2b242 speicherte die Zinsabgrenzung mit return_basis = TR
    (z. B. in Test-/Integrationsbestaenden). Die Quelle ``:yield_accrual``
    belegt einen Modellertrag; die TR-Spalte gilt nicht als Gesamtrendite."""
    row = SimpleNamespace(source="backfill:yfinance:^IRX:yield_accrual", sub_asset_class="Liquiditaet_USD",
                          return_currency="USD", return_basis="TR")
    assert resolve_row_provenance(row) == ("USD", RETURN_BASIS_MODEL_ACCRUAL)
    assert not is_total_return_basis(resolve_row_provenance(row)[1])
    # Kontrolle: eine belegte Gesamtrendite ohne Zinsreihen-Quelle bleibt TR.
    control = SimpleNamespace(source="backfill:yfinance:BIL", sub_asset_class="Liquiditaet_USD",
                              return_currency="USD", return_basis="TR")
    assert resolve_row_provenance(control) == ("USD", "TR")


# -- Katalog: Quotierung je Quelle ---------------------------------------------

def _yield_symbols():
    return {(ps.provider, ps.symbol): ps for sub in SUB_ASSET_CATALOG.values()
            for ps in sub.provider_symbols if ps.is_yield}


def test_catalog_distinguishes_quoting_per_source():
    found = _yield_symbols()
    assert found[("yfinance", "^IRX")].yield_quote == YIELD_QUOTE_DISCOUNT_ACT360
    # d1chf2 (H-354 P1-B): CHF-Geldmarkt nur noch SARON (SNB), Geldmarktsatz ACT/360.
    assert found[("snb", "zirepo/D0(H0)")].yield_quote == YIELD_QUOTE_MONEY_MARKET_ACT360
    assert ("bloomberg", "SSARON Index") not in found and ("bloomberg", "SF0001M Index") not in found
    assert found[("bloomberg", "USGG3M Index")].yield_quote is None  # nicht belegt
    for ps in found.values():
        assert ps.yield_quote is None or ps.yield_quote in YIELD_QUOTES
    for sub in SUB_ASSET_CATALOG.values():
        for ps in sub.provider_symbols:
            assert ps.is_yield or ps.yield_quote is None


def test_source_with_undocumented_quote_writes_nothing_typed(sf):
    """Nur USGG3M (Quotierung nicht belegt) -> kein Ertrag, typisiert. D1-12:
    2005 statt 1955 (vor 2001 sperrt bereits der Handelskalender)."""
    series = {"USGG3M Index": _daily(Date(2004, 12, 31), Date(2005, 12, 30), "1.5")}
    with sf() as s:
        res = sab.backfill_sub_asset_annual_returns(
            s, SimpleNamespace(providers=[_Prov("bloomberg", series)]),
            from_year=2005, to_year=2005, sub_asset_keys=["Liquiditaet_USD"])
        s.commit()
        assert s.query(AssetClassAnnualReturn).count() == 0
    assert [e.get("code") for e in res["errors"]] == ["YIELD_QUOTE_UNDOCUMENTED"]
