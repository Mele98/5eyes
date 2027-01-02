"""H-328 P0-1a/b: Herkunft, Nahtstellen und Spruenge der Tageskursreihe.

Befund (Pruefer D1, H-328): ``asset_class_price_history`` fuehrte weder
Renditebasis noch Anbieter noch Bereinigungsstand. Ein Nachladen eines
Teilfensters (die bereinigte Reihe wird bei jeder Ausschuettung rueckwirkend
umskaliert) oder ein Ersatzanbieter ohne Bereinigung erzeugte an der Nahtstelle
einen stillen Kurssprung (AGG 2023 in CHF -16.8 % statt -3.4 %); «nur Luecken
fuellen» mischte Kurse ohne Ausschuettungen in eine Gesamtrenditereihe.

Vertrag:
* jede Zeile traegt Anbieter, Ticker, Basis (TR/PR), Bereinigungsstand,
  Abrufzeit und Rohkurs; der Tagesmodus weist die Basis je Reihe aus;
* eine Reihe wird nur verlaengert, wenn der neue Abruf die gespeicherten Tage
  bestaetigt, sonst als Ganzes atomar ersetzt (Fall A-C ergeben dieselbe
  Rendite) oder typisiert abgelehnt (Fall D, TR -> PR, unvollstaendig);
* Segmente verschiedener Basis/Anbieter/Bereinigungsstaende werden beim Lesen
  nicht verkettet (BACKTEST_DAILY_SERIES_SPLICED);
* Bewegungen ueber der Schranke je Klasse ohne Bestaetigung durch den Rohkurs
  sperren (BACKTEST_DAILY_PRICE_JUMP_UNEXPLAINED), bestaetigte werden markiert;
* ein identischer Backfill laesst den Eingangs-Fingerabdruck gleich, eine
  geaenderte Zahl oder Herkunft aendert ihn;
* App (API-Pflichthinweis) und PDF zeigen dieselbe Herkunft, ohne interne Codes.

Orakel: eigene Gesamtrendite aus Rohkurs + Ausschuettung (Fraction), nicht
ueber die Produktfunktion.
"""
from __future__ import annotations
from tests.alembic_head import ALEMBIC_HEAD

import dataclasses
import datetime as dt
from decimal import Decimal
from fractions import Fraction
from math import sin

import pytest

from tests.test_h292_bt01_backtest_fx import DE, _mandate, _now, _run, sf  # noqa: F401
from tests.market_data_fake_support import issued

BONDS = {"equities": 0, "bonds": 10000, "real_estate": 0, "alternatives": 0, "liquidity": 0}
EQUITY = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
# D1-8 (H-328 P1-1): ein CHF-Mandat rechnet Obligationen nur mit Reihen in CHF
# (Tageskurse in USD -> Jahresaufloesung mit Schweizer Reihen). Die Tagesmechanik
# (Bereinigung, Naht, Spruenge) pruefen diese Tests darum mit einem USD-Mandat auf
# derselben USD-Reihe; die Wechselkurs-Faelle mit einem CHF-Mandat auf der
# Aktienreihe (gleiche Kurse, Umrechnung USD -> CHF).
USD_REF = "USD"
SYMBOLS = {"Aktien": "URTH", "Obligationen": "AGG", "Immobilien": "VNQ", "Alternative": "GLD",
           "Liquiditaet": "BIL"}
END_2022 = dt.date(2022, 12, 30)
END_2023 = dt.date(2023, 12, 29)
DIVIDEND = Fraction(3, 10)  # 0.30 USD am ersten Handelstag jedes Monats


def _bdays(a: dt.date, b: dt.date) -> list[dt.date]:
    out, d = [], a
    while d <= b:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


DAYS = _bdays(dt.date(2021, 12, 31), END_2023)
CLOSE = {d: Fraction(10000 + int(300 * sin(i / 17.0)) - i, 100) for i, d in enumerate(DAYS)}
EX_DAYS = {d for i, d in enumerate(DAYS) if i > 0 and d.month != DAYS[i - 1].month}


def _adjusted(epoch: dt.date) -> dict[dt.date, Fraction]:
    """Bereinigter Kurs wie beim Anbieter, Stand ``epoch``: Faktor
    (1 - D / Vortageskurs) fuer jeden Ex-Tag nach dem Datum bis ``epoch``."""
    out, factor = {}, Fraction(1)
    days = [d for d in DAYS if d <= epoch]
    for i in range(len(days) - 1, -1, -1):
        d = days[i]
        out[d] = CLOSE[d] * factor
        if d in EX_DAYS:
            factor *= 1 - DIVIDEND / CLOSE[days[i - 1]]
    return out


def _bar(symbol, d, close, adj, provider):
    from services.market_data.base import Bar

    c = Decimal(close.numerator) / Decimal(close.denominator)
    a = None if adj is None else Decimal(adj.numerator) / Decimal(adj.denominator)
    return issued(Bar(symbol=symbol, date=d, open=c, high=c, low=c, close=c, currency="USD",
               adjusted_close=a, source=provider))


class Agg:
    """Anbieter: ``adjusted`` = bereinigte Kurse Stand ``epoch`` (Abruf an
    diesem Tag, keine spaeteren Daten), sonst nur Schlusskurse."""

    def __init__(self, *, adjusted=True, epoch=END_2023, provider="yfinance", min_date=None):
        self.adjusted, self.epoch, self.provider, self.min_date = adjusted, epoch, provider, min_date
        self.adj = _adjusted(epoch)
        self.calls: list[tuple[str, dt.date, dt.date]] = []

    def get_history(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        days = [d for d in DAYS if start <= d <= end and d <= self.epoch
                and (self.min_date is None or d >= self.min_date)]
        if symbol == "CHF=X":
            return [_bar(symbol, d, Fraction(9, 10), None, self.provider) for d in days]
        return [_bar(symbol, d, CLOSE[d], self.adj[d] if self.adjusted else None, self.provider) for d in days]


def _backfill(SF, agg, start, end, overwrite=True):
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices

    with SF() as s:
        out = backfill_asset_class_prices(s, agg, from_year=start, to_year=end, symbol_map=SYMBOLS,
                                          overwrite=overwrite)
        s.commit()
    return out


def _oracle_tr(year: int) -> Fraction:
    """Gesamtrendite aus Rohkurs + Ausschuettung (Wiederanlage am Ex-Tag)."""
    days = [d for d in DAYS if d.year == year or d == max(x for x in DAYS if x.year == year - 1)]
    growth = Fraction(1)
    for prev, cur in zip(days, days[1:]):
        growth *= (CLOSE[cur] + (DIVIDEND if cur in EX_DAYS else 0)) / CLOSE[prev]
    return growth - 1


def _oracle_pr(year: int) -> Fraction:
    days = [d for d in DAYS if d.year == year or d == max(x for x in DAYS if x.year == year - 1)]
    return CLOSE[days[-1]] / CLOSE[days[0]] - 1


def _bt_2023(SF):
    mid = _mandate(SF, weights=BONDS, base_currency=USD_REF)
    return _run(SF, mid, resolution="daily", start_year=2023, end_year=2023, strategy_fee_bps=0)


def _total_bps(res):
    return res["soll"]["rebalanced"]["metrics"]["total_return_bps"]


def test_oracle_self_check():
    """Orakel selbst nachgerechnet: Ausschuettungen machen ~3.6 Pp aus."""
    tr, pr = float(_oracle_tr(2023)), float(_oracle_pr(2023))
    assert 0.03 < tr - pr < 0.04
    adj = _adjusted(END_2023)
    # Anbieterkonvention (Faktor 1 - D / Vortageskurs) und Wiederanlage zum
    # Schlusskurs des Ex-Tags unterscheiden sich um rund 1 bp im Jahr.
    days = [d for d in DAYS if d >= END_2022]
    assert abs(float(adj[days[-1]] / adj[days[0]] - 1) - tr) < 2e-4


def _oracle_adj(year: int) -> Fraction:
    """Rendite nach Anbieterkonvention (bereinigter Kurs Stand Ende 2023)."""
    adj = _adjusted(END_2023)
    days = [d for d in DAYS if d.year == year or d == max(x for x in DAYS if x.year == year - 1)]
    return adj[days[-1]] / adj[days[0]] - 1


def test_case_a_single_load_is_total_return_with_provenance(sf):
    _backfill(sf, Agg(), 2022, 2023)
    res = _bt_2023(sf)
    assert res.get("blocked") is None
    assert abs(_total_bps(res) - float(_oracle_tr(2023)) * 10000) <= 2
    assert abs(_total_bps(res) - float(_oracle_adj(2023)) * 10000) <= 1
    assert res["return_basis_by_series"]["bonds"] == "TR"
    prov = res["series_provenance"]["bonds"]
    assert prov["provider"] == "yfinance" and prov["symbol"] == "AGG" and prov["return_basis"] == "TR"
    assert prov["adjustment_as_of"]
    assert res["return_basis_series"] == [["Obligationen", "TR"]]


def test_case_b_partial_reload_after_new_distributions_replaces_whole_series(sf):
    """Abruf 2022 Anfang 2023, dann 2023 heute: frueher -3.6 % Phantomsprung am 3.1.2023."""
    first = Agg(epoch=END_2022)
    _backfill(sf, first, 2022, 2022)
    second = Agg(epoch=END_2023)
    report = _backfill(sf, second, 2023, 2023)
    # das ganze gespeicherte Fenster wurde mitgeladen (Nahtstelle pruefbar)
    assert any(sym == "AGG" and start <= dt.date(2022, 1, 3) for sym, start, _e in second.calls)
    assert report["series"]["Obligationen"]["action"] == "replaced"
    res = _bt_2023(sf)
    assert abs(_total_bps(res) - float(_oracle_tr(2023)) * 10000) <= 2
    assert all(abs(c["move_bps"]) < 600 for c in res.get("price_jump_checks") or [])


def test_case_c_fallback_without_adjustment_then_adjusted_reload(sf):
    _backfill(sf, Agg(adjusted=False, provider="stooq", epoch=END_2022), 2022, 2022)
    _backfill(sf, Agg(epoch=END_2023), 2023, 2023)
    res = _bt_2023(sf)
    assert abs(_total_bps(res) - float(_oracle_tr(2023)) * 10000) <= 2
    assert res["series_provenance"]["bonds"]["provider"] == "yfinance"


def test_case_d_gap_fill_never_mixes_price_only_into_total_return(sf):
    from core.reason_codes import ReasonCode

    _backfill(sf, Agg(adjusted=False, provider="stooq"), 2022, 2023)
    report = _backfill(sf, Agg(), 2022, 2023, overwrite=False)
    refused = [e for e in report["errors"] if e.get("asset_class") == "Obligationen"]
    assert refused and refused[0]["reason_code"] == ReasonCode.MARKET_DATA_DAILY_SERIES_REFUSED.value
    assert refused[0]["cause"] == "gap_fill_incompatible"
    res = _bt_2023(sf)
    # Reihe bleibt unvermischt eine Kursreihe; seit dem Koordinator-Entscheid
    # (nur Gesamtrenditen) wird damit nicht gerechnet (test_h328_total_return_only).
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_SERIES_PRICE_RETURN_ONLY.value
    assert res["blocked"]["series"][0]["cause"] == "price_return"
    assert res["soll"] is None


def test_total_return_series_is_never_replaced_by_price_only_fallback(sf):
    from models.snapshots import AssetClassPriceHistory

    _backfill(sf, Agg(), 2022, 2023)
    report = _backfill(sf, Agg(adjusted=False, provider="stooq"), 2022, 2023, overwrite=True)
    causes = {e["cause"] for e in report["errors"] if "cause" in e}
    assert causes == {"basis_downgrade"}
    with sf() as s:
        assert {r.return_basis for r in s.query(AssetClassPriceHistory)} == {"TR"}


def test_confirming_reload_extends_and_keeps_rows_untouched(sf):
    from models.snapshots import AssetClassPriceHistory

    _backfill(sf, Agg(epoch=END_2023), 2022, 2022)
    with sf() as s:
        before = {(r.asset_class, r.price_date): (r.updated_at, r.adjustment_as_of)
                  for r in s.query(AssetClassPriceHistory).filter_by(asset_class="Obligationen")}
    report = _backfill(sf, Agg(epoch=END_2023), 2023, 2023, overwrite=True)
    assert report["series"]["Obligationen"]["action"] == "extended"
    with sf() as s:
        rows = s.query(AssetClassPriceHistory).filter_by(asset_class="Obligationen").all()
        after = {(r.asset_class, r.price_date): (r.updated_at, r.adjustment_as_of) for r in rows}
    assert before and {k: v for k, v in after.items() if k in before} == before
    assert len({epoch for _u, epoch in after.values()}) == 1
    assert len(rows) == sum(1 for d in DAYS if d >= dt.date(2022, 1, 3))


def test_reload_that_does_not_cover_the_stored_window_is_refused(sf):
    from models.snapshots import AssetClassPriceHistory

    _backfill(sf, Agg(epoch=END_2022), 2022, 2022)
    report = _backfill(sf, Agg(epoch=END_2023, min_date=dt.date(2023, 1, 2)), 2023, 2023)
    assert {e["cause"] for e in report["errors"] if "cause" in e} == {"reload_incomplete"}
    with sf() as s:
        assert s.query(AssetClassPriceHistory).filter(AssetClassPriceHistory.price_date >= "2023-01-01").count() == 0


def _rows(SF, cls, points, *, source="backfill:X", **prov):
    from models.snapshots import AssetClassPriceHistory
    import uuid

    t = _now()
    with SF() as s:
        for d, close, extra in points:
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=cls, price_date=d,
                                         close_rappen=close, currency="CHF", source=source,
                                         created_at=t, updated_at=t, **{**prov, **extra}))
        s.commit()


def _flat(SF, days, skip=(), **prov):
    for cls in DE:
        if cls in skip:
            continue
        _rows(SF, cls, [(d, 100_00, {"raw_close_rappen": 100_00}) for d in days], **prov)


DAYS3 = ["2023-01-02", "2023-01-03", "2023-01-04"]
TR_PROV = {"provider": "yfinance", "symbol": "X", "return_basis": "TR", "adjustment_as_of": "2026-12-26T10:00:00"}


@pytest.mark.parametrize("second,cause", [
    ({**TR_PROV, "adjustment_as_of": "2027-01-05T10:00:00"}, "adjustment"),
    ({**TR_PROV, "provider": "stooq"}, "provider"),
    ({**TR_PROV, "return_basis": "PR", "adjustment_as_of": None}, "basis"),
    ({"provider": None, "symbol": None, "return_basis": None, "adjustment_as_of": None}, "legacy_mixed"),
])
def test_segments_that_do_not_match_are_never_spliced(sf, second, cause):
    from core.reason_codes import ReasonCode

    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    _rows(sf, "Obligationen", [("2023-01-02", 100_00, {"raw_close_rappen": 100_00}),
                               ("2023-01-03", 100_00, {"raw_close_rappen": 100_00})], **TR_PROV)
    _rows(sf, "Obligationen", [("2023-01-04", 100_00, {"raw_close_rappen": 100_00})], **second)
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_DAILY_SERIES_SPLICED.value
    assert res["blocked"]["cause"] == cause
    assert "Obligationen" in res["blocked"]["message"] and "neu laden" not in res["blocked"]["message"]
    # H-337 P2-6: die Handlungsanweisung steht nur fuer die Beratung (App/API).
    action = res["blocked"]["advisor_action"]
    assert "neu laden" in action and res["advisor_notes"] == [action]


@pytest.mark.parametrize("raw_cur,cause", [
    (None, "raw_close_missing"),        # Altbestand: nicht pruefbar
    (100_00, "adjustment_jump"),        # Rohkurs ruhig: Bereinigungssprung
    (50_00, "split_suspect"),           # Splitverdacht: nicht bereinigt
])
def test_unexplained_jump_blocks_the_window(sf, raw_cur, cause):
    from core.reason_codes import ReasonCode

    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    move = 50_00 if cause == "split_suspect" else 86_74  # -50 % bzw. -13.26 % (H-328 Fall B)
    _rows(sf, "Obligationen", [("2023-01-02", 100_00, {"raw_close_rappen": 100_00}),
                               ("2023-01-03", move, {"raw_close_rappen": raw_cur}),
                               ("2023-01-04", move, {"raw_close_rappen": raw_cur})], **TR_PROV)
    res = _run(sf, mid, resolution="daily")
    blocked = res["blocked"]
    assert blocked["reason_code"] == ReasonCode.BACKTEST_DAILY_PRICE_JUMP_UNEXPLAINED.value
    assert blocked["cause"] == cause and blocked["series"] == "bonds" and blocked["date"] == "2023-01-03"
    assert "03.01.2023" in blocked["message"] and "Obligationen" in blocked["message"]
    assert res["soll"] is None


def test_market_move_confirmed_by_raw_close_is_marked_not_blocked(sf):
    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    # -10 % im bereinigten Kurs, Rohkurs -9.8 % (Ausschuettung 0.2 % am Ex-Tag)
    _rows(sf, "Obligationen", [("2023-01-02", 100_00, {"raw_close_rappen": 100_00}),
                               ("2023-01-03", 90_00, {"raw_close_rappen": 90_20}),
                               ("2023-01-04", 90_00, {"raw_close_rappen": 90_20})], **TR_PROV)
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    (check,) = res["price_jump_checks"]
    assert check["verdict"] == "market_move" and check["series"] == "bonds" and check["date"] == "2023-01-03"
    assert check["move_bps"] == pytest.approx(-1000.0)


@pytest.mark.parametrize("pct,flagged", [(599, False), (601, True)])
def test_threshold_boundary_per_class(sf, pct, flagged):
    """Schranke Obligationen 6 %: darunter nicht geprueft, darueber schon."""
    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    p = 100_00 * (10000 + pct) // 10000
    _rows(sf, "Obligationen", [("2023-01-02", 100_00, {"raw_close_rappen": 100_00}),
                               ("2023-01-03", p, {"raw_close_rappen": p}),
                               ("2023-01-04", p, {"raw_close_rappen": p})], **TR_PROV)
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    assert bool(res["price_jump_checks"]) is flagged


def test_fx_jump_above_threshold_blocks(sf):
    from core.reason_codes import ReasonCode
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    import uuid

    mid = _mandate(sf, weights=EQUITY)
    _flat(sf, DAYS3, **TR_PROV)
    t = _now()
    with sf() as s:
        for r in s.query(AssetClassPriceHistory):
            r.currency = "USD"
        for d, rate in zip(DAYS3, (9000, 6000, 6000)):  # -33 %: Datenfehler
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d,
                                      rate_to_chf_x10000=rate, source="backfill:CHF=X",
                                      created_at=t, updated_at=t))
        s.commit()
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_DAILY_PRICE_JUMP_UNEXPLAINED.value
    assert res["blocked"]["cause"] == "fx_jump" and res["blocked"]["series"] == "fx:USD/CHF"


def test_legacy_rows_are_marked_basis_unknown_never_guessed(sf):
    """Altbestand ohne Herkunft: nichts geraten. Die Basis ist «unbekannt» und
    sperrt wie eine Kursrendite (Koordinator-Entscheid, nur Gesamtrenditen);
    Herkunfts- und Hinweistext fuer eine unbekannte Reihe ohne Gewicht bleiben."""
    from core.customer_terms import DAILY_PRICE_ORIGIN_UNKNOWN, NOTICE_RETURN_BASIS_NOT_RECORDED, daily_price_notice, return_basis_notice

    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3)  # ohne Herkunft
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == "BACKTEST_SERIES_PRICE_RETURN_ONLY"
    assert res["blocked"]["series"][0]["cause"] == "unknown"
    assert "Renditebasis nicht erfasst" in res["blocked"]["message"]
    assert return_basis_notice(None) == NOTICE_RETURN_BASIS_NOT_RECORDED
    assert DAILY_PRICE_ORIGIN_UNKNOWN in daily_price_notice([["Obligationen", None, None, None]])


def test_daily_refresh_rows_are_price_return_with_provenance(sf, monkeypatch):
    from types import SimpleNamespace

    import services.market_data_daily_refresh as mdr
    from models.snapshots import AssetClassPriceHistory

    def _eod(symbol, on_date):
        return issued(SimpleNamespace(date=dt.date(2026, 12, 23), close=Decimal("100.00"), symbol=symbol,  # H-379
                                      adjusted_close=Decimal("97.00"), currency="USD", source="yfinance"))

    with sf() as s:
        errors: list = []
        assert mdr._refresh_asset_class_prices(s, SimpleNamespace(get_eod=_eod), errors) == 5
        s.commit()
        rows = s.query(AssetClassPriceHistory).all()
    assert {(r.return_basis, r.provider, r.close_rappen, r.raw_close_rappen) for r in rows} == {
        ("PR", "yfinance", 100_00, 100_00)}
    assert {r.source for r in rows} == {f"daily:{sym}" for sym in mdr.DEFAULT_SYMBOL_MAP.values()}


def test_identical_backfill_keeps_fingerprint_real_change_alters_it(sf):
    from models.snapshots import AssetClassPriceHistory

    _backfill(sf, Agg(), 2022, 2023)
    mid = _mandate(sf, weights=BONDS, base_currency=USD_REF)
    run = lambda: _run(sf, mid, resolution="daily", start_year=2023, end_year=2023)  # noqa: E731
    base = run()
    _backfill(sf, Agg(), 2022, 2023)  # identisch
    again = run()
    assert again["input_evidence_hash"] == base["input_evidence_hash"]
    with sf() as s:
        row = s.query(AssetClassPriceHistory).filter_by(asset_class="Obligationen", price_date="2023-06-01").one()
        row.close_rappen += 1
        s.commit()
    changed = run()
    assert changed["input_evidence_hash"] != base["input_evidence_hash"]
    with sf() as s:
        row = s.query(AssetClassPriceHistory).filter_by(asset_class="Obligationen", price_date="2023-06-01").one()
        row.close_rappen -= 1
        row.raw_close_rappen += 1  # nur die Herkunft (Rohkurs) aendert sich
        s.commit()
    assert run()["input_evidence_hash"] not in (base["input_evidence_hash"], changed["input_evidence_hash"])


def test_used_fx_rate_is_part_of_the_fingerprint(sf):
    from models.snapshots import AssetClassFxHistory

    _backfill(sf, Agg(), 2022, 2023)
    mid = _mandate(sf, weights=EQUITY)
    base = _run(sf, mid, resolution="daily", start_year=2023, end_year=2023)
    assert base["input_evidence"]["fx_rate_rows"] > 0
    with sf() as s:
        row = s.query(AssetClassFxHistory).filter_by(price_date="2023-06-01").one()
        row.rate_to_chf_x10000 += 1
        s.commit()
    assert _run(sf, mid, resolution="daily", start_year=2023, end_year=2023)["input_evidence_hash"] != (
        base["input_evidence_hash"])


def test_app_api_and_pdf_show_the_same_provenance(sf):
    """G4: derselbe Kundentext in API/App (required_notices) und PDF, ohne
    Anbieter- oder Tickernamen und ohne interne Codes."""
    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import _notices

    _backfill(sf, Agg(), 2022, 2023)
    mid = _mandate(sf, weights=BONDS, base_currency=USD_REF)
    res = _run(sf, mid, resolution="daily", start_year=2023, end_year=2023)
    api = next(n["text"] for n in res["required_notices"] if n["key"] == "data_source")
    stamp = res["series_provenance"]["bonds"]["adjustment_as_of"][:10]
    shown = f"{stamp[8:10]}.{stamp[5:7]}.{stamp[:4]}"
    assert f"Tageskurse aller Reihen: öffentlich zugängliche Marktdaten, Kurse ausschüttungsbereinigt (Stand {shown})." in api
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2023, end_year=2023,
                                    benchmark_weights_bps=None, resolution="daily", strategy_fee_bps=0)
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=dt.date(2026, 12, 27), base_currency=USD_REF)
    pdf = next(n["text"] for n in _notices(ctx, data) if n["key"] == "data_source")
    assert pdf == api
    for internal in ("yfinance", "stooq", "AGG", "TR", "backfill:", "BACKTEST_"):
        assert internal not in api


def test_provider_labels_have_one_source():
    """Wächter: Anbieterbezeichnungen nur in core/customer_terms.py."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    frontend = root.parent / "ares-desktop" / "frontend"
    hits = []
    for base, pattern in ((root / "services" / "pdf", "*.py"), (root / "routers", "*.py"),
                          (frontend, "*.js")):
        for path in base.rglob(pattern):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "zugängliche Marktdaten" in text or "ausschüttungsbereinigt (Stand" in text:
                hits.append(str(path))
    assert hits == []


def test_admin_status_lists_segments_with_provenance(sf):
    from routers.system import get_asset_class_prices_status

    _rows(sf, "Aktien", [("2023-01-02", 100_00, {})])  # Altbestand
    _backfill(sf, Agg(), 2022, 2023)
    with sf() as s:
        status = get_asset_class_prices_status(db=s, current_user=None)
    segs = {(g["asset_class"], g["source"]): g for g in status["segments"]}
    assert segs[("Aktien", "backfill:X")]["provenance_recorded"] is False
    agg = segs[("Obligationen", "backfill:AGG")]
    assert agg["provider"] == "yfinance" and agg["return_basis"] == "TR" and agg["provenance_recorded"]


def test_migration_up_down_up_and_runtime_patch_agree(tmp_path):
    import sqlite3
    from pathlib import Path

    from alembic import command
    from alembic.script import ScriptDirectory

    import database
    from models.snapshots import AssetClassPriceHistory
    from tests.h10_support import alembic_cfg

    cols = ("provider", "symbol", "return_basis", "adjustment_as_of", "fetched_at", "raw_close_rappen")
    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert script.get_heads() == [ALEMBIC_HEAD]  # Kopf und Kette: tests/alembic_head.py
    # int4b: H-328 haengt hinter W4-1 (#1174, b4d8e2f6a1c3), im PR an a9e4c2f7b316.
    assert script.get_revision("c4d8e2a6f9b1").down_revision == "b4d8e2f6a1c3"
    path = tmp_path / "h328.db"
    cfg = alembic_cfg(f"sqlite:///{path}")

    def _have():
        with sqlite3.connect(path) as conn:
            return {r[1] for r in conn.execute("PRAGMA table_info(asset_class_price_history)")}

    command.upgrade(cfg, "head")
    assert set(cols) <= _have()
    command.downgrade(cfg, "b4d8e2f6a1c3")
    assert not set(cols) & _have()
    with sqlite3.connect(path) as conn:  # int4b: nur H-328 zurueck, W4-1 bleibt
        assert "equity_beta_x100" in {r[1] for r in conn.execute("PRAGMA table_info(products)")}
    command.upgrade(cfg, "head")
    assert set(cols) <= _have()
    source = Path(database.__file__).read_text(encoding="utf-8")
    for c in cols:
        assert f"('{c}', " in source
        assert c in AssetClassPriceHistory.__table__.columns


@pytest.mark.parametrize("cause", ["provider_mixed", "adjustment_partial"])
def test_one_fetch_must_come_from_one_provider_with_one_basis(sf, cause):
    from models.snapshots import AssetClassPriceHistory

    class Mixed(Agg):
        def get_history(self, symbol, start, end):
            bars = super().get_history(symbol, start, end)
            if symbol != "AGG":
                return bars
            k = len(bars) // 2
            # A1209c-01: Kopie bleibt ein Balken der Provider-Schicht (Stempel neu gesetzt)
            tail = [issued(dataclasses.replace(b, **({"source": "stooq"} if cause == "provider_mixed"
                                                     else {"adjusted_close": None}))) for b in bars[k:]]
            return bars[:k] + tail

    report = _backfill(sf, Mixed(), 2022, 2023)
    assert [e["cause"] for e in report["errors"] if "cause" in e] == [cause]
    with sf() as s:
        assert s.query(AssetClassPriceHistory).filter_by(asset_class="Obligationen").count() == 0
