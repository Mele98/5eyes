"""H-292 BT-17: kein erfundenes Startkapital.

Befund: Ohne ermittelbares Beratungsvermoegen rechnete der Backtest mit
100'000, der Hinweis nannte fest «CHF 100'000» (auch bei EUR-Mandaten, das
PDF zeigte dann «EUR 100'000»). Jetzt: indexierte Darstellung (Start = 100),
``value_basis = "index"``, kein Betrag und keine Waehrung im Hinweis.
"""
from __future__ import annotations


from models.allocation import TargetAllocation
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401


def _drop_snapshot(SF, mid):
    with SF() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        ta.advisory_wealth_at_generation_rappen = 0
        s.commit()


def test_missing_advisory_wealth_is_indexed_not_invented(sf):
    mid = _mandate(sf, base_currency="EUR")
    _drop_snapshot(sf, mid)
    for y in range(2015, 2020):
        _annual(sf, y, {de: 300 for de in DE}, currency="EUR")
    res = _run(sf, mid)
    assert res["value_basis"] == "index"
    assert res["initial_value_rappen"] == 100_00
    assert res["soll"]["rebalanced"]["wealth_path_rappen"][0][1] == 100_00
    assert not any("100'000" in w or "CHF" in w for w in res["warnings"])
    assert any("indexiert" in w for w in res["warnings"])


def test_known_advisory_wealth_stays_amount(sf):
    mid = _mandate(sf)
    _annual(sf, 2020, {de: 300 for de in DE}, currency="CHF")
    res = _run(sf, mid)
    assert res["value_basis"] == "amount"
    assert res["initial_value_rappen"] == 100_000_00
