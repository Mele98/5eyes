"""H-340 (Codex-Urteil #1175 @d01890fa): Staffelsprung nur bei effektiv tieferer
Gebühr (C-H340-02), Benchmark nur vor Gebühren -> Netto «nicht berechnet»
(C-H340-07), Rollfenster nur aus dem letzten lückenlosen Block (C-H340-04) und
eine Jahresentscheidung für alle Kanäle (C-H340-03).

Alle Daten synthetisch; isolierte Temp-DB über die Fixture ``sf``.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from core import customer_terms as ct
from core.fee_agreement import normalize_fee_agreement
from core.fee_schedule import annual_fee_rappen, schedule_tiers_text, whole_mode_drop_limits, whole_mode_drops
from tests.test_h292_bt01_backtest_fx import _daily, _dense, _run, sf  # noqa: F401
from tests.test_h324_fee_schedule_paths import _seed_schedule

ZERO = dict.fromkeys(("management_fee_bps", "custody_fee_bps", "platform_fee_bps",
                      "onboarding_fee_bps", "entry_fee_bps"), 0)


def _whole(tiers, minimum=None, flat=None, ccy="EUR", **rates):
    schedule = {"currency": ccy, "mode": "whole", "tiers": tiers, "minimum_fee_rappen": minimum,
                "flat_fee_rappen": flat, "applies_to": "default_advisory_fee_bps"}
    agreement = normalize_fee_agreement({"schedule": schedule, **{**ZERO, **rates}})
    return agreement, agreement["schedule"]


def _texts(schedule, linear=None):
    from services.cost_disclosure import _fee_schedule_texts

    summary = dict(schedule, tiers_text=schedule_tiers_text(schedule),
                   whole_drop_limits_rappen=whole_mode_drop_limits(schedule, linear))
    return _fee_schedule_texts(summary, None, 10_000_001)


# ── C-H340-02: «ist die Gebühr tiefer» nur, wenn die effektiven Beträge sinken ──

@pytest.mark.parametrize("minimum, below, above, drop", [
    (None, 100_000, 60_000, True),      # EUR 1'000 -> 600: wirklich tiefer
    (0, 100_000, 60_000, True),
    (120_000, 120_000, 120_000, False),  # Minimum EUR 1'200 fängt den Satzwechsel auf
])
def test_drop_sentence_only_when_the_effective_fee_falls(minimum, below, above, drop):
    agreement, schedule = _whole([[10_000_000, 100], [None, 60]], minimum=minimum)
    # je ein Cent unter und über der Schwelle (EUR 100'000)
    assert [annual_fee_rappen(agreement, b) for b in (9_999_999, 10_000_001)] == [below, above]
    texts = " ".join(_texts(schedule))
    assert ("tiefer" in texts) is drop
    if drop:
        assert ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(
            limit="EUR 100'000", at="EUR 1'000", above="EUR 600") in texts
    else:
        assert whole_mode_drops(schedule) == []


def test_several_thresholds_each_checked_with_minimum_and_flat_fee():
    """Drei Stufen; das Minimum fängt nur die erste Schwelle auf, die Pauschale
    verschiebt beide Beträge gleich."""
    agreement, schedule = _whole([[10_000_000, 100], [50_000_000, 80], [None, 60]],
                                 minimum=350_000, flat=10_000)
    fee = lambda b: annual_fee_rappen(agreement, b)  # noqa: E731
    assert (fee(10_000_000), fee(10_000_001)) == (360_000, 360_000)  # kein Sprung (Minimum)
    assert (fee(50_000_000), fee(50_000_001)) == (410_000, 360_000)  # Sprung 4'100 -> 3'600
    assert whole_mode_drops(schedule) == [(50_000_000, 410_000, 360_000)]
    texts = [t for t in _texts(schedule) if "tiefer" in t]
    assert texts == [ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(
        limit="EUR 500'000", at="EUR 4'100", above="EUR 3'600")]


def test_other_linear_components_and_rounding_are_part_of_the_check():
    """Ein Satzwechsel, der kleiner ist als die sonstigen Jahressätze auf einem Cent
    plus Rundung, ist kein Sprung: der Text verlangt fallende Gesamtbeträge."""
    agreement, schedule = _whole([[10_000_000, 100], [None, 99]], custody_fee_bps=20)
    fee = lambda b: annual_fee_rappen(agreement, b)  # noqa: E731
    assert fee(10_000_001) < fee(10_000_000)  # 1'000 + 200 -> 990 + 200
    assert whole_mode_drop_limits(schedule, agreement["rates"]) == [10_000_000]
    # Rundung: Staffel allein fällt (3 -> 2 Rappen), mit der Depotgebühr bleibt die
    # gerundete Gesamtgebühr gleich (3 -> 3) -> kein Sprung.
    tiny, tiny_schedule = _whole([[254, 100], [None, 98]], custody_fee_bps=20)
    only = {"rates": {}, "schedule": tiny_schedule}
    assert (annual_fee_rappen(only, 254), annual_fee_rappen(only, 255)) == (3, 2)
    assert (annual_fee_rappen(tiny, 254), annual_fee_rappen(tiny, 255)) == (3, 3)
    assert whole_mode_drop_limits(tiny_schedule) == [254]
    assert whole_mode_drop_limits(tiny_schedule, tiny["rates"]) == []
    # gleicher Satz nach der Schwelle: kein Sprung, kein Text
    _agreement2, flat_schedule = _whole([[10_000_000, 100], [None, 100]])
    assert whole_mode_drops(flat_schedule) == [] and not any("tiefer" in t for t in _texts(flat_schedule))


@pytest.mark.parametrize("minimum, drop", [(None, True), (120_000, False)])
def test_cost_disclosure_and_preview_agree(minimum, drop):
    from routers.allocation import preview_fee_schedule
    from schemas.allocation import FeeSchedulePreviewRequest
    from services import cost_disclosure as cd

    raw = {"schedule": {"currency": "EUR", "mode": "whole", "tiers": [[10_000_000, 100], [None, 60]],
                        "minimum_fee_rappen": minimum, "applies_to": "management_fee_bps"}}
    payload = cd.calculate_cost_disclosure(
        advisory_wealth_rappen=10_000_001, currency="EUR",
        positions=[{"amount_rappen": 10_000_001, "weight_bps": 10_000, "ter_bps": 20}],
        fee_model=dict(raw), transaction_cost_bps=0)
    summary = payload["fee_schedule"]
    assert (summary["whole_drop_limits_rappen"] == [10_000_000]) is drop
    assert any("tiefer" in t for t in summary["texts"]) is drop
    preview = preview_fee_schedule(FeeSchedulePreviewRequest(
        fee_agreement={**{k: v for k, v in ZERO.items() if k != "management_fee_bps"}, **raw},
        amount_rappen=10_000_001), None)
    assert preview.valid
    assert any("tiefer" in t for t in preview.warnings) is drop


# ── C-H340-04: Rollfenster nur aus dem letzten lückenlosen Block ────────────

def test_rolling_window_uses_only_the_last_contiguous_block():
    from core.backtest_relative import last_contiguous_block, standard_windows

    w = standard_windows([2019, 2020, 2022, 2023, 2024])
    assert last_contiguous_block([2019, 2020, 2022, 2023, 2024]) == [2022, 2023, 2024]
    assert w["rolling_5"] is None and w["rolling_10"] is None
    assert w["status"]["rolling_5"]["reason_code"] == "BACKTEST_ROLLING_WINDOW_GAP"
    assert w["status"]["rolling_5"]["block"] == (2022, 2024)
    assert w["status"]["rolling_5"]["contiguous_years"] == 3
    assert w["status"]["rolling_10"]["reason_code"] == "BACKTEST_ROLLING_WINDOW_SHORT"
    assert w["standard"] == (2019, 2024) and w["gap_years"] == [2021]
    control = standard_windows(range(2020, 2025))
    assert control["rolling_5"] == (2020, 2024) and control["gap_years"] == []


def _annual_exact(years, returns):
    return {"periods_per_year": 1, "labels": list(years), "returns": list(returns)}


def test_payload_window_with_a_gap_is_not_available_and_whole_period_is_labelled():
    """Codex red340: die Markierung 99 im ausgeschlossenen Jahr 2021 darf nie in ein
    5-Jahres-Fenster geraten; das Standardfenster heisst dann «Ganze Laufzeit»."""
    from services.backtest_strategy import EXACT_KEY, relative_backtest_payload

    years = [2019, 2020, 2022, 2023, 2024]

    def side(rets):
        return {"rebalanced": {EXACT_KEY: _annual_exact(years, rets)}}

    res = relative_backtest_payload({"soll": side([1, 1, 1, 1, 1]), "benchmark": side([0, 0, 0, 0, 0])},
                                    "benchmark")
    win = res["windows"]
    assert win["rolling_5"]["start_year"] is None
    assert win["rolling_5"]["reason_code"] == "BACKTEST_ROLLING_WINDOW_GAP"
    assert win["rolling_5"]["note"] == ct.BACKTEST_ROLLING_GAP_TEXT.format(gap="2021", start=2022, end=2024, n=3)
    assert res["relative_metrics"]["rolling_5"]["gross"] is None
    assert win["standard"]["label"] == ct.BACKTEST_WINDOW_WHOLE_PERIOD_LABEL
    assert win["standard"]["gap_years"] == [2021]
    assert win["standard"]["note"] == "2021 ist kein volles gemeinsames Jahr."
    assert win["standard"]["span_text"] == "2019–2024 (6 Kalenderjahre, davon 5 volle)"
    assert res["annual_table"]["intro_text"] == ct.BACKTEST_ANNUAL_TABLE_GAP_TEXT.format(gap="2021")
    assert [r["year"] for r in res["annual_table"]["rows"]] == years
    control = relative_backtest_payload(
        {"soll": {"rebalanced": {EXACT_KEY: _annual_exact(range(2020, 2025), [1] * 5)}},
         "benchmark": {"rebalanced": {EXACT_KEY: _annual_exact(range(2020, 2025), [0] * 5)}}}, "benchmark")
    assert control["windows"]["rolling_5"]["years"] == 5
    assert control["windows"]["standard"]["label"] == ct.BACKTEST_WINDOW_LABELS["standard"]
    assert control["windows"]["standard"]["note"] is None
    assert control["windows"]["standard"]["span_text"] == "2020–2024 (5 J.)"
    assert control["annual_table"]["intro_text"] == ct.BACKTEST_ANNUAL_TABLE_TEXT


# ── C-H340-03: eine Jahresentscheidung für alle Kanäle ──────────────────────

def _views(full_years):
    from services import backtest_strategy as bt

    start = date(2019, 12, 31)
    dates = [start + timedelta(days=i) for i in range(1, (date(2024, 12, 31) - start).days + 1)]
    samples = [(d, {"liquidity": 1}) for d in dates]
    return bt._build_daily_path_views(10_000_000, {"liquidity": 10_000}, start, samples, 0,
                                      fee_bps_per_year=10, full_years=full_years)


def test_injected_year_list_reaches_every_variant():
    from services.backtest_strategy import EXACT_KEY

    # int4c K1 (C-H333-02): ohne Entscheidung keine Datumsregel -- kein Jahr voll.
    for decision, expected in ((None, []),
                               ([2020, 2021, 2023, 2024], [2020, 2021, 2023, 2024])):
        data = _views(decision)
        for block in (data, data["gross"]):
            for key in ("rebalanced", "no_rebalance"):
                assert [y for y, _r in block[key][EXACT_KEY]["yearly"]] == expected, (decision, key)
                assert block[key]["metrics"]["years_count"] == len(expected)
                assert [p["year"] for p in block[key][EXACT_KEY]["partial"]] == (
                    [2020, 2021, 2022, 2023, 2024] if decision is None else [2022])


def test_injected_year_list_is_the_same_on_both_sides_in_the_backtest(sf, monkeypatch):  # noqa: F811
    """Ein Tageslauf mit injizierter Jahresliste (2022 fehlt): Jahreszeilen,
    Zeitfenster, Teiljahre und Periodenzähler stimmen auf beiden Seiten und in
    allen vier Varianten (netto/brutto × mit/ohne Neugewichtung) überein."""
    from services import backtest_strategy as bt
    from tests.test_w4_2_backtest_relative import BENCH_W

    decided = [2020, 2021, 2023, 2024]
    seen = []

    def decision(year_coverage):  # int4c K1: Entscheidung aus dem Kalender des Laufs
        seen.append(year_coverage)
        return decided

    monkeypatch.setattr(bt, "_daily_full_year_decision", decision)
    mid = _seed_schedule(sf)
    _daily(sf, "CHF", _dense([("2019-12-31", 100_00), ("2021-06-30", 120_00), ("2022-12-30", 110_00),
                              ("2024-12-31", 140_00)]))
    res = _run(sf, mid, resolution="daily", benchmark_weights_bps=dict(BENCH_W))
    assert res["resolution_used"] == "daily" and len(seen) == 1
    for side in ("soll", "benchmark"):
        view = res[side]
        blocks = [view] + ([view["gross"]] if view.get("gross") else [])
        for block in blocks:
            for key in ("rebalanced", "no_rebalance"):
                metrics = block[key]["metrics"]
                assert metrics["years_count"] == 4, (side, key)
    assert res["soll"].get("gross")  # Strategie mit Staffel: netto und brutto
    assert [r["year"] for r in res["annual_table"]["rows"]] == decided
    assert res["windows"]["rolling_5"]["reason_code"] == "BACKTEST_ROLLING_WINDOW_SHORT"  # 4 < 5 volle Jahre
    assert res["windows"]["standard"]["gap_years"] == [2022]
    assert res["period"]["full_calendar_years"] == 4
    assert 2022 in [p["year"] for p in res["partial_years"]]
    # int4c K1: Teiljahre folgen derselben Entscheidung (kein entschiedenes Jahr als Teiljahr).
    assert not {p["year"] for p in res["partial_years"]} & set(decided)


# ── C-H340-07: Benchmark nur vor Gebühren -> Netto «nicht berechnet» ────────

@pytest.mark.parametrize("cost", [100, 0])
def test_fee_table_benchmark_net_is_not_calculated_without_a_fee(cost):
    from services.pdf.base import BacktestData
    from services.pdf.documents.backtest import _fee_table_rows

    path, net = [(2020, 100_000), (2021, 100_000)], [(2020, 100_000), (2021, 99_000)]
    d = BacktestData(mandate_number="M-000001", initial_value_rappen=100_000, strategy_fee_bps=100,
                     benchmark_fee_bps=cost, soll_gross_wealth_path_rappen=path, soll_wealth_path_rappen=net,
                     benchmark_wealth_path_rappen=net if cost else path,
                     benchmark_gross_wealth_path_rappen=path if cost else [])
    row = _fee_table_rows(d, "CHF")[-1]
    if cost:
        assert row[2:5] == ("CHF 1'000", "CHF 990", "CHF 10")
    else:
        assert row == ("Benchmark", ct.BACKTEST_FEE_NOT_CALCULATED_TEXT.format(basis="vor Gebühren"),
                       "CHF 1'000", "—", "—", "—")
        assert "CHF 0" not in row


def test_api_never_offers_a_net_benchmark_value_for_a_gross_index(sf):  # noqa: F811
    """API/App: ohne Benchmark-Gebühr gibt es keinen Brutto-/Netto-Block der
    Vergleichsseite; netto ist als nicht gleichwertig markiert."""
    from tests.test_w4_2_backtest_relative import BENCH_W

    res = _run(sf, _seed_schedule(sf), benchmark_weights_bps=dict(BENCH_W))
    assert not res["benchmark"].get("gross")
    assert res["comparison"]["net_equivalent"] is False
    assert all(row["active_net_bps"] is None for row in res["annual_table"]["rows"])


def test_window_intro_text_matches_the_rule():
    """Standard = ganze Laufzeit, Rollfenster nur lückenlos (kein «seit der letzten Datenlücke»)."""
    assert "seit der letzten Datenlücke" not in ct.BACKTEST_WINDOW_TEXT
    assert "ganze Laufzeit" in ct.BACKTEST_WINDOW_TEXT and "ohne Lücke" in ct.BACKTEST_WINDOW_TEXT


def test_gap_texts_are_whole_sentences():
    assert ct.gap_years_text([2022]) == "2022" and ct.gap_years_text([2019, 2021, 2022]) == "2019, 2021 und 2022"
    assert ct.not_measurable_foot(["tracking ok.", "tracking ok."]) == "«nicht messbar» – Tracking ok."
    assert ":" not in ct.BACKTEST_TE_ZERO_TEXT


def _sentences(text):
    import re

    return [s for s in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if s]


def test_backtest_pdf_with_a_gap_reads_correctly(sf, monkeypatch):  # noqa: F811
    """Koordinator H-340: Lückenfall im Kunden-PDF (extrahierter Text).
    Jahrestabelle nennt die Lücke statt «jedes Kalenderjahr», Zeitraum trennt
    Kalender- und volle Jahre, Fussnoten sind ganze Sätze (höchstens ein
    Doppelpunkt, Satzanfang gross)."""
    from io import BytesIO

    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services import backtest_strategy as bt
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_w4_2_backtest_relative import BENCH_W

    monkeypatch.setattr(bt, "_daily_full_year_decision",
                        lambda year_coverage: [2017, 2018, 2019, 2020, 2021, 2023, 2024])
    mid = _seed_schedule(sf)
    _daily(sf, "CHF", _dense([("2016-12-30", 100_00), ("2019-06-28", 120_00), ("2022-12-30", 110_00),
                              ("2024-12-31", 140_00)]))
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(BENCH_W), resolution="daily")
    pdf = ReportLabRenderer().render_backtest(PDFContext(
        mandate_name="Muster", advisor_name="Ärni", report_date=date(2026, 12, 27), base_currency="CHF",
        mandate_type="Anlageberatung", jurisdiction="CH"), data)
    flat = " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages)
    assert ct.BACKTEST_ANNUAL_TABLE_TEXT not in flat
    assert ct.BACKTEST_ANNUAL_TABLE_GAP_TEXT.format(gap="2022") in flat
    assert "Ganze Laufzeit 2017–2024 (8 Kalenderjahre, davon 7 volle)" in flat
    assert "(8 J.)" not in flat
    assert "2022 ist kein volles gemeinsames Jahr." in flat
    assert "Tracking Error 0:" not in flat and "nicht messbar:" not in flat
    start = flat.index(ct.BACKTEST_WINDOW_TEXT)  # nach dem Abschnittstitel
    block = flat[start:flat.index("Jahresrenditen", start)]
    for sentence in _sentences(block):
        assert sentence.count(":") <= 1, sentence
    foot = block[block.index("2022 ist kein volles"):]
    for sentence in _sentences(foot):
        assert sentence[0].isupper() or sentence[0] in "«0123456789", sentence
