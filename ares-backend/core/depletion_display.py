"""E2E2-03 / KN3-B N-917R2-02: Verzehr-Regel der Kunden-PDFs (reines Blatt,
nur Standardbibliothek).

Faellt der mittlere Verlauf unter null, ergeben zeitgewichtete Median-Rendite
(-100 %), Drawdown (100 %) und Sharpe-Ratio sinnlose Zahlen. Statt dieser Werte
steht in jedem Kunden-PDF "nicht aussagekräftig – Vermögen aufgebraucht bis
Ende JJJJ" wie in der App (advisor-guidance.js ``depletionYear``/
``depletionPhrase``). Eine Quelle fuer alle Erzeuger (Anlagestrategie,
Vertrag, SOLL/IST-Vergleich, Depotcheck, Advisory-Report); Re-Exporte in
services/pdf/base.py und services/pdf/components/sollist_vergleich.py.

H-325 N3: EINE Schreibweise im ganzen Produkt (Kacheln, Anlagestrategie,
Faecher, App-Reichweite, Reporting): «aufgebraucht bis Ende JJJJ» im
Achsenjahr der Faecher-Achse (Spalte c = Stand Ende Jahr, ``depletion_axis_year``),
eine Finanzierungsluecke «ab JJJJ» (Jahr, in dem sie entsteht). Waechter:
tests/test_h325_w4_4_review.py (Quelltext-Scan und Kanal-Querschnitt).

H-330 H3: «aufgebraucht» hat zwei Ebenen, bewusst verschieden:
- Pfad-Ebene (Engine ``_first_depletion_offset``; Verzehr-Risiko
  ``target_depletion_probability_pct``, kumulierte Reihe und Zaehler
  ``target_depletion_cumulative_*``, Langlebigkeits-Saetze): ein Pfad gilt ab
  der ersten Spalte mit Vermoegen <= 0 als aufgebraucht (nichts mehr da).
- Darstellung des Medians (hier: Kachel, Faecher, Anlagestrategie, App-Kachel
  und -Reichweite): erste Spalte strikt < 0, also die erste Zahlung, die nicht
  mehr gedeckt ist. Bei genau 0 nennt die Darstellung darum das spaetere Jahr;
  alle Kanaele der Darstellung rechnen gleich (Querschnitt-Test).
"""
from __future__ import annotations

NOT_MEANINGFUL = "nicht aussagekräftig"
TOTAL_LOSS_BPS = -10_000


DEPLETED_PHRASE = "Vermögen aufgebraucht"
FUNDING_GAP_PHRASE = "Finanzierungslücke"


# A1216-01 (CIO 02.01.2027): IST-Sicht der App (Gesamtvermoegen). Faellt das
# Finanzvermoegen unter null, fuehrt die App die ungedeckten Ausgaben wie die
# Engine als Finanzierungsluecke mit (DECUM-DEFICIT-001) und zieht sie vom
# Wert ab; nie ein negatives Vermoegen, nie ein still gekappter Wert. Bleiben
# Immobilie oder Vorsorge, ist nur das Finanzvermoegen aufgebraucht. Die App
# bekommt diese Vorlagen vom Server (cashflow-projection ``depletion_terms``),
# Platzhalter {year} und {amount}; keine zweite Textquelle im Frontend.
FINANCIAL_DEPLETED_PHRASE = "Finanzvermögen aufgebraucht"


DEPLETED_GAP_TEMPLATE = "aufgebraucht bis Ende {year} · Finanzierungslücke CHF {gap}"


def depleted_gap_text(end_year: int, gap_rappen: int) -> str:
    """Kundentext bei Verzehr: Jahr, in dessen Verlauf das Finanzvermögen aufgebraucht ist, plus kumulierte ungedeckte Lücke bis Horizontende (positiv, ganze Franken, Hausformat format_chf_rappen ohne Vorzeichen)."""
    gap = int(gap_rappen)
    if gap < 0:
        raise ValueError("gap_rappen muss >= 0 sein (Finanzierungslücke als positive Grösse)")
    # Reines Blatt: ganze Franken kaufmaennisch (ROUND_HALF_UP, exakt als Ganzzahl,
    # gap >= 0) mit Apostroph wie format_chf_rappen(..., with_unit=False) (Test A1216).
    francs = (gap + 50) // 100
    return DEPLETED_GAP_TEMPLATE.format(year=int(end_year), gap=f"{francs:,}".replace(",", "'"))


def ist_depletion_terms() -> dict[str, str]:
    """Textvorlagen der App-IST-Sicht (Kachel, Hinweis, Tooltip)."""
    return {
        "depleted_gap": DEPLETED_GAP_TEMPLATE,  # Kachel: depleted_gap_text, {gap} ohne Einheit
        "depleted": f"{DEPLETED_PHRASE} bis Ende {{year}}",
        "financial_depleted": f"{FINANCIAL_DEPLETED_PHRASE} bis Ende {{year}}",
        "gap_from": f"{FUNDING_GAP_PHRASE} ab {{year}}",
        "gap_year": f"{FUNDING_GAP_PHRASE} {{year}}: {{amount}}",
        "gap_cumulative": f"{FUNDING_GAP_PHRASE} kumuliert bis Ende {{year}}: {{amount}}",
        "gap_note": (
            "Geplante Ausgaben, die das Finanzvermögen nicht mehr deckt, sind als "
            "Finanzierungslücke ausgewiesen und vom Wert abgezogen; die Grafik zeigt "
            "kein Vermögen unter null."
        ),
    }


def depletion_by_end_text(year) -> str:
    """H-325 N3: «aufgebraucht bis Ende JJJJ» (Achsenjahr, Stand Ende Jahr)."""
    return f"aufgebraucht bis Ende {year}"


def depletion_phrase(started_positive: bool, year) -> str:
    """H-325 N3: «Vermögen aufgebraucht bis Ende JJJJ» bzw. bei Startwert <= 0
    «Finanzierungslücke ab JJJJ» (das Jahr, in dem die Luecke entsteht)."""
    if not year:
        return DEPLETED_PHRASE if started_positive else FUNDING_GAP_PHRASE
    if started_positive:
        return f"{DEPLETED_PHRASE} bis Ende {year}"
    return f"{FUNDING_GAP_PHRASE} ab {year}"


def depletion_axis_year(year_labels, index: int) -> str | None:
    """H-325 N3: Jahr der Spalte ``index`` in der Konvention der Faecher-Achse
    (``fan_axis_year_labels``): Spalte 0 = Stichtag im Startjahr, Spalte c >= 1
    = Stand Ende Kalenderjahr ``label[c] - 1``. ``None``, wenn nicht lesbar."""
    labels = list(year_labels) if isinstance(year_labels, (list, tuple)) else []
    if not 0 <= int(index) < len(labels):
        return None
    year = _year_of(labels[index])
    if year is None:
        return None
    return year if int(index) == 0 else str(int(year) - 1)


def depletion_note(year_labels, series, offset: int = 0) -> str | None:
    """Erste Spalte strikt unter null im Verlauf ``series`` (+ ``offset``, z. B.
    die externe Reserve wie beim gedruckten Endwert). Gleiche Regel wie die App
    (advisor-guidance.js ``depletionYear``/``depletionPhrase``): "Vermögen
    aufgebraucht bis Ende JJJJ", bei Startwert <= 0 "Finanzierungslücke ab
    JJJJ" -- JJJJ im Achsenjahr (H-325 N3, ``depletion_axis_year``), dasselbe
    Jahr wie die Marke im Faecher."""
    if not isinstance(series, (list, tuple)) or not series:
        return None
    raw = [int(value or 0) for value in series]
    values = [value + (int(offset) if value else 0) for value in raw]
    for index, value in enumerate(values):
        if value < 0:
            # KN4-B / N-917R3-07: Wortwahl wie die App am ROHEN Startwert
            # (advisor-guidance.js), nicht am um die Reserve korrigierten.
            return depletion_phrase(raw[0] > 0, depletion_axis_year(year_labels, index))
    return None


def _year_of(label) -> str | None:
    """Kalenderjahr aus einem Jahreslabel (``2042``, ``"2042"``, ``"2042-12-31"``,
    ``"Ende 2042"``); ``None``, wenn keine vierstellige Jahreszahl 1900-2999
    enthalten ist (nie blind die ersten vier Zeichen, KN4-B N-917R3-07)."""
    text = "" if label is None else str(label)
    runs, current = [], ""
    for char in text + " ":
        if char.isdigit():
            current += char
        else:
            if current:
                runs.append(current)
            current = ""
    for run in runs:
        if len(run) == 4 and 1900 <= int(run) <= 2999:
            return run
    return None


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


_DEPLETION_QUANTILES = (("p50", "Median"), ("p25", "P25"), ("p10", "P10"))


def fan_depletion_points(paths: dict | None) -> list[dict]:
    """H-318c P1-3: erste Spalte, in der ein Quantil des Faechers unter null
    faellt (= Vermoegen aufgebraucht bis Ende des Achsenjahres ``year``, H-321
    P2-2; gleiche Regel wie ``depletion_note``:
    strikt unter null, Start > 0), Pfade des Faechers (``time_axis``, ``p50``,
    ``p25``, ``p10``),
    je fuer Median, P25 und P10. Leer, wenn kein Quantil aufgebraucht ist."""
    if not isinstance(paths, dict):
        return []
    time_axis = list(paths.get("time_axis") or [])
    axis = [label[:4] for label in fan_axis_year_labels(time_axis)]
    out: list[dict] = []
    for key, label in _DEPLETION_QUANTILES:
        values = [_finite(v) for v in (paths.get(key) or [])]
        if len(values) != len(time_axis) or not values or values[0] is None or not values[0] > 0:
            continue
        for index, value in enumerate(values):
            if value is not None and value < 0:
                # H-321 P2-2: Jahr wie die Achse (Spalte c = Stand Ende Jahr
                # time_axis[0] + c - 1, fan_axis_year_labels) -> «bis Ende JJJJ».
                out.append({"key": key, "label": label, "index": index, "year": axis[index]})
                break
    return out


def fan_depletion_note(paths: dict | None) -> str | None:
    """H-318c P1-3: Kundentext zum Verzehr unter dem Faecher, oder None.

    Regel (Rechenkern): faellt ein Verlauf unter null, ist das Vermoegen
    aufgebraucht; geplante Ausgaben danach sind nicht gedeckt und werden als
    Finanzierungsluecke gefuehrt, nicht als Verschuldung angelegt. Die Grafik
    zeigt deshalb kein negatives Vermoegen."""
    points = fan_depletion_points(paths)
    if not points:
        return None
    by_key = {point["key"]: point for point in points}
    parts = []
    if "p50" in by_key:
        parts.append(f"Vermögen im Median {depletion_by_end_text(by_key['p50']['year'])}")
    tail = [f"{by_key[k]['label']} bis Ende {by_key[k]['year']}" for k in ("p25", "p10") if k in by_key]
    if parts:
        head = parts[0] + (f" (ungünstige Verläufe: {', '.join(tail)})" if tail else "")
    else:
        head = "Im ungünstigen Verlauf Vermögen aufgebraucht: " + ", ".join(tail)
    return (
        head + ". Die Grafik endet bei null: aufgebrauchtes Vermögen wird nicht negativ "
        "dargestellt; geplante Ausgaben danach sind nicht gedeckt (Finanzierungslücke)."
    )


def not_meaningful_text(note: str | None) -> str:
    """Kennzahl-Ersatz bei Verzehr: "nicht aussagekräftig – <Hinweis>"."""
    return f"{NOT_MEANINGFUL} – {note}" if note else NOT_MEANINGFUL


def depleted(note: str | None, cagr_bps: int | None) -> bool:
    """Verzehr belegt (Hinweis) oder Totalverlust-Median (-100 %)."""
    return bool(note) or (cagr_bps is not None and int(cagr_bps) <= TOTAL_LOSS_BPS)


def fan_axis_year_labels(time_axis) -> list[str]:
    """Integrationsbefund 2 (#1169): Achsenbeschriftung des Faechers als
    Jahresende. Spalte ``c`` (c >= 1) ist der Stand Ende Kalenderjahr
    ``time_axis[0] + c - 1`` (``time_axis[c]`` = Jahresanfang danach), Spalte 0
    der Stichtag im Startjahr. Damit endet die Achse beim selben Jahr wie der
    Satz «Prognosehorizont bis Ende JJJJ» (vorher eine Marke = Jahresanfang
    danach, z. B. 2071 neben «bis Ende 2070»). Nicht lesbare Labels bleiben
    unveraendert."""
    out: list[str] = []
    for index, label in enumerate(list(time_axis or [])):
        year = _year_of(label)
        if year is None:
            out.append(str(label))
        else:
            out.append(year if index == 0 else str(int(year) - 1))
    return out


# H-321 P2-3: regelmaessige Jahresmarken des Faechers (PDF, Reporting, App):
# Startjahr, jedes volle 1/2/5/10/20. Jahr (kleinster Schritt, bei dem die
# Spanne hoechstens FAN_AXIS_MAX_TICKS runde Marken ergibt) und das Endjahr; eine runde Marke naeher als
# 2/5 Schritt an Start oder Ende entfaellt (keine Ueberlappung).
FAN_AXIS_MAX_TICKS = 8
FAN_AXIS_TICK_STEPS = (1, 2, 5, 10, 20)


# H-325 N4: die erste Marke ist der Stichtag (Spalte 0), alle anderen ein
# Jahresende -- beschriftet «heute» in allen Kanaelen (PDF, App, Reporting).
FAN_AXIS_TODAY_LABEL = "heute"


def fan_axis_tick_text(axis_labels, index: int) -> str:
    """Text der Achsenmarke ``index``: «heute» fuer den Stichtag, sonst das Jahr."""
    labels = list(axis_labels or [])
    return FAN_AXIS_TODAY_LABEL if int(index) == 0 and len(labels) > 1 else str(labels[index])


def fan_axis_tick_indices(axis_labels, max_ticks: int = FAN_AXIS_MAX_TICKS) -> list[int]:
    """Indizes der beschrifteten Marken zu ``axis_labels`` (fan_axis_year_labels).
    Nicht lesbare Labels: Start und Ende."""
    labels = list(axis_labels or [])
    n = len(labels)
    if n <= 1:
        return list(range(n))
    years = [_year_of(label) for label in labels]
    if any(year is None for year in years):
        return [0, n - 1]
    first, last = int(years[0]), int(years[-1])
    if last == first:  # nur Stichtag und Ende Startjahr: eine Marke
        return [n - 1]
    span = last - first
    step = next((s for s in FAN_AXIS_TICK_STEPS if span // s + 1 <= max_ticks), FAN_AXIS_TICK_STEPS[-1])
    ticks, seen = [0], {first}
    for index in range(1, n - 1):
        year = int(years[index])
        if year in seen or year % step:
            continue
        if 5 * (year - first) >= 2 * step and 5 * (last - year) >= 2 * step:
            ticks.append(index)
            seen.add(year)
    ticks.append(n - 1)
    return ticks
