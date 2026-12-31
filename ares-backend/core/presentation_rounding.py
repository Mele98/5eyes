"""G7 -- gemeinsamer Rundungsformatter fuer Kundenevidenz (App + PDF).

Vertrag (Policy ``ares-rounding/1``), identisch umgesetzt in

* ``ares-backend/core/presentation_rounding.py``  (dieses Modul: PDF/Backend)
* ``ares-desktop/frontend/presentation-rounding.js``   (Classic-App, Standalone-Modul)
* ``ares-desktop/frontend/reporting/src/lib/presentationRounding.ts`` (React)

und gekoppelt ueber EINEN Golden-Vektor
``ares-backend/core/presentation_rounding_golden.json``, den die Python-,
Classic- und React-Tests lesen (Abweichung = roter Test).
``services.presentation_rounding`` ist der Vertragsname (Codex-Reproducer) und
re-exportiert dieses Modul.

Reines Stdlib-Blattmodul (Architektur-Ratsche, FAN_OUT_EXEMPT_LEAVES): nur
``json``/``typing``; exakte Dezimalarithmetik ueber Python-Ganzzahlen
(Vorzeichen, Koeffizient, Exponent) -- dieselbe Darstellung wie die
BigInt-Implementierung der beiden JS-Kanaele.

Regeln
------
1. Rechenwerte bleiben Integer-bps bzw. Integer-Minor-Units. Gerundet wird
   nur hier, an der Praesentationsgrenze. Dieses Modul liest Werte, es
   aendert keine Fachwerte, Schwellen, Restriktionen oder Persistenz.
2. Rundung: exakte Dezimalarithmetik, ``ROUND_HALF_UP`` symmetrisch
   (Gleichstand vom Nullpunkt weg): ``+12.25 -> +12.3`` und ``-12.25 -> -12.3``.
   Kein Float-``format``/``round`` (Banker's Rounding), kein ``toFixed``.
   Gleitkomma-Eingaben werden ueber ihre kuerzeste Round-trip-Darstellung
   (Python ``repr`` = JS ``String(n)``) gelesen, nie ueber die Binaerexpansion
   -- so ergibt ``12.35`` immer ``12.4`` (``toFixed``/``format`` lieferten 12.3).
3. Ein auf null gerundeter Wert traegt kein Vorzeichen (``-4 bps -> 0.0 %``).
4. Tausendertrennung: gerades Apostroph U+0027 (``1'250'000``), Dezimalpunkt.
5. "Keine Angabe" (None/leer/NaN/inf) -> ``NO_VALUE`` (U+2014); null ist ein
   Wert (``0.0 %``, ``CHF 0``). Beides wird nie vermischt.
6. Prozent: ``<zahl><sep>%``; Geld: ``<WAEHRUNG> <zahl>`` mit explizitem
   Minor-Unit-Exponenten (CHF/USD/EUR 2, JPY 0); signiert: ``+CHF 12``.
7. Typografie ist eine verlustfreie Glyphenschicht ueber derselben Zahl:
   ``plain`` (PDF): Minus ``-``, Leerzeichen vor ``%`` U+0020;
   ``screen`` (App): Minus U+2212, geschuetztes Leerzeichen U+00A0 vor ``%``
   (CIO-Entscheid AA-UX-FORMAT-001). Ziffern sind in beiden identisch.
8. Summenerhaltung (Largest Remainder / Hamilton): Anteile einer Gruppe
   werden gemeinsam apportioniert: floor auf Anzeigeeinheiten, die fehlenden
   Einheiten (Ziel = Half-up-Rundung der Gruppensumme bzw. vorgegebenes
   Ziel) gehen an die groessten Nachkommareste; Gleichstand in der
   uebergebenen kanonischen Reihenfolge (Anlageklassen
   ``equities, bonds, real_estate, alternatives, liquidity``; Unterklassen
   nach Name, Codepoint-Ordnung). Volle Allokation (10000 bps) -> exakt
   ``100.0 %``. Unterklassen (plus ggf. Rest "ohne Unterklasse") werden auf
   den angezeigten Klassenwert apportioniert. Negative Gewichte sind kein
   Apportionierungsfall (``ValueError``).

Apportionierte Werte werden als Dezimalstrings (``"33.4"``) geliefert.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Sequence

ROUNDING_POLICY_VERSION = "ares-rounding/1"
NO_VALUE = "—"
GOLDEN_FILENAME = "presentation_rounding_golden.json"

# Kanonische Reihenfolge der Anlageklassen (Gleichstandsregel der Apportionierung).
CANONICAL_ASSET_CLASS_ORDER: tuple[str, ...] = (
    "equities", "bonds", "real_estate", "alternatives", "liquidity",
)

_TYPOGRAPHY = {
    "plain": {"minus": "-", "pct_sep": " "},
    "screen": {"minus": "−", "pct_sep": " "},
}

# Speicher-Exponent (N-894-01): ALLE ``*_rappen``-Felder fuehrt Ares mit festem
# Faktor 100 -- auch JPY (services/currency/converter.py "gleicher Faktor 100").
# Gespeicherte Betraege werden deshalb immer mit Exponent 2 gelesen; nur die
# angezeigten Nachkommastellen folgen ISO 4217 (``CURRENCY_EXPONENTS``, JPY 0).
STORAGE_EXPONENT = 2

# ISO-4217-Minor-Unit-Exponenten (= maximale Anzeige-Nachkommastellen).
CURRENCY_EXPONENTS: dict[str, int] = {
    "CHF": 2, "EUR": 2, "USD": 2, "GBP": 2, "SEK": 2, "NOK": 2, "DKK": 2,
    "CAD": 2, "AUD": 2, "JPY": 0,
}

_DIGITS = "0123456789"


def _glyphs(typography: str) -> dict[str, str]:
    if typography not in _TYPOGRAPHY:
        raise ValueError(f"unbekannte Typografie: {typography!r}")
    return _TYPOGRAPHY[typography]


def _parse_text(text: str) -> tuple[bool, int, int] | None:
    """Dezimaltext (auch Exponentenschreibweise) -> (negativ, Koeffizient, Exponent)."""
    s = text.strip()
    if not s:
        return None
    neg = False
    if s[0] in "+-":
        neg = s[0] == "-"
        s = s[1:]
    exp = 0
    low = s.lower()
    if "e" in low:
        mant, _, exp_text = low.partition("e")
        body = exp_text[1:] if exp_text[:1] in "+-" else exp_text
        if not body or any(ch not in _DIGITS for ch in body):
            return None
        exp = int(exp_text)
        s = mant
    int_part, dot, frac = s.partition(".")
    if (not int_part and not frac) or any(ch not in _DIGITS for ch in int_part + frac):
        return None
    coef = int((int_part or "0") + frac)
    return (neg and coef != 0, coef, exp - len(frac))


def to_decimal(value: Any) -> tuple[bool, int, int] | None:
    """Wert -> exakte Dezimaldarstellung ``(negativ, Koeffizient, Exponent)``;
    ``None`` = keine Angabe. Floats ueber ``repr`` (kuerzeste Round-trip-Form)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, tuple) and len(value) == 3:
        return value
    if isinstance(value, int):
        return (value < 0, abs(value), 0)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return _parse_text(repr(value))
    if isinstance(value, str):
        return _parse_text(value)
    text = str(value)  # z. B. decimal.Decimal (ohne Import: Textform ist exakt)
    if text.lower() in ("nan", "snan", "inf", "-inf", "infinity", "-infinity"):
        return None
    return _parse_text(text)


def _scale(d: tuple[bool, int, int], k: int) -> tuple[bool, int, int]:
    return (d[0], d[1], d[2] + k)


def _round_units(d: tuple[bool, int, int], decimals: int) -> tuple[bool, int]:
    """Half-up vom Nullpunkt weg -> (negativ, Einheiten) mit Wert Einheiten*10^-decimals."""
    neg, coef, exp = d
    shift = exp + decimals
    if shift >= 0:
        units = coef * 10 ** shift
    else:
        p = 10 ** (-shift)
        q, r = divmod(coef, p)
        units = q + 1 if 2 * r >= p else q
    return (neg and units != 0, units)


def _group(int_digits: str) -> str:
    out = []
    for i, ch in enumerate(reversed(int_digits)):
        if i and i % 3 == 0:
            out.append("'")
        out.append(ch)
    return "".join(reversed(out))


def _digits(units: int, decimals: int) -> str:
    s = str(units)
    if decimals <= 0:
        return _group(s)
    s = s.rjust(decimals + 1, "0")
    return _group(s[:-decimals]) + "." + s[-decimals:]


def format_decimal(value: Any, decimals: int = 0, *, signed: bool = False,
                   typography: str = "plain") -> str:
    """Zahl mit fester Nachkommastellenzahl, Apostroph-Gruppierung."""
    d = to_decimal(value)
    if d is None:
        return NO_VALUE
    neg, units = _round_units(d, int(decimals))
    body = _digits(units, int(decimals))
    if neg:
        return _glyphs(typography)["minus"] + body
    if signed and units != 0:
        return "+" + body
    return body


def format_percent(value_pct: Any, decimals: int = 1, *, signed: bool = False,
                   typography: str = "plain") -> str:
    """Wert in Prozentpunkten -> ``12.3 %``."""
    core = format_decimal(value_pct, decimals, signed=signed, typography=typography)
    if core == NO_VALUE:
        return core
    return core + _glyphs(typography)["pct_sep"] + "%"


def format_percent_bps(bps: Any, decimals: int = 1, *, signed: bool = False,
                       typography: str = "plain") -> str:
    """Integer-bps -> ``12.3 %`` (``1225 -> 12.3 %``, ``-1225 -> -12.3 %``)."""
    d = to_decimal(bps)
    if d is None:
        return NO_VALUE
    return format_percent(_scale(d, -2), decimals, signed=signed, typography=typography)


def format_pp_bps(bps: Any, decimals: int = 1, *, typography: str = "plain") -> str:
    """Differenz zweier Quoten in Prozentpunkten: ``450 -> +4.5 Pp`` (0 ohne
    Vorzeichen). H-318b A2: EINE Einheit fuer PDF, Classic-App und React."""
    d = to_decimal(bps)
    if d is None:
        return NO_VALUE
    core = format_decimal(_scale(d, -2), decimals, signed=True, typography=typography)
    return core + _glyphs(typography)["pct_sep"] + "Pp"


def format_pp_difference_bps(a_bps: Any, b_bps: Any, decimals: int = 1, *,
                             typography: str = "plain") -> str:
    """Abweichung zweier ANGEZEIGTER Quoten (H-318b A4): jede Quote half-up auf
    ``decimals`` wie in ihrer Zelle, die Differenz der angezeigten Werte in Pp,
    damit die Zeile aufgeht (19.2 % - 13.3 % = +5.9 Pp). Status und Farbe
    bleiben auf den ungerundeten Werten."""
    a, b = to_decimal(a_bps), to_decimal(b_bps)
    if a is None or b is None:
        return NO_VALUE
    (na, ua), (nb, ub) = (_round_units(_scale(x, -2), decimals) for x in (a, b))
    diff = (-ua if na else ua) - (-ub if nb else ub)
    return format_pp_bps((diff < 0, abs(diff), 2 - decimals), decimals, typography=typography)


def format_probability_pct(value_pct: Any, *, typography: str = "plain") -> str:
    """Wahrscheinlichkeit in Prozentpunkten -> ganzzahlig ``73 %``.

    H-318c P2-5 (Bankpraxis): nie 100 % bzw. 0 %, ausser exakt -- ab 99.5
    ``> 99 %``, ueber 0 bis 0.5 ``< 1 %``."""
    d = to_decimal(value_pct)
    sep = _glyphs(typography)["pct_sep"]
    if d is not None and not d[0] and d[1]:
        tenths = _tenths_compare(d)
        if 995 <= tenths[0] and tenths < (1000, 0):
            return f">{sep}99{sep}%"
        if tenths <= (5, 0):
            return f"<{sep}1{sep}%"
    return format_percent(value_pct, 0, typography=typography)


# H-358 N1: Grenze der Zielerreichung. Erfolgswahrscheinlichkeit und
# Fehlbetrag (P25) folgen derselben Schwelle: exakter Erfolgsanteil >= 3/4
# <=> Fehlbetrag P25 = 0 (services.optimizer.goal_attribution.
# weighted_shortfall_p25, services.portfolio_engine_mc_simulation.
# _shortfall_threshold_value). Ein Fehlbetrag > 0 heisst also: exakt unter
# 75 %. Rundet die Anzeige trotzdem auf 75 (74.5 bis unter 75.5, bzw. ein
# Rundungsfehler der Gleitkommasumme), steht dort «< 75 %» statt «75 %».
GOAL_SHORTFALL_SUCCESS_THRESHOLD_PCT = 75


def format_goal_probability_pct(value_pct: Any, shortfall_p25_rappen: Any = None, *, typography: str = "plain") -> str:
    """Erfolgswahrscheinlichkeit eines Ziels neben seinem Fehlbetrag (P25).

    Wie ``format_probability_pct``; nur wenn der Fehlbetrag > 0 ist und die
    gerundete Anzeige 75 % ergaebe, lautet sie «< 75 %» (H-358 N1)."""
    text = format_probability_pct(value_pct, typography=typography)
    threshold = GOAL_SHORTFALL_SUCCESS_THRESHOLD_PCT
    try:
        positive = shortfall_p25_rappen is not None and int(shortfall_p25_rappen) > 0
    except (TypeError, ValueError):
        positive = False
    if positive and text == format_probability_pct(threshold, typography=typography):
        sep = _glyphs(typography)["pct_sep"]
        return f"<{sep}{threshold}{sep}%"
    return text


def format_goal_bps_as_probability(bps: Any, shortfall_p25_rappen: Any = None) -> str:
    """``format_bps_as_probability`` mit der Grenze aus ``format_goal_probability_pct``."""
    d = to_decimal(bps)
    if d is None:
        return NO_VALUE
    return format_goal_probability_pct(_scale(d, -2), shortfall_p25_rappen)


# H-358 w4g5: EINE Regel fuer jede Wahrscheinlichkeitsanzeige (Regel 2,
# kaufmaennisch half-up). Wahrscheinlichkeit 0..1 -> ganze bps exakt half-up
# (Gleitkomma ueber repr, ein exakter Anteil ganzzahlig), danach die Anzeige
# ueber ``format_bps_as_probability``. Derselbe exakte Anteil ergibt so in
# SOLL (Optimierung) und IST (Simulation) dieselben bps und denselben Text.
# H-318c P2-5: nur exakt 0/1 wird 0/10000 -- dazwischen 1..9999.
# H-365 N-c4: ganze Prozent EINSTUFIG aus dem exakten Wert. Die bps sind nur der
# Transport; sie sind half-up gerundet, ausser an einer Halbstelle ``x50``, die
# aus einem kleineren exakten Wert entstuende (z. B. 15/1001 = 1.4985 % -> 149
# statt 150, Anzeige 1 % statt 2 %) bzw. aus einem Wert knapp ueber 0.5 % (51,
# Anzeige 1 % statt «< 1 %»). Fehler stets < 1 bp; ``format_bps_as_probability``
# auf den bps ist damit gleich der einstufigen Regel auf dem exakten Wert, auch
# an den Grenzen 0.5 % und 99.5 %.
def _faithful_bps(num: int, den: int) -> int:
    """Exakter Wert ``num/den`` bps (>= 0) -> ganze bps half-up, Halbstelle treu."""
    units = (2 * num + den) // (2 * den)
    if units % 100 == 50 and units * den != num:
        if num < units * den:
            units -= 1
        elif units == 50:
            units = 51
    return units


def _clamp_probability_bps(bps: int, positive: bool, below_one: bool) -> int:
    bps = max(0, min(10000, bps))
    if below_one and bps >= 10000:
        return 9999
    if positive and bps <= 0:
        return 1
    return bps


def probability_bps(probability: Any) -> int | None:
    """Wahrscheinlichkeit 0..1 -> ganze bps (half-up, exakt). ``None`` = keine Angabe."""
    d = to_decimal(probability)
    if d is None:
        return None
    neg_in, coef, exp = d
    if neg_in and coef:
        return 0
    shift = exp + 4
    units = _faithful_bps(coef * 10 ** shift, 1) if shift >= 0 else _faithful_bps(coef, 10 ** (-shift))
    below_one = neg_in or (coef * 10 ** exp < 1 if exp >= 0 else coef < 10 ** (-exp))
    return _clamp_probability_bps(units, not neg_in and coef != 0, below_one)


def share_whole_pct(numerator: int, denominator: int) -> int:
    """Exakter Anteil -> ganze Prozent, kaufmaennisch (half-up), fuer ganzzahlige
    Felder (z. B. Verzehrwahrscheinlichkeit); kein Float-``round``.

    H-365 A2: nur exakt 0 bzw. alle ergibt 0 bzw. 100; dazwischen 1..99 (wie
    ``share_probability_bps``). Das Feld ist eine Rechen-/Sortiergroesse; die
    sichtbare Zahl kommt aus den bps (``format_bps_as_probability``), damit
    1 von 1'000 «< 1 %» heisst und nicht «1 %»."""
    num, den = int(numerator), max(1, int(denominator))
    num = max(0, min(den, num))
    pct = (200 * num + den) // (2 * den)
    if 0 < num < den:
        pct = max(1, min(99, pct))
    return pct


def exact_ratio(value: Any) -> tuple[int, int] | None:
    """Gleitkomma/Decimal/int -> exakter Bruch (Zaehler, Nenner) ueber die
    Dezimaldarstellung (``repr``), wie ``probability_bps``; ``None`` = keine Angabe."""
    d = to_decimal(value)
    if d is None:
        return None
    neg, coef, exp = d
    num, den = (coef * 10 ** exp, 1) if exp >= 0 else (coef, 10 ** (-exp))
    return (-num if neg else num), den


def share_probability_bps(numerator: int, denominator: int) -> int | None:
    """Exakter Anteil ``numerator/denominator`` -> ganze bps (half-up), wie
    ``probability_bps``; ``None`` ohne Nenner."""
    num, den = int(numerator), int(denominator)
    if den <= 0:
        return None
    num = max(0, min(den, num))
    return _clamp_probability_bps(_faithful_bps(10000 * num, den), num > 0, num < den)


def _tenths_compare(d: tuple[bool, int, int]) -> tuple[int, int]:
    """Nichtnegativer Wert in Zehnteln als (ganze Zehntel, Rest>0) -- exakt,
    ohne Fliesskomma (vergleichbar mit (995, 0), (1000, 0), (5, 0))."""
    _neg, coef, exp = d
    shift = exp + 1
    if shift >= 0:
        return coef * 10 ** shift, 0
    whole, rest = divmod(coef, 10 ** (-shift))
    return whole, 1 if rest else 0


def currency_exponent(currency: str) -> int:
    code = str(currency or "").upper().strip()
    if code not in CURRENCY_EXPONENTS:
        raise ValueError(f"Minor-Unit-Exponent fuer Waehrung {currency!r} unbekannt")
    return CURRENCY_EXPONENTS[code]


def display_decimals(currency: str) -> int:
    """ISO-Anzeige-Nachkommastellen der Waehrung (unbekannt: 2)."""
    return CURRENCY_EXPONENTS.get(str(currency or "").upper().strip(), 2)


def _is_decimal_literal(text: str) -> bool:
    """``[+-]?Ziffern(.0*)?`` -- wie die Regex in JS/TS (keine 0x/0b/Exponenten/_)."""
    t = text.strip()
    if t[:1] in "+-":
        t = t[1:]
    head, dot, tail = t.partition(".")
    return bool(head) and all(c in _DIGITS for c in head) and (not dot or all(c == "0" for c in tail))


def _require_int(value: Any, what: str) -> int:
    """N-894-06: Ganzzahl erzwingen (gleiche Regel in JS/TS): bool, None, nicht
    ganzzahlige Werte -> ValueError."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{what}: Ganzzahl erwartet")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and not _is_decimal_literal(value):
        raise ValueError(f"{what}: Ganzzahl erwartet, erhalten {value!r}")
    d = to_decimal(value)
    if d is None or (d[2] < 0 and d[1] % 10 ** (-d[2]) != 0):
        raise ValueError(f"{what}: Ganzzahl erwartet, erhalten {value!r}")
    v = d[1] * 10 ** d[2] if d[2] >= 0 else d[1] // 10 ** (-d[2])
    return -v if d[0] else v


def format_stored_amount(rappen: Any, currency: str, decimals: int = 0, *,
                         typography: str = "plain") -> str:
    """Gespeicherter Ares-Betrag (``*_rappen``, Exponent 2) -> Anzeige in der
    Waehrung; Nachkommastellen ``decimals``, hoechstens ISO (JPY 0)."""
    unit = _unit(currency)
    shown = min(int(decimals), display_decimals(unit))
    return format_money_minor(rappen, unit, STORAGE_EXPONENT, shown, typography=typography)


def _unit(currency: str) -> str:
    unit = str(currency or "").upper().strip()
    if not unit:
        raise ValueError("Waehrung ist Pflicht")
    return unit


def format_money_minor(minor: Any, currency: str, exponent: int, decimals: int | None = None,
                       *, typography: str = "plain") -> str:
    """Minor-Units -> ``CHF 10.05`` / ``USD -10.05`` / ``JPY 5``.

    ``decimals`` = angezeigte Nachkommastellen (Default: Exponent der
    Waehrung; ganze Franken: ``decimals=0``, Half-up auf den Franken).
    """
    unit = _unit(currency)
    d = to_decimal(minor)
    if d is None:
        return NO_VALUE
    shown = int(exponent) if decimals is None else int(decimals)
    return f"{unit} {format_decimal(_scale(d, -int(exponent)), shown, typography=typography)}"


def format_signed_money_minor(minor: Any, currency: str, exponent: int,
                              decimals: int | None = None, *, typography: str = "plain") -> str:
    """Signierter Betrag (Delta): ``+CHF 12'346`` / ``-CHF 12'346`` / ``CHF 0``."""
    unit = _unit(currency)
    d = to_decimal(minor)
    if d is None:
        return NO_VALUE
    shown = int(exponent) if decimals is None else int(decimals)
    neg, units = _round_units(_scale(d, -int(exponent)), shown)
    body = _digits(units, shown)
    if units == 0:
        return f"{unit} {body}"
    sign = _glyphs(typography)["minus"] if neg else "+"
    return f"{sign}{unit} {body}"


def format_compact_amount(major: Any, *, typography: str = "plain") -> str:
    """Betrag in ganzen Einheiten kompakt (ohne Waehrung): ``2.85 Mio.``."""
    d = to_decimal(major)
    if d is None:
        return NO_VALUE
    _, coef, exp = d
    shift = exp - 6
    at_least_million = coef != 0 if shift >= 0 else coef >= 10 ** (-shift)
    if at_least_million:
        return format_decimal(_scale(d, -6), 2, typography=typography) + " Mio."
    return format_decimal(d, 0, typography=typography)


def format_money_compact_minor(minor: Any, currency: str, exponent: int, *,
                               typography: str = "plain") -> str:
    """Ab 1 Mio. ``CHF 2.85 Mio.``, darunter ganze Einheiten ``CHF 850'000``."""
    unit = str(currency or "").upper().strip()
    d = to_decimal(minor)
    if d is None:
        return NO_VALUE
    return f"{unit} {format_compact_amount(_scale(d, -int(exponent)), typography=typography)}"


# ---------------------------------------------------------------------------
# Summenerhaltung
# ---------------------------------------------------------------------------

def apportion_units(values: Sequence[Any], decimals: int, target_units: int | None = None) -> list[int]:
    """Largest Remainder: bps-Werte -> ganzzahlige Anzeigeeinheiten (10^-decimals %).

    Gleichstand: Reihenfolge der Eingabe (= kanonische Reihenfolge des Aufrufers).
    """
    ds = []
    for raw in values:
        d = to_decimal(raw)
        if d is None:
            raise ValueError("Apportionierung braucht Werte, keine leeren Angaben")
        if d[0]:
            raise ValueError("Apportionierung ist nur fuer nicht-negative Gewichte definiert")
        ds.append(_scale(d, int(decimals) - 2))
    e = min([0] + [d[2] for d in ds])
    p = 10 ** (-e)
    ints = [d[1] * 10 ** (d[2] - e) for d in ds]
    units = [v // p for v in ints]
    rems = [v % p for v in ints]
    if target_units is None:
        target_units = _round_units((False, sum(ints), e), 0)[1]
    missing = int(target_units) - sum(units)
    if missing < 0 or missing > sum(1 for r in rems if r):
        raise ValueError("Ziel der Apportionierung ist mit den Werten unvereinbar")
    order = sorted(range(len(units)), key=lambda i: (-rems[i], i))
    for idx in order[:missing]:
        units[idx] += 1
    return units


def _target_units(target_display: Any, decimals: int) -> int | None:
    if target_display is None:
        return None
    d = to_decimal(target_display)
    if d is None:
        raise ValueError("target_display fehlt")
    return _round_units(d, decimals)[1]


def apportion_percent_bps(values_bps: Sequence[Any], decimals: int = 1, *,
                          target_display: Any = None) -> list[str]:
    """bps-Gewichte -> angezeigte Prozentwerte als Dezimalstrings, Summe erhalten.

    ``target_display``: vorgegebene Gruppensumme in Prozent (z. B. der
    angezeigte Klassenwert fuer seine Unterklassen). Ohne: Summe der Werte.
    """
    n = int(decimals)
    units = apportion_units(values_bps, n, _target_units(target_display, n))
    return [_digits(u, n).replace("'", "") for u in units]


def format_apportioned_percent_bps(values_bps: Sequence[Any], decimals: int = 1, *,
                                   typography: str = "plain", target_display: Any = None) -> list[str]:
    return [format_percent(v, decimals, typography=typography)
            for v in apportion_percent_bps(values_bps, decimals, target_display=target_display)]


def ordered_for_apportionment(keys: Iterable[str]) -> list[str]:
    """Anlageklassen-Schluessel in kanonischer Reihenfolge (unbekannte zuletzt, stabil)."""
    keys = list(keys)
    rank = {k: i for i, k in enumerate(CANONICAL_ASSET_CLASS_ORDER)}
    return sorted(keys, key=lambda k: (rank.get(k, len(rank)), keys.index(k)))


def _positive(value: Any) -> bool:
    d = to_decimal(value)
    return d is not None and not d[0] and d[1] != 0


def apportion_bucket_bps(allocation_bps: Mapping[str, Any], decimals: int = 1) -> dict[str, str]:
    """Anlageklassen-Gewichte -> angezeigte Prozent je Klasse (kanonische Gleichstandsregel)."""
    keys = ordered_for_apportionment(k for k in allocation_bps if _positive(allocation_bps.get(k)))
    shown = apportion_percent_bps([allocation_bps[k] for k in keys], decimals)
    return dict(zip(keys, shown))


def apportion_sub_bps(class_display: Any, subs: Mapping[str, Any], class_bps: Any,
                      decimals: int = 1) -> dict[str, str]:
    """Unterklassen einer Klasse -> angezeigte Prozent.

    Unterklassen (Gleichstand nach Name, Codepoint-Ordnung) plus ggf. ein Rest
    "ohne Unterklasse" (Klasse minus Summe, zuletzt) werden auf den angezeigten
    Klassenwert apportioniert; der Rest wird nicht als Unterklasse ausgegeben.
    Uebersteigen die Unterklassen die Klasse (inkonsistente Daten), werden sie
    auf ihre eigene Summe apportioniert. Identisch zu aaChartPrepare (aa-chart.js).
    """
    names = sorted(k for k in subs if _positive(subs.get(k)))
    if not names:
        return {}
    values: list[Any] = [subs[k] for k in names]
    ds = [to_decimal(v) or (False, 0, 0) for v in values + [class_bps or 0]]
    e = min([0] + [d[2] for d in ds])
    ints = [(-1 if d[0] else 1) * d[1] * 10 ** (d[2] - e) for d in ds]
    total, klass = sum(ints[:-1]), ints[-1]
    if total <= klass:
        if total < klass:
            values.append((False, klass - total, e))
        shown = apportion_percent_bps(values, decimals, target_display=class_display)
    else:
        shown = apportion_percent_bps(values, decimals)
    return dict(zip(names, shown[:len(names)]))


_ASSET_CLASS_KEYS = {
    "aktien": "equities", "equities": "equities",
    "obligationen": "bonds", "anleihen": "bonds", "bonds": "bonds",
    "immobilien": "real_estate", "real_estate": "real_estate", "real estate": "real_estate",
    "alternative": "alternatives", "alternativen": "alternatives", "alternatives": "alternatives",
    "liquiditaet": "liquidity", "liquidität": "liquidity", "liquidity": "liquidity",
}


def asset_class_key(label: Any) -> str:
    """Anlageklassen-Bezeichnung (deutsch oder Engine-Schluessel) -> Engine-Schluessel."""
    raw = str(label or "").strip()
    return _ASSET_CLASS_KEYS.get(raw.lower(), raw)


def whole_units(minor: Any, exponent: int = 2) -> int:
    """Minor-Units -> ganze Waehrungseinheiten, Half-up (symmetrisch)."""
    d = to_decimal(minor)
    if d is None:
        return 0
    neg, units = _round_units(_scale(d, -int(exponent)), 0)
    return -units if neg else units


def split_largest_remainder(total: int, weights: Sequence[Any], labels: Sequence[Any]) -> list[int]:
    """Ganzzahlige Aufteilung nach Largest Remainder (Hamilton). Gleichstand:
    groesseres Gewicht, dann Label (Codepoint-Ordnung), dann Position.
    Gewichte muessen ganzzahlig sein (N-894-06)."""
    clean = [max(0, _require_int(w, "Gewicht")) for w in weights]
    weight_sum = sum(clean)
    total = int(total)
    if weight_sum <= 0 or total <= 0:
        return [0] * len(clean)
    floors = [total * w // weight_sum for w in clean]
    rems = [total * w % weight_sum for w in clean]
    order = sorted(range(len(clean)), key=lambda i: (-rems[i], -clean[i], str(labels[i]), i))
    for i in order[: total - sum(floors)]:
        floors[i] += 1
    return floors


def presentation_amounts(advisory_minor: Any, base_minor: Any, weights: Sequence[Any],
                         labels: Sequence[Any], exponent: int = STORAGE_EXPONENT) -> dict[str, Any]:
    """Betraege der Soll-Darstellung in ganzen Waehrungseinheiten (App + PDF identisch).

    Beratungsvermoegen und Strategiebasis Half-up auf ganze Einheiten, Reserve =
    Differenz, Klassenbetraege = Largest-Remainder-Aufteilung der Strategiebasis
    nach Gewicht -- so summieren Klassen exakt auf die Basis und Basis + Reserve
    exakt auf das Beratungsvermoegen. ``labels`` = Engine-Schluessel.
    """
    adv = max(0, _require_int(advisory_minor, "Beratungsvermoegen"))
    base_raw = adv if base_minor is None else max(0, _require_int(base_minor, "Strategiebasis"))
    base = whole_units(min(base_raw, adv), exponent)
    advisory = whole_units(adv, exponent)
    keys = [asset_class_key(lb) for lb in labels]
    buckets = split_largest_remainder(base, weights, keys) if base > 0 else [0] * len(keys)
    return {"advisory_units": advisory, "base_units": base,
            "reserve_units": max(0, advisory - base), "bucket_units": buckets}


# ---------------------------------------------------------------------------
# Antwortartefakte + Golden-Vektor
# ---------------------------------------------------------------------------

def presentation_artifact(raw: Any, unit: str, display: str) -> dict[str, Any]:
    """Evidenzzeile: Rohwert, Einheit, Policy-Version, Anzeige."""
    return {
        "raw": raw,
        "unit": unit,
        "policy_version": ROUNDING_POLICY_VERSION,
        "display": display,
    }


def golden_path() -> str:
    """Pfad des gemeinsamen Golden-Vektors (neben diesem Modul)."""
    base = __file__.replace("\\", "/").rsplit("/", 1)[0]
    return base + "/" + GOLDEN_FILENAME


def load_golden() -> dict[str, Any]:
    with open(golden_path(), encoding="utf-8") as handle:
        data = json.load(handle)
    if data.get("policy_version") != ROUNDING_POLICY_VERSION:
        raise RuntimeError("Golden-Vektor gehoert zu einer anderen Rundungs-Policy")
    return data


def golden_vectors() -> dict[str, str]:
    """Benannte Golden-Faelle -> erwartete Anzeige (Typografie ``plain``)."""
    return {case["id"]: case["plain"] for case in load_golden()["cases"]}


def run_case(fn: str, args: Sequence[Any], typography: str) -> Any:
    """Fuehrt einen Golden-Fall aus (dieselben Funktionsnamen in JS/TS)."""
    t = typography

    def opt(i: int, default: int) -> int:
        return int(args[i]) if len(args) > i else default

    if fn == "number":
        return format_decimal(args[0], opt(1, 0), typography=t)
    if fn == "signed_number":
        return format_decimal(args[0], opt(1, 0), signed=True, typography=t)
    if fn == "percent_bps":
        return format_percent_bps(args[0], opt(1, 1), typography=t)
    if fn == "signed_percent_bps":
        return format_percent_bps(args[0], opt(1, 1), signed=True, typography=t)
    if fn == "pp_bps":
        return format_pp_bps(args[0], opt(1, 1), typography=t)
    if fn == "pp_difference_bps":
        return format_pp_difference_bps(args[0], args[1], opt(2, 1), typography=t)
    if fn == "percent":
        return format_percent(args[0], opt(1, 1), typography=t)
    if fn == "probability_pct":
        return format_probability_pct(args[0], typography=t)
    if fn == "goal_probability_pct":
        return format_goal_probability_pct(args[0], args[1], typography=t)
    if fn in ("probability_bps", "share_probability_bps"):  # H-358 w4g5: bps und Anzeige
        if fn == "probability_bps":
            b, shortfall = probability_bps(args[0]), (args[1] if len(args) > 1 else None)
        else:
            b, shortfall = share_probability_bps(args[0], args[1]), (args[2] if len(args) > 2 else None)
        if b is None:
            return [NO_VALUE, NO_VALUE]
        return [str(b), format_goal_probability_pct((False, b, -2), shortfall, typography=t)]
    if fn == "money_minor":
        return format_money_minor(args[0], args[1], args[2], args[3] if len(args) > 3 else None, typography=t)
    if fn == "signed_money_minor":
        return format_signed_money_minor(args[0], args[1], args[2], args[3] if len(args) > 3 else None, typography=t)
    if fn == "money_compact_minor":
        return format_money_compact_minor(args[0], args[1], args[2], typography=t)
    if fn == "apportion_percent_bps":
        return format_apportioned_percent_bps(args[0], args[1], typography=t,
                                              target_display=args[2] if len(args) > 2 else None)
    if fn == "stored_amount":
        return format_stored_amount(args[0], args[1], int(args[2]) if len(args) > 2 else 0, typography=t)
    if fn == "presentation_amounts":
        r = presentation_amounts(args[0], args[1], args[2], args[3], int(args[4]) if len(args) > 4 else 2)
        return [str(r["advisory_units"]), str(r["base_units"]), str(r["reserve_units"])] + [str(u) for u in r["bucket_units"]]
    if fn == "apportioned_sum":
        n = opt(1, 1)
        return format_percent((False, sum(apportion_units(args[0], n)), -n), n, typography=t)
    raise ValueError(f"unbekannte Golden-Funktion {fn!r}")


# ---------------------------------------------------------------------------
# PDF-Komfortfunktionen (Typografie ``plain``); services.pdf.components.swiss_numbers
# re-exportiert sie. Komponenten importieren direkt aus diesem Blattmodul.
# ---------------------------------------------------------------------------

def format_bps_as_pct(bps: Any, *, decimals: int = 1) -> str:
    """``4250 -> 42.5 %``; keine Angabe -> ``NO_VALUE``."""
    return format_percent_bps(bps, decimals)


def format_bps_as_probability(bps: Any) -> str:
    """Wahrscheinlichkeit in bps -> ganze Prozent mit Grenzen (H-318c P2-5,
    ``format_probability_pct``): ``9960 -> > 99 %``, ``30 -> < 1 %``."""
    d = to_decimal(bps)
    if d is None:
        return NO_VALUE
    return format_probability_pct(_scale(d, -2))


def format_bps_signed_pct(bps: Any, *, decimals: int = 1) -> str:
    """``450 -> +4.5 %`` (0 ohne Vorzeichen)."""
    return format_percent_bps(bps, decimals, signed=True)


def format_bps_loss_pct(bps: Any, *, decimals: int = 1) -> str:
    """Verlust (z. B. Drawdown, als positive bps gefuehrt) als negative Prozentzahl:
    ``1287 -> -12.9 %``. Auf 0 gerundet ohne Vorzeichen (``0``/``3 -> 0.0 %``,
    nie «-0.0 %», H-306 Rest 3); keine Angabe -> ``NO_VALUE``."""
    d = to_decimal(bps)
    if d is None:
        return NO_VALUE
    return format_percent_bps((True, d[1], d[2]), decimals)


def format_pct_value(value_pct: Any, *, decimals: int = 1) -> str:
    """Wert bereits in Prozentpunkten -> ``12.3 %``."""
    return format_percent(value_pct, decimals)


def format_number(value: Any, *, decimals: int = 0) -> str:
    return format_decimal(value, decimals)


def format_amount_minor(minor: Any, currency: str = "CHF", *, decimals: int = 0) -> str:
    """Gespeicherter Ares-Betrag (Rappen-Feld, Exponent 2) -> ``CHF 12'345``
    (ganze Einheiten, Half-up). JPY: ``JPY 84'126'984`` (N-894-01)."""
    unit = str(currency or "CHF").upper().strip() or "CHF"
    return format_stored_amount(minor, unit, decimals)


def format_minor_number(minor: Any, *, exponent: int = 2, decimals: int = 0) -> str:
    """Minor-Units -> Zahl ohne Waehrung (``1234550 -> 12'346``), Half-up."""
    d = to_decimal(minor)
    if d is None:
        return NO_VALUE
    return format_decimal(_scale(d, -int(exponent)), decimals)


def allocation_pct_texts(allocation_bps: Mapping[str, Any], *, decimals: int = 1) -> dict[str, str]:
    """Anlageklassen-Gewichte -> apportionierte Anzeige (Summe exakt 100.0 %)."""
    data = dict(allocation_bps or {})
    shown = apportion_bucket_bps(data, decimals)
    return {
        key: format_percent(shown[key], decimals) if key in shown else format_percent_bps(0, decimals)
        for key in data
    }


def sub_allocation_pct_texts(class_display_pct: str, subs: Mapping[str, Any], class_bps: Any,
                             *, decimals: int = 1) -> dict[str, str]:
    """Unterklassen -> Anzeige, summiert auf den angezeigten Klassenwert."""
    class_value = str(class_display_pct).replace("%", "").replace(" ", "").strip()
    if to_decimal(class_value) is None:
        raise ValueError("Klassenwert fehlt")
    shown = apportion_sub_bps(class_value, dict(subs or {}), class_bps, decimals)
    return {key: format_percent(value, decimals) for key, value in shown.items()}


__all__ = [
    "CANONICAL_ASSET_CLASS_ORDER", "CURRENCY_EXPONENTS", "GOLDEN_FILENAME", "NO_VALUE",
    "ROUNDING_POLICY_VERSION", "STORAGE_EXPONENT", "allocation_pct_texts", "display_decimals", "format_stored_amount", "apportion_bucket_bps",
    "apportion_percent_bps", "apportion_sub_bps", "apportion_units", "asset_class_key", "currency_exponent",
    "format_amount_minor", "format_apportioned_percent_bps", "format_bps_as_pct",
    "format_bps_signed_pct", "format_compact_amount", "format_decimal", "format_minor_number",
    "format_money_compact_minor", "format_money_minor", "format_number", "format_pct_value",
    "format_bps_as_probability", "format_percent", "format_percent_bps", "format_pp_bps", "format_pp_difference_bps", "format_probability_pct", "format_goal_probability_pct", "format_goal_bps_as_probability", "GOAL_SHORTFALL_SUCCESS_THRESHOLD_PCT", "probability_bps", "share_probability_bps", "share_whole_pct", "exact_ratio", "format_signed_money_minor",
    "golden_path", "golden_vectors", "load_golden", "ordered_for_apportionment",
    "presentation_amounts", "presentation_artifact", "run_case", "split_largest_remainder",
    "sub_allocation_pct_texts", "to_decimal", "whole_units",
]
