"""w41b (Codex C-H351-01, H-347 N-P2-2/N-P2-4/P3-2): Bonitaets-Aggregat.

* Die Hinweisquote High Yield + ohne Rating kommt aus den Rohbetraegen (1:1:1 ->
  66.7 %), nicht aus der Summe gerundeter Zeilen (66.6 %).
* Die Zeilen nutzen den groessten Rest mit Sichtbarkeit; weicht die Quote von
  der Summe der gezeigten Zeilen ab, steht ein Rundungshinweis mit dieser Summe.
* Schwelle exakt in Rappen (9'999 / 10'000 / 10'001 von 100'000), Teil knapp
  unter 100 % heisst «> 99.9 %», Vergleichsgrundlage immer mit Rappen.
* Die Anzeigeschicht liegt in ``core`` (rein), ``depot_check`` waechst nicht.

Orakel: eigene Rechnung mit Fraction (groesster Rest, Sichtbarkeit, half-up).
"""
from __future__ import annotations

import ast
import itertools
from fractions import Fraction
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
GROUPS = ("investment_grade", "high_yield", "nr", "nicht_erfasst")
RATING = {"investment_grade": "AA", "high_yield": "BB", "nr": "NR", "nicht_erfasst": "nicht_erfasst"}
RISK = ("high_yield", "nr", "nicht_erfasst")


def _block(amounts: dict[str, int]):
    from services.depot_check import IST_STATUS_COMPLETE, _credit_quality_block

    pos = {g: a for g, a in amounts.items() if a}
    result = {"ist_bewertung_status": IST_STATUS_COMPLETE, "total_advisory_wealth_rappen": 10 * sum(pos.values())}
    return _credit_quality_block(result, pos, pos, {g: RATING[g] for g in pos}, 0)


def _oracle_rows(amounts: dict[str, int]) -> dict[str, int]:
    """Groesster Rest (Rest, dann Betrag, dann Reihenfolge) mit Sichtbarkeit:
    jede Gruppe > 0 hat mindestens 1 Zehntel, abgegeben von der groessten."""
    total = sum(amounts.values())
    exact = {g: Fraction(1000 * amounts.get(g, 0), total) for g in GROUPS}
    out = {g: int(exact[g]) for g in GROUPS}
    order = sorted(GROUPS, key=lambda g: (-(exact[g] - out[g]), -amounts.get(g, 0), GROUPS.index(g)))
    for g in order[:1000 - sum(out.values())]:
        out[g] += 1
    for g in GROUPS:
        if amounts.get(g, 0) > 0 and out[g] == 0:
            donor = max((k for k in GROUPS if amounts.get(k, 0) > 0), key=lambda k: (out[k], -GROUPS.index(k)))
            out[donor] -= 1
            out[g] = 1
    return out


def _oracle_share(part: int, total: int) -> tuple[str, int]:
    r = int(Fraction(1000 * part, total) + Fraction(1, 2))
    if part > 0 and r == 0:
        return "< 0.1 %", 1
    if 0 < part < total and r == 1000:
        return "> 99.9 %", 999
    return f"{r // 10}.{r % 10} %", r


def test_three_thirds_aggregate_from_raw_amounts_with_rounding_hint():
    block = _block({"investment_grade": 1, "high_yield": 1, "nr": 1})
    assert [r["heute"] for r in block["anzeige"]] == ["33.4 %", "33.3 %", "33.3 %"]
    assert len(block["hinweise"]) == 2
    assert block["hinweise"][0].startswith("High Yield und Obligationen ohne Rating machen 66.7 % der")
    assert block["hinweise"][1] == ("Die Quote 66.7 % ist aus den ungerundeten Beträgen gerechnet; die gerundeten "
                                    "Zeilen High Yield und ohne Rating der Tabelle ergeben zusammen 66.6 %.")


@pytest.mark.parametrize("risk", [9_999, 10_000, 10_001])
def test_threshold_exact_in_rappen_with_split_risk_groups(risk):
    """9'999 / 10'000 / 10'001 von 100'000 (Schwelle 10 %): nur 10'001 ueberschreitet;
    die gedruckte Quote 10.0 % nennt die Grundlage mit Rappen auf beiden Seiten."""
    hy, nr = risk // 2, risk - risk // 2
    block = _block({"investment_grade": 100_000 - risk, "high_yield": hy, "nr": nr})
    exceeded = Fraction(risk, 100_000) > Fraction(1, 10)
    assert block["schwelle_ueberschritten"] is exceeded
    if not exceeded:
        assert block["hinweise"] == []
        return
    francs, rappen = divmod(risk, 100)
    assert f"machen 10.0 % (CHF {francs}.{rappen:02d} von CHF 1'000.00) der Obligationen" in block["hinweise"][0]
    rows = _oracle_rows({"investment_grade": 100_000 - risk, "high_yield": hy, "nr": nr})
    shown = rows["high_yield"] + rows["nr"]
    assert (len(block["hinweise"]) == 2) is (shown != 100)


@pytest.mark.parametrize("amounts,z", [
    ({"investment_grade": 1, "high_yield": 99_999}, "> 99.9 %"),
    ({"investment_grade": 1, "high_yield": 50_000, "nr": 49_999}, "> 99.9 %"),
    ({"investment_grade": 49, "high_yield": 99_951}, "> 99.9 %"),
    ({"investment_grade": 50, "high_yield": 99_950}, "> 99.9 %"),  # 99.95 % half-up = 100.0, aber ein Teil
    ({"investment_grade": 51, "high_yield": 99_949}, "99.9 %"),
])
def test_part_just_below_100_percent_never_reads_all(amounts, z):
    """Teil knapp unter 100 %: «> 99.9 %», nie «100.0 %»."""
    block = _block(amounts)
    hint = block["hinweise"][0]
    total = sum(amounts.values())
    assert _oracle_share(sum(amounts.get(g, 0) for g in RISK), total)[0] == z
    assert f"machen {z} der Obligationen" in hint, hint
    assert "100.0 %" not in hint


def test_aggregate_matches_the_fraction_oracle_on_a_grid():
    """Alle Kombinationen kleiner Betraege: Quote = half-up des Rohanteils, Zeilen =
    groesster Rest mit Sichtbarkeit, Rundungshinweis genau bei Abweichung."""
    values = (0, 1, 2, 3, 7, 1000, 99_999)
    for combo in itertools.product(values, repeat=4):
        amounts = dict(zip(GROUPS, combo))
        total = sum(combo)
        risk = sum(amounts[g] for g in RISK)
        if total == 0 or risk * 10 <= total:
            continue
        block = _block(amounts)
        rows = _oracle_rows(amounts)
        text, visible = _oracle_share(risk, total)
        assert f"machen {text} der Obligationen" in block["hinweise"][0], (combo, block["hinweise"])
        shown = sum(_oracle_share(amounts[g], total)[1] if _oracle_share(amounts[g], total)[0][0] in "<>"
                    else rows[g] for g in RISK if amounts[g] > 0)
        assert (len(block["hinweise"]) == 2) is (shown != visible), (combo, block["hinweise"])
        assert sum(rows.values()) == 1000
        heute = {r["gruppe"]: r["heute"] for r in block["anzeige"]}
        for g in GROUPS:
            if amounts[g]:
                share = _oracle_share(amounts[g], total)
                want = share[0] if share[0][0] in "<>" else f"{rows[g] // 10}.{rows[g] % 10} %"
                assert heute[g] == want, (combo, g, heute)


def test_display_layer_is_pure_core_and_depot_check_does_not_grow():
    """H-347 N-P2-4: Anzeigeschicht ohne Datenbank/Dienste in core; depot_check
    darf nicht wachsen (Stand vor w41b: 3192 Zeilen)."""
    tree = ast.parse((BACKEND / "core" / "credit_quality_display.py").read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert all(m == "__future__" or m == "typing" or m.startswith("core") for m in imported), imported
    lines = (BACKEND / "services" / "depot_check.py").read_text(encoding="utf-8").count("\n")
    assert lines < 3192, lines
    src = (BACKEND / "services" / "depot_check.py").read_text(encoding="utf-8")
    # Die Anzeige-Logik steht nur im Blatt (depot_check reicht den Kontext herein).
    for marker in ('"investment_grade": sum(int(raw.get(k)', "CREDIT_QUALITY_PARTS[g]", "CREDIT_THRESHOLD_BASIS_TEXT.format"):
        assert marker not in src, marker
