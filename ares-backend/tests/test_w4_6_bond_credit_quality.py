"""H-314 W4-6: Bonitaetsverteilung der Obligationen aus dem erfassten Rating.

Vertrag (Spezifikation H-314 W4-6):
* Bezug O = Obligationenbetrag des bewerteten IST (Bucket ``bonds``, inkl.
  Fremdtitel); Anteil je Klasse AAA ... CCC, NR, «nicht erfasst» in bp mit
  groesstem Rest (Summe 10000).
* Investment Grade = AAA ... BBB, High Yield = BB ... CCC, ohne Rating = NR +
  nicht erfasst (getrennt). NR ist ein erfasster Wert, «nicht erfasst» ein
  leeres Feld; keines zaehlt zu Investment Grade. Abdeckung = Anteil von O mit
  erfasstem Wert (inkl. NR).
* Keine Obligationen -> «nicht anwendbar» (RATING_NO_BOND_EXPOSURE), nie 0 %.
* IST nicht vollstaendig bewertet -> keine Zahl (STRESS_EXPOSURE_NOT_VALUED).

Orakel (G3) unabhaengig: die erwarteten bp rechnet dieser Test selbst aus den
Betraegen (Bruchrechnung), nicht ueber die Produktfunktion.
"""
from __future__ import annotations

import re

from fractions import Fraction

import pytest

from models.review import Product
from services import depot_check_snapshot as dca
from services import depot_snapshot as ds
from services import depot_check as dc  # Attribute zur Laufzeit: am Basiskopf je Test rot (G1)
from tests.test_depot_snapshot_ist_stress import AS_OF, FX, NOW, _seed, session_factory  # noqa: F401

# Orakel W4-6 §9: O = CHF 400'000, Depot V = CHF 1'000'000.
ORACLE_HOLDINGS = (
    ("rp-eq", "Aktien", "CHF", 6_000_000, 10_000),           # 600'000 Aktien
    ("rp-fa", "Obligationen", "CHF", 3_000_000, 10_000),     # Fonds A 300'000 AA
    ("rp-fb", "Obligationen", "CHF", 500_000, 10_000),       # Fonds B 50'000 BB
    ("rp-ac", "Obligationen", "CHF", 300_000, 10_000),       # Anleihe C 30'000 leer
    ("rp-ad", "Obligationen", "CHF", 200_000, 10_000),       # Anleihe D 20'000 NR
)
ORACLE_RATINGS = {"rp-fa": "AA", "rp-fb": "BB", "rp-ac": None, "rp-ad": "NR"}
ORACLE_AMOUNTS_CHF = {"rp-fa": 300_000, "rp-fb": 50_000, "rp-ac": 30_000, "rp-ad": 20_000}
DEPOT_CHF = 1_000_000


def _set_ratings(s, ratings):
    for pid, rating in ratings.items():
        s.get(Product, f"prod-{pid}").credit_rating = rating
    s.flush()


def _oracle_bps(part_chf: int, whole_chf: int) -> int:
    """Eigene Rechnung: exakter Bruch in bp (alle Orakelwerte sind ganzzahlig)."""
    value = Fraction(part_chf * 10000, whole_chf)
    assert value.denominator == 1, value
    return int(value)


def _analysis(s, mandate):
    snapshot = ds.build_depot_snapshot(s, mandate, as_of=AS_OF, fx_source=FX)
    ds.persist_depot_snapshot(s, snapshot, mandate=mandate, created_by="adv-a", created_at=NOW)
    s.flush()
    return dca.build_depot_check_analysis(s, mandate, snapshot)


@pytest.fixture()
def oracle_block(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s, holdings=ORACLE_HOLDINGS)
        _set_ratings(s, ORACLE_RATINGS)
        analysis = _analysis(s, mandate)
    return analysis["result"]


def test_oracle_distribution_matches_independent_calculation(oracle_block):
    block = oracle_block["bond_credit_quality"]
    o_chf = sum(ORACLE_AMOUNTS_CHF.values())
    assert o_chf == 400_000
    ist = block["ist"]
    assert block["status"] == "berechnet" and block["reason_code"] is None
    assert ist["betrag_rappen"] == o_chf * 100
    expected = {"AA": _oracle_bps(300_000, o_chf), "BB": _oracle_bps(50_000, o_chf),
                "nicht_erfasst": _oracle_bps(30_000, o_chf), "NR": _oracle_bps(20_000, o_chf)}
    assert expected == {"AA": 7500, "BB": 1250, "nicht_erfasst": 750, "NR": 500}
    assert {k: v for k, v in ist["klassen_bps"].items() if v} == expected
    assert sum(ist["klassen_bps"].values()) == 10000
    assert ist["investment_grade_bps"] == 7500
    assert ist["high_yield_bps"] == 1250
    assert ist["ohne_rating_bps"] == 1250 and ist["nr_bps"] == 500 and ist["nicht_erfasst_bps"] == 750
    assert ist["abdeckung_bps"] == _oracle_bps(o_chf - 30_000, o_chf) == 9250
    # Koordinator-Korrektur zu §9: HY 50'000 + NR 20'000 + nicht erfasst 30'000
    # = 100'000 von CHF 1'000'000 = 1000 bp des Depots.
    assert block["high_yield_ohne_rating_depot_bps"] == _oracle_bps(100_000, DEPOT_CHF) == 1000


def test_customer_sentence_and_threshold_hint(oracle_block):
    block = oracle_block["bond_credit_quality"]
    assert block["texte"] == [
        "Bonität der Obligationen (gemäss erfasstem Rating): 75.0 % Investment Grade, "
        "12.5 % High Yield, 5.0 % ohne Rating, für 7.5 % ist kein Rating erfasst.",
        "High Yield bedeutet tiefere Bonität: höhere Zinsen, aber ein höheres Ausfallrisiko.",
        "Bei Fonds ist ein einziges, durchschnittliches Rating erfasst. Einzelne Anlagen im "
        "Fonds können schlechter bewertet sein.",
    ]
    # 25 % > Schwelle 10 % des Obligationenbetrags (Katalogwert, nicht IC-freigegeben).
    assert block["schwelle_bps"] == 1000 and block["schwelle_ueberschritten"] is True
    hint = ("High Yield und Obligationen ohne Rating machen 25.0 % der Obligationen aus "
            "(Hinweisschwelle 10.0 %; Vorlagewerte – noch nicht freigegeben).")
    assert block["hinweise"] == [hint] and hint in oracle_block["warnings"]
    assert block["katalog_version"] == "credit_quality_catalog_v1" and len(block["katalog_hash"]) == 64


def test_rating_column_of_top_positions_comes_from_the_same_field(oracle_block):
    ratings = {row["product_name"]: row.get("credit_rating") for row in oracle_block["top_positions"]}
    assert ratings == {"Fonds rp-eq": None, "Fonds rp-fa": "AA", "Fonds rp-fb": "BB",
                       "Fonds rp-ac": "nicht_erfasst", "Fonds rp-ad": "NR"}


def test_soll_comparison_uses_the_target_amounts(oracle_block):
    soll = oracle_block["bond_credit_quality"]["soll"]
    # _seed: jeder Titel hat den Zielbetrag CHF 100'000 -> vier gleiche Obligationen.
    assert soll["betrag_rappen"] == 4 * 100_000_00
    assert {k: v for k, v in soll["klassen_bps"].items() if v} == {
        "AA": 2500, "BB": 2500, "nicht_erfasst": 2500, "NR": 2500}
    assert soll["investment_grade_bps"] == 2500 and soll["abdeckung_bps"] == 7500


# --- Mutationen §9 ----------------------------------------------------------

def test_mutation_nr_is_never_investment_grade():
    dist = dc._rating_distribution({"a": 100}, {"a": "NR"})
    assert dist["investment_grade_bps"] == 0 and dist["nr_bps"] == 10000
    assert dist["abdeckung_bps"] == 10000  # NR ist ein erfasster Wert


def test_mutation_not_recorded_is_never_normalised_away():
    amounts = {k: v * 100 for k, v in ORACLE_AMOUNTS_CHF.items()}
    dist = dc._rating_distribution(amounts, {"rp-fa": "AA", "rp-fb": "BB", "rp-ad": "NR"})
    # Wegnormiert waere AA = 300/370 = 81.1 %; richtig ist 300/400 = 75 %.
    assert dist["klassen_bps"]["AA"] == 7500 != 8108
    assert dist["nicht_erfasst_bps"] == 750 and dist["abdeckung_bps"] == 9250


def test_mutation_three_thirds_use_largest_remainder():
    dist = dc._rating_distribution({"a": 1, "b": 1, "c": 1}, {"a": "AAA", "b": "BB", "c": "NR"})
    shares = [dist["klassen_bps"][k] for k in ("AAA", "BB", "NR")]
    assert sum(dist["klassen_bps"].values()) == 10000
    assert sorted(shares) == [3333, 3333, 3334]
    groups = (dist["investment_grade_bps"], dist["high_yield_bps"], dist["nr_bps"], dist["nicht_erfasst_bps"])
    assert sum(groups) == 10000


def test_mutation_no_bonds_is_not_applicable_never_zero_percent(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s, holdings=(("rp-eq", "Aktien", "CHF", 6_000_000, 10_000),))
        block = _analysis(s, mandate)["result"]["bond_credit_quality"]
    assert block["status"] == "nicht_anwendbar"
    assert block["reason_code"] == "RATING_NO_BOND_EXPOSURE"
    assert block["ist"] is None and block["soll"] is None
    assert block["texte"] == ["Bonität der Obligationen: nicht anwendbar, das Depot enthält keine Obligationen."]
    assert "0.0 %" not in " ".join(block["texte"])


def test_position_without_product_data_counts_as_not_recorded():
    dist = dc._rating_distribution({"ext:x": 50, "rp": 50}, {"rp": "A"})
    assert dist["klassen_bps"]["nicht_erfasst"] == 5000 and dist["investment_grade_bps"] == 5000


def test_unknown_rating_text_is_not_a_recorded_value(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s, holdings=ORACLE_HOLDINGS)
        _set_ratings(s, {**ORACLE_RATINGS, "rp-fa": " aa "})  # normalisiert -> AA
        block = _analysis(s, mandate)["result"]["bond_credit_quality"]
    assert block["ist"]["klassen_bps"]["AA"] == 7500


def test_derived_ist_has_no_figures(session_factory):
    """Ohne erfassten Bestand ist das IST aus Zielbetraegen abgeleitet: keine Zahl."""
    with session_factory() as s:
        _advisor, mandate = _seed(s, holdings=ORACLE_HOLDINGS)
        _set_ratings(s, ORACLE_RATINGS)
        from models.review import RecommendationHolding, RecommendationPosition

        for row in s.query(RecommendationHolding).all():
            s.delete(row)
        for row in s.query(RecommendationPosition).all():
            row.current_amount_rappen = 0  # kein Bestand: IST faellt auf die Zielbetraege
        s.flush()
        result = dc.compute_depot_check(s, mandate)
    assert result["ist_bewertung_status"] != "vollstaendig"
    block = result["bond_credit_quality"]
    assert block["status"] == "nicht_berechnet" and block["reason_code"] == "STRESS_EXPOSURE_NOT_VALUED"
    assert block["ist"] is None
    assert block["texte"] == ["Bonität der Obligationen: für diesen Depotcheck nicht berechnet "
                              "(das heutige Depot ist nicht vollständig bewertet)."]


def test_stale_soll_hides_the_soll_distribution(oracle_block):
    hidden = dict(oracle_block, soll_ausgeblendet=True)
    block = dc._credit_quality_block(hidden, {"a": 100}, {"a": 100}, {"a": "AA"}, 0)
    assert block["soll"] is None and block["ist"]["klassen_bps"]["AA"] == 10000


def test_rating_values_match_the_product_schema():
    from schemas.review import _CREDIT_RATINGS
    assert dc.RATING_CLASSES == _CREDIT_RATINGS


def _credit(ist_amounts, ratings, soll_amounts=None):
    from services import depot_check as dc

    result = {"ist_bewertung_status": dc.IST_STATUS_COMPLETE, "total_advisory_wealth_rappen": sum(ist_amounts.values())}
    return dc._credit_quality_block(result, ist_amounts, soll_amounts or {}, ratings, 0)


def _cells(block, side="heute"):
    return [(r["gruppe"], r[side]) for r in block["anzeige"]]


def test_credit_sentence_and_table_drop_zero_groups():
    """H-332 (Koordinator 27.12.): keine Nullanteile in Satz und Tabelle (API,
    App, PDF lesen dieselben Texte und Zeilen). Ohne Anteil «ohne Rating» bzw.
    «nicht erfasst» entfaellt der Satzteil ganz."""
    block = _credit({"a": 100_000}, {"a": "AA"}, {"a": 100_000})
    assert block["texte"][0] == "Bonität der Obligationen (gemäss erfasstem Rating): 100.0 % Investment Grade."
    assert [(r["gruppe"], r["heute"], r["strategie"]) for r in block["anzeige"]] == [
        ("investment_grade", "100.0 %", "100.0 %")]
    assert not re.search(r"(?<![\d.])0\.0 %", block["texte"][0]) and "ohne Rating" not in block["texte"][0]
    mixed = _credit({"a": 60_000, "b": 40_000}, {"a": "AA", "b": "BB"}, {"a": 100_000})
    assert mixed["texte"][0].endswith(": 60.0 % Investment Grade, 40.0 % High Yield.")
    assert [(r["gruppe"], r["heute"], r["strategie"]) for r in mixed["anzeige"]] == [
        ("investment_grade", "60.0 %", "100.0 %"), ("high_yield", "40.0 %", "0.0 %")]


def test_credit_tiny_share_reads_below_one_tenth():
    """Grenzfall: Anteil > 0, aber < 0.05 % -> «< 0.1 %», der Rest nie «100.0 %»;
    ohne Strategie steht das Zeichen vom Server."""
    from core.customer_terms import CREDIT_NO_STRATEGY_VALUE

    block = _credit({"a": 9_999_900, "b": 100}, {"a": "AA"})  # b ohne Rating: 0.001 %
    assert block["texte"][0] == ("Bonität der Obligationen (gemäss erfasstem Rating): > 99.9 % Investment Grade, "
                                 "für < 0.1 % ist kein Rating erfasst.")
    assert [(r["gruppe"], r["heute"], r["strategie"]) for r in block["anzeige"]] == [
        ("investment_grade", "> 99.9 %", CREDIT_NO_STRATEGY_VALUE),
        ("nicht_erfasst", "< 0.1 %", CREDIT_NO_STRATEGY_VALUE)]
    tiny = _credit({"a": 10**9, "b": 1}, {"a": "AA", "b": "BB"}, {"a": 10**9})
    assert [(r["gruppe"], r["heute"], r["strategie"]) for r in tiny["anzeige"]] == [
        ("investment_grade", "> 99.9 %", "100.0 %"), ("high_yield", "< 0.1 %", "0.0 %")]


def _tenths(text):
    return int(text.replace(" %", "").replace(".", ""))


@pytest.mark.parametrize("amounts,ratings,expected", [
    # H-342 N-P1-3: drei gleiche Positionen -> 33.4 / 33.3 / 33.3 (Summe 100.0 %)
    ({"a": 100, "b": 100, "c": 100}, {"a": "AA", "b": "BB", "c": "NR"},
     [("investment_grade", "33.4 %"), ("high_yield", "33.3 %"), ("nr", "33.3 %")]),
    ({"a": 7, "b": 7, "c": 7}, {"a": "AAA", "b": "B", "c": "nicht_erfasst"},
     [("investment_grade", "33.4 %"), ("high_yield", "33.3 %"), ("nicht_erfasst", "33.3 %")]),
    # sechs gleiche Positionen auf vier Gruppen: 2/6, 2/6, 1/6, 1/6
    ({k: 1 for k in "abcdef"}, {"a": "AA", "b": "A", "c": "BB", "d": "B", "e": "NR"},
     [("investment_grade", "33.3 %"), ("high_yield", "33.3 %"), ("nr", "16.7 %"), ("nicht_erfasst", "16.7 %")]),
])
def test_credit_display_sums_to_exactly_100(amounts, ratings, expected):
    """Anzeige in Zehntelprozent nach groesstem Rest aus den Rappen (wie #1166
    ``credit_quality_view``): jede Spalte summiert sich auf genau 100.0 %."""
    block = _credit(amounts, ratings, amounts)
    assert _cells(block) == expected and _cells(block, "strategie") == expected
    for side in ("heute", "strategie"):
        assert sum(_tenths(r[side]) for r in block["anzeige"]) == 1000
    assert block["texte"][0].split(": ", 1)[1].startswith(expected[0][1])
    assert sum(block["ist"]["klassen_bps"].values()) == 10000  # Rechnung unveraendert


def test_high_yield_sentence_only_with_high_yield():
    """H-342 P2-6: «High Yield bedeutet …» nur, wenn ein Titel High Yield ist
    (heute oder in der Strategie)."""
    from core.customer_terms import CREDIT_HY_TEXT

    assert CREDIT_HY_TEXT not in _credit({"a": 1, "b": 1}, {"a": "AA", "b": "NR"}, {"a": 1})["texte"]
    assert CREDIT_HY_TEXT in _credit({"a": 1, "b": 1}, {"a": "AA", "b": "BB"})["texte"]
    assert CREDIT_HY_TEXT in _credit({"a": 1}, {"a": "AA", "b": "CCC"}, {"b": 1})["texte"]  # nur Strategie


def test_credit_rows_render_in_pdf_and_app_alike():
    """PDF und App zeigen die Serverzeilen unveraendert, auch das Zeichen ohne
    Strategie (H-342 P2-2: eine Quelle, kein Umschreiben in der App)."""
    from core.customer_terms import CREDIT_NO_STRATEGY_VALUE
    from services.pdf.components.depotcheck_soll import make_credit_quality_table
    from tests.test_w4_56_depot_check_channels import _render_app

    for soll in ({"a": 100_000}, None):
        block = _credit({"a": 60_000, "b": 40_000}, {"a": "AA", "b": "BB"}, soll)
        cells = [[str(c) for c in row] for row in make_credit_quality_table(block)._cellvalues[1:]]
        assert cells == [[r["label"], r["heute"], r["strategie"]] for r in block["anzeige"]]
        app = _render_app({"bond_credit_quality": block})
        start = app.index("Strategie") + 1
        assert app[start:start + 3 * len(block["anzeige"])] == [
            text for r in block["anzeige"] for text in (r["label"], r["heute"], r["strategie"])]
    assert cells[0][2] == CREDIT_NO_STRATEGY_VALUE == "—"
