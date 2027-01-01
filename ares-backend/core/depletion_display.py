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
AROUND_YEARS_WORD = "um"  # H-375 F1: «um 2050/2051»
BETWEEN_YEARS_WORD = "zwischen"  # mcq2 (A1212 A5): «zwischen 2049 und 2052»
AFTER_YEAR_WORD = "nach"  # mcq3 (B4): «nach 2049» -- unsicherer Bereich reicht ueber den Horizont
FUNDING_GAP_PHRASE = "Finanzierungslücke"


def depletion_by_end_text(year) -> str:
    """H-325 N3: «aufgebraucht bis Ende JJJJ» (Achsenjahr, Stand Ende Jahr)."""
    return f"aufgebraucht bis Ende {year}"


def depletion_phrase(started_positive: bool, year, alt_year=None, span=None) -> str:
    """H-325 N3: «Vermögen aufgebraucht bis Ende JJJJ» bzw. bei Startwert <= 0
    «Finanzierungslücke ab JJJJ» (das Jahr, in dem die Luecke entsteht).
    H-375 F1: unterscheidet die Simulation das Jahr nicht sicher vom
    Nachbarjahr ``alt_year``, «um JJJJ/JJJJ». mcq2 (A5): ``span`` = (erstes,
    letztes) unsicheres Jahr; ab drei Jahren «zwischen JJJJ und JJJJ»."""
    if not year:
        return DEPLETED_PHRASE if started_positive else FUNDING_GAP_PHRASE
    spanned = depletion_span_text(span)
    if spanned:
        return f"{DEPLETED_PHRASE if started_positive else FUNDING_GAP_PHRASE} {spanned}"
    if alt_year and str(alt_year) != str(year):
        return f"{DEPLETED_PHRASE if started_positive else FUNDING_GAP_PHRASE} {depletion_around_years_text(year, alt_year)}"
    if started_positive:
        return f"{DEPLETED_PHRASE} bis Ende {year}"
    return f"{FUNDING_GAP_PHRASE} ab {year}"


def end_value_text(value_rappen, format_amount) -> str:
    """mcq3 (Altbestand, Lehre pkq): ein Endvermoegen unter null ist kein
    Vermoegen. Statt eines negativen Betrags der bestehende Kundentext der
    Verzehr-Regel (E2E2-03: «Werte unter null zeigen die Finanzierungslücke»):
    «Finanzierungslücke CHF 803'336» (nicht gedeckter Betrag, positiv).
    Sonst der formatierte Betrag."""
    try:
        negative = value_rappen is not None and not isinstance(value_rappen, bool) and int(value_rappen) < 0
    except (TypeError, ValueError):
        negative = False
    if negative:
        return f"{FUNDING_GAP_PHRASE} {format_amount(-int(value_rappen))}"
    return format_amount(value_rappen)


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


def depletion_note(year_labels, series, offset: int = 0, precision=None, scope: str = "target") -> str | None:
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
        if value < 0 or (offset == 0 and _precision_entry(precision, scope, "p50") is not None):
            # mcq2 (A1212 A4): mit Praezisionsblock bestimmt der Eintrag der
            # Simulation (ungerundete Reihe, Wilson) Spalte und Bereich, nie die
            # gerundete Anzeige-Reihe; nur ohne Reserve-Aufschlag (neue Laeufe).
            entry = _precision_entry(precision, scope, "p50") if offset == 0 else None
            if entry is not None:
                column, first, last, open_end = entry
                return depletion_phrase(raw[0] > 0, depletion_axis_year(year_labels, column),
                                        span=(depletion_axis_year(year_labels, first), depletion_axis_year(year_labels, last),
                                              depletion_axis_year(year_labels, max(0, first - 1)) if open_end else None))
            # KN4-B / N-917R3-07: Wortwahl wie die App am ROHEN Startwert
            # (advisor-guidance.js), nicht am um die Reserve korrigierten.
            alt = _alt_column(precision, scope, "p50", index)
            alt_year = depletion_axis_year(year_labels, alt) if alt is not None else None
            return depletion_phrase(raw[0] > 0, depletion_axis_year(year_labels, index), alt_year)
    return None


def _precision_entry(precision, scope: str, key: str) -> tuple[int, int, int, bool] | None:
    """mcq2 (A4/A5): (Spalte, erste, letzte unsichere Spalte, offen am Horizont)
    des Aufbrauchs aus ``monte_carlo.display_precision`` (neue Laeufe mit
    Bereich), sonst None. mcq3 (B4): ``open_end`` (``core.mc_precision.
    depletion_columns``); Laeufe ohne das Feld: False (Bereich wie bisher)."""
    if not isinstance(precision, dict):
        return None
    entry = (precision.get(f"{scope}_depletion_columns") or {}).get(key)
    if not isinstance(entry, dict) or not all(
            isinstance(entry.get(name), int) and not isinstance(entry.get(name), bool)
            for name in ("column", "first", "last")):
        return None
    column, first, last = int(entry["column"]), int(entry["first"]), int(entry["last"])
    return (column, first, last, entry.get("open_end") is True) if first <= column <= last else None


def depletion_span_text(span) -> str | None:
    """mcq2 (A5): «um JJJJ/JJJJ» (zwei benachbarte Jahre) bzw. «zwischen JJJJ
    und JJJJ» (drei und mehr Jahre); None, wenn das Jahr eindeutig ist.

    mcq3 (B4): ``span`` = (erstes, letztes, nach) mit ``nach`` = Jahr vor dem
    ersten unsicheren Jahr, wenn der Bereich am Horizont offen ist: «nach JJJJ».
    Begruendung: belegt ist nur die Untergrenze (bis Ende JJJJ liegt das Quantil
    sicher ueber null); ein Ende (Jahr, «um», «zwischen», «spätestens») gibt die
    Simulation nicht her, weil das Aufbrauchen auch nach dem Horizont liegen kann."""
    if isinstance(span, (list, tuple)) and len(span) == 3 and span[2]:
        return f"{AFTER_YEAR_WORD} {span[2]}"
    if isinstance(span, (list, tuple)) and len(span) == 3:
        span = span[:2]
    if not isinstance(span, (list, tuple)) or len(span) != 2 or not span[0] or not span[1]:
        return None
    a, b = sorted((str(span[0]), str(span[1])))
    if a == b:
        return None
    if a.isdigit() and b.isdigit() and int(b) - int(a) >= 2:
        return f"{BETWEEN_YEARS_WORD} {a} und {b}"
    return f"{AROUND_YEARS_WORD} {a}/{b}"


def _alt_column(precision, scope: str, key: str, column: int) -> int | None:
    """H-375 F1: Nachbarspalte, die die Simulation nicht sicher vom
    Aufbrauchjahr unterscheidet (``monte_carlo.display_precision``, Wilson,
    core/mc_precision.py) -- nur, wenn der Kanal dieselbe Spalte ermittelt hat
    wie die Simulation (Altlauf mit Reserve-Aufschlag: nie)."""
    if not isinstance(precision, dict):
        return None
    entry = (precision.get(f"{scope}_depletion_columns") or {}).get(key)
    if not isinstance(entry, dict) or entry.get("column") != column:
        return None
    alt = entry.get("alt")
    return alt if isinstance(alt, int) and not isinstance(alt, bool) else None


def depletion_around_years_text(first, second) -> str:
    """H-375 F1: «um 2050/2051» (die zwei Jahre, zwischen denen die Simulation
    nicht sicher unterscheidet, aufsteigend)."""
    a, b = sorted((str(first), str(second)))
    return f"{AROUND_YEARS_WORD} {a}/{b}"


def depletion_when_text(year, alt_year=None, span=None) -> str:
    """«bis Ende JJJJ» bzw. «um JJJJ/JJJJ» (H-375 F1) bzw. «zwischen JJJJ und
    JJJJ» (mcq2, A5: drei und mehr unsichere Jahre)."""
    spanned = depletion_span_text(span)
    if spanned:
        return spanned
    if alt_year and str(alt_year) != str(year):
        return depletion_around_years_text(year, alt_year)
    return f"bis Ende {year}"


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
        entry = _precision_entry(paths.get("display_precision"), "target", key)
        if entry is not None and 0 <= entry[0] < len(axis):
            # mcq2 (A4/A5): Spalte und Bereich aus der ungerundeten Simulation.
            column, first, last, open_end = entry
            out.append({"key": key, "label": label, "index": column, "year": axis[column], "alt_year": None,
                        "span": (axis[min(first, len(axis) - 1)], axis[min(last, len(axis) - 1)],
                                 axis[min(max(0, first - 1), len(axis) - 1)] if open_end else None)})
            continue
        for index, value in enumerate(values):
            if value is not None and value < 0:
                # H-321 P2-2: Jahr wie die Achse (Spalte c = Stand Ende Jahr
                # time_axis[0] + c - 1, fan_axis_year_labels) -> «bis Ende JJJJ».
                alt = _alt_column(paths.get("display_precision"), "target", key, index)
                out.append({"key": key, "label": label, "index": index, "year": axis[index],
                            "alt_year": axis[alt] if alt is not None and 0 <= alt < len(axis) else None})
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
        p50 = by_key["p50"]
        parts.append(f"Vermögen im Median aufgebraucht {depletion_when_text(p50['year'], p50.get('alt_year'), p50.get('span'))}")
    tail = [f"{by_key[k]['label']} {depletion_when_text(by_key[k]['year'], by_key[k].get('alt_year'), by_key[k].get('span'))}"
            for k in ("p25", "p10") if k in by_key]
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
