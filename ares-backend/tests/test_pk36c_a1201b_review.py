"""PK-36c: Befunde des Pruefers A1201b (H-377) zu eigenen Fonds im Backtest und
im Depot-Check.

* P1-1  ``splitInRow`` -> Kopf allein am Seitenende (Test im Layout-Test von
        ``test_pk36b_a1201_nav_review``, Blockanalyse).
* P2-1  Kurskorrektur nach dem Wissensstand aenderte den Nachdruck still.
* P2-2  Nachdruck nach Ersatz der Reihe: rechnet jetzt mit den gespeicherten
        Renditen und Kursen; Altbestand ehrlich «nicht reproduzierbar».
* P2-3  Tracking Error (Test im Brutto/Netto-Test von ``test_pk36b``).
* P2-4  Hoechstens drei Fondsnamen in Datenquelle und Herkunft.
* P3-2  Sharpe «keine Streuung» exakt; P3-3 Reihenfolge; P3-4 Rot nur bei
        negativem Text; P3-5 Mutantenluecken; P3-6 ``strict_tenant``.

Fester Stichtag 02.01.2027 (Daten), Orakel unabhaengig mit ``Fraction``.
"""
from __future__ import annotations

import json
from fractions import Fraction
from types import SimpleNamespace

import pytest

from tests.test_pk36_nav_im_backtest import (  # noqa: F401 - Fixture und Helfer
    FX_USD, NAV_YE, T0, _batch, _blocked, _classes, _end, _fund_rows, _fx, _mandate, _oracle_end_wealth,
    _oracle_fund_returns, _run, _seed_fund, _seed_fx, last_session, sf,
)
from models.mandates import Mandate
from models.review import Product

GATE = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})
BENCH = {"weights_bps": {"equities": 5000, "bonds": 4500, "real_estate": 0, "alternatives": 0, "liquidity": 500},
         "status": {"status": "available"}}
K = "2026-12-21T08:00:00.000Z"  # Erstellung des gespeicherten Depot-Checks
DAY_2021 = last_session("XNYS", 2021).isoformat()


def _binding(s, mandate, **kw):
    """Bindung wie im gespeicherten Depot-Check (kanonisches JSON)."""
    from services.backtest_strategy import fund_series_binding

    return json.loads(json.dumps(fund_series_binding(s, mandate, **kw)))


def _perf(s, mandate, **kw):
    from routers.pdf_reports import _build_depotcheck_performance

    return _build_depotcheck_performance(mandate, s, GATE, benchmark=BENCH, **kw)


def _note(s, mandate, binding, performance):
    from routers.pdf_reports import _depotcheck_fund_note

    return _depotcheck_fund_note(s, mandate, {"result": {"fund_series_binding": binding}}, K, performance)


def _replace_2021(sf, delta="0.01", decided_at="2026-12-28T10:00:00.000Z"):
    """Ersatz der Reihe (Modus «ersetzen»): NAV am letzten Bewertungstag 2021 +0.01."""
    rows = [(d, f"{Fraction(nav) + Fraction(delta):.2f}" if d.isoformat() == DAY_2021 else nav, dist)
            for d, nav, dist in _fund_rows()]
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=rows, mode="replace", replace=True,
           decided_at=decided_at)


# ---------------------------------------------------------------------------
# P2-1: Kurskorrektur nach dem Wissensstand
# ---------------------------------------------------------------------------
def test_fx_correction_after_known_at(sf):
    """Probe des Pruefers: hoeher priorisierter Kurs ``backfill:korrektur``
    fuer den USD-Jahresendkurs 2021 (+150), erfasst nach dem Wissensstand."""
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    live = _run(sf, mid)
    item = live["fund_series"][0]
    known = item["known_at"]
    with sf() as s:
        before = _binding(s, s.get(Mandate, mid), known_at=known)
    _fx(sf, "USD", [(last_session("XNYS", 2021), FX_USD[2021] + 150)], source="backfill:korrektur",
        created_at="2026-12-28T10:00:00.000Z")
    again = _run(sf, mid, known_at=known)
    assert _end(again) == _end(live) == round(_oracle_end_wealth(_oracle_fund_returns()))
    assert again["fund_series"][0]["returns_exact"] == item["returns_exact"]
    assert again["fund_series"][0]["fx_used"] == item["fx_used"]
    assert again["input_evidence_hash"] == _run(sf, mid, known_at=known)["input_evidence_hash"]
    # Positivkontrolle: heute zaehlt die Korrektur (hoehere Prioritaet) ...
    now = _run(sf, mid)
    assert _end(now) != _end(live)
    assert now["fund_series"][0]["fx_used"][DAY_2021]["native"] == [DAY_2021, FX_USD[2021] + 150,
                                                                    "backfill:korrektur"]
    # ... und der wirksame Wissensstand ist der Kurs (mit ihm nachgerechnet: bitgleich).
    assert now["fund_series"][0]["known_at"] == "2026-12-28T10:00:00+00:00"
    assert now["fund_series"][0]["known_at_source"] == "latest_fx_rate"
    replay = _run(sf, mid, known_at=now["fund_series"][0]["known_at"])
    assert replay["soll"]["rebalanced"]["wealth_path_rappen"] == now["soll"]["rebalanced"]["wealth_path_rappen"]
    with sf() as s:
        mandate = s.get(Mandate, mid)
        assert _binding(s, mandate, known_at=known) == before
        after = _binding(s, mandate)
    # Bindung traegt je Fonds Datum, Kurs und Quelle: die Korrektur aendert sie.
    assert before[0][5]["fx_used"][DAY_2021]["native"] == [DAY_2021, FX_USD[2021], "backfill:t"]
    assert after[0][5]["fx_used"][DAY_2021]["native"] == [DAY_2021, FX_USD[2021] + 150, "backfill:korrektur"]
    assert before != after


def test_fx_rate_changed_in_place_after_known_at_is_unknown_for_that_state(sf):
    """Eine damals erfasste Zeile, die seither geaendert wurde: der damalige
    Kurs ist unbekannt -> Sperre (nie still der neue Wert, nie ein Nachbartag)."""
    from models.snapshots import AssetClassFxHistory

    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    known = _run(sf, mid)["fund_series"][0]["known_at"]
    with sf() as s:
        row = s.query(AssetClassFxHistory).filter(AssetClassFxHistory.price_date == DAY_2021).one()
        row.rate_to_chf_x10000, row.updated_at = FX_USD[2021] + 150, "2026-12-28T10:00:00.000Z"
        s.commit()
    blocked = _blocked(_run(sf, mid, known_at=known), "fx")
    assert blocked["ccy"] == "USD" and "31.12.2021" in blocked["message"]
    assert _run(sf, mid)["fund_series"][0]["fx_used"][DAY_2021]["native"][1] == FX_USD[2021] + 150


def test_fx_rate_without_zone_counts_as_utc(sf):
    """Erfassung ohne Zone = UTC (wie die uebrigen Ares-Zeitpunkte)."""
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    known = _run(sf, mid)["fund_series"][0]["known_at"]  # 20.12.2026 09:15 UTC
    _fx(sf, "USD", [(last_session("XNYS", 2021), FX_USD[2021] + 150)], source="backfill:korrektur",
        created_at="2026-12-20T09:30:00")  # 15 Min. danach (UTC), als Ortszeit waere es davor
    _fx(sf, "USD", [(last_session("XNYS", 2022), FX_USD[2022] + 150)], source="backfill:korrektur",
        created_at="2026-12-20T09:00:00")  # 15 Min. davor (UTC), eine Stunde spaeter waere es danach
    used = _run(sf, mid, known_at=known)["fund_series"][0]["fx_used"]
    assert used[DAY_2021]["native"][1] == FX_USD[2021]
    assert used[last_session("XNYS", 2022).isoformat()]["native"][1] == FX_USD[2022] + 150


# ---------------------------------------------------------------------------
# P2-2: Nachdruck rechnet mit den gespeicherten Renditen und Kursen
# ---------------------------------------------------------------------------
def test_stored_depotcheck_reprints_after_nav_replace_with_the_stored_returns(sf):
    from core.customer_terms import FUND_SERIES_CHANGED_NOTE

    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        binding = _binding(s, mandate)
        then = _perf(s, mandate, known_at=K, fund_replay=binding)
        live_then = _perf(s, mandate)
        assert _note(s, mandate, binding, then) is None  # unveraendert: kein Hinweis
    assert then["data_pending"] is False and then["wealth_path_rappen"] == live_then["wealth_path_rappen"]
    _replace_2021(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        reprint = _perf(s, mandate, known_at=K, fund_replay=binding)
        old_path = _perf(s, mandate, known_at=K)  # ohne gespeicherte Renditen: damalige Fassung fehlt
        live_now = _perf(s, mandate)
        note = _note(s, mandate, binding, reprint)
    assert reprint["data_pending"] is False
    assert reprint["wealth_path_rappen"] == then["wealth_path_rappen"] and reprint["metrics"] == then["metrics"]
    assert reprint["fund_series_rows"] == then["fund_series_rows"]
    assert old_path["data_pending"] is True and "nicht mehr gespeichert" in old_path["note"]
    assert live_now["wealth_path_rappen"] != then["wealth_path_rappen"]
    assert note == FUND_SERIES_CHANGED_NOTE.format(date="21.12.2026")
    # Orakel unabhaengig: Fondsrenditen und Endwert wie vor dem Ersatz.
    res = _run(sf, mid, known_at=K, fund_replay=binding)
    oracle = _oracle_fund_returns()
    assert {int(y): Fraction(v) for y, v in res["fund_series"][0]["returns_exact"].items()} == oracle
    assert abs(_end(res) - round(_oracle_end_wealth(oracle))) <= 1


def test_stored_depotcheck_reprints_after_fx_correction_with_the_stored_rates(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        binding = _binding(s, mandate)
        then = _perf(s, mandate, known_at=K, fund_replay=binding)
    _fx(sf, "USD", [(last_session("XNYS", 2021), FX_USD[2021] + 150)], source="backfill:korrektur",
        created_at="2026-12-28T10:00:00.000Z")
    with sf() as s:
        mandate = s.get(Mandate, mid)
        reprint = _perf(s, mandate, known_at=K, fund_replay=binding)
        assert _perf(s, mandate)["wealth_path_rappen"] != then["wealth_path_rappen"]
        assert _note(s, mandate, binding, reprint).startswith("Fondsdaten eigener Fonds: Der Performancevergleich")
    assert reprint["wealth_path_rappen"] == then["wealth_path_rappen"]


def test_old_stored_depotcheck_without_returns_is_not_reproducible(sf):
    """Altbestand (Bindung ohne Renditen und Kurse): eigener ehrlicher Satz;
    der Hinweis «zeigt den Stand» erscheint nicht (kein Vergleich gezeigt)."""
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        old = [row[:5] for row in _binding(s, mandate)]
        perf = _perf(s, mandate, known_at=K, fund_replay=old)
        note = _note(s, mandate, old, perf)
    assert perf["data_pending"] is True and perf["unavailable"]["cause"] == "not_reproducible"
    assert perf["note"] == ("Historischer Vergleich nicht verfügbar: Hausfonds Obligationen USD: Der damalige "
                            "Vergleich ist nicht reproduzierbar, der gespeicherte Depot-Check enthält die "
                            "verwendeten Fondsrenditen nicht. Für einen Vergleich den Depot-Check neu speichern.")
    assert perf["unavailable"]["advisor_action"] == "Depot-Check neu speichern."
    assert note is None


def test_stored_record_in_another_reference_currency_is_not_reproducible(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        binding = _binding(s, mandate)
        binding[0][5]["reference_currency"] = "EUR"
        assert _perf(s, mandate, known_at=K, fund_replay=binding)["unavailable"]["cause"] == "not_reproducible"


def test_stored_depotcheck_without_own_funds_reprints_with_the_proxies_of_then(sf):
    """Damals ohne eigene Fonds (Bindung leer), seither eine Reihe erfasst:
    der Nachdruck rechnet wie damals mit der Ersatzreihe und sagt es."""
    _classes(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        assert _binding(s, mandate) is None
        then = _perf(s, mandate)
    _seed_fund(sf, decided_at="2026-12-28T10:00:00.000Z")
    with sf() as s:
        mandate = s.get(Mandate, mid)
        reprint = _perf(s, mandate, known_at=K, fund_replay=[])
        note = _note(s, mandate, [], reprint)
        assert _perf(s, mandate)["wealth_path_rappen"] != then["wealth_path_rappen"]
    assert reprint["wealth_path_rappen"] == then["wealth_path_rappen"] and "fund_series_rows" not in reprint
    assert note is not None and "seither erfasst" in note


def test_depotcheck_data_reprints_with_the_stored_binding():
    """Verdrahtung im Produktaufrufer: Performancevergleich mit der
    gespeicherten Bindung, Hinweis erst nach dem Vergleich (mit ihm)."""
    import ast

    from tests.test_pk36_nav_im_backtest import BACKEND

    tree = ast.parse((BACKEND / "routers/pdf_reports.py").read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_build_depotcheck_data")
    calls = {getattr(n.func, "id", ""): n for n in ast.walk(fn) if isinstance(n, ast.Call)}
    replay = next(k.value for k in calls["_build_depotcheck_performance"].keywords if k.arg == "fund_replay")
    assert isinstance(replay, ast.Call) and replay.func.id == "_depotcheck_fund_replay"
    assert [a.id for a in replay.args] == ["analysis"]
    note = calls["_depotcheck_fund_note"]
    assert [getattr(a, "id", None) for a in note.args] == ["db", "mandate", "analysis", "fund_known_at", "performance"]
    backtest = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_build_backtest_data")
    run = next(n for n in ast.walk(backtest) if isinstance(n, ast.Call) and getattr(n.func, "id", "") ==
               "run_strategy_backtest")
    assert any(k.arg == "fund_replay" and getattr(k.value, "id", "") == "fund_replay" for k in run.keywords)


def test_replayed_series_reads_the_stored_rows():
    from services.backtest_data import FUND_SERIES_RECORD_VERSION, _replayed_series, _sealed
    from services.fund_nav_series import FundSeriesUnavailable

    # A1201c-01: Record mit eigenem Pruefwert, gebunden an die Zeile (s-a, 1, x, y).
    record = _sealed({"record": FUND_SERIES_RECORD_VERSION, "reference_currency": "CHF",
                      "series": {"series_id": "s-a", "version": 1, "state_sha256": "x", "points_sha256": "y"}})
    out = _replayed_series([["p-a", "s-a", 1, "x", "y", record], ["p-b", "s-b", "unavailable", "stale"],
                            ["p-c", "s-c", 2, "x", "y"]], ["p-a", "p-b", "p-c", "p-d"])
    assert out["p-a"] == record and "p-d" not in out
    assert isinstance(out["p-b"], FundSeriesUnavailable) and out["p-b"].cause == "stale"
    assert isinstance(out["p-c"], FundSeriesUnavailable) and out["p-c"].cause == "not_reproducible"


# ---------------------------------------------------------------------------
# P2-4: hoechstens drei Fondsnamen, Verweis auf die Tabelle
# ---------------------------------------------------------------------------
def test_data_source_and_metric_origin_name_at_most_three_funds():
    from core.customer_terms import data_source_notice, fund_metric_origin_rows, fund_names_text

    assert fund_names_text(["A", "B", "C"]) == "A, B, C"
    assert fund_names_text(["A", "B", "C", "D"]) == ("A, B, C und 1 weitere (siehe Tabelle «Datengrundlage "
                                                     "eigener Fonds»)")
    series = [["Aktien", "Aktien Welt", ["CHF"], "index_tr"]] + [
        [f"Tranche {i}", None, ["USD"], "fund_nav"] for i in range(1, 10)]
    text = data_source_notice(series, "CHF")
    assert ("Tranche 1, Tranche 2, Tranche 3 und 6 weitere (siehe Tabelle «Datengrundlage eigener Fonds»): "
            "eigene NAV-Reihe des Fonds (USD), ungesichert in CHF umgerechnet") in text
    assert "Tranche 4" not in text
    items = [{"label": f"Tranche {i}", "fund_years": [2019, 2020, 2021], "proxy_years": []} for i in range(1, 10)]
    items += [{"label": f"Kurz {i}", "fund_years": [], "proxy_years": [2019]} for i in range(1, 6)]
    (row,) = fund_metric_origin_rows(items)
    assert row[1] == ("Fondsdaten: Tranche 1, Tranche 2, Tranche 3 und 6 weitere (siehe Tabelle «Datengrundlage "
                      "eigener Fonds») (2019–2021); übrige Positionen: Ersatzreihe Anlageklasse; Kurz 1, Kurz 2, "
                      "Kurz 3 und 2 weitere (siehe Tabelle «Datengrundlage eigener Fonds»): Ersatzreihe "
                      "Anlageklasse (weniger als 3 volle Fondsjahre)")


# ---------------------------------------------------------------------------
# P3-2: Sharpe «keine Streuung» exakt (auch bei TE/IR geprueft)
# ---------------------------------------------------------------------------
def test_sharpe_constant_non_integer_excess_has_no_dispersion():
    from services.backtest_strategy import _excess_return_sharpe_x100

    returns = [round(123.4567 + k, 6) for k in range(1, 6)]
    risk_free = [30 + k for k in range(1, 6)]
    # exakt konstant 93.4567 bp -- als Gleitkomma einmal 93.45670000000001
    assert len({Fraction(repr(r)) - f for r, f in zip(returns, risk_free)}) == 1
    assert len({r - f for r, f in zip(returns, risk_free)}) > 1
    assert _excess_return_sharpe_x100(returns, risk_free, 1) is None
    # Kontrolle: eine echte Streuung bleibt messbar. A1201c-04: 1e-6 bp (eine
    # Rundungseinheit) ist Rauschen und nicht messbar (Grenzfaelle in test_pk36d).
    returns[0] = round(returns[0] + 0.000001, 6)
    assert _excess_return_sharpe_x100(returns, risk_free, 1) is None
    returns[0] = round(returns[0] + 0.0001, 6)
    assert _excess_return_sharpe_x100(returns, risk_free, 1) is not None


def test_tracking_error_zero_rule_holds_for_a_constant_non_integer_difference():
    """Gepruefte Nachbarregel (IR): der TE-Nullpunkt hat eine Toleranz
    (0.005 bp, H-324 P2-6); eine konstante, nicht ganzzahlige Differenz
    ergibt TE 0 und keine IR (nicht die Float-Grenze der Sharpe-Ratio)."""
    from core.backtest_relative import REASON_TE_ZERO, compute_relative_metrics

    strategy = [round(123.4567 + k, 6) for k in range(1, 6)]
    out = compute_relative_metrics(strategy, [30 + k for k in range(1, 6)], 1)
    assert out["te_bps"] == 0 and out["ir_x100"] is None and out["ir_status"] == {"reason_code": REASON_TE_ZERO}


# ---------------------------------------------------------------------------
# P3-3: Reihenfolge der Fonds (Anlageklasse, Name natuerlich, Produkt-ID)
# ---------------------------------------------------------------------------
def test_fund_order_is_bucket_then_natural_name_then_product_id(sf):
    from services.backtest_data import fund_position_order

    _classes(sf)
    _seed_fx(sf)
    with sf() as s:
        for pid, name, cls in (("p-a", "Tranche 11", "Obligationen"), ("p-b", "Tranche 2", "Obligationen"),
                               ("p-c", "Zeta Aktien", "Aktien"), ("p-d", "Tranche 2", "Obligationen")):
            s.add(Product(id=pid, tenant_id="t-a", isin=None, product_name=name, product_type="Fonds",
                          asset_class=cls, currency="USD", is_active=1, created_at=T0, updated_at=T0))
        s.commit()
    for pid in ("p-a", "p-b", "p-c", "p-d"):
        _batch(sf, tenant="t-a", product=pid, series_id=f"s-{pid}", rows=_fund_rows(), mode="create",
               decided_at="2026-12-20T09:15:00.000Z")
    mid = _mandate(sf, positions=(("p-a", 1000), ("p-b", 1000), ("p-d", 1000), ("p-other", 1000),
                                  ("p-c", 3000), ("p-eq", 2500), ("p-liq", 500)))
    res = _run(sf, mid)
    expected = ["p-c", "p-b", "p-d", "p-a"]
    assert [i["product_id"] for i in res["fund_series"]] == expected
    assert [r[0] for r in res["fund_series_rows"]] == ["Zeta Aktien", "Tranche 2", "Tranche 2", "Tranche 11"]
    with sf() as s:
        assert [row[0] for row in _binding(s, s.get(Mandate, mid))] == expected
    assert fund_position_order("bonds", "Tranche 2", "z") < fund_position_order("bonds", "tranche 11", "a")
    assert fund_position_order("equities", "Z", "z") < fund_position_order("bonds", "A", "a")


# ---------------------------------------------------------------------------
# P3-4: Rot nur fuer einen angezeigten negativen Wert
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("drawdown_bps,red", [(0, False), (4, False), (6, True), (1287, True)])
def test_drawdown_is_red_only_when_the_shown_text_is_negative(drawdown_bps, red):
    from services.pdf.components.backtest_metrics import make_backtest_metrics_table, make_gross_net_metrics_table

    metrics = {"total_return_bps": 1000, "cagr_bps": 200, "vol_bps": 500, "sharpe_x100": 40,
               "max_drawdown_bps": drawdown_bps, "best_year_bps": 900, "worst_year_bps": -300,
               "win_rate_x100": 6000, "start_value_rappen": 100, "end_value_rappen": 110}
    for table in (make_backtest_metrics_table(metrics),
                  make_gross_net_metrics_table([("Strategie", metrics, None, False)], currency="CHF")):
        row = next(r for r in table._cellvalues if "Drawdown" in r[0].text)
        assert ("#7f1d1d" in row[1].text) is red, (drawdown_bps, row[1].text)


def test_every_negative_colour_site_checks_the_shown_text():
    import ast

    from tests.test_pk36_nav_im_backtest import BACKEND

    source = (BACKEND / "services/pdf/components/backtest_metrics.py").read_text(encoding="utf-8")
    assert source.count('color="#7f1d1d"') == 2
    tree = ast.parse(source)
    guarded = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "shows_negative"]
    assert len(guarded) == 2


# ---------------------------------------------------------------------------
# P3-5: Mutantenluecken (Pruefwert der Werte, naive Zeit, Wissensstand)
# ---------------------------------------------------------------------------
def test_binding_carries_the_points_checksum_of_the_read_values(sf):
    from services.fund_nav_series import read_fund_series

    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    with sf() as s:
        (row,) = _binding(s, s.get(Mandate, mid))
        snap = read_fund_series(s, "t-a", ["p-fund"])["p-fund"]
    assert row[:5] == ["p-fund", "s-p-fund", 1, snap.state_sha256, snap.points_sha256()]
    assert len(row[4]) == 64 and row[5]["series"]["points_sha256"] == row[4]


def test_analysis_created_at_without_zone_is_utc(sf):
    from models.snapshots import DepotCheckAnalysisSnapshot
    from services.depot_check_snapshot import analysis_created_at

    mid = _mandate(sf)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        s.add(DepotCheckAnalysisSnapshot(id="dca-naive", mandate_id=mid, client_id=mandate.client_id, tenant_id="t-a",
                                         depot_snapshot_id="x", depot_snapshot_hash="h", as_of_date="2026-12-31",
                                         analysis_json="{}", analysis_hash="h", result_hash="r", created_by="adv",
                                         created_at="2026-12-31T10:00:00"))
        s.commit()
        assert analysis_created_at(s, {"analysis_snapshot_id": "dca-naive"}) == "2026-12-31T10:00:00+00:00"


def test_effective_knowledge_state_is_the_latest_of_several_funds(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, decided_at="2026-06-01T08:00:00.000Z")
    _seed_fund(sf, product="p-other", ccy="CHF", decided_at="2026-12-20T09:15:00.000Z")
    mid = _mandate(sf)
    res = _run(sf, mid)
    assert [i["known_at"] for i in res["fund_series"]] == ["2026-12-20T09:15:00.000Z"] * 2
    assert {i["known_at_source"] for i in res["fund_series"]} == {"latest_approval"}
    again = _run(sf, mid, known_at=res["fund_series"][0]["known_at"])
    assert again["soll"]["rebalanced"]["wealth_path_rappen"] == res["soll"]["rebalanced"]["wealth_path_rappen"]


# ---------------------------------------------------------------------------
# P3-6: Bindung unter strikter Trennung wie der Backtest
# ---------------------------------------------------------------------------
def test_binding_passes_strict_tenant(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, tenant="main", product="p-fund", series_id="s-main")
    mid = _mandate(sf, tenant=None)
    with sf() as s:
        mandate = s.get(Mandate, mid)
        assert _binding(s, mandate, strict_tenant=True) == [["None", "", "unavailable", "tenant_missing"]]
        assert _binding(s, mandate)[0][1] == "s-main"  # Einzelfirma (Tier 1) wie bisher
