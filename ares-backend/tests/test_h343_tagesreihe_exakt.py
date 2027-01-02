"""H-343 (Codex, 28.12.): Tagesreihe -- Symbol je Zeile, exakte
Wechselkursschranke, Splitverdacht aus Rundungsintervallen.

Vertrag:
* C-H343-04: Quelle und Symbol werden je Zeile abgeglichen. Beim Schreiben
  lehnt ein Widerspruch ab; beim Lesen ist jedes fehlende oder abweichende
  Symbol ein Befund der Reihe (auch in der Mitte, in jeder Reihenfolge). Die
  Positivliste «Kursrendite = Gesamtrendite» gilt je Zeile. Eine gewichtete
  Reihe mit gemischten Symbolen sperrt SOLL und Benchmark, eine ungewichtete
  wird nur ausgewiesen.
* C-H343-02: Wechselkurs je Bein gegen CHF, Sperre genau dann, wenn
  ``10 * max(a, b) > 13 * min(a, b)`` (Festkomma x10000, Ganzzahl).
* C-H343-03: Splitverdacht genau dann, wenn ``2 * |q * neu - p * alt| <= p + q``
  fuer ein Verhaeltnis p/q (Rappen, Ganzzahl); ohne Ereignisbeleg nur Verdacht.

Orakel unabhaengig: Fraction-Rechnung im Test, nie ueber die Produktfunktion.
"""
from __future__ import annotations

from fractions import Fraction
from types import SimpleNamespace

import pytest

from tests import test_h292_bt01_backtest_fx as _bt01
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h328_daily_provenance import BONDS, DAYS3, EQUITY, TR_PROV  # noqa: F401
from tests.test_h337_tagesreihe_auflagen import DE, LIQ, SNB, SNB_DAYS, _fx, _put

GLD, FUT = "GLD", "GC=F"  # GLD steht auf der Positivliste, der Future GC=F nicht
PR_YF = {"provider": "yfinance", "return_basis": "PR", "adjustment_as_of": None}


def _fresh_dbs(tmp_path, n):
    """Je Fall eine eigene Datenbank (wie die Codex-Probe): ein Fallblock in
    EINEM Test, damit Kontrollfaelle und geaenderte Faelle zusammen pruefen."""
    for i in range(n):
        (tmp_path / str(i)).mkdir()
        gen = _bt01.sf.__wrapped__(tmp_path / str(i))
        try:
            yield i, next(gen)
        finally:
            gen.close()


def _gold_case(SF, symbols, *, weight=10000, benchmark=None, source="backfill:GLD"):
    """Alternative = Tagesreihe mit den Symbolen ``symbols`` (je Zeile), alle
    in derselben Quelle; uebrige Klassen ruhig (Gesamtrendite)."""
    mid = _mandate(SF, weights=dict(LIQ, liquidity=10000 - weight, alternatives=weight))
    for cls in DE:
        for i, d in enumerate(DAYS3):
            if cls == "Alternative":
                _put(SF, cls, [(d, 10000 + i, 10000 + i)], source=source, **dict(PR_YF, symbol=symbols[i]))
            else:
                _put(SF, cls, [(d, 10000 + i, 10000 + i)], source="backfill:X", **TR_PROV)
    return _run(SF, mid, resolution="daily", benchmark_weights_bps=benchmark)


# ---------------------------------------------------------------------------
# C-H343-04: gemischte Symbole
# ---------------------------------------------------------------------------
MIX343 = [([GLD] * 3, 10000), ([FUT] * 3, 10000), ([GLD, FUT, FUT], 0), ([GLD, FUT, FUT], 10000),
          ([FUT, GLD, GLD], 10000)]
MIX343_EXPECTED = [True, False, True, False, False]  # Codex mix343.py: SOLL-Reihe ja/nein


def test_codex_mix343_cases_aaa_bbb_abb_unweighted_abb_weighted_baa(tmp_path):
    outcomes = [bool(_gold_case(SF, *MIX343[i][:1], weight=MIX343[i][1]).get("soll"))
                for i, SF in _fresh_dbs(tmp_path, len(MIX343))]
    assert outcomes == MIX343_EXPECTED


@pytest.mark.parametrize("symbols", [
    [GLD, FUT, FUT],   # ABB
    [FUT, GLD, GLD],   # BAA (umgekehrt)
    [FUT, FUT, GLD],   # BBA
    [GLD, GLD, FUT],   # AAB: Abweichung erst in der letzten Zeile
    [GLD, None, GLD],  # fehlendes Symbol in der Mitte
    [GLD, FUT, GLD],   # abweichendes Symbol in der Mitte
], ids=["ABB", "BAA", "BBA", "AAB", "A-none-A", "ABA"])
def test_mixed_or_missing_symbol_blocks_a_weighted_series_in_any_position(sf, symbols):
    res = _gold_case(sf, symbols)
    assert res["soll"] is None
    blocked = res["blocked"]
    assert blocked["reason_code"] == "BACKTEST_DAILY_SERIES_SPLICED"
    assert blocked["cause"] == "symbol" and blocked["series"] == "alternatives"
    assert "verschiedener Instrumente" in blocked["message"]
    assert GLD not in blocked["message"] and FUT not in blocked["message"]  # kein Ticker im Kundentext


@pytest.mark.parametrize("symbols", [[GLD, FUT, FUT], [GLD, None, GLD]], ids=["ABB", "A-none-A"])
def test_mixed_symbol_without_weight_is_only_reported(sf, symbols):
    res = _gold_case(sf, symbols, weight=0)
    assert res.get("blocked") is None and res["soll"] is not None
    (finding,) = res["series_findings"]["alternatives"]
    assert finding["reason_code"] == "BACKTEST_DAILY_SERIES_SPLICED" and finding["cause"] == "symbol"


def test_mixed_symbol_weighted_only_in_the_benchmark_blocks(sf):
    bench = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 10000, "liquidity": 0}
    res = _gold_case(sf, [GLD, FUT, FUT], weight=0, benchmark=bench)
    assert res["soll"] is None and res["blocked"]["cause"] == "symbol"


def test_symbol_differing_from_the_source_is_a_finding_even_if_uniform(sf):
    """BBB in der Quelle backfill:GLD: das Symbol der Zeilen widerspricht der
    Quelle -- Befund, nicht stille Uebernahme der ersten Zeile."""
    res = _gold_case(sf, [FUT] * 3, weight=0)
    assert res.get("blocked") is None
    assert [f["cause"] for f in res["series_findings"]["alternatives"]] == ["symbol"]


@pytest.mark.parametrize("symbols", [[None, None, None], ["SYN", None, "SYN"], ["SYN", "SYN", "ALT"]],
                         ids=["none-none-none", "SYN-none-SYN", "SYN-SYN-ALT"])
def test_source_without_symbol_still_needs_one_symbol_on_every_row(sf, symbols):
    """Quelle ohne Symbolvorgabe (z. B. «t»): auch dann braucht jede belegte
    Zeile ein Symbol, und alle Zeilen dasselbe."""
    res = _gold_case(sf, symbols, source="t")
    assert res["soll"] is None and res["blocked"]["cause"] == "symbol", res.get("blocked")


def test_whitelist_is_checked_per_row():
    """Positivliste je Zeile: eine einzige Zeile ausserhalb der Liste macht die
    Reihe zur Kursrendite, egal an welcher Stelle (Produktfunktion direkt)."""
    from services.backtest_data import DailySegment, _daily_total_return_fields

    def seg(symbol):
        return DailySegment(("yfinance", "PR", None, symbol, 10000))

    for symbols, want in [([GLD] * 3, None), ([GLD, GLD, FUT], "price_return"), ([FUT, GLD, GLD], "price_return")]:
        segments = {b: {} for b in ("equities", "bonds", "real_estate", "liquidity")}
        segments["alternatives"] = {d: seg(s) for d, s in zip(DAYS3, symbols)}
        prov = {b: {"return_basis": "TR", "provider": "yfinance", "symbol": "X"} for b in segments}
        prov["alternatives"] = {"return_basis": "PR", "provider": "yfinance", "symbol": GLD,
                                "first_date": DAYS3[0], "last_date": DAYS3[-1]}
        gaps = _daily_total_return_fields(prov, segments)["total_return_gaps"]
        assert (list(gaps.get("alternatives", {"x": 0})) if want else gaps.get("alternatives")) == (
            [want] if want else None), symbols


def test_write_rejects_a_row_whose_symbol_contradicts_its_source(sf):
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    from decimal import Decimal

    from tests.market_data_fake_support import issued

    def bar(symbol):  # A1209c-01: Balken der Provider-Schicht statt freier Strings
        return issued(SimpleNamespace(symbol=symbol, symbol_source="provider_response", close=Decimal("1.00")))

    with sf() as s:
        for source, symbol in [("backfill:GLD", FUT), ("backfill:GLD", None), ("daily:AGG", "URTH")]:
            with pytest.raises(SymbolIdentityRefused):  # A1209b-01: eine typisierte Sperre
                _upsert_price(s, asset_class="Alternative", price_date="2023-01-02", close_rappen=100,
                              currency="USD", source=source, overwrite=True, provider="yfinance",
                              bar=bar(symbol), return_basis="PR", raw_close_rappen=100)
        ok, action = _upsert_price(s, asset_class="Alternative", price_date="2023-01-02", close_rappen=100,
                                   currency="USD", source="backfill:GLD", overwrite=True, provider="yfinance",
                                   bar=bar(GLD), return_basis="PR", raw_close_rappen=100)
        assert ok and action == "created"


def test_plan_never_extends_rows_of_another_symbol():
    from services.market_data.asset_class_price_backfill import plan_series_write

    def row(d, symbol):
        return SimpleNamespace(price_date=d, close_rappen=500, provider="fixture", return_basis="TR",
                               adjustment_as_of="v", symbol=symbol)

    fresh = {d: (500, 500, "USD") for d in DAYS3[:2]}
    same = [row(d, GLD) for d in DAYS3[:2]]
    mixed = [row(DAYS3[0], GLD), row(DAYS3[1], FUT)]
    missing = [row(DAYS3[0], None), row(DAYS3[1], GLD)]
    kw = dict(provider="fixture", basis="TR", symbol=GLD, source="backfill:GLD")
    assert plan_series_write(same, fresh, overwrite=False, **kw)[0] == "extended"
    for existing in (mixed, missing):
        plan, refusal = plan_series_write(existing, fresh, overwrite=False, **kw)
        assert plan is None and refusal["cause"] == "gap_fill_incompatible" and refusal["symbol_rows"] == 1
        assert plan_series_write(existing, fresh, overwrite=True, **kw)[0] == "replaced"
    plan, refusal = plan_series_write(same, fresh, overwrite=True, provider="fixture", basis="TR",
                                      symbol=FUT, source="backfill:GLD")
    assert plan is None and refusal["cause"] == "symbol_mismatch"


# ---------------------------------------------------------------------------
# C-H343-02: Wechselkursschranke exakt
# ---------------------------------------------------------------------------
def _fx_blocks(a: int, b: int) -> bool:
    """Orakel: Faktor zwischen den beiden Kursen groesser als 13/10."""
    return Fraction(max(a, b), min(a, b)) > Fraction(13, 10)


def test_fx_leg_jump_is_an_exact_integer_comparison():
    from services.backtest_data import fx_leg_jump

    pairs = [(10_000, 13_000), (13_000, 10_000),      # Grenze: beide frei
             (10_000, 13_001), (13_001, 10_000),      # Grenze + 1 Einheit: beide gesperrt
             (10_000, 12_999), (12_999, 10_000),      # Grenze - 1 Einheit: frei
             (13_000, 9_999), (9_999, 13_000),        # Rueckgang knapp ueber 1 - 10/13
             (13_000, 10_001), (7_700, 10_010), (7_700, 10_011)]
    assert [fx_leg_jump(a, b) for a, b in pairs] == [_fx_blocks(a, b) for a, b in pairs]
    assert [fx_leg_jump(a, b) for a, b in pairs] == [fx_leg_jump(b, a) for a, b in pairs]
    assert [_fx_blocks(a, b) for a, b in pairs] == [False, False, True, True, False, False, True, True,
                                                    False, False, True]


FX_CASES = (
    # sechs historische Kombinationen, archivierte Testkurse 14.-16.1.2015
    # (u. a. EUR-Mandat mit CHF-Reihe +20.7805 % an einem Tag): nie gesperrt
    [(base, ccy, SNB) for base, ccy in (("EUR", "CHF"), ("CHF", "EUR"), ("USD", "CHF"), ("EUR", "USD"),
                                        ("USD", "EUR"), ("CHF", "USD"))]
    # Grenze beidseitig und +-1 Einheit (Festkomma x10000), USD-Bein, CHF-Mandat
    + [("CHF", "USD", {"USD": (p, p, q)}) for p, q in (
        (10_000, 13_000), (13_000, 10_000), (10_000, 13_001), (13_001, 10_000),
        (10_000, 12_999), (12_999, 10_000), (13_000, 9_999), (13_000, 10_001))]
)


def test_fx_leg_threshold_daily_path_historic_combinations_and_both_borders(tmp_path):
    seen = []
    for i, SF in _fresh_dbs(tmp_path, len(FX_CASES)):
        base, ccy, quotes = FX_CASES[i]
        mid = _mandate(SF, base_currency=base, weights=EQUITY)  # D1-8: Aktienreihe, alle Reihen gleich
        for cls in DE:
            _put(SF, cls, [(d, 10000, 10000) for d in SNB_DAYS], source="backfill:X", currency=ccy, **TR_PROV)
        for c, rates in quotes.items():
            _fx(SF, c, list(zip(SNB_DAYS, rates)))

        def fx(c):
            return Fraction(quotes[c][-1], quotes[c][0]) if c != "CHF" else Fraction(1)

        want = fx(ccy) / fx(base) - 1
        block = any(_fx_blocks(r[0], r[-1]) for r in quotes.values())
        res = _run(SF, mid, resolution="daily")
        if block:
            assert res["blocked"]["cause"] == "fx_jump", (i, res.get("blocked"))
            msg = res["blocked"]["message"]
            assert "−23.0769" in msg and "+30 %" in msg and "−23 %" not in msg
        else:
            assert res.get("blocked") is None, (i, res.get("blocked"))
            path = res["soll"]["rebalanced"]["wealth_path_rappen"]
            assert abs(Fraction(path[-1][1], path[0][1]) - 1 - want) < Fraction(1, 10**6), i
        seen.append((round(float(want) * 100, 4), block))
    assert seen[0] == (20.7805, False)
    assert [b for _w, b in seen] == [False] * 6 + [False, False, True, True, False, False, True, False]


# ---------------------------------------------------------------------------
# C-H343-03: Splitverdacht aus Rundungsintervallen
# ---------------------------------------------------------------------------
RATIOS = [(1, 10), (1, 5), (1, 4), (1, 3), (1, 2), (2, 3), (3, 2), (2, 1), (3, 1), (4, 1), (5, 1), (10, 1)]


def _oracle_split(alt: int, neu: int) -> bool:
    """Unabhaengig: gibt es alt' in [alt-1/2, alt+1/2], neu' in [neu-1/2,
    neu+1/2] mit neu'/alt' = p/q? Schnitt von [p(alt-1/2), p(alt+1/2)] und
    [q(neu-1/2), q(neu+1/2)] (beide Intervalle in Fraction)."""
    half = Fraction(1, 2)
    for p, q in RATIOS:
        lo = max(p * (alt - half), q * (neu - half))
        hi = min(p * (alt + half), q * (neu + half))
        if lo <= hi:
            return True
    return False


SPLIT_CASES = [
    (100_000, 50_000, True), (100_000, 50_020, False), (100_000, 50_030, False),   # Codex
    (100_000, 50_001, False), (100_000, 49_999, False),                         # 1:2 +-1 Rp.
    (100_001, 50_000, True), (100_001, 50_001, True),                           # Rand: |2neu-alt| = 1
    (100_001, 49_999, False), (100_001, 50_002, False),                         # Rand + 1 Rp.
    (100_005, 10_000, True), (100_006, 10_000, False), (99_995, 10_000, True), (99_994, 10_000, False),
    (10_000, 15_001, True), (10_000, 15_002, False), (10_000, 6_667, True), (10_000, 6_668, False),
]


def test_split_suspect_is_the_exact_rounding_interval_intersection():
    from services.backtest_data import _split_like

    assert [_oracle_split(a, n) for a, n, _w in SPLIT_CASES] == [w for _a, _n, w in SPLIT_CASES]
    assert [_split_like(a, n) for a, n, _w in SPLIT_CASES] == [w for _a, _n, w in SPLIT_CASES]


def test_split_suspect_exhaustive_against_the_oracle():
    from services.backtest_data import _split_like

    for alt in (9_999, 10_000, 10_001, 33_333, 100_001):
        for p, q in RATIOS:
            centre = alt * p // q
            for neu in range(max(1, centre - 3), centre + 4):
                assert _split_like(alt, neu) is _oracle_split(alt, neu), (alt, neu)


@pytest.mark.parametrize("close,verdict", [(50_00, "split_suspect"), (50_02, "market_move")])
def test_split_suspect_is_named_honestly_in_code_and_customer_text(sf, close, verdict):
    mid = _mandate(sf, weights={"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0,
                                "liquidity": 0})
    for cls in DE:
        pts = [(DAYS3[0], 100_00, 100_00), (DAYS3[1], close, close), (DAYS3[2], close, close)] \
            if cls == "Aktien" else [(d, 100_00, 100_00) for d in DAYS3]
        _put(sf, cls, pts, source="backfill:X", **TR_PROV)
    res = _run(sf, mid, resolution="daily")
    if verdict == "split_suspect":
        assert res["blocked"]["cause"] == "split_suspect"
        assert "Splitverdacht" in res["blocked"]["message"] and "nicht belegt" in res["blocked"]["message"]
    else:
        assert res.get("blocked") is None
        (check,) = res["price_jump_checks"]
        assert check["verdict"] == "market_move"


def test_jump_policy_version_names_the_exact_rules(sf):
    from services.backtest_data import DAILY_JUMP_POLICY_VERSION

    assert DAILY_JUMP_POLICY_VERSION.startswith("daily-jump-check.v3:")
    for part in ("factor13/10-int", "split-suspect-rounding-interval-int", "symbol-per-row"):
        assert part in DAILY_JUMP_POLICY_VERSION
    mid = _mandate(sf, weights=BONDS)
    for cls in DE:
        _put(sf, cls, [(d, 100_00, 100_00) for d in DAYS3], source="backfill:X", **TR_PROV)
    assert _run(sf, mid, resolution="daily")["price_jump_policy"] == DAILY_JUMP_POLICY_VERSION
