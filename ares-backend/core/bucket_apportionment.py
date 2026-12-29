"""Eine Rundungsregel fuer Bucket-Betraege und Bucket-Gewichte (Codex H-301, H301-04/05).

Befunde H-301:

* H301-04: ``_target_bucket_values`` rundete jede Klasse einzeln und gab den
  Rest der letzten Klasse (Liquiditaet). Bei 10'000'003 Rappen und viermal
  25 % erhielt jede Klasse 2'500'001 Rappen, die Liquiditaet **-1 Rappen**;
  eine Klasse mit Ziel null erhielt den Rundungsrest.
* H301-05: ``_weights_from_bucket_values`` rundete jede Klasse einzeln;
  drei gleich grosse Bestaende ergaben 3 x 3'333 = **9'999 bp**.

Regel (Hamilton / groesste Reste), reine Ganzzahlarithmetik:

1. Quote ``total * w_i / W`` (``W`` = Summe der Gewichte) wird abgerundet.
2. Die fehlenden Einheiten ``total - sum(floor)`` (< Anzahl Klassen) gehen
   einzeln an die Klassen mit dem groessten Rest ``total * w_i mod W``.
3. Gleichstand beim Rest: zuerst das groessere Gewicht, dann die feste
   Bucket-Reihenfolge (``BUCKET_FIELDS``). Damit ist das Ergebnis
   unabhaengig von der Reihenfolge der Eingabe-Dicts.

Folgen fuer jede nichtnegative Eingabe: Summe exakt (Rappen bzw. 10'000 bp),
kein negatives Bucket, eine Klasse mit Gewicht null bleibt null, jede Klasse
liegt weniger als eine Einheit neben ihrer exakten Quote.

Bandpruefung: ob ein Bestand ausserhalb seines Bandes liegt, wird mit
ganzzahligen Kreuzprodukten auf den Originalbetraegen entschieden
(``value * 10'000`` gegen ``band_bps * total``), nicht auf gerundeten
Gewichten. Ein durch die Restverteilung zusaetzlicher Basispunkt ist damit
nie ein Bandbruch, und ein knapp ausserhalb liegender Bestand wird nicht
durch Rundung "hineingerundet".
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

BPS_TOTAL = 10_000

BUCKET_APPORTIONMENT_POLICY_ID = "largest_remainder_weight_bucket_order_v1"


def _clean_nonnegative_int(value, *, what: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{what} muss eine Ganzzahl sein, erhalten {value!r}.")
    number = int(value or 0)
    if number != (value or 0):
        raise ValueError(f"{what} muss eine Ganzzahl sein, erhalten {value!r}.")
    if number < 0:
        raise ValueError(f"{what} muss >= 0 sein, erhalten {value!r}.")
    return number


def largest_remainder(total: int, weights: Mapping[str, int], keys: Sequence[str]) -> dict[str, int]:
    """Teilt ``total >= 0`` nach ``weights`` auf die ``keys`` auf (Regel: Modul-Docstring).

    Fehlende Schluessel zaehlen als Gewicht 0. Ist die Gewichtssumme 0, ist
    das Ergebnis lauter Nullen.
    """
    # CI-1 (H-344): Schnellweg fuer reine nichtnegative ``int`` (Monte-Carlo-
    # Heisspfad, Millionen Aufrufe je Lauf). ``_clean_nonnegative_int`` gibt
    # fuer genau diese Eingaben den Wert unveraendert zurueck; alles andere
    # (bool, None, float, negativ) nimmt den bisherigen Weg mit denselben
    # Fehlermeldungen in derselben Reihenfolge (erst ``total``, dann die
    # Gewichte; H-346 B3). Ohne fehlende Einheiten bleibt
    # die Sortierung aus: sie verteilt dann nichts.
    if type(total) is int and total >= 0:
        clean = {key: weights.get(key, 0) for key in keys}
        if all(type(w) is int and w >= 0 for w in clean.values()):
            weight_sum = sum(clean.values())
            if weight_sum <= 0 or total == 0:
                return {key: 0 for key in keys}
            if len(clean) == len(keys):  # Schluessel eindeutig: Index = Position
                result = {}
                ranked = []
                for index, key in enumerate(keys):
                    weight = clean[key]
                    result[key], remainder = divmod(total * weight, weight_sum)
                    ranked.append((-remainder, -weight, index, key))
                missing = total - sum(result.values())
                if missing:
                    # Gleiche Ordnung wie unten (Rest, Gewicht, Position); der
                    # Index ist eindeutig, der Schluessel wird nie verglichen.
                    ranked.sort()
                    for entry in ranked[:missing]:
                        result[entry[3]] += 1
                return result
    total = _clean_nonnegative_int(total, what="Betrag")
    clean = {key: _clean_nonnegative_int(weights.get(key, 0), what=f"Gewicht {key}") for key in keys}
    weight_sum = sum(clean.values())
    if weight_sum <= 0 or total == 0:
        return {key: 0 for key in keys}
    result: dict[str, int] = {}
    remainders: dict[str, int] = {}
    for key in keys:
        result[key], remainders[key] = divmod(total * clean[key], weight_sum)
    missing = total - sum(result.values())
    position = {key: index for index, key in enumerate(keys)}
    order = sorted(keys, key=lambda k: (-remainders[k], -clean[k], position[k]))
    for key in order[:missing]:
        result[key] += 1
    return result


def largest_remainder_visible(total: int, weights: Mapping[str, int], keys: Sequence[str]) -> dict[str, int]:
    """Wie ``largest_remainder``, aber jede Klasse mit Gewicht > 0 erhaelt
    mindestens 1 Einheit (H-342 N-P1-2: ein Anteil > 0 verschwindet nie, und ein
    Teil heisst damit nie «alles»). Die Einheiten dafuer gibt die jeweils
    groesste Klasse ab; die Summe bleibt exakt. Hat ``total`` weniger Einheiten
    als Klassen mit Gewicht > 0, bleibt das Ergebnis von ``largest_remainder``."""
    result = largest_remainder(total, weights, keys)
    positive = [key for key in keys if int(weights.get(key, 0) or 0) > 0]
    if len(positive) > int(total or 0):
        return result
    position = {key: index for index, key in enumerate(keys)}
    for key in positive:
        if result[key] == 0:
            donor = max(positive, key=lambda k: (result[k], -position[k]))
            result[donor] -= 1
            result[key] = 1
    return result


def apportion_rappen(total_rappen: int, weights_bps: Mapping[str, int], keys: Sequence[str]) -> dict[str, int]:
    """Rappen-Betraege je Bucket fuer ein Gewichtsprofil in bp.

    Ein negativer Gesamtbetrag (Defizit) wird betragsmaessig aufgeteilt und
    mit Vorzeichen zurueckgegeben; die Summe bleibt exakt.
    """
    total = int(total_rappen or 0)
    if total < 0:
        return {key: -amount for key, amount in largest_remainder(-total, weights_bps, keys).items()}
    return largest_remainder(total, weights_bps, keys)


def apportion_weights_bps(values_rappen: Mapping[str, int], keys: Sequence[str]) -> dict[str, int]:
    """Gewichte in bp (Summe exakt 10'000) aus Bestaenden; negative Bestaende zaehlen 0."""
    clean = {key: max(0, int(values_rappen.get(key, 0) or 0)) for key in keys}
    if sum(clean.values()) <= 0:
        return {key: 0 for key in keys}
    return largest_remainder(BPS_TOTAL, clean, keys)


def outside_band(value_rappen: int, total_rappen: int, min_bps: int, max_bps: int) -> bool:
    """Liegt der Bestand ausserhalb ``[min_bps, max_bps]`` des Totals? (Kreuzprodukt)

    ``value`` und ``total`` wie fuer die Gewichte: negative Werte zaehlen 0.
    Ohne positives Total ist jedes Gewicht 0 (wie bisher).
    """
    if type(value_rappen) is int and type(total_rappen) is int and type(min_bps) is int and type(max_bps) is int:
        # CI-1 (H-344): Schnellweg fuer reine ``int`` -- dieselbe Rechnung ohne
        # die Umwandlungen, die fuer ``int`` nichts aendern.
        value = value_rappen if value_rappen > 0 else 0
        total = total_rappen if total_rappen > 0 else 0
        scaled = value * BPS_TOTAL
        if total <= 0:
            scaled, total = 0, 1
        return scaled < min_bps * total or scaled > max_bps * total
    value = max(0, int(value_rappen or 0))
    total = max(0, int(total_rappen or 0))
    scaled = value * BPS_TOTAL
    if total <= 0:
        scaled, total = 0, 1
    return scaled < int(min_bps) * total or scaled > int(max_bps) * total


__all__ = [
    "BPS_TOTAL",
    "BUCKET_APPORTIONMENT_POLICY_ID",
    "apportion_rappen",
    "apportion_weights_bps",
    "largest_remainder",
    "largest_remainder_visible",
    "outside_band",
]
