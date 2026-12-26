"""H-306 Nachaudit (CIO-Sicht): runde Achsenteilstriche in den PDF-Diagrammen.

Befund: Die Y-Achse des Backtest-PDFs teilte ``[min - 5 %, max + 5 %]`` in
fuenf gleiche Teile; beschriftet waren krumme Betraege (EUR 3'851'504,
EUR 5'384'888 ...). Dasselbe im Drawdown-Diagramm (``min - 10 %`` in drei
Teilen). Jetzt: Teilstriche im 1-2-5-Raster, die Achse umschliesst alle Werte
(inkl. Startwert), die x-Achse beginnt beim Startjahr.
"""
from __future__ import annotations

import re

import pytest
from reportlab.graphics.shapes import String

from services.pdf.components.drawdown_chart import make_drawdown_chart
from services.pdf.components.wealth_chart import make_wealth_chart, nice_axis_ticks


def _is_125(step: int) -> bool:
    while step % 10 == 0 and step >= 10:
        step //= 10
    return step in (1, 2, 5)


def _labels(drawing, anchor="end"):
    return [s for s in drawing.contents if isinstance(s, String) and s.textAnchor == anchor]


def _num(text: str) -> int:
    return int(re.sub(r"[^0-9-]", "", text.replace("−", "-")))


@pytest.mark.parametrize("lo,hi", [(385_150_400, 1_151_842_600), (96_843_00, 166_000_00),
                                   (10000, 16290), (99_990_00, 100_010_00), (5, 5)])
def test_nice_axis_ticks_are_round_and_enclose_range(lo, hi):
    ticks = nice_axis_ticks(lo, hi, target=5, min_step=100)
    steps = {b - a for a, b in zip(ticks, ticks[1:])}
    assert len(steps) == 1, ticks
    step = steps.pop()
    assert step >= 100 and _is_125(step), ticks
    assert all(t % step == 0 for t in ticks), ticks
    assert ticks[0] <= lo and ticks[-1] >= hi and 2 <= len(ticks) <= 9, ticks


def test_wealth_chart_y_labels_are_round_amounts_and_axis_starts_at_start():
    path = [(2014, 420_000_000), (2016, 512_345_678), (2020, 700_123_456), (2024, 1_151_842_600)]
    bench = [(2014, 420_000_000), (2024, 980_765_432)]
    d = make_wealth_chart(path, bench, currency="EUR")
    values = [_num(s.text) for s in _labels(d) if s.text.startswith("EUR")]
    assert values == sorted(values) and len(values) >= 3, values
    step = values[1] - values[0]
    assert _is_125(step) and all(v % step == 0 for v in values), values
    assert values[0] <= 4_200_000 and values[-1] >= 11_518_426
    # x-Achse: erstes Jahreslabel = Startjahr des Pfads
    years = [s.text for s in _labels(d, "middle")]
    assert years[0] == "2014", years


def test_wealth_chart_index_basis_labels_round():
    d = make_wealth_chart([(2014, 10000), (2019, 13377), (2024, 16290)], value_basis="index")
    values = [_num(s.text) for s in _labels(d)]
    assert values == [100, 120, 140, 160, 180], values


def test_drawdown_chart_y_labels_are_round_percent():
    dd = [{"year": 2014, "drawdown_bps": 0}, {"year": 2018, "drawdown_bps": -1287},
          {"year": 2024, "drawdown_bps": 0}]
    d = make_drawdown_chart(dd)
    labels = [s.text for s in _labels(d)]
    assert labels == ["-15 %", "-10 %", "-5 %", "0 %"], labels


@pytest.mark.parametrize("which", ["wealth", "drawdown"])
def test_legend_entries_do_not_overlap(which):
    if which == "wealth":
        d = make_wealth_chart([(2019, 10_000_000), (2023, 11_900_000)], [(2019, 10_000_000), (2023, 11_500_000)])
    else:
        d = make_drawdown_chart([{"year": 2019, "drawdown_bps": 0}, {"year": 2023, "drawdown_bps": -600}],
                                [{"year": 2019, "drawdown_bps": 0}, {"year": 2023, "drawdown_bps": -450}])
    legend = [s for s in _labels(d, "start") if s.text in ("SOLL-Strategie", "Benchmark")]
    assert len(legend) == 2
    assert abs(legend[0].y - legend[1].y) >= legend[0].fontSize + 1, [(s.text, s.y) for s in legend]
