"""PK-36 Ende-zu-Ende mit der echten oeffentlichen Fondsreihe (D1-6-Fixture):
Import ueber die Schnittstelle mit Vier-Augen-Freigabe, dann Lesen fuer den
Backtest. Orakel (Codex H-356 «Paket 7»): 42'532'044 / 47'666'681 =
-10.7719624951 %, Reinvestition am 10.08.2022 (0.68 zu 66.49)."""
from __future__ import annotations

import json
from datetime import date
from fractions import Fraction

from models.nav_history import FundNavImportBatch, FundNavSeries
from services.fund_nav_series import read_fund_series
from tests.test_d1_6_nav_import import (  # noqa: F401 - Fixtures
    _client,
    body,
    env,
    fixture_rows,
    import_ok,
)


def test_imported_public_fund_series_is_read_bound_and_reinvested_on_ex_day(env):  # noqa: F811
    call, factory = env
    rows, _data = fixture_rows()
    import_ok(call, body(rows))
    with factory() as db:
        series = db.query(FundNavSeries).filter(FundNavSeries.product_id == "p-a").one()
        batch = db.query(FundNavImportBatch).filter(FundNavImportBatch.series_id == series.id).one()
        snap = read_fund_series(db, "t-a", ["p-a"])["p-a"]
        # Fremde Firma mit derselben ISIN (p-b): nie gelesen.
        assert read_fund_series(db, "t-b", ["p-a"]) == {}
        assert read_fund_series(db, "t-a", ["p-b"]) == {}
    assert snap.total_return is True and snap.return_basis == "PR" and snap.distributions_complete is True
    levels = snap.levels()
    assert levels[date(2023, 1, 12)] == Fraction(42_532_044, 47_666_681)
    assert f"{float(levels[date(2023, 1, 12)] - 1) * 100:.10f}" == "-10.7719624951"
    assert levels[date(2022, 8, 10)] / levels[date(2022, 8, 9)] == (Fraction("66.49") + Fraction("0.68")) / Fraction("67.36")
    # Gebundene Fassung = gespeicherter Zustand nach der Freigabe.
    binding = snap.binding()
    assert binding["version"] == series.version == 1
    assert binding["state_sha256"] == series.state_sha256 == batch.series_state_after
    assert binding["approved_at"] == batch.decided_at and binding["point_count"] == 217
    assert snap.year_end_day(2022) == date(2022, 12, 30)  # SIX: 31.12.2022 ist Samstag
    # Wissensstand vor der Freigabe: keine Fassung.
    with factory() as db:
        before = read_fund_series(db, "t-a", ["p-a"], known_at="2000-01-01T00:00:00.000Z")["p-a"]
    assert before.cause == "version_unavailable"
    assert json.loads(batch.payload)["distributions_complete"] is True
