"""[INT] Runde 3c: #1148 (Depot-Check-Darstellung) x #1149 (Depot-Check-Rechnung).

#1149 liefert neue Felder, die #1148 noch nicht kannte:
- ``ist_bewertung_status == "unvollstaendig"`` (AUD-DC-09): Titel nicht bewertbar,
  ``ist_bps``/Total ``None``, Kundenhinweis ``ist_bewertung_hinweis``. Die App
  zeigte dort IST «0.0 %» und Drift -- ein fiktives IST (AUD-DC-08).
- ``vermoegensbasis.investierbares_vermoegen_rappen`` (AUD-DC-03): die definierte
  Basis der Zielbetraege. Das PDF rechnete sie aus der Summe der Zielbetraege.
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_h306_dc_presentation import _app_data, _base, _pages, _render_app  # noqa: E402

HINT = "Ein Titel ist nicht bewertbar – Anteile des Depots sind nicht ausgewiesen."


def _partial(**kw):
    buckets = {"equities": {"label": "Aktien", "ist_bps": None, "soll_bps": 7468, "drift_bps": None,
                            "band_min_bps": 6000, "band_max_bps": 7500, "in_band": None}}
    return _app_data(buckets=buckets, ist_bewertung_status="unvollstaendig", total_advisory_wealth_rappen=None,
                     **kw)


def test_app_partially_valued_depot_shows_the_hint_and_no_ist():
    out = _render_app(_partial(ist_bewertung_hinweis=HINT))
    drift = out["dc-bucket-drift"]
    assert HINT in drift
    cells = drift.split("</th></tr></thead>")[1].split("</td>")
    assert "—" in cells[1] and "0.0" not in cells[1]  # IST-Spalte leer, keine Ersatznull
    assert "Fonds" not in out["dc-top-positions"] and out["dc-fc-hhi"] == "—"
    assert out["dc-country-hhi"] == "HHI —"


def test_app_partially_valued_depot_without_hint_uses_the_generic_notice():
    out = _render_app(_partial())
    assert "IST nicht verfügbar" in out["dc-bucket-drift"]


def test_app_fully_valued_depot_still_shows_ist():
    out = _render_app(_app_data(ist_bewertung_status="vollstaendig"))
    assert "IST nicht verfügbar" not in out["dc-bucket-drift"] and "Fonds" in out["dc-top-positions"]


def test_pdf_target_basis_is_the_defined_investable_wealth():
    subs = [{"asset_class": "equities", "sub_asset_class": "Aktien Schweiz", "weight_bps": 3360,
             "amount_rappen": 69_006_000, "products": 1},
            {"asset_class": "bonds", "sub_asset_class": "Obligationen CHF", "weight_bps": 6640,
             "amount_rappen": 136_294_000, "products": 1}]
    flat = " ".join(_pages(_base(sub_allocations=subs, target_basis_rappen=205_313_896)))
    assert "Basis der Zielbeträge: investierbares Vermögen CHF 2'053'139" in flat
    # Gegenprobe: ohne Feld (aeltere Analyse) die Summe der Zielbetraege.
    flat_old = " ".join(_pages(_base(sub_allocations=subs)))
    assert "Basis der Zielbeträge: investierbares Vermögen CHF 2'053'000" in flat_old


def test_pdf_builder_binds_the_1149_fields():
    src = (BACKEND_ROOT / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'or dc.get("ist_bewertung_status") == "unvollstaendig"' in src
    assert 'target_basis_rappen=(dc.get("vermoegensbasis") or {}).get("investierbares_vermoegen_rappen")' in src
