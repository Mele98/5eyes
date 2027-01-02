"""Sprint U-39 (2026-06-06): Tests fuer die neuen depot_check-Helper-Funktionen.

Verifiziert dass die Extraktion (init_result_dict + load_positions +
aggregate_warnings) identisches Verhalten wie der Original-Inline-Block
liefert.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from services.depot_check import (
    _DRIFT_WARNING_THRESHOLD_BPS,
    _HHI_COUNTRY_WARNING_THRESHOLD,
    _HHI_SECTOR_WARNING_THRESHOLD,
    _HHI_TOP_POSITIONS_WARNING_THRESHOLD,
    _ILLIQUID_WARNING_THRESHOLD_BPS,
    _aggregate_warnings,
    _bucket_from_position_type,
    _bucket_key_from_product,
    _init_result_dict,
)


# ---------------------------------------------------------------------------
# Kontrollrunde 2026-09-20: _bucket_from_position_type -- alle 7 DB-CHECK-
# permittierten WealthPosition.position_type-Werte muessen explizit gemappt
# sein (ares_schema.sql:542-544: 'Depot','Liquidität',
# 'Immobilien','Vorsorge','Alternative','Hypothek','Custom'). Vorher fielen
# 'Liquidität' (mit Umlaut) UND 'Custom' beide still auf denselben Fallback
# -- fuer 'Liquidität' zufaellig richtig, fuer 'Custom' (von der DB explizit
# erlaubt, vom Frontend wie 'Alternative' behandelt) fachlich falsch: eine
# echte Alternative-Risikoposition verschwand unsichtbar in "Liquiditaet".
# ---------------------------------------------------------------------------

def test_bucket_from_position_type_covers_all_schema_permitted_values():
    # ist1 (H-378 C-H378-03): Depot und Vorsorge tragen ihre Anlageklasse in der
    # erfassten Aufteilung, nicht im Typ -- ohne Aufteilung unbekannt (None),
    # vorher Depot = 100 % Aktien (Persona A 84.9 % statt 46.70 % Aktien).
    from services.depot_check import wealth_position_split_bps
    unsplit = {f"alloc_{k}_bps": None for k in ("equities", "bonds", "real_estate", "alternatives", "liquidity")}
    assert wealth_position_split_bps(SimpleNamespace(position_type="Depot", **unsplit)) is None
    assert wealth_position_split_bps(SimpleNamespace(position_type="Vorsorge", **unsplit)) is None
    assert _bucket_from_position_type("Liquidität") == "liquidity"
    assert _bucket_from_position_type("Immobilien") == "real_estate"
    assert _bucket_from_position_type("Alternative") == "alternatives"
    assert _bucket_from_position_type("Custom") == "alternatives"
    # 'Hypothek' erreicht diese Funktion nie live (assignment='Verbindlichkeit'
    # wird in _load_positions vorher ausgefiltert), aber falls doch: sollte
    # nicht in "liquidity" verschwinden.
    assert _bucket_from_position_type("Hypothek") != "liquidity"


def test_bucket_from_position_type_custom_was_previously_misclassified_as_liquidity():
    """Regression-Lock: 'Custom' darf NICHT mehr 'liquidity' ergeben."""
    assert _bucket_from_position_type("Custom") == "alternatives"


def test_bucket_from_position_type_unknown_value_falls_back_to_alternatives_not_liquidity():
    """Ein unklassifizierbarer Wert soll als Risiko sichtbar bleiben (wie
    beim Product-Pfad _bucket_key_from_product), nicht in 'liquidity'
    verschwinden."""
    assert _bucket_from_position_type("Voellig Unbekannt") == "alternatives"
    assert _bucket_from_position_type(None) == "alternatives"


def test_bucket_fallback_consistent_between_product_and_position_type_paths():
    """Beide Fallback-Pfade (Product-Klassifikation vs. WealthPosition-
    Klassifikation) muessen fuer einen unbekannten Wert dasselbe konservative
    Bucket liefern -- keine Asymmetrie mehr zwischen den beiden Pfaden."""
    unmapped = SimpleNamespace(
        asset_class="Voellig Unbekannt", product_type="", sub_asset_class="",
        product_name="",
    )
    assert _bucket_key_from_product(unmapped) == "alternatives"
    assert _bucket_from_position_type("Voellig Unbekannt") == "alternatives"


# ---------------------------------------------------------------------------
# Konstanten — Magic-Number-Entfernung
# ---------------------------------------------------------------------------

def test_warning_thresholds_match_original_magic_numbers():
    """Schwellen muessen mit den Original-Magic-Numbers uebereinstimmen.

    Kontrollrunde 2026-09-20: _HHI_COUNTRY_WARNING_THRESHOLD 5000 -> 2500,
    an die PDF-Compliance-Ampel angeglichen (services/advisory_report.py::
    _check_diversifikation, "rot" bereits ab HHI>2500) -- war vorher
    inkonsistent (Live-Screen "alles ok" bei einer Konzentration, die das
    PDF bereits als "rot" auswies)."""
    assert _HHI_COUNTRY_WARNING_THRESHOLD == 2500
    assert _HHI_SECTOR_WARNING_THRESHOLD == 2500
    assert _HHI_TOP_POSITIONS_WARNING_THRESHOLD == 1500
    assert _ILLIQUID_WARNING_THRESHOLD_BPS == 3000
    assert _DRIFT_WARNING_THRESHOLD_BPS == 1500


# ---------------------------------------------------------------------------
# _init_result_dict
# ---------------------------------------------------------------------------

def test_init_result_dict_has_all_top_level_keys():
    mandate = SimpleNamespace(id="m-test-39")
    result = _init_result_dict(mandate)
    expected_keys = {
        "mandate_id",
        "total_advisory_wealth_rappen",
        # Kontrollrunde 2026-09-20: True wenn die TargetAllocation unter
        # einem aelteren, nicht mehr aktuellen Risikoprofil erstellt wurde.
        "target_allocation_stale",
        "target_allocation_inputs_stale",
        # H-310 «bfs»: typisierte Ursache der Input-Veraltung (Tafelgrund)
        "target_allocation_inputs_stale_cause",
        # STALE-ALLOCATION-HIDE-TARGETS-001
        "soll_ausgeblendet",
        "buckets",
        "country_exposure_bps",
        "sector_exposure_bps",
        "currency_exposure_bps",
        "currency_exposure_source_bps",  # PO-06
        "soll_country_exposure_bps",
        "soll_sector_exposure_bps",
        "soll_currency_exposure_bps",
        "country_exposure_drift_bps",
        "sector_exposure_drift_bps",
        "currency_exposure_drift_bps",
        "concentration_hhi",
        "top_positions",
        "fund_characteristics",
        "liquidity_profile",
        "warnings",
        # H-306 AUD-DC-01: Abdeckung je Dimension, Sektoren der Aktienquote
        "country_exposure_coverage_bps",
        "sector_exposure_coverage_bps",
        "currency_exposure_coverage_bps",
        # C-H333-09: ungerundete Abdeckung (Zaehler/Nenner) je Dimension
        "exposure_zuordnung",
        "equity_share_bps",
        "equity_sector_exposure_bps",
        "soll_equity_sector_exposure_bps",
        # H-306 AUD-DC-09: Status der IST-Bewertung, bewerteter Teilbestand
        "ist_bewertung_status",
        "bewerteter_teilbestand_rappen",
        # ist1 (H-378 C-H378-05): Herkunft des IST, Wert nur der Depotpositionen
        "ist_quelle",
        "depotwert_erfasst_rappen",
        # H-306 AUD-DC-03: Vermoegensbasis (eine Definition je Etikett)
        "vermoegensbasis",
        # [INT] 3c (CIO 24.12.): sichtbare Ueberleitung der Vermoegensgroessen
        "vermoegensbasis_ueberleitung",
        # H-306 AUD-DC-05: Umschlagsbasis; AUD-DC-09: Hinweis bei Teilbewertung
        "umschlagsbasis",
        "ist_bewertung_hinweis",
        # H-310b A2: HHI konservativ + nur zugeordnet + Abdeckung je Dimension
        "concentration_hhi_zugeordnet",
        "concentration_hhi_abdeckung_bps",
        # H-314 W4-6 / W4-5: Bonitaet der Obligationen, Tracking Error ex ante
        "bond_credit_quality",
        "tracking_error_exante",
        # H-318b P2-2/P1-6: Anzeige der IST-Tabelle (Summe 100.0 %) und
        # Punktband-Hinweise in CHF (App und PDF aus einer Quelle)
        "ist_anzeige",
        "band_hinweise",
        # H-318b (A318b2): Ziel/Band des Depotchecks auf den Depotwert (eigene Felder)
        "depot_basis",
        # H-314 W4-1: hypothetische Szenarien H1-H6
        "hypothetical_stress",
    }
    assert expected_keys == set(result.keys())


def test_init_result_dict_mandate_id_string_coerced():
    mandate = SimpleNamespace(id="m-test-39")
    assert _init_result_dict(mandate)["mandate_id"] == "m-test-39"


def test_init_result_dict_none_mandate_id_yields_empty_string():
    mandate = SimpleNamespace(id=None)
    assert _init_result_dict(mandate)["mandate_id"] == ""


def test_init_result_dict_warnings_starts_empty():
    mandate = SimpleNamespace(id="x")
    result = _init_result_dict(mandate)
    assert result["warnings"] == []


def test_init_result_dict_concentration_hhi_subkeys():
    mandate = SimpleNamespace(id="x")
    result = _init_result_dict(mandate)
    assert set(result["concentration_hhi"].keys()) == {
        "country", "sector", "currency", "top_positions",
    }


# ---------------------------------------------------------------------------
# _aggregate_warnings
# ---------------------------------------------------------------------------

def _empty_result() -> dict:
    return _init_result_dict(SimpleNamespace(id="m-x"))


def test_no_warnings_when_no_thresholds_breached():
    result = _empty_result()
    _aggregate_warnings(result)
    assert result["warnings"] == []


def test_country_hhi_above_threshold_yields_warning():
    result = _empty_result()
    result["concentration_hhi"]["country"] = 5500
    _aggregate_warnings(result)
    assert any("Länder-Konzentration" in w for w in result["warnings"])


def test_country_hhi_below_threshold_no_warning():
    result = _empty_result()
    result["concentration_hhi"]["country"] = _HHI_COUNTRY_WARNING_THRESHOLD
    _aggregate_warnings(result)
    assert not any("Länder-Konzentration" in w for w in result["warnings"])


def test_sector_hhi_above_threshold_yields_warning():
    result = _empty_result()
    result["concentration_hhi"]["sector"] = 3000
    _aggregate_warnings(result)
    assert any("Sektor-Konzentration" in w for w in result["warnings"])


def test_top_positions_hhi_yields_warning_with_top_3_share():
    result = _empty_result()
    result["concentration_hhi"]["top_positions"] = 2000
    result["top_positions"] = [
        {"weight_bps": 3000},
        {"weight_bps": 2000},
        {"weight_bps": 1000},
        {"weight_bps": 500},
    ]
    _aggregate_warnings(result)
    msg = next(w for w in result["warnings"] if "Top-3-Positionen" in w)
    # 3000+2000+1000 = 6000bps = 60%
    assert "60.0%" in msg


def test_illiquid_above_threshold_yields_warning():
    result = _empty_result()
    result["liquidity_profile"]["illiquid_bps"] = 3500
    _aggregate_warnings(result)
    assert any("Illiquider Anteil" in w for w in result["warnings"])


def test_bucket_out_of_band_yields_warning():
    result = _empty_result()
    result["buckets"] = {
        "equities": {
            "label": "Aktien",
            "in_band": False,
            "ist_bps": 6500,
            "band_min_bps": 4000,
            "band_max_bps": 5500,
        },
    }
    _aggregate_warnings(result)
    msg = next(w for w in result["warnings"] if "Aktien" in w)
    assert "ausserhalb Toleranzband" in msg or "außerhalb Toleranzband" in msg


def test_country_drift_above_threshold_yields_warning():
    result = _empty_result()
    result["country_exposure_drift_bps"] = {"CH": 2000, "US": -500}
    _aggregate_warnings(result)
    msg = next(w for w in result["warnings"] if "Land-Drift" in w)
    assert "CH" in msg
    assert "Überhang" in msg


def test_currency_drift_negative_yields_unterhang_warning():
    result = _empty_result()
    result["currency_exposure_drift_bps"] = {"USD": -2000}
    _aggregate_warnings(result)
    msg = next(w for w in result["warnings"] if "Währung-Drift" in w)
    assert "Unterhang" in msg


def test_drift_below_threshold_no_warning():
    result = _empty_result()
    result["country_exposure_drift_bps"] = {"CH": 1000}  # < 1500 Schwelle
    _aggregate_warnings(result)
    assert not any("Drift" in w for w in result["warnings"])
