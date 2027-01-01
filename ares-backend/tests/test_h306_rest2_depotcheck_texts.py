"""H-306 rest2 Punkte 2-5 (Depotcheck/Kundentexte), CIO-Massstab.

2. Liquiditaets-Punktband (fixe Zielreserve, z. B. 2.64 % - 2.64 %): benannt als
   «fixe Liquiditätsreserve». H-310b (Koordinator 24.12., 5-bp-Toleranz
   REJECTED): geprueft wird der Reservebetrag in CHF (+/- CHF 1), nicht die
   gerundete Quote.
3. Fremdmarke der Sektorklassifikation nie in Produkt-/Kundentexten.
4. Kein «10 %»-Default der Kapitalbezugssteuer mehr behauptet (H301-01).
5. Sektornamen der Produktdaten deutsch, unbekannte Schluessel sichtbar.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.test_depot_check import (  # noqa: F401
    _make_mandate,
    _make_product,
    _make_rec_position,
    _make_rec_run,
    _make_target_allocation,
    _make_user,
    session_factory,
)

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent


# ---------------------------------------------------------------------------
# Punkt 2: Punktband / fixe Liquiditaetsreserve
# ---------------------------------------------------------------------------


def test_fixed_band_rule():
    from core.band_rule import in_band, in_band_measured, is_fixed_band

    assert is_fixed_band(264, 264) and not is_fixed_band(0, 0) and not is_fixed_band(200, 300)
    # H-310b: keine bp-Toleranz mehr; mit Betrag entscheidet der Betrag.
    assert in_band_measured(264, 264, 264) is True
    assert in_band_measured(260, 264, 264) is False and in_band_measured(269, 264, 264) is False
    assert in_band_measured(258, 264, 264) is False and in_band_measured(750, 264, 264) is False
    assert in_band_measured(263, 264, 264, current_rappen=26_400_00, reserve_rappen=26_400_00) is True
    assert in_band_measured(264, 264, 264, current_rappen=26_300_00, reserve_rappen=26_400_00) is False
    # Normale Baender und 0/0 unveraendert (KN3-B Nachtrag 2).
    for args in ((5, 0, 0), (0, 0, 0), (999, 1000, 2500), (2600, 1000, 2500), (None, 0, 100)):
        assert in_band_measured(*args) == in_band(*args)


def _depot_with_fixed_liquidity(s, liquidity_ist_rappen: int):
    _make_user(s)
    mandate = _make_mandate(s)
    run = _make_rec_run(s, mandate_id=mandate.id, client_id=mandate.client_id)
    s.flush()
    eq = _make_product(s, asset_class="Aktien", sub_asset_class="Aktien Schweiz",
                       country_exposure_json=json.dumps({"CH": 10000}))
    liq = _make_product(s, asset_class="Liquidität", sub_asset_class="Geldmarktfonds",
                        country_exposure_json=json.dumps({"CH": 10000}))
    s.flush()
    # Zielbetraege der Strategie: 97.36 % / 2.64 % von CHF 1 Mio (Reserve CHF 26'400).
    _make_rec_position(s, run_id=run.id, product_id=eq.id,
                       current_amount_rappen=1_000_000_00 - liquidity_ist_rappen,
                       target_amount_rappen=973_600_00, target_weight_bps=9736)
    _make_rec_position(s, run_id=run.id, product_id=liq.id, current_amount_rappen=liquidity_ist_rappen,
                       target_amount_rappen=26_400_00, target_weight_bps=264)
    ta = _make_target_allocation(s, mandate_id=mandate.id, equities_bps=9736, bonds_bps=0,
                                 real_estate_bps=0, alternatives_bps=0, liquidity_bps=264)
    ta.band_liquidity_min_bps = 264
    ta.band_liquidity_max_bps = 264
    s.commit()
    return mandate


def test_depot_check_fixed_reserve_is_checked_as_amount_and_named(session_factory):  # noqa: F811
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        exact = compute_depot_check(s, _depot_with_fixed_liquidity(s, 26_400_00))
    liq = exact["buckets"]["liquidity"]
    assert liq["band_min_bps"] == liq["band_max_bps"] == 264
    assert liq["band_fixed_reserve_rappen"] == 26_400_00
    assert liq["in_band"] is True
    assert liq["band_fixed_label"] == "fixe Liquiditätsreserve"
    assert exact["buckets"]["equities"]["band_fixed_label"] is None
    assert not any(w.startswith("Liquidität") for w in exact["warnings"])


def test_depot_check_fixed_reserve_rounded_quote_is_not_in_band(session_factory):  # noqa: F811
    """26'300 = 2.63 %: frueher «Rundung, im Band»; der Betrag weicht CHF 100 ab."""
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        result = compute_depot_check(s, _depot_with_fixed_liquidity(s, 26_300_00))
    liq = result["buckets"]["liquidity"]
    assert liq["ist_bps"] == 263 and liq["in_band"] is False
    (warning,) = [w for w in result["warnings"] if w.startswith("Liquidität")]
    assert "gehalten CHF 26'300" in warning and "verlangt CHF 26'400" in warning


def test_depot_check_fixed_reserve_real_deviation_stays_outside(session_factory):  # noqa: F811
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        result = compute_depot_check(s, _depot_with_fixed_liquidity(s, 75_000_00))
    liq = result["buckets"]["liquidity"]
    assert liq["in_band"] is False
    (warning,) = [w for w in result["warnings"] if w.startswith("Liquidität")]
    assert "fixen Liquiditätsreserve" in warning and "2.6%-2.6%" not in warning
    assert "gehalten CHF 75'000" in warning and "verlangt CHF 26'400" in warning


def test_pdf_drift_table_names_fixed_reserve():
    from services.pdf.components.drift_table import make_drift_table

    buckets = {"liquidity": {"label": "Liquidität", "ist_bps": 750, "soll_bps": 264, "drift_bps": 486,
                             "band_min_bps": 264, "band_max_bps": 264, "in_band": False,
                             "band_fixed_label": "fixe Liquiditätsreserve"}}
    table = make_drift_table(buckets)
    texts = " ".join(str(getattr(c, "text", c)) for row in table._cellvalues for c in row)
    assert "fixe Liquiditätsreserve 2.6 %" in texts
    assert "2.6 % – 2.6 %" not in texts


def test_app_renders_fixed_band_label():
    js = (REPO / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    # pk69h (A1182e P2-4): der Bandwert kommt aus der einen Bandregel (bandIstTexts).
    assert "b.band_fixed_label ? escapeHtml(b.band_fixed_label) + ' ' + escapeHtml(bt.min)" in js
    assert "AresRounding.bandIstTexts(" in js


# ---------------------------------------------------------------------------
# Punkt 3: keine Fremdmarke der Sektorklassifikation in Produkt-/Kundentexten
# ---------------------------------------------------------------------------
_BRAND = re.compile(r"GICS")
_SCAN_ROOTS = (
    (BACKEND, ("*.py",)),
    (REPO / "ares-desktop" / "frontend", ("*.js", "*.html", "*.ts", "*.tsx")),
)
_SKIP_PARTS = {"node_modules", "tests", "dist", "vendor", "__pycache__", "alembic"}


def _product_files():
    for root, patterns in _SCAN_ROOTS:
        for pattern in patterns:
            for path in root.rglob(pattern):
                if _SKIP_PARTS & set(path.relative_to(REPO).parts):
                    continue
                yield path


def test_no_sector_classification_brand_in_product_code():
    hits = [f"{p.relative_to(REPO)}:{i}" for p in _product_files()
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
            if _BRAND.search(line)]
    assert hits == [], hits


def test_esg_fossil_text_is_neutral():
    text = (BACKEND / "services" / "portfolio_engine_payload.py").read_text(encoding="utf-8")
    assert "(Sektor «Energie» gemäss gepflegter Sektor-Aufschlüsselung)" in text


# ---------------------------------------------------------------------------
# Punkt 4: kein 10-%-Default der Kapitalbezugssteuer behauptet
# ---------------------------------------------------------------------------


def test_no_ten_percent_lumpsum_tax_default_claimed():
    pattern = re.compile(r"Default 10 ?%|defensive[rn]? Default 10|10 ?% (fuer|für) 3a", re.IGNORECASE)
    hits = []
    for p in _product_files():
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pattern.search(line) and "Vorher (bis 2026-12-22)" not in line:
                hits.append(f"{p.relative_to(REPO)}:{i}: {line.strip()}")
    assert hits == [], hits


# ---------------------------------------------------------------------------
# Punkt 5: deutsche Sektornamen, unbekannte sichtbar
# ---------------------------------------------------------------------------


def test_sector_labels_german_and_unknown_visible():
    from core.customer_terms import sector_display_map, sector_label, sector_labels
    from services.product_exposures import _SECTOR_PROXIES_BY_SUB_CLASS

    assert sector_label("Information Technology") == "Informationstechnologie"
    assert sector_label("Health Care") == "Gesundheitswesen"
    assert sector_label("Tech") == "nicht zugeordnet: Tech"
    # Jeder Schluessel der Standard-Proxys hat einen deutschen Namen.
    keys = {k for row in _SECTOR_PROXIES_BY_SUB_CLASS.values() for k in row}
    assert not [k for k in keys if sector_label(k).startswith("nicht zugeordnet")]
    assert sector_labels({"Energy": 1}, {"X": 2}) == {"Energy": "Energie", "X": "nicht zugeordnet: X"}
    assert sector_display_map({"Energy": 100, "Utilities": 50}) == {"Energie": 100, "Versorger": 50}


def test_advisory_report_section_uses_german_sector_labels():
    from services.advisory_report import _build_branchen

    out = _build_branchen({"sector_exposure_bps": {"Information Technology": 6000, "Tech": 4000},
                                   "soll_sector_exposure_bps": {"Information Technology": 5000}})
    labels = [it["label"] for it in out["items"]]
    assert "Informationstechnologie" in labels and "Information Technology" not in labels
    assert not any(re.fullmatch(r"[A-Z][a-z]+( [A-Z][a-z]+)+", label) for label in labels), labels


def test_depot_check_payload_and_drift_warning_use_german_labels(session_factory):  # noqa: F811
    from services.depot_check import compute_depot_check
    from services.depot_check_snapshot import public_depot_check_payload

    with session_factory() as s:
        _make_user(s)
        mandate = _make_mandate(s)
        run = _make_rec_run(s, mandate_id=mandate.id, client_id=mandate.client_id)
        s.flush()
        tech = _make_product(s, sub_asset_class="Aktien Global",
                             sector_exposure_json=json.dumps({"Information Technology": 10000}),
                             country_exposure_json=json.dumps({"US": 10000}))
        other = _make_product(s, sub_asset_class="Aktien Global",
                              sector_exposure_json=json.dumps({"Weltraum": 10000}),
                              country_exposure_json=json.dumps({"US": 10000}))
        s.flush()
        _make_rec_position(s, run_id=run.id, product_id=tech.id,
                           current_amount_rappen=800_000_00, target_amount_rappen=200_000_00)
        _make_rec_position(s, run_id=run.id, product_id=other.id,
                           current_amount_rappen=200_000_00, target_amount_rappen=800_000_00)
        s.commit()
        result = compute_depot_check(s, mandate)
    drift = [w for w in result["warnings"] if w.startswith("Sektor-Drift")]
    assert any("'Informationstechnologie'" in w for w in drift), drift
    assert any("'nicht zugeordnet: Weltraum'" in w for w in drift), drift
    assert not any("Information Technology" in w for w in drift)
    payload = public_depot_check_payload({"result": result, **{k: None for k in _identity_keys()}})
    assert payload["sector_labels"]["Information Technology"] == "Informationstechnologie"
    assert payload["sector_labels"]["Weltraum"] == "nicht zugeordnet: Weltraum"
    # Daten bleiben (englische Schluessel in den Expositionen).
    assert "Information Technology" in payload["sector_exposure_bps"]


def _identity_keys():
    from services.depot_check_snapshot import _IDENTITY_KEYS

    return _IDENTITY_KEYS


def test_depotcheck_pdf_sector_bars_use_german_labels():
    import inspect

    import services.pdf.documents.depotcheck as doc

    assert "make_exposure_bars(sector_display_map(data.soll_sector_exposure_bps))" in inspect.getsource(doc)


def test_app_sector_list_uses_backend_labels():
    js = (REPO / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    # [INT] 3c: kombiniert mit #1148/#1149 (dcNoIst: ``d`` ist {} ohne
    # bewertbaren Bestand, dcRenderExposureList faengt fehlende Werte ab).
    assert "dcRenderExposureList('dc-sector-list', d.sector_exposure_bps, data.sector_labels);" in js
    assert "escapeHtml((labels && labels[kv[0]]) || kv[0])" in js


@pytest.mark.parametrize("path", ["services/advisory_report.py"])
def test_sector_order_keys_all_mapped(path):
    from core.customer_terms import SECTOR_DISPLAY_LABELS
    from services.advisory_report import _SECTOR_ORDER

    assert set(_SECTOR_ORDER) <= set(SECTOR_DISPLAY_LABELS)
