"""Codex H-333 (27.12.) C-H333-07: Anzeige der Bonitaetsverteilung.

Vorher rundete die PDF-Tabelle jede Zeile einzeln: drei gleich grosse Positionen
AAA/BB/NR -> 33.3 + 33.3 + 33.3 + 0.0 = 99.9 %. Jetzt: Zehntelprozent nach
groesstem Rest aus den Rohbetraegen (Summe 100.0 %), dieselben Werte in Tabelle,
Satz und App; Gruppen ohne Betrag (heute und Strategie) entfallen. Die Hinweis-
schwelle bleibt exakt auf Rappen; gleicht die gedruckte Quote der Schwelle, nennt
der Hinweis die Vergleichsgrundlage. Rechnung (bp, TE) unveraendert.

Orakel: eigene Rechnung mit Fraction (Zehntelprozent, groesster Rest).
"""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

GROUPS = ("investment_grade", "high_yield", "nr", "nicht_erfasst")
LABELS = ("Investment Grade (AAA bis BBB)", "High Yield (BB bis CCC)", "Ohne Rating (NR)", "Kein Rating erfasst")
RATING_GROUP = {"AAA": 0, "AA": 0, "A": 0, "BBB": 0, "BB": 1, "B": 1, "CCC": 1, "NR": 2}


def _oracle_tenths(amounts: list[int]) -> list[int]:
    """Groesster Rest auf 1000 Zehntelprozent (Gleichstand: groesseres Gewicht, dann Reihenfolge)."""
    total = sum(amounts)
    exact = [Fraction(1000 * a, total) for a in amounts]
    out = [int(x) for x in exact]
    order = sorted(range(len(amounts)), key=lambda i: (-(exact[i] - out[i]), -amounts[i], i))
    for i in order[:1000 - sum(out)]:
        out[i] += 1
    return out


def _block(amounts: dict[str, int], ratings: dict[str, str], soll: dict[str, int] | None = None):
    from services.depot_check import _credit_quality_block

    result = {"ist_bewertung_status": "vollstaendig", "total_advisory_wealth_rappen": sum(amounts.values())}
    return _credit_quality_block(result, amounts, soll or {}, ratings, 0)


def _group_amounts(amounts, ratings) -> list[int]:
    out = [0, 0, 0, 0]
    for key, amount in amounts.items():
        out[RATING_GROUP.get(ratings.get(key), 3)] += amount
    return out


def _pct(tenths: int) -> str:
    return f"{tenths // 10}.{tenths % 10} %"


def _shown(amounts: list[int], i: int) -> str:
    """Orakel der Anzeige (Koordinator 28.12., wie #1174): ein Betrag > 0 nie
    «0.0 %» («< 0.1 %»), ein Teil nie «100.0 %» («> 99.9 %»)."""
    tenths = _oracle_tenths(amounts)[i]
    if amounts[i] > 0 and tenths == 0:
        return "< 0.1 %"
    if 0 < amounts[i] < sum(amounts) and tenths == 1000:
        return "> 99.9 %"
    return _pct(tenths)


@pytest.mark.parametrize("scale", [1, 7, 55, 361, 99_999])
def test_three_equal_positions_sum_to_100_percent(scale):
    amounts = {"a": scale, "b": scale, "c": scale}
    ratings = {"a": "AAA", "b": "BB", "c": "NR"}
    block = _block(amounts, ratings)
    groups = _group_amounts(amounts, ratings)
    tenths = _oracle_tenths(groups)
    expected = [(LABELS[i], _pct(tenths[i])) for i in range(4) if groups[i] > 0]
    assert [(r["label"], r["heute"]) for r in block["anzeige"]] == expected
    assert expected == [(LABELS[0], "33.4 %"), (LABELS[1], "33.3 %"), (LABELS[2], "33.3 %")]
    assert sum(Fraction(r["heute"].split()[0]) for r in block["anzeige"]) == 100
    assert block["texte"][0] == ("Bonität der Obligationen (gemäss erfasstem Rating): 33.4 % Investment Grade, "
                                 "33.3 % High Yield, 33.3 % ohne Rating.")
    # Rechnung unveraendert: bp nach groesstem Rest (Summe 10000)
    assert sum(block["ist"]["klassen_bps"].values()) == 10000


@pytest.mark.parametrize("amounts", [
    {"a": 1, "b": 1, "c": 1, "d": 1, "e": 1, "f": 1, "g": 1},
    {"a": 3, "b": 2, "c": 1, "d": 1},
    {"a": 10_000_010, "b": 3, "c": 7},
    {"a": 2, "b": 1},
])
def test_display_columns_always_add_up_and_never_show_empty_groups(amounts):
    ratings = dict(zip(sorted(amounts), ("AA", "B", "NR", "CCC", "A", "BBB", "NR")))
    soll = {key: amount * 2 + 1 for key, amount in amounts.items()}
    block = _block(amounts, ratings, soll)
    groups, planned = _group_amounts(amounts, ratings), _group_amounts(soll, ratings)
    shown = [i for i in range(4) if groups[i] or planned[i]]
    assert [r["label"] for r in block["anzeige"]] == [LABELS[i] for i in shown]
    assert [r["heute"] for r in block["anzeige"]] == [_shown(groups, i) for i in shown]
    assert [r["strategie"] for r in block["anzeige"]] == [_shown(planned, i) for i in shown]
    for column, raw in (("heute", groups), ("strategie", planned)):
        # Summe aus dem groessten Rest bleibt 100.0 %; ein Betrag > 0 heisst nie 0.0 %
        assert sum(_oracle_tenths(raw)) == 1000
        values = [r[column] for r in block["anzeige"]]
        assert all(v != "0.0 %" for v, i in zip(values, shown) if raw[i] > 0), values
        assert all(v != "100.0 %" for v, i in zip(values, shown) if 0 < raw[i] < sum(raw)), values
        if not any(v.startswith(("<", ">")) for v in values):
            assert sum(Fraction(v.split()[0]) for v in values) == 100


def test_tiny_group_reads_below_one_tenth_and_the_rest_never_reads_all():
    """Fall 3 (10'000'010 / 3 / 7 Rappen): High Yield und NR sind > 0, runden aber
    auf 0 Zehntelprozent -> «< 0.1 %»; Investment Grade -> «> 99.9 %»."""
    block = _block({"a": 10_000_010, "b": 3, "c": 7}, {"a": "AA", "b": "B", "c": "NR"})
    assert [(r["gruppe"], r["heute"]) for r in block["anzeige"]] == [
        ("investment_grade", "> 99.9 %"), ("high_yield", "< 0.1 %"), ("nr", "< 0.1 %")]
    assert block["texte"][0] == ("Bonität der Obligationen (gemäss erfasstem Rating): > 99.9 % Investment Grade, "
                                 "< 0.1 % High Yield, < 0.1 % ohne Rating.")


def test_threshold_hint_matches_the_rows_shown():
    """Drei gleich grosse Teile: Tabelle 33.4/33.3/33.3. C-H351-01: die Quote kommt
    aus den Rohbetraegen (2/3 -> 66.7 %), der Rundungshinweis nennt die Summe der
    gezeigten Zeilen HY + NR (66.6 %)."""
    block = _block({"a": 1, "b": 1, "c": 1}, {"a": "AAA", "b": "BB", "c": "NR"})
    assert block["hinweise"][0].startswith("High Yield und Obligationen ohne Rating machen 66.7 % der Obligationen")
    assert block["hinweise"][1] == ("Die Quote 66.7 % ist aus den ungerundeten Beträgen gerechnet; die gerundeten "
                                    "Zeilen High Yield und ohne Rating der Tabelle ergeben zusammen 66.6 %.")


def test_pdf_and_app_show_the_server_rows():
    from services.pdf.components.depotcheck_soll import make_credit_quality_table
    from services.pdf.fonts import register_editorial_fonts
    from tests.test_w4_56_depot_check_channels import _render_app

    register_editorial_fonts()
    block = _block({"a": 1, "b": 1, "c": 1}, {"a": "AAA", "b": "BB", "c": "NR"})
    table = make_credit_quality_table(block)
    from core.customer_terms import CREDIT_NO_STRATEGY_VALUE

    assert CREDIT_NO_STRATEGY_VALUE == "—"
    assert table._cellvalues[1:] == [[LABELS[0], "33.4 %", "—"], [LABELS[1], "33.3 %", "—"],
                                     [LABELS[2], "33.3 %", "—"]]
    texts = _render_app({"bond_credit_quality": block})
    for label, value in ((LABELS[0], "33.4 %"), (LABELS[1], "33.3 %"), (LABELS[2], "33.3 %")):
        assert label in texts and value in texts, texts
    assert LABELS[3] not in texts and "0.0 %" not in texts
    assert texts.count("—") >= 3 and "-" not in texts  # Zeichen vom Server, App schreibt nichts um
    assert block["texte"][0] in texts


def test_stored_block_without_display_reads_unchanged():
    from services.pdf.components.depotcheck_soll import make_credit_quality_table

    old = _block({"a": 1, "b": 1, "c": 1}, {"a": "AAA", "b": "BB", "c": "NR"})
    old.pop("anzeige")
    rows = make_credit_quality_table(old)._cellvalues[1:]
    assert [r[1] for r in rows] == ["33.3 %", "33.3 %", "33.3 %", "0.0 %"]  # wie gespeichert, keine neue Rechnung


@pytest.mark.parametrize("hy_rappen", [9_999, 10_000, 10_001, 10_040, 10_070])
def test_threshold_is_exact_and_names_the_basis_when_the_printed_share_equals_it(hy_rappen):
    block = _block({"a": 100_000 - hy_rappen, "b": hy_rappen}, {"a": "AAA", "b": "BB"})
    exceeded = Fraction(hy_rappen, 100_000) > Fraction(1, 10)
    assert block["schwelle_ueberschritten"] is exceeded
    assert bool(block["hinweise"]) is exceeded
    if exceeded:
        hint = block["hinweise"][0]
        # C-H351-01: Quote aus dem Rohbetrag (half-up), P3-2: beide Betraege mit Rappen.
        printed = int(Fraction(1000 * hy_rappen, 100_000) + Fraction(1, 2))
        if printed == 100:
            francs, rappen = divmod(hy_rappen, 100)
            assert f"machen 10.0 % (CHF {francs}.{rappen:02d} von CHF 1'000.00) der Obligationen" in hint, hint
        else:
            assert f"machen {_pct(printed)} der Obligationen aus (Hinweisschwelle 10.0 %" in hint, hint
