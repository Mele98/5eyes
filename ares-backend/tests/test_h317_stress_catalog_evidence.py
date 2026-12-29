"""H-317: Stresskatalog mit belegten Werten der Backtest-Proxies.

Befund (H-317-stresskatalog-quellenpruefung.md): von 50 Katalogwerten waren 27
abweichend und 7 nicht belegbar (z. B. Alternative 1973 +40 % statt Gold +73 %,
Immobilien 2008 -37 % gegen -47.7 % der deklarierten Reihe, Liquiditaet 2022
+1 % statt -0.24 %); Erholungsdauer 2008 36 statt 60 Monate.
Koordinator-Entscheid 25.12.: Variante A (Proxy-Reihen wie Backtest), Alternative
= Gold ueberall, Liquiditaet 1973 = 0 mit Hinweis, Covid exakt auf die Fenster,
Erholung vom Tief bis Vorkrisenhoch (TR wo belegt, sonst Kursindex mit Hinweis).

Orakel: die Werte sind hier ABGESCHRIEBEN (aus der Belegtabelle, nicht aus dem
Produkt importiert); Portfolio 40/30/10/10/10 in Lokalwaehrung, mit exakten
Bruechen nachgerechnet (Dotcom 2000 per Hand: -5.168 + 3.489 + 2.637 - 0.544
+ 0.25 = +0.634 %).
"""
from __future__ import annotations

from fractions import Fraction

import pytest

from tests.stress_fx_helpers import IDENTITY_FX

B = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
# Szenario -> Phasen (Aktien, Obligationen, Immobilien, Alternative/Gold, Liquiditaet) in bp
BELEG = {
    "dotcom_2000_2002": [(-1292, 1163, 2637, -544, 250), (-1682, 844, 1393, 75, 291), (-1989, 1026, 382, 2557, 95)],
    "global_financial_crisis_2008": [(-4071, 524, -3773, 432, 158), (2999, 593, 2799, 2504, 2)],
    "covid_2020": [(-3178, 66, -3819, 238, -16), (6989, 680, 4884, 2128, -54)],
    "bonds_crash_2022": [(-1814, -1301, -2437, 55, -24)],
    "stagflation_1973_1974": [(-1451, -111, -1552, 7296, 0), (-2448, 435, -2140, 6615, 972)],
}
RECOVERY = {"dotcom_2000_2002": (49, "price"), "global_financial_crisis_2008": (60, "price"),
            "covid_2020": (5, "total_return"), "bonds_crash_2022": (14, "total_return"),
            "stagflation_1973_1974": (59, "price")}
# Belegte Jahresrenditen 2020 (bp) der Reihen: Covid-Phasen muessen sie ergeben.
COVID_YEAR = (1590, 751, -800, 2417, -71)
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# (kumuliert, MDD) in bp, exakt; 2022 liegt genau auf -1356.5.
ORACLE = {
    "dotcom_2000_2002": (Fraction(-360), Fraction(424)),
    "global_financial_crisis_2008": (Fraction(-223), Fraction(1790)),
    "covid_2020": (Fraction(1489), Fraction(1611)),
    "bonds_crash_2022": (Fraction(-13565, 10), Fraction(13565, 10)),
    "stagflation_1973_1974": (Fraction(-342), Fraction(342)),
}


def _by_id():
    from core.stress_catalog import STRESS_CATALOG

    return {sc["id"]: sc for sc in STRESS_CATALOG}


def test_catalog_values_are_the_documented_evidence():
    cat = _by_id()
    assert list(cat) == list(BELEG)
    for sid, phases in BELEG.items():
        entries = cat[sid]["annual_returns_bps"]
        assert [tuple(e[b] for b in B) for e in entries] == phases, sid
        assert (cat[sid]["recovery_months"], cat[sid]["recovery_basis"]) == RECOVERY[sid]


def test_every_cell_names_proxy_source_and_quality():
    from core.stress_catalog import STRESS_CATALOG_CURRENCY, STRESS_CATALOG_PROXY_NAMES

    for sid, sc in _by_id().items():
        for e in sc["annual_returns_bps"]:
            for b in B:
                cell = e["sources"][b]
                assert cell["source"].startswith("H-317 "), (sid, b)
                assert cell["source_quality"] in ("primary", "secondary", "assumption"), (sid, b)
                # Codex C-H333-03: ein nicht belegter Ersatzwert ist nie ein Beleg.
                unproven = "nicht belegbar" in (cell.get("note") or "") or "belegbar" in cell["source"]
                assert (cell["source_quality"] == "assumption") is unproven, (sid, b, cell)
                proxy = cell["proxy"]
                assert proxy["currency"] == STRESS_CATALOG_CURRENCY[b] and proxy["hedged"] is False
                assert proxy["window"], (sid, b)
                if not (b == "bonds" and sid == "stagflation_1973_1974"):
                    assert proxy["name"] == STRESS_CATALOG_PROXY_NAMES[b], (sid, b)
    assert STRESS_CATALOG_PROXY_NAMES["alternatives"] == "Gold"


def test_decisions_gold_liquidity_1973_and_covid_windows():
    cat = _by_id()
    st = cat["stagflation_1973_1974"]["annual_returns_bps"]
    assert (st[0]["alternatives"], st[1]["alternatives"]) == (7296, 6615)
    assert st[0]["sources"]["alternatives"]["source_quality"] == "secondary"
    assert st[0]["liquidity"] == 0 and "nicht belegbar" in st[0]["sources"]["liquidity"]["note"]
    assert st[0]["sources"]["liquidity"]["source_quality"] == "assumption"  # Codex C-H333-03
    assert "Ersatzreihen, US-Daten" in cat["stagflation_1973_1974"]["period"]
    p1, p2 = cat["covid_2020"]["annual_returns_bps"]
    assert -3300 <= p1["equities"] <= -3100  # Crash bis Tiefpunkt ca. -32 %
    for j, b in enumerate(B):
        year = (1 + Fraction(p1[b], 10000)) * (1 + Fraction(p2[b], 10000)) - 1
        assert abs(year * 10000 - COVID_YEAR[j]) <= Fraction(3, 2), b
        if b != "liquidity":
            assert "abgeleitet" in p2["sources"][b]["note"]


@pytest.mark.parametrize("sid", list(ORACLE))
def test_engine_path_matches_oracle(sid):
    from services.backtest_stress import _compute_scenario_path

    out = _compute_scenario_path(_by_id()[sid], W, IDENTITY_FX)
    cum, mdd = ORACLE[sid]
    assert abs(out["cumulative_return_bps"] - cum) <= Fraction(1, 2)
    assert abs(out["max_drawdown_bps"] - mdd) <= Fraction(1, 2)


def test_customer_text_names_gold_and_sources_in_every_channel():
    from services.backtest_stress import stress_currency_context
    from services.optimizer.stress_scenarios import _catalog_meta

    ctx = stress_currency_context("CHF", [])
    note = ctx["source_note"]
    assert "Alternative: Gold als Ersatzreihe" in note
    assert "Sekundärquelle" in note and "Ersatzreihen, US-Daten" in note
    assert "in Monaten vom Tiefpunkt bis zum Wiedererreichen des Vorkrisenhochs" in note  # G5: Kopf «Erholung (Mt.)»
    # D1-8 (H-328 P1-1): Erholungsdauer nie aus dem Kursindex (vorher «Dauer eher länger»).
    assert "nur Kursindex ohne Dividenden belegt – Erholungsdauer nicht berechnet" in note
    assert "Dauer eher länger" not in note
    assert "aus der belegten Jahresrendite 2020 abgeleitet" in note
    assert "nicht belegbar, mit 0 % angesetzt" in note
    # Replay/A-B/Depotcheck/Beratungsbericht zeigen currency_note, das Optimierer-Panel source_note.
    # H-317b: currency_note ist gegliedert; jeder Baustein der Datengrundlage steht darin.
    from core.customer_terms import STRESS_RECOVERY_DEFINITION, _stress_source_parts
    from services.backtest_stress import STRESS_CATALOG_PROXY_NAMES, _SCENARIOS

    parts = _stress_source_parts(_SCENARIOS, STRESS_CATALOG_PROXY_NAMES)
    pieces = [parts["proxies"], parts["secondary"], *parts["scenario_notes"], parts["price_index"],
              STRESS_RECOVERY_DEFINITION]
    assert all(pieces) and len(pieces) == 6
    for piece in pieces:
        assert piece in note and piece in ctx["currency_note"], piece
    assert _catalog_meta("covid_2020")["source_note"] == note
    # keine Index-, Produkt- oder Anbietermarken im Kundentext
    for brand in ("MSCI", "Bloomberg", "Nareit", "FTSE", "Damodaran", "SARON", "URTH", "GLD", "VNQ", "AGG"):
        assert brand not in note


def test_optimizer_panel_renders_source_note():
    from pathlib import Path

    front = Path(__file__).resolve().parents[2] / "ares-desktop/frontend"
    runtime = (front / "goal-review-runtime.js").read_text(encoding="utf-8")
    start = runtime.index("function renderStressTable(")
    assert "aresStressSourceNote(stressEvals)" in runtime[start:runtime.index("\n}\n", start)]
    helper = (front / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert "function aresStressSourceNote(" in helper and "e.source_note" in helper


def test_assumption_is_its_own_class_and_named_in_every_channel():
    """Codex C-H333-03: 50 Zellen = 24 Primaer-, 25 Sekundaerbelege und genau eine
    Annahme (Liquiditaet 1973, 0 %). Kunden- und Beratertext nennen die Annahme
    ausdruecklich; der Ersatzwert und sein Hinweis bleiben."""
    from collections import Counter

    from core.stress_catalog import STRESS_SOURCE_QUALITIES
    from services.backtest_stress import stress_currency_context
    from services.optimizer.stress_scenarios import _catalog_meta

    assert STRESS_SOURCE_QUALITIES == ("primary", "secondary", "assumption")
    quality = Counter()
    assumed = []
    for sid, sc in _by_id().items():
        for e in sc["annual_returns_bps"]:
            for b in B:
                quality[e["sources"][b]["source_quality"]] += 1
                if e["sources"][b]["source_quality"] == "assumption":
                    assumed.append((sid, e["year"], b, e[b]))
    assert quality == {"primary": 24, "secondary": 25, "assumption": 1}
    assert assumed == [("stagflation_1973_1974", 1973, "liquidity", 0)]
    note = stress_currency_context("CHF", [])["source_note"]
    assert "Annahme ohne Beleg: Liquidität 1973 (Ölkrise + Stagflation 1973-1974)." in note
    assert "nicht belegbar, mit 0 % angesetzt" in note
    assert _catalog_meta("stagflation_1973_1974")["source_note"] == note  # Optimierer-Panel (Berater)


def test_catalog_is_versioned_and_bound_analyses_keep_their_catalog():
    """Neuer Katalog = neuer Hash; eine mit dem frueheren Katalog gespeicherte
    Analyse liest ihre gebundenen Szenarien unveraendert und nennt die Aenderung."""
    from core.stress_catalog import STRESS_CATALOG_PRIOR_HASHES, STRESS_CATALOG_VERSION
    from services.backtest_stress import stress_catalog_hash
    from services.depot_check_snapshot import bound_inputs_note

    prior = STRESS_CATALOG_PRIOR_HASHES["H-317/2026-12-25"]
    assert STRESS_CATALOG_VERSION == "H-317/2026-12-27"
    assert stress_catalog_hash() not in STRESS_CATALOG_PRIOR_HASHES.values()
    stored = {"captured_on": "2026-12-25", "cost_disclosure_hash": "c", "benchmark_hash": "b",
              "stress_catalog_hash": prior}
    note = bound_inputs_note({"inputs": stored}, {**stored, "stress_catalog_hash": stress_catalog_hash()})
    assert note.startswith("Stand vom 25.12.2026: Stresskatalog seit dem gespeicherten Depot-Check geaendert.")
    assert bound_inputs_note({"inputs": stored}, stored) is None
