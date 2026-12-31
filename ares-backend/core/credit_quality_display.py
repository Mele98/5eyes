"""Anzeige der Bonitaetsverteilung der Obligationen (H-347 N-P2-4: reine Logik
aus ``services.depot_check`` hierher; reines Blatt, nur Standardbibliothek).

Texte (``core.customer_terms``), Rundung (``largest_remainder_visible``) und
Prozentformat (``format_bps_as_pct``) reicht der Aufrufer im Kontext ``ctx``
herein (eine Quelle je Text, Regel und Format; keine zweite Formel hier):

* Zeilen (C-H333-07, C-H351-01): Zehntelprozent je Gruppe nach groesstem Rest
  mit Sichtbarkeit aus den Rohbetraegen, Summe je Spalte genau 100.0 %. Der
  Text haengt am Rohanteil: ein Betrag > 0, der ungerundet unter 0.05 % liegt,
  heisst «< 0.1 %», ein Teil ab 99.95 % heisst «> 99.9 %».
* Aggregat (C-H351-01 / H-347 N-P2-2): die Quote High Yield + ohne Rating wird
  aus den Rohbetraegen gerundet (1:1:1 -> 66.7 %, nicht 66.6 % aus den Zeilen).
  Weicht sie von der Summe der gezeigten Zeilen ab, steht ein Rundungshinweis.
* Vergleichsgrundlage (H-347 P3-2): beide Betraege mit Rappen
  («CHF 1'000.01 von CHF 10'000.00»), nie gemischt.

``ctx``-Schluessel: ``apportion`` (total, Gewichte, Schluessel -> Einheiten),
``pct_tenths`` (Zehntel -> Text), ``labels``, ``parts``, ``lead``,
``no_value``, ``threshold_text``, ``basis_text``, ``rounding_text``, ``ic``.
"""
from __future__ import annotations

from typing import Any, Mapping

RATING_CLASSES = ("AAA", "AA", "A", "BBB", "BB", "B", "CCC", "NR")
RATING_NOT_RECORDED = "nicht_erfasst"
RATING_KEYS = RATING_CLASSES + (RATING_NOT_RECORDED,)
INVESTMENT_GRADE = ("AAA", "AA", "A", "BBB")
HIGH_YIELD = ("BB", "B", "CCC")
RATING_GROUPS = ("investment_grade", "high_yield", "nr", "nicht_erfasst")
#: Gruppen der Hinweisquote (High Yield und ohne Rating, NR wie nicht erfasst).
RISK_GROUPS = ("high_yield", "nr", "nicht_erfasst")
CREDIT_STATUS_COMPUTED = "berechnet"
TENTHS = 1000


def rounded_tenths(part: int, total: int) -> int:
    """Rohanteil in Zehntelprozent, kaufmaennisch gerundet (exakt, ganzzahlig)."""
    return (2 * TENTHS * int(part) + int(total)) // (2 * int(total))


def share_text(part: int, total: int, ctx: Mapping[str, Any], tenths: int | None = None) -> tuple[str, int]:
    """(Text, sichtbare Zehntel) eines Anteils ``part / total``.

    ``tenths``: Anzeigewert der Tabelle (groesster Rest); ohne Angabe der
    gerundete Rohanteil. Grenzfaelle aus dem Rohanteil: ``0 < part`` und
    gerundet 0 -> «< 0.1 %» (sichtbar 1), ``part < total`` und gerundet 1000
    -> «> 99.9 %» (sichtbar 999)."""
    pct = ctx["pct_tenths"]
    part, total = int(part), int(total)
    rounded = rounded_tenths(part, total)
    if part > 0 and rounded == 0:
        return "< " + pct(1), 1
    if 0 < part < total and rounded == TENTHS:
        return "> " + pct(TENTHS - 1), TENTHS - 1
    shown = rounded if tenths is None else int(tenths)
    return pct(shown), shown


def credit_group_tenths(distribution: Mapping | None, ctx: Mapping[str, Any]) -> dict | None:
    """Gruppenbetraege (Rappen) und Zehntelprozent (Summe 1000) aus
    ``betrag_je_klasse_rappen``; nie aus einzeln gerundeten bp."""
    if not distribution:
        return None
    raw = distribution.get("betrag_je_klasse_rappen") or {}
    group_amounts = {
        "investment_grade": sum(int(raw.get(k) or 0) for k in INVESTMENT_GRADE),
        "high_yield": sum(int(raw.get(k) or 0) for k in HIGH_YIELD),
        "nr": int(raw.get("NR") or 0),
        "nicht_erfasst": int(raw.get(RATING_NOT_RECORDED) or 0),
    }
    return {"amounts": group_amounts, "tenths": ctx["apportion"](TENTHS, group_amounts, RATING_GROUPS)}


def credit_tenths_text(view: Mapping, group: str, ctx: Mapping[str, Any]) -> str:
    """Anzeigewert einer Gruppe (Tabelle und Satz)."""
    return share_text(view["amounts"][group], sum(view["amounts"].values()), ctx, view["tenths"][group])[0]


def credit_quality_view(block: Mapping | None, ctx: Mapping[str, Any]) -> list[dict] | None:
    """Zeilen der Bonitaetstabelle fuer PDF und App (eine Quelle); eine Gruppe
    ohne Betrag heute UND in der Strategie entfaellt (keine Nullkategorie)."""
    if not block or block.get("status") != CREDIT_STATUS_COMPUTED:
        return None
    ist, soll = credit_group_tenths(block.get("ist"), ctx), credit_group_tenths(block.get("soll"), ctx)
    rows = []
    for group in RATING_GROUPS:
        held = ist["amounts"][group] if ist else 0
        planned = soll["amounts"][group] if soll else 0
        if held <= 0 and planned <= 0:
            continue
        rows.append({"gruppe": group, "label": ctx["labels"][group],
                     "heute": credit_tenths_text(ist, group, ctx) if ist else ctx["no_value"],
                     "strategie": credit_tenths_text(soll, group, ctx) if soll else ctx["no_value"]})
    return rows


def credit_quality_sentence(ist: Mapping, ctx: Mapping[str, Any]) -> str:
    view = credit_group_tenths(ist, ctx)
    parts = [ctx["parts"][g].format(v=credit_tenths_text(view, g, ctx))
             for g in RATING_GROUPS if view["amounts"][g] > 0]
    return ctx["lead"] + ", ".join(parts) + "."


def amount_text_cents(currency: str, minor: Any) -> str:
    """Betrag mit Rappen: ``CHF 10'000.00`` (P3-2: beide Seiten gleich genau)."""
    francs, rappen = divmod(max(0, int(minor or 0)), 100)
    grouped = f"{francs:,}".replace(",", "'")
    return f"{currency} {grouped}.{rappen:02d}"


def credit_threshold_hints(ist: Mapping, threshold: str, currency: str, ctx: Mapping[str, Any]) -> list[str]:
    """Hinweise zur ueberschrittenen Schwelle (der Aufrufer prueft die
    Ueberschreitung exakt in Rappen); ``threshold`` = gedruckte Schwelle.

    Quote z aus den Rohbetraegen (High Yield + ohne Rating), nicht aus den
    gerundeten Zeilen. Gleicht die gedruckte Quote der Schwelle, nennt der
    Hinweis die Vergleichsgrundlage mit Rappen. Weicht z von der Summe der
    gezeigten Zeilen ab: Rundungshinweis mit dieser Summe."""
    view = credit_group_tenths(ist, ctx)
    total = sum(view["amounts"].values())
    risk = sum(view["amounts"][g] for g in RISK_GROUPS)
    z_plain, z_visible = share_text(risk, total, ctx)
    z = z_plain
    if z_plain == threshold:
        ccy = str(currency or "CHF").upper()
        z = ctx["basis_text"].format(z=z_plain, part=amount_text_cents(ccy, risk),
                                     total=amount_text_cents(ccy, total))
    hints = [ctx["threshold_text"].format(z=z, x=threshold, ic=ctx["ic"])]
    rows_sum = sum(share_text(view["amounts"][g], total, ctx, view["tenths"][g])[1]
                   for g in RISK_GROUPS if view["amounts"][g] > 0)
    if rows_sum != z_visible:
        hints.append(ctx["rounding_text"].format(z=z_plain, s=ctx["pct_tenths"](rows_sum)))
    return hints
