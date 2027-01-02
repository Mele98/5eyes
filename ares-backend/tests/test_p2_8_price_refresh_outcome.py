"""P2-8 (H-282/H-284): Marktdaten-Refresh meldete Erfolg trotz 5 Fehlern.

Befund am Code: ``refresh_prices_for_mandate``/``refresh_all_prices`` lieferten
nur Zaehler; ``refreshLivePricesForMandate`` zeigte immer einen gruenen
Erfolgshinweis («…, 5 Fehler»), die Administration («Preise aktualisieren»)
zeigte das Ergebnis immer in Erfolgsfarbe.

Soll: Teilausfall = ``partial`` mit Anzahl und betroffenen Instrumenten,
Totalausfall = ``error``; die Oberflaeche zeigt Warnung bzw. Fehler.
"""
from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_refresh_prices_for_mandate import (  # noqa: F401 -- Fixture
    _now,
    _seed_mandate_with_two_products,
    session_factory,
)

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _point(product, price=10000):
    from tests.market_data_fake_support import confirmed_point

    return confirmed_point(product, price_date=datetime.date.today().isoformat(), price_rappen=price,
                           currency="USD", source="mock")


def _mandate_refresh(session_factory, ok_ids):
    from price_updater import refresh_prices_for_mandate

    mid, ids = _seed_mandate_with_two_products(session_factory)
    pa, pb = ids[0], ids[1]
    chosen = {"a": pa, "b": pb}

    def fake_fetch(products):
        by_id = {p.id: p for p in products}
        points = {chosen[k]: _point(by_id[chosen[k]]) for k in ok_ids}
        failures = {p.id: {"lookup_symbol": "SYM_" + p.product_name[:4].upper(), "lookup_mode": "isin",
                           "error": "Kein Kurs beim Anbieter"} for p in products if p.id not in points}
        return points, failures

    with patch("price_updater.fetch_latest_prices_batch", side_effect=fake_fetch):
        with session_factory() as s:
            return refresh_prices_for_mandate(s, mid)


def test_mandate_refresh_all_ok_is_ok(session_factory):
    summary = _mandate_refresh(session_factory, ["a", "b"])
    assert summary["status"] == "ok"
    assert summary["problem_count"] == 0 and summary["affected_instruments"] == []
    assert summary["message"] == "Kurse aktualisiert: 2 Produkte geprüft, 2 aktualisiert, 0 unverändert."


def test_mandate_refresh_partial_failure_is_partial_with_count_and_instruments(session_factory):
    summary = _mandate_refresh(session_factory, ["a"])
    assert summary["status"] == "partial"
    assert summary["problem_count"] == 1
    assert [a["product_name"] for a in summary["affected_instruments"]] == ["Test Bond ETF"]
    assert summary["message"] == ("Kurse nur teilweise aktualisiert: 1 von 2 Produkten ohne aktuellen Kurs "
                                  "(Test Bond ETF (SYM_TEST)); 1 aktualisiert, 0 unverändert.")


def test_mandate_refresh_full_failure_is_error(session_factory):
    summary = _mandate_refresh(session_factory, [])
    assert summary["status"] == "error"
    assert summary["problem_count"] == 2
    assert summary["message"].startswith("Kursaktualisierung fehlgeschlagen: kein Produkt hat einen aktuellen Kurs")
    assert "2 von 2 betroffen" in summary["message"]


def test_mandate_refresh_without_run_is_empty_not_success(session_factory):
    from price_updater import refresh_prices_for_mandate

    with session_factory() as s:
        summary = refresh_prices_for_mandate(s, str(uuid.uuid4()))
    assert summary["status"] == "empty"
    assert "Recommendation-Run" in summary["message"]


def test_admin_refresh_with_five_errors_is_partial(session_factory):
    """Der gemeldete Fall: 5 Fehler bei einem Gesamt-Refresh."""
    from models.review import Product
    from price_updater import refresh_all_prices

    now = _now()
    with session_factory() as s:
        for i in range(7):
            s.add(Product(id=f"p{i}", isin=f"IE00TEST000{i}", product_name=f"Fonds {i}", product_type="ETF",
                          asset_class="Aktien", currency="USD", is_active=1, created_at=now, updated_at=now))
        s.commit()

    def fake_fetch(products):
        ok = {p.id for p in products[:2]}
        return ({p.id: _point(p) for p in products[:2]},
                {p.id: {"lookup_symbol": None, "lookup_mode": "isin", "error": "Kein Kurs beim Anbieter"}
                 for p in products if p.id not in ok})

    with patch("price_updater.fetch_latest_prices_batch", side_effect=fake_fetch), \
            patch("price_updater.get_market_data_setup_status", return_value={}):
        with session_factory() as s:
            summary = refresh_all_prices(s)
    assert summary["failed"] == 5
    assert summary["status"] == "partial"
    assert summary["problem_count"] == 5
    assert len(summary["affected_instruments"]) == 5
    assert summary["message"].startswith("Kurse nur teilweise aktualisiert: 5 von 7 Produkten ohne aktuellen Kurs")
    assert "und 0 weitere" not in summary["message"]
    assert summary["message"].count("Fonds ") == 5


def test_admin_refresh_lists_at_most_five_names_then_more():
    from price_updater import apply_refresh_outcome

    failures = [{"product_id": f"p{i}", "product_name": f"F{i}", "error": "x"} for i in range(8)]
    out = apply_refresh_outcome({"processed": 10, "inserted": 2, "failed": 8, "failures": failures})
    assert out["status"] == "partial"
    assert "F0, F1, F2, F3, F4 und 3 weitere" in out["message"]
    assert len(out["affected_instruments"]) == 8


_NODE = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function extract(header) {
  const start = src.indexOf(header);
  if (start < 0) throw new Error('nicht gefunden: ' + header);
  const end = src.indexOf('\n}\n', start);
  return src.slice(start, end + 2);
}
const shown = [];
global.window = global;
window.showAppSuccess = (m, o) => shown.push(['success', m, o.title]);
window.showAppWarn = (m, o) => shown.push(['warn', m, o.title]);
window.showAppError = (m, o) => shown.push(['error', m, o.title]);
global.document = {getElementById: (id) => id === 'admin-result' ? adminBox : null};
const adminBox = {style: {}, textContent: ''};
global.getActiveMandateId = () => 'm1';
global.isDemoMandateId = () => false;
global.refreshPortfolioFromStoredState = async () => true;
global.updateStrategyStatus = () => {};
global.adminRefreshMarketStatus = async () => {};
global.parseApiError = (e, f) => f;
let next = null;
global.API = {post: async () => next};
eval(extract('async function refreshLivePricesForMandate('));
eval(extract('function formatAdminPriceRefresh('));
eval(extract('function showAdminResult('));
eval(extract('async function adminRefreshPricesNow('));
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const admin = [];
  for (const c of cases) {
    next = c; await refreshLivePricesForMandate();
    next = c; await adminRefreshPricesNow();
    admin.push([adminBox.style.color, adminBox.textContent.split('\n')[0]]);
  }
  process.stdout.write(JSON.stringify({shown, admin}));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_ui_reports_partial_as_warning_and_full_failure_as_error():
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    cases = [
        {"status": "ok", "message": "Kurse aktualisiert: 2 Produkte geprüft, 2 aktualisiert, 0 unverändert."},
        {"status": "partial", "message": "Kurse nur teilweise aktualisiert: 5 von 7 Produkten ohne aktuellen Kurs (…)."},
        {"status": "error", "message": "Kursaktualisierung fehlgeschlagen: kein Produkt hat einen aktuellen Kurs."},
    ]
    proc = subprocess.run(["node", "-e", _NODE, str(FRONT / "ares-main-12.js")], input=json.dumps(cases),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["shown"] == [
        ["success", "Live-Preise: " + cases[0]["message"], "Marktdaten"],
        ["warn", "Live-Preise: " + cases[1]["message"], "Marktdaten unvollständig"],
        ["error", "Live-Preise: " + cases[2]["message"], "Marktdaten unvollständig"],
    ]
    assert out["admin"] == [
        ["var(--n6)", cases[0]["message"]],
        ["var(--neg)", cases[1]["message"]],
        ["var(--neg)", cases[2]["message"]],
    ]
