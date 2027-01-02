from __future__ import annotations

import math
from calendar import monthrange
from datetime import date

from core.inflation_time import due_inflation_factor  # zielwk2 (CIO 6)
from services.valuation_clock import valuation_date


SUPPORTED_FREQUENCIES = {
    "monatlich",
    "quartalsweise",
    "halbjährlich",
    "jährlich",
    "einmalig",
}

_TOKEN_FIXUPS = {
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "Ã¤": "ae",
    "Ã¶": "oe",
    "Ã¼": "ue",
}


def _normalize_token(value: str | None) -> str:
    normalized = str(value or "").strip().lower()
    for source, target in _TOKEN_FIXUPS.items():
        normalized = normalized.replace(source, target)
    return normalized.replace("?", "").replace(" ", "").replace("-", "")


def _parse_date(value: str | None) -> date | None:
    raw = str(value or "").strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _add_months(anchor: date, months: int) -> date:
    year = anchor.year + (anchor.month - 1 + months) // 12
    month = (anchor.month - 1 + months) % 12 + 1
    day = min(anchor.day, monthrange(year, month)[1])
    return date(year, month, day)


def annual_amount_rappen(amount_rappen: int, frequency: str | None) -> int:
    """Jahresbetrag eines Betrags je Zahlung (monatlich x12, quartalsweise x4,
    halbjaehrlich x2, sonst x1). Einzige Regel fuer Zielanalyse und Bericht
    (zielwk: der Zielwert eines Zahlungsstroms ist in jedem Kanal der
    Jahresbetrag, goal_metric_contract)."""
    factor = {"monatlich": 12, "quartalsweise": 4, "halbjährlich": 2, "halbjaehrlich": 2}
    return int(amount_rappen or 0) * factor.get(normalize_frequency(frequency), 1)


def normalize_frequency(value: str | None) -> str:
    raw = str(value or "").strip()
    normalized = _normalize_token(raw)
    mapping = {
        "monatlich": "monatlich",
        "monthly": "monatlich",
        "quartalsweise": "quartalsweise",
        "vierteljaehrlich": "quartalsweise",
        "quarter": "quartalsweise",
        "quarterly": "quartalsweise",
        "quarteryearly": "quartalsweise",
        "halbjaehrlich": "halbjährlich",
        "semiannual": "halbjährlich",
        "semiannually": "halbjährlich",
        "jaehrlich": "jährlich",
        "annual": "jährlich",
        "yearly": "jährlich",
        "annually": "jährlich",
        "einmalig": "einmalig",
        "once": "einmalig",
        "oneoff": "einmalig",
        "onetime": "einmalig",
    }
    return mapping.get(normalized, raw or "jährlich")


def normalize_nature(value: str | None, frequency: str | None = None) -> str:
    normalized = _normalize_token(value)
    if normalize_frequency(frequency) == "einmalig":
        return "einmalig"
    if normalized in {"einmalig", "oneoff", "once"}:
        return "einmalig"
    return "wiederkehrend"


def event_date_for_cashflow(
    valid_from: str | None,
    valid_until: str | None,
    fallback_today: date | None = None,
) -> date:
    return _parse_date(valid_from) or _parse_date(valid_until) or fallback_today or valuation_date()


def contribution_for_year(
    *,
    amount_rappen: int,
    frequency: str | None,
    nature: str | None,
    valid_from: str | None,
    valid_until: str | None,
    year: int,
    inflation_factor: float = 1.0,
    not_before: date | None = None,
    payment_factor=None,
) -> int:
    """Annualisierter Beitrag eines Cashflows fuer ein Ziel-Jahr.

    K-03: ``not_before`` ist der Bewertungsstichtag der Projektion. Das
    Vermoegen ist per diesem Tag bewertet, Zahlungen davor stecken schon im
    Bestand und zaehlen nicht nochmals. Ohne Datum (``valid_from`` leer)
    beginnt die Serie im Stichtagsjahr am Stichtag selbst.

    H285-01: Ein wiederkehrender Betrag OHNE Startdatum zaehlt im
    Stichtagsjahr fuer JEDE Frequenz denselben Anteil seines Jahresbetrags:
    ``Jahresbetrag x Restmonate / 12`` (kaufmaennisch auf Rappen gerundet).
    Restmonate = Monate vom Stichtagsmonat (mitgezaehlt) bis Dezember bzw.
    bis ``valid_until`` (``remaining_months_from``); das ist dieselbe
    Monatszaehlung, die eine am Stichtag beginnende, datierte Monatsrate
    ergibt. Ein Termin ist ohne Datum nicht bekannt -- vorher blieb ein
    Jahresbetrag deshalb ganz (60'000 am 14.12.), dieselbe Zahlung als
    Monatsrate zaehlte 5'000. Ab dem Folgejahr zaehlt das volle Jahr.
    Datierte Serien bleiben terminscharf (Faelligkeiten ab Stichtag).

    B1: ``inflation_factor`` skaliert den Periodenbetrag (vom Aufrufer
    berechnet als ``Pi(1+inflation_t)`` fuer is_inflation_linked Cashflows,
    sonst 1.0). User gibt Beträge in heutigen Rappen (real) ein, Backend
    rechnet die nominalen Zukunfts-Rappen.

    zielwk2 (CIO 01.01.2027 Punkt 6): ``payment_factor(termin)`` statt
    ``inflation_factor`` -- Teuerung JE ZAHLUNG auf ihren Termin (Ziele,
    ``recurring_occurrence_series``); die Jahressumme wird einmal gerundet.
    Ein undatierter Betrag im Stichtagsjahr (Termin unbekannt) traegt die
    Teuerung des Stichtags.
    """
    if payment_factor is not None:
        inflation_factor = 1.0
    amount = int(round(int(amount_rappen or 0) * float(inflation_factor or 1.0)))
    if amount == 0:
        return 0

    frequency_value = normalize_frequency(frequency)
    nature_value = normalize_nature(nature, frequency_value)
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)
    start = _parse_date(valid_from)
    end = _parse_date(valid_until)

    if end and start and end < start:
        return 0

    if frequency_value == "einmalig" or nature_value == "einmalig":
        event_date = event_date_for_cashflow(valid_from, valid_until)
        if not_before is not None and event_date < not_before:
            return 0
        return amount if event_date.year == year else 0

    if end and end < year_start:
        return 0
    if start and start > year_end:
        return 0

    months_per_occurrence = {
        "monatlich": 1,
        "quartalsweise": 3,
        "halbjährlich": 6,
        "jährlich": 12,
    }.get(frequency_value, 12)

    anchor = start or year_start
    effective_end = min(end or year_end, year_end)
    if start is None and not_before is not None and not_before.year == year:
        # H285-01: frequenzunabhaengiger Restjahres-Anteil (siehe Docstring).
        return valuation_year_share(
            (amount if payment_factor is None else int(round(amount * payment_factor(not_before))))
            * (12 // months_per_occurrence),
            remaining_months_from(not_before, effective_end),
        )

    # Occurrences index-basiert vom ANKER berechnen statt 'current' fortlaufend
    # driften zu lassen: _add_months klemmt den Tag in kurzen Monaten (z.B. 31->28),
    # was sonst permanent erhalten bleibt und den Occurrence-Count an der
    # valid_until-Grenze um 1 verzaehlt. Jede Occurrence re-klemmt vom Original-Tag.
    occurrences = 0
    weighted = 0.0
    k = 0
    while True:
        occ = _add_months(anchor, k * months_per_occurrence)
        if occ > effective_end:
            break
        if occ >= year_start and (not_before is None or occ >= not_before):
            occurrences += 1
            weighted += payment_factor(occ) if payment_factor is not None else 0.0
        k += 1

    if payment_factor is not None:
        return int(round(amount * weighted))

    return amount * occurrences


def remaining_months_from(not_before: date, until: date | None = None) -> int:
    """H285-01: Restmonate des Stichtagsjahres, Stichtagsmonat mitgezaehlt.

    Gezaehlt werden die Monatstermine ab ``not_before`` (Tag des Stichtags,
    in kurzen Monaten geklemmt) bis Jahresende bzw. ``until``: 14.12. -> 1,
    27.03. -> 10, 01.01. -> 12.
    """
    limit = date(not_before.year, 12, 31)
    if until is not None and until < limit:
        limit = until
    months = 0
    while months < 12 and _add_months(not_before, months) <= limit:
        months += 1
    return months


def valuation_year_share(annual_rappen: int, months: int) -> int:
    """H285-01: ``annual_rappen x months / 12``, kaufmaennisch gerundet."""
    numerator = int(annual_rappen or 0) * max(0, min(12, int(months)))
    sign = -1 if numerator < 0 else 1
    return sign * ((2 * abs(numerator) + 12) // 24)


def valuation_year_months(base_year: int | None) -> int:
    """H285-01: Restmonate des ersten Projektionsjahres (12 ausserhalb des
    Stichtagsjahres). Fuer Serien, die einen undatierten Jahresposten
    korrigieren (Hypothekarzins/Amortisation) und im Stichtagsjahr denselben
    Anteil brauchen wie der Posten selbst."""
    if base_year is None:
        return 12
    cutoff = _projection_cutoff(int(base_year))
    return 12 if cutoff is None else remaining_months_from(cutoff)


def _is_one_off_flow(frequency: str | None, nature: str | None) -> bool:
    frequency_value = normalize_frequency(frequency)
    nature_value = normalize_nature(nature, frequency_value)
    return frequency_value == "einmalig" or nature_value == "einmalig"


def _compound_inflation_factor(
    inflation_series_bps: list[int] | None,
    start_year: int | None,
    target_year: int,
) -> float:
    """B1: kumulierter Inflations-Faktor von ``start_year`` bis ``target_year``.

    inflation_series_bps[i] = Inflation in bps fuer das Jahr ``start_year + i``.
    Faktor fuer Jahr t (= start_year + t) = Pi_{i=0..t-1}(1 + inflation_i / 10000).
    Im Start-Jahr selber: Faktor 1.0 (User-Input ist heute-Wert).
    """
    if not inflation_series_bps:
        return 1.0
    base = int(start_year or target_year)
    offset = int(target_year) - base
    if offset <= 0:
        return 1.0
    factor = 1.0
    for i in range(offset):
        if i >= len(inflation_series_bps):
            # Falls Series zu kurz: letzter Wert wird konstant fortgeschrieben
            inflation = inflation_series_bps[-1]
        else:
            inflation = inflation_series_bps[i]
        factor *= 1.0 + (int(inflation or 0) / 10000.0)
    return factor


def recurring_occurrence_series(
    *,
    amount_per_occurrence_rappen: int,
    frequency: str | None,
    start_date: date | None,
    end_date: date | None,
    is_ongoing: bool,
    base_year: int,
    horizon_years: int,
    inflation_series_bps: list[int] | None = None,
    probability_factor: float = 1.0,
) -> list[int]:
    """Occurrence-exakte Jahresbetraege einer wiederkehrenden Serie.

    GOAL-RECURRENCE-SCHEDULE-001 / ADR-2 (Owner-Entscheid 2026-10-11): die
    EINE Herleitung, die sowohl der Solver (services/optimizer/
    goal_liabilities.py) als auch der Reporting-MC (services/
    portfolio_engine_mc_simulation.py) fuer wiederkehrende Ziele benutzen.
    Beide zaehlten vorher beruehrte Kalenderjahr-LABELS
    (``target.year - start.year + 1``) und buchten in jedes Label den
    VOLLEN Jahresbetrag -- ein Teiljahr am Anfang oder Ende wurde damit
    wie ein voll bezahltes Jahr behandelt.

    Rueckgabe: Liste der Laenge ``horizon_years``; Index ``i`` ist das
    KALENDERJAHR ``base_year + i``. Das ist bewusst dieselbe Achse, die
    ``net_cashflow_series``, der Inflationspfad und die Steuer-Jahre
    (``TaxContext.calendar_year = base_calendar_year + t``) schon benutzen --
    alle vier Serien werden im Wealth-Rekursionsschritt auf demselben Index
    verrechnet (``wealth[:, t+1] = ... + cashflow[t] - liability[t]``), also
    muessen sie dieselbe Bucket-Definition haben. ADR-2b schliesst die
    Gegenrichtung (Cashflow-Architektur auf Jahrestag-Buckets umbauen)
    ausdruecklich aus, ADR-2c verlangt den Aufruf dieses Enumerators.

    ``amount_per_occurrence_rappen`` ist der PERIODENBETRAG (CHF pro Monat
    bei monatlich), NICHT der annualisierte Betrag -- die Annualisierung
    entsteht hier aus der tatsaechlichen Anzahl Faelligkeiten pro Jahr.

    ``inflation_series_bps`` wird pro Bucket kumulativ angewandt, mit
    Faktor 1.0 im Bucket ``base_year`` (User-Eingaben sind heutige Rappen) --
    dieselbe B1-Konvention wie bei Cashflows.

    ``probability_factor`` gewichtet bedingte Ziele (``probability_pct``) und
    wird PRO BUCKET gerundet, weil der Liability-Pfad pro Jahr eine ganze
    Rappenzahl sein muss. Der Gesamtbetrag ist damit per Konstruktion die
    Summe des Pfads.

    Dass diese Gewichtung hier sitzt und nicht beim Aufrufer, ist ein Fix,
    nicht Geschmack (Befund aus dem Codex-Review vom 2026-10-11, selbst
    nachgemessen): Solver und Reporting-MC wendeten sie unabhaengig an, mit
    verschiedener Granularitaet UND verschiedenem Rundungsmodus --

        Solver:    round(101 * 0.5) pro Bucket, dann summiert  -> 50+50 = 100
        Reporting: Summe 202, dann * 0.5, dann int()            ->        101

    Zwei jaehrliche Raten zu 101 Rappen bei 50 % ergaben so 100 gegen 101
    Rappen. Das ist dieselbe Solver/Reporting-Paritaetsklasse, die PR #576
    geschlossen hatte. Mit der Gewichtung im gemeinsamen Enumerator kann sie
    nicht wieder aufgehen.
    """
    years = max(0, int(horizon_years))
    if years == 0:
        return []
    amount = int(amount_per_occurrence_rappen or 0)
    if amount == 0:
        return [0] * years

    # Enddatum-Semantik, uebernommen aus recurring_outflow_window, damit
    # sich an dieser Stelle NUR die Betragsrechnung aendert:
    #   * Enddatum gesetzt -> es gewinnt, auch gegen is_ongoing.
    #   * kein Enddatum, is_ongoing -> laeuft bis zum Horizont-Ende
    #     (valid_until=None; contribution_for_year klemmt das effektive Ende
    #     ohnehin auf das jeweilige Jahresende).
    #   * kein Enddatum, nicht laufend -> genau ein Jahr ab Start.
    effective_end = end_date
    if end_date is None and not is_ongoing:
        anchor = start_date or date(int(base_year), 1, 1)
        effective_end = date(anchor.year, 12, 31)

    # frequency='einmalig' wuerde in contribution_for_year den Einmalig-Zweig
    # ziehen (normalize_nature leitet 'einmalig' aus der Frequenz ab, der
    # nature-Parameter kann das nicht ueberstimmen). Fuer einen
    # Einmalbetrag ist Einmalige_Ausgabe der eigene Zieltyp mit eigenem
    # Builder; hier ist es ein Modellinputfehler und keine stille Annahme.
    if normalize_frequency(frequency) == "einmalig":
        raise ValueError(
            "recurring_occurrence_series ist nur fuer wiederkehrende Serien "
            "zulaessig; frequency='einmalig' gehoert zum Einmal-Builder."
        )

    base = int(base_year)
    weight = float(probability_factor if probability_factor is not None else 1.0)
    # K-03: dieselbe Stichtagsgrenze wie net_cashflow_series (ADR-2-Paritaet:
    # Ziel und gleicher Cashflow belasten dieselben Buckets).
    not_before = _projection_cutoff(base)
    if inflation_series_bps:
        # zielwk2 (CIO 01.01.2027 Punkt 6): Teuerung je Zahlung auf ihren
        # Termin, exakte Laufzeit ab Stichtag (core.inflation_time, dieselbe
        # Regel wie Einmalausgabe und Vermoegensziel). Ursprung: der Stichtag;
        # eine Serie mit anderem Startjahr (Rueckblick, Tests mit festem Jahr)
        # ab dem 1. Januar ihres ersten Jahres.
        origin = not_before or date(base, 1, 1)
        series = list(inflation_series_bps)
        return [
            int(round(contribution_for_year(
                amount_rappen=amount,
                frequency=frequency,
                nature="wiederkehrend",
                valid_from=start_date.isoformat() if start_date else None,
                valid_until=effective_end.isoformat() if effective_end else None,
                year=base + offset,
                not_before=not_before,
                payment_factor=lambda due: due_inflation_factor(series, origin, due),
            ) * weight))
            for offset in range(years)
        ]
    return [
        int(round(contribution_for_year(
            amount_rappen=amount,
            frequency=frequency,
            nature="wiederkehrend",
            valid_from=start_date.isoformat() if start_date else None,
            valid_until=effective_end.isoformat() if effective_end else None,
            year=base + offset,
            inflation_factor=_compound_inflation_factor(
                inflation_series_bps, base, base + offset
            ),
            not_before=not_before,
        ) * weight))
        for offset in range(years)
    ]


def required_calendar_buckets(
    *,
    amount_per_occurrence_rappen: int,
    frequency: str | None,
    start_date: date | None,
    end_date: date | None,
    is_ongoing: bool,
    base_year: int,
) -> int:
    """Anzahl Kalenderjahr-Buckets, die die LETZTE Faelligkeit noch fasst.

    ADR-2 (2026-10-11): der Simulationshorizont muss lang genug sein, damit
    kein Ziel aus dem Fenster faellt -- aber auch nicht laenger. Aus
    ``end_date.year`` abgeleitet ist er systematisch EIN JAHR zu lang,
    sobald Monat/Tag des Enddatums vor dem Anker-Tag der Serie liegen:

        Serie 2031-10-10 .. 2056-10-03, jaehrlich
        letzte Faelligkeit 2055-10-10  -> 30 Buckets reichen
        end_date.year = 2056           -> 31 Buckets

    Ein zu langer Horizont ist nicht neutral: er gibt dem Optimizer ein
    zusaetzliches Wachstumsjahr und verschiebt damit die Allokation in
    Richtung Risiko. Betroffen waere etwa jedes zweite Mandat (jedes, dessen
    Enddatum vor dem Anker-Tag liegt).

    Rueckgabe 0 heisst "dieses Ziel begrenzt den Horizont nicht" -- ein
    laufender Strom ohne Enddatum laeuft per Definition bis zum Horizont und
    kann ihn nicht bestimmen.
    """
    if is_ongoing and end_date is None:
        return 0
    if end_date is None:
        anchor = start_date
        return 0 if anchor is None else max(1, int(anchor.year) - int(base_year) + 1)

    upper = max(1, int(end_date.year) - int(base_year) + 1)
    series = recurring_occurrence_series(
        amount_per_occurrence_rappen=max(1, int(amount_per_occurrence_rappen or 1)),
        frequency=frequency,
        start_date=start_date,
        end_date=end_date,
        is_ongoing=is_ongoing,
        base_year=base_year,
        horizon_years=upper,
    )
    paid = [i for i, value in enumerate(series) if value]
    if not paid:
        # Kein Zahlungstermin im Fenster (z.B. vollstaendig vergangen):
        # das Ziel begrenzt den Horizont nicht.
        return 0
    return paid[-1] + 1


def _convert_cf_amount_to_target_currency(
    cf,
    fx_source,
    target_currency: str,
) -> int:
    """Sprint B3 (2026-06-07): Konvertiert cf.amount_rappen zu target_currency.

    Gleiche Waehrung bleibt unveraendert. Fuer jede echte Fremdwaehrungs-
    Konvertierung ist eine explizite FX-Quelle erforderlich. Unbekannte
    Waehrungen und ungueltige effektive Kurse sind Modellinputfehler; eine
    stille 1:1-Annahme ist nicht zulaessig.
    """
    raw_amount = int(getattr(cf, "amount_rappen", 0) or 0)
    if raw_amount == 0:
        return raw_amount
    cf_currency = str(getattr(cf, "currency", "") or "CHF").upper().strip()
    if not cf_currency:
        cf_currency = "CHF"
    target = str(target_currency or "CHF").upper().strip()
    if cf_currency == target:
        return raw_amount
    label = str(getattr(cf, "label", "") or "").strip()
    if fx_source is None:
        raise ValueError(
            f"Keine FX-Quelle fuer Cashflow '{label or cf_currency}' "
            f"({cf_currency}->{target}); eine stille 1:1-Konvertierung ist "
            "nicht zulaessig."
        )
    try:
        rate = float(fx_source.cross_rate(cf_currency, target))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(
            f"Keine gueltige FX-Rate fuer Cashflow "
            f"'{label or cf_currency}' ({cf_currency}->{target}); eine "
            "stille 1:1-Konvertierung ist nicht zulaessig."
        ) from exc
    if not math.isfinite(rate) or rate <= 0.0:
        raise ValueError(
            f"Ungueltige FX-Rate fuer Cashflow '{label or cf_currency}' "
            f"({cf_currency}->{target}): {rate}."
        )
    # CCX-P3-FX: exakte Konversion (Kursverhaeltnis x10000, ares-rounding/1,
    # ISO-Exponent der Zielwaehrung) statt Gleitkomma-Rundung.
    try:
        return fx_source.convert_storage_amount(raw_amount, cf_currency, target)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(
            f"Keine gueltige FX-Rate fuer Cashflow "
            f"'{label or cf_currency}' ({cf_currency}->{target}); eine "
            "stille 1:1-Konvertierung ist nicht zulaessig."
        ) from exc


def totals_for_year(
    cashflows: list,
    year: int | None = None,
    *,
    inflation_series_bps: list[int] | None = None,
    start_year: int | None = None,
    fx_source=None,
    target_currency: str = "CHF",
    not_before: date | None = None,
) -> dict[str, int]:
    """Aggregiert alle Cashflows fuer ein Ziel-Jahr.

    Sprint B3 (2026-06-07) — Multi-Currency-Support:
        fx_source (optional fuer reine Zielwaehrungs-Cashflows): FXRateSource-
        Instanz. Fremdwaehrungs-Cashflows erfordern eine Quelle und werden von
        cf.currency auf target_currency (default 'CHF') konvertiert.

        target_currency: Ziel-Waehrung fuer die aggregierten Totals (Default CHF).
    """
    target_year = int(year or valuation_date().year)
    inflation_factor_universal = _compound_inflation_factor(
        inflation_series_bps, start_year, target_year
    )
    recurring_income = 0
    capital_inflow = 0
    recurring_expense = 0
    capital_outflow = 0
    for cf in cashflows:
        # B1: nur is_inflation_linked Cashflows werden inflationiert.
        # Aufrufer kann inflation_series_bps weglassen -> Faktor 1.0 (nominal).
        is_linked = bool(getattr(cf, "is_inflation_linked", 0))
        cf_factor = inflation_factor_universal if is_linked else 1.0
        # Sprint B3: zuerst zu target_currency konvertieren, dann annualisieren.
        # WICHTIG: Conversion VOR Inflation, damit Inflation in target_currency
        # angewendet wird (CH-Inflation auf CHF-Werte, nicht auf USD-Werte).
        amount_in_target = _convert_cf_amount_to_target_currency(
            cf, fx_source, target_currency,
        )
        amount = contribution_for_year(
            amount_rappen=amount_in_target,
            frequency=getattr(cf, "frequency", None),
            nature=getattr(cf, "nature", None),
            valid_from=getattr(cf, "valid_from", None),
            valid_until=getattr(cf, "valid_until", None),
            year=target_year,
            inflation_factor=cf_factor,
            not_before=not_before,
        )
        if amount == 0:
            continue
        one_off = _is_one_off_flow(
            frequency=getattr(cf, "frequency", None),
            nature=getattr(cf, "nature", None),
        )
        if str(getattr(cf, "cashflow_type", "")) == "Income":
            if one_off:
                capital_inflow += amount
            else:
                recurring_income += amount
        elif str(getattr(cf, "cashflow_type", "")) == "Expense":
            if one_off:
                capital_outflow += amount
            else:
                recurring_expense += amount
    income = recurring_income + capital_inflow
    expense = recurring_expense + capital_outflow
    return {
        "year": target_year,
        "recurring_income_rappen": recurring_income,
        "capital_inflow_rappen": capital_inflow,
        "income_rappen": income,
        "recurring_expense_rappen": recurring_expense,
        "capital_outflow_rappen": capital_outflow,
        "expense_rappen": expense,
        "net_rappen": income - expense,
    }


def _projection_cutoff(base_year: int) -> date | None:
    """K-03: Stichtag, ab dem Zahlungen im ersten Projektionsjahr zaehlen.

    Nur wenn die Serie im Jahr des Bewertungsstichtags beginnt; eine Serie
    mit anderem Startjahr (Rueckblick, Tests mit festem Jahr) bleibt ganz.
    """
    today = valuation_date()
    return today if int(base_year) == today.year else None


def net_cashflow_series(
    cashflows: list,
    years: int,
    start_year: int | None = None,
    *,
    inflation_series_bps: list[int] | None = None,
    fx_source=None,
    target_currency: str = "CHF",
) -> list[int]:
    """Liefert net_rappen pro Jahr ueber den Horizont.

    Sprint B3: Optionaler fx_source aktiviert Multi-Currency-Conversion.
    Backwards-Compat: ohne fx_source bleibt das alte Verhalten unveraendert.

    K-03: Beginnt die Serie im Jahr des Bewertungsstichtags, zaehlen im
    ersten Jahr nur Zahlungen ab dem Stichtag (siehe ``contribution_for_year``).
    """
    base_year = int(start_year or valuation_date().year)
    not_before = _projection_cutoff(base_year)
    return [
        totals_for_year(
            cashflows,
            base_year + offset,
            inflation_series_bps=inflation_series_bps,
            start_year=base_year,
            fx_source=fx_source,
            target_currency=target_currency,
            not_before=not_before,
        )["net_rappen"]
        for offset in range(max(0, years))
    ]


def recurring_net_cashflow_series(
    cashflows: list,
    years: int,
    start_year: int | None = None,
    *,
    inflation_series_bps: list[int] | None = None,
    fx_source=None,
    target_currency: str = "CHF",
) -> list[int]:
    """Sprint B3: fx_source + target_currency Backwards-Compat-Passthrough.

    K-03: erstes Jahr ab Bewertungsstichtag wie ``net_cashflow_series``.
    """
    base_year = int(start_year or valuation_date().year)
    not_before = _projection_cutoff(base_year)
    series = []
    for offset in range(max(0, years)):
        totals = totals_for_year(
            cashflows,
            base_year + offset,
            inflation_series_bps=inflation_series_bps,
            start_year=base_year,
            fx_source=fx_source,
            target_currency=target_currency,
            not_before=not_before,
        )
        series.append(totals["recurring_income_rappen"] - totals["recurring_expense_rappen"])
    return series


def future_value_with_cashflow_series(
    current_rappen: int,
    contribution_series_rappen: list[int],
    expected_return_bps: int,
) -> int:
    rate = expected_return_bps / 10000
    future = float(current_rappen)
    for contribution in contribution_series_rappen:
        future = future * (1 + rate) + float(contribution or 0)
    return int(round(future))
