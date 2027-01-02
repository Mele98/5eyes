"""[INT] 3c: Kombination #1148 x #1153 bei Sektoren ohne Daten.

#1148 (H-306 AUD-DC-01) fuehrt Anteile ohne Sektordaten unter dem Schluessel
«nicht zugeordnet»; #1153 (rest2) setzt vor unbekannte Schluessel das Praefix
«nicht zugeordnet: ». Zusammen zeigte das Depot-Check-PDF, die App-Liste und
der Drift-Hinweis «nicht zugeordnet: nicht zugeordnet»."""
from __future__ import annotations


def test_unassigned_key_keeps_its_name():
    from core.customer_terms import (
        SECTOR_UNASSIGNED_KEY,
        sector_display_map,
        sector_label,
        sector_labels,
    )
    from services.product_exposures import UNASSIGNED_EXPOSURE_KEY

    assert SECTOR_UNASSIGNED_KEY == UNASSIGNED_EXPOSURE_KEY
    assert sector_label(UNASSIGNED_EXPOSURE_KEY) == "nicht zugeordnet"
    assert sector_labels({UNASSIGNED_EXPOSURE_KEY: 300, "X": 1}) == {
        "X": "nicht zugeordnet: X", "nicht zugeordnet": "nicht zugeordnet"}
    assert sector_display_map({UNASSIGNED_EXPOSURE_KEY: 300, "Energy": 100}) == {
        "nicht zugeordnet": 300, "Energie": 100}
    # Unbekannte Schluessel behalten das Praefix (#1153-Vertrag).
    assert sector_label("Tech") == "nicht zugeordnet: Tech"


def test_ist_bucket_table_names_the_fixed_reserve_band():
    """#1153 benennt das Punktband (Drift-Tabelle, App); die IST-Tabelle aus
    #1148 «Ihr heutiges Depot» zeigt es ebenso statt «2.6 % - 2.6 %»."""
    from core.band_rule import fixed_band_label
    from tests.test_h306_dc_presentation import _depot_b, _pages

    label = fixed_band_label("liquidity")
    buckets = _depot_b().buckets
    buckets = {k: dict(v) for k, v in buckets.items()}
    buckets["liquidity"]["band_fixed_label"] = label
    pages = _pages(_depot_b(buckets=buckets))
    first = next(p for p in pages if "Ihr heutiges Depot Bewertung" in p)
    assert f"{label} 2.6 %" in first
    assert "2.6 % - 2.6 %" not in first and "2.6 % – 2.6 %" not in first
    assert "60.0 % – 75.0 %" in first  # echte Bandbreite unveraendert (pk69e: Format mit Halbgeviertstrich)
