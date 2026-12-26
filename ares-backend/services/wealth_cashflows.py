"""Vermögensgetriebene Cashflows (2026-06-14).

Leitet aus Vermögenspositionen die periodischen Cashflows ab, die sonst nur
'im Hintergrund' existierten — damit Hypothekarzins, Amortisation, Miet- und
Zinserträge SICHTBAR im Cashflow auftauchen und in Summe/Projektion zählen.

Fachlogik (verifiziert gegen models/wealth.py + schemas/wealth.py):
  • Hypothek (position_type='Hypothek', assignment='Verbindlichkeit'):
        current_value_rappen = Schuld; mortgage_interest_rate_bps = Zinssatz.
        -> Hypothekarzins/Jahr (AUSGABE) = |Schuld| * rate_bps / 10000
        -> Amortisation/Jahr (AUSGABE)   = mortgage_amortization_rappen
  • Immobilien:
        -> Mieteinnahmen/Jahr (EINNAHME) = property_rental_income_rappen
  • Liquidität:
        -> Liquiditätszins/Jahr (EINNAHME) = current_value * liquidity_rate_bps / 10000

BEWUSST NICHT abgeleitet: reine Wertsteigerung von Depot/Alternative
(asset_expected_return_bps) — das ist Vermögenswachstum, steckt bereits in der
Verzehr-Projektion; als Cashflow wäre es Doppelzählung.

Die erzeugten Objekte sind READ-ONLY (kein DB-Eintrag) und tragen die Attribute,
die cashflow_timeline.totals_for_year/contribution_for_year via getattr liest.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import ClassVar, Optional

from core.property_gate import mortgage_projection_enabled, mortgages_without_interest_rate
from core.reason_codes import DomainError, ReasonCode
from services.wealth_position_semantics import (  # H-299 P3: Anpassungs-Ids
    ADJUSTABLE_DERIVED_KINDS,
    ADJUSTED_CASHFLOW_PREFIX,
    adjusted_cashflow_id,
    adjusted_derived_ids,
    adjusted_derived_target,
    is_direct_real_estate_position,
    is_liquidity_position,
    is_mortgage_position,
)


@dataclass
class DerivedCashflow:
    """Abgeleiteter, schreibgeschützter Cashflow aus einer Vermögensposition.

    Attribute spiegeln die von cashflow_timeline gelesenen Cashflow-Felder +
    Herkunfts-Marker (is_derived/source/origin_position_id) für die UI."""
    id: str
    client_id: str
    cashflow_type: str            # 'Income' | 'Expense'
    label: str
    amount_rappen: int
    currency: str = "CHF"
    frequency: str = "jährlich"
    nature: str = "wiederkehrend"
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    is_inflation_linked: int = 0
    notes: Optional[str] = None
    is_active: int = 1
    # Herkunft (für UI-Kennzeichnung 'automatisch aus Vermögen')
    is_derived: int = 1
    source: str = "wealth_position"
    origin_position_id: Optional[str] = None
    origin_position_type: Optional[str] = None
    # Vermögens-Topf der Quellposition ("Beratungsvermögen" / "Anderes Vermögen").
    # Macht sichtbar, dass z.B. Mieterträge aus 'Anderem Vermögen' stammen, das in
    # der Beratungs-/Allokationsansicht NICHT auftaucht — sonst wirkt eine Einnahme
    # ohne sichtbare Quelle.
    origin_assignment: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _rate_amount(value_rappen: int | None, rate_bps: int | None) -> int:
    """Periodenbetrag aus Kapital * Satz (bps). Vorzeichen-neutral (abs)."""
    v = abs(int(value_rappen or 0))
    r = int(rate_bps or 0)
    if v == 0 or r == 0:
        return 0
    return int(round(v * r / 10000.0))


REFINANCE_RATE_BPS = 300        # nach Ablauf/SARON-Frist mit 3% rechnen (User-Vorgabe 2026-06-14)
SARON_FIXED_YEARS = 5           # SARON: aktueller Satz 5 Jahre, danach 3%


def _is_direct_amortization(amortization_type) -> bool:
    # ACHTUNG: "indirekt" enthält den Substring "direkt" — daher zuerst ausschliessen.
    t = str(amortization_type or "").strip().lower()
    if "indirekt" in t or "indirect" in t:
        return False
    return "direkt" in t or "direct" in t


def _is_saron(mortgage_type) -> bool:
    t = str(mortgage_type or "").strip().lower()
    return "saron" in t or "variabel" in t or "variable" in t


def _year_of(date_str) -> int | None:
    s = str(date_str or "").strip()
    if len(s) >= 4 and s[:4].isdigit():
        return int(s[:4])
    return None


def _convert_position_rappen(
    amount_rappen: int,
    position,
    fx_source,
    target_currency: str,
) -> int:
    amount = int(amount_rappen or 0)
    if amount == 0:
        return amount
    source_currency = str(
        getattr(position, "currency", "") or "CHF"
    ).upper().strip()
    target = str(target_currency or "CHF").upper().strip()
    if source_currency == target:
        return amount
    if fx_source is None:
        raise ValueError(
            f"Keine FX-Quelle fuer Hypothekenpfad "
            f"{source_currency}->{target}; eine stille 1:1-Konvertierung "
            "ist nicht zulaessig."
        )
    try:
        rate = float(fx_source.cross_rate(source_currency, target))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Fehlender FX-Kurs {source_currency}/{target} für Hypothekenpfad."
        ) from exc
    if not math.isfinite(rate) or rate <= 0.0:
        raise ValueError(
            f"Ungueltiger FX-Kurs {source_currency}/{target} fuer "
            f"Hypothekenpfad: {rate}."
        )
    return int(round(amount * rate))


def mortgage_interest_schedule(
    *,
    debt_rappen: int,
    rate_bps: int,
    amortization_rappen: int = 0,
    amortization_type=None,
    mortgage_type=None,
    maturity_date=None,
    horizon_years: int,
    start_year: int,
    refinance_rate_bps: int = REFINANCE_RATE_BPS,
    saron_fixed_years: int = SARON_FIXED_YEARS,
    first_year_months: int = 12,
) -> list[int]:
    """Jahres-Hypothekarzins (Rappen) über ``horizon_years`` ab ``start_year``.

    Fachlogik (User-Entscheid 2026-06-14):
      • Direkte Amortisation reduziert die Schuld jährlich (Floor 0) → sinkender
        Zins. Indirekte Amortisation lässt die Schuld unverändert (fliesst in 3a).
      • Zinssatz: aktueller ``rate_bps`` bis zum Ablauf (Fix-Hypothek: bis
        ``maturity_date``; SARON/variabel: ``saron_fixed_years`` Jahre), danach
        ``refinance_rate_bps`` (3%). Ohne maturity_date bei Fix: aktueller Satz
        bleibt (kein Cutover).

    Reine Funktion (keine DB/Seiteneffekte) — Fundament für die Projektions-
    Integration (Schritt B). Index i = Jahr ``start_year + i``.
    """
    debt0 = abs(int(debt_rappen or 0))
    base_rate = int(rate_bps or 0)
    amort = abs(int(amortization_rappen or 0)) if _is_direct_amortization(amortization_type) else 0
    n = max(0, int(horizon_years or 0))
    saron = _is_saron(mortgage_type)
    maturity_year = _year_of(maturity_date)

    schedule: list[int] = []
    for i in range(n):
        year = int(start_year) + i
        # Schuld zu Jahresbeginn (direkte Amortisation reduziert linear, Floor 0;
        # im Stichtagsjahr nur um den Restjahres-Anteil, siehe
        # ``amortized_principal_rappen``).
        debt_i = max(0, debt0 - amortized_principal_rappen(amort, i, first_year_months))
        # Zinssatz dieses Jahres.
        if saron:
            rate_i = base_rate if i < int(saron_fixed_years) else int(refinance_rate_bps)
        elif maturity_year is not None:
            rate_i = base_rate if year <= maturity_year else int(refinance_rate_bps)
        else:
            rate_i = base_rate  # Fix ohne Ablaufdatum: aktueller Satz bleibt
        schedule.append(int(round(debt_i * rate_i / 10000.0)))
    return schedule


def _first_year_share(annual_rappen: int, months: int) -> int:
    """H285-01: ``annual x months / 12``, kaufmaennisch gerundet -- dieselbe
    Rechnung wie ``cashflow_timeline.valuation_year_share`` (dort zaehlt der
    abgeleitete Posten selbst; Gleichheit per Test gepinnt). Lokal, weil die
    Architektur-Ratsche diesem Modul keinen weiteren Projektimport erlaubt."""
    numerator = int(annual_rappen or 0) * max(0, min(12, int(months)))
    sign = -1 if numerator < 0 else 1
    return sign * ((2 * abs(numerator) + 12) // 24)


def amortized_principal_rappen(annual_rappen: int, years: int, first_year_months: int = 12) -> int:
    """H285-01 (Auflage Abnahme 15.12.): nach ``years`` Projektionsjahren
    kumuliert bezahlte Amortisation. Im Stichtagsjahr ist nur der
    Restjahres-Anteil faellig (``first_year_months`` / 12, wie beim Cashflow
    und beim Zins), danach der volle Jahresbetrag. Vorher sank die Schuld im
    Stichtagsjahr um das volle Jahr (12'000), bezahlt wurde 1/12 (1'000):
    11'000 Phantomvermoegen. Default 12: ``annual x years`` wie bisher."""
    years = int(years or 0)
    if years <= 0:
        return 0
    annual = abs(int(annual_rappen or 0))
    return _first_year_share(annual, first_year_months) + annual * (years - 1)


def mortgage_interest_adjustment_series(
    positions: list,
    horizon_years: int,
    start_year: int,
    *,
    fx_source=None,
    target_currency: str = "CHF",
    first_year_months: int = 12,
    adjusted_ids=frozenset(),
) -> list[int]:
    """Jahres-Anpassung der Zinslast für die PROJEKTION (Rappen, additiv auf das
    Netto-Cashflow-Series). Pro Jahr i: Summe über Hypotheken von
    (Zins_heute − Zins_Jahr_i). Positiv = weniger Zinslast (direkte Amortisation
    baut Schuld ab), negativ = mehr (Refinanzierung auf 3% nach Ablauf/SARON-Frist).

    Der statische 'heutige' Hypothekarzins steckt bereits im Cashflow-Series
    (derive_wealth_cashflows: _rate_amount(current_value_rappen,
    mortgage_interest_rate_bps) — der EINGEGEBENE, gespeicherte Satz, nicht
    der ggf. bereits verfallene Schedule-Satz); diese Serie korrigiert ihn
    jahresabhängig, ohne die heutige Cashflow-Ansicht/Summe zu verändern.

    MORTGAGE-REFINANCE-001 (Audit 2026-09-14): `base` MUSS exakt denselben
    Betrag wie die statische Basis in derive_wealth_cashflows ergeben, nicht
    schedule[0]. Ist die Laufzeit bereits vor start_year abgelaufen, liefert
    schedule[0] bereits den Refinanzierungssatz (die Schedule kennt kein
    "heute"), waehrend der abgeleitete Basis-Cashflow weiterhin den
    eingegebenen Altsatz zeigt. Mit base=schedule[0] wurde die Korrektur in
    diesem Fall faelschlich 0 und der wirksame Cashflow blieb dauerhaft beim
    Altsatz stehen, obwohl die Schedule korrekt den Refi-Satz auswies.

    H285-01: ``first_year_months`` < 12 (Projektion ab Bewertungsstichtag,
    ``cashflow_timeline.valuation_year_months``): der abgeleitete Zins zaehlt
    im Stichtagsjahr nur den Restjahres-Anteil, die Korrektur des ersten
    Jahres deshalb ebenso. Default 12 (Kalenderjahr-Ansicht): ganzes Jahr.

    H-299 P3: eine vom Berater uebernommene Zinszeile (``adjusted_ids``)
    ersetzt den statischen Posten; ihre Korrektur entfaellt."""
    n = max(0, int(horizon_years or 0))
    adj = [0] * n
    if n == 0 or not mortgage_projection_enabled():
        # K1 Property-Gate: keine Refinanzierungs-/Amortisationsprojektion.
        return adj
    for pos in positions or []:
        if getattr(pos, "deleted_at", None):
            continue
        if int(getattr(pos, "is_active", 1) or 0) != 1:
            continue
        if str(getattr(pos, "position_type", "") or "") != "Hypothek":
            continue
        if f"derived:mortgage_interest:{getattr(pos, 'id', '')}" in adjusted_ids:
            continue
        s = mortgage_interest_schedule(
            debt_rappen=getattr(pos, "current_value_rappen", 0),
            rate_bps=getattr(pos, "mortgage_interest_rate_bps", 0),
            amortization_rappen=getattr(pos, "mortgage_amortization_rappen", 0),
            amortization_type=getattr(pos, "mortgage_amortization_type", None),
            mortgage_type=getattr(pos, "mortgage_type", None),
            maturity_date=getattr(pos, "mortgage_maturity_date", None),
            horizon_years=n, start_year=start_year, first_year_months=first_year_months,
        )
        if not s:
            continue
        # Dieselbe Formel wie der statische Basis-Cashflow in
        # derive_wealth_cashflows() -- NICHT s[0], das bei bereits
        # abgelaufener Laufzeit schon den Refi-Satz enthalten kann.
        base = _rate_amount(
            getattr(pos, "current_value_rappen", 0),
            getattr(pos, "mortgage_interest_rate_bps", 0),
        )
        for i in range(n):
            adj[i] += _convert_position_rappen(
                _first_year_share(base - s[i], first_year_months) if i == 0 else base - s[i],
                pos,
                fx_source,
                target_currency,
            )
    return adj


def mortgage_amortization_adjustment_series(
    positions: list,
    horizon_years: int,
    *,
    fx_source=None,
    target_currency: str = "CHF",
    start_year: int | None = None,
    retirement_year: int | None = None,
    first_year_months: int = 12,
) -> list[int]:
    """Correct the recurring direct-amortization cashflow after payoff.

    ``derive_wealth_cashflows`` exposes the entered annual amount so the
    current cashflow view stays transparent.  A direct mortgage can, however,
    pay at most its remaining principal.  This series is added to the negative
    base cashflow and therefore contains the positive overstatement to reverse.
    Indirect amortization remains a recurring transfer into the pledged-asset
    series and is deliberately not capped here.

    KN-B / E2E2-09 (CTO-Entscheid 2026-11-19) fuer den K1-Modus (Property-Gate,
    keine Schuldabbau-/Verpfaendungsprojektion):

    * Direkte Amortisation endet, sobald die kumulierte Amortisation die heutige
      Schuld erreicht; das letzte Jahr wird anteilig gerechnet. Die Schuld
      sinkt seit K-12 genau um die bezahlten Raten (amortization_balance_series).
    * Indirekte Amortisation (Nachtrag 1) tilgt die Schuld nicht, sie fliesst in
      die Saeule 3a: sie laeuft bis und mit dem Pensionierungsjahr des Kunden
      (Ende der 3a-Einzahlungen) und endet danach. Ohne Pensionierungsjahr
      (oder ohne Startjahr) gilt die bestehende Horizontregel: sie laeuft ueber
      den ganzen Projektionshorizont.

    H285-01: ``first_year_months`` < 12 (Projektion ab Bewertungsstichtag):
    im Stichtagsjahr ist nur der Restjahres-Anteil der Amortisation faellig
    (wie beim abgeleiteten Posten selbst); die Restschuld sinkt im ersten Jahr
    nur um diesen Anteil.
    """
    n = max(0, int(horizon_years or 0))
    adjustment = [0] * n
    k1_payoff_cap = not mortgage_projection_enabled()
    for pos in positions or []:
        if getattr(pos, "deleted_at", None):
            continue
        if int(getattr(pos, "is_active", 1) or 0) != 1:
            continue
        if str(getattr(pos, "position_type", "") or "") != "Hypothek":
            continue
        direct = _is_direct_amortization(getattr(pos, "mortgage_amortization_type", None))
        if not k1_payoff_cap and not direct:
            continue
        debt = abs(int(getattr(pos, "current_value_rappen", 0) or 0))
        annual = abs(
            int(getattr(pos, "mortgage_amortization_rappen", 0) or 0)
        )
        if annual <= 0:
            continue
        if not direct:
            # Indirekt (K1): bis und mit Pensionierungsjahr, danach keine 3a-Einzahlung.
            if start_year is None or not retirement_year:
                continue
            for index in range(n):
                if int(start_year) + index > int(retirement_year):
                    due = _first_year_share(annual, first_year_months) if index == 0 else annual
                    adjustment[index] += _convert_position_rappen(due, pos, fx_source, target_currency)
            continue
        remaining = debt
        for index in range(n):
            due = _first_year_share(annual, first_year_months) if index == 0 else annual
            actual_payment = min(due, remaining)
            adjustment[index] += _convert_position_rappen(
                due - actual_payment,
                pos,
                fx_source,
                target_currency,
            )
            remaining -= actual_payment
    return adjustment


def amortization_balance_series(
    mode: str,
    debt_rappen: int,
    annual_rappen: int,
    *,
    horizon: int,
    start_year: int | None = None,
    retirement_year: int | None = None,
    first_year_months: int = 12,
) -> tuple[list[int], list[int]]:
    """K-12 (H-282): Bilanzseite der Amortisation, Index 0..horizon.

    H285-01 (Auflage 15.12., Integration K-12 x H285-01): im Stichtagsjahr
    ist nur der Restjahres-Anteil bezahlt (``first_year_months`` / 12, wie
    ``amortized_principal_rappen`` und die Ausgabe), danach das volle Jahr.

    Die Amortisation fliesst als abgeleitete Ausgabe ab
    (``derive_wealth_cashflows`` + ``mortgage_amortization_adjustment_series``).
    Ihre Gegenbuchung muss in der Gesamtvermoegens-Sicht genau gleich gross
    sein, sonst verschwindet Geld: im K1-Modus sank vorher weder die Schuld
    noch wuchs ein 3a-Gegenwert (10'000/Jahr ueber 15 Jahre = -150'000).

    * direkt: Schuld sinkt um die tatsaechlich bezahlten Raten (gedeckelt
      bei der heutigen Schuld, wie die Ausgabe).
    * indirekt: Schuld bleibt, der verpfaendete 3a-Wert waechst um die
      bezahlten Einzahlungen (0 % Rendite). Im K1-Modus enden sie mit dem
      Pensionierungsjahr, genau wie die Ausgabe; sonst ungedeckelt
      (MORTGAGE-INDIRECT-AMORTIZATION-001: cash_out == pledged_increase).

    Unveraendert gesperrt (K1): Wertsteigerung der Liegenschaft,
    Refinanzierung und Zinsabbau auf der kleineren Schuld.
    """
    n = max(0, int(horizon or 0))
    debt = max(0, int(debt_rappen or 0))
    annual = max(0, int(annual_rappen or 0))
    outstanding = [debt] * (n + 1)
    pledged = [0] * (n + 1)
    if annual <= 0 or mode not in {"direct", "indirect"}:
        return outstanding, pledged
    k1_retirement_cap = (
        not mortgage_projection_enabled() and start_year is not None and bool(retirement_year)
    )
    paid = 0
    for year in range(1, n + 1):
        flow_year = year - 1  # Ausgabe im Jahr t wirkt auf den Stand t+1
        due = _first_year_share(annual, first_year_months) if flow_year == 0 else annual
        if mode == "direct":
            paid += min(due, debt - paid)
            outstanding[year] = debt - paid
        else:
            if not (k1_retirement_cap and int(start_year) + flow_year > int(retirement_year)):
                paid += due
            pledged[year] = paid
    return outstanding, pledged


def require_mortgage_interest_rates(positions: list) -> list:
    """K1-Nachtrag 1 (N-913-01): vor Generate -- eine Hypothek mit Schuld > 0
    ohne Zinssatz wuerde still mit 0 % gerechnet. 409 mit Wegweiser statt
    stillem 0; liefert die Positionen unveraendert zurueck."""
    missing = mortgages_without_interest_rate(positions)
    if missing:
        raise DomainError(
            ReasonCode.MORTGAGE_INTEREST_RATE_MISSING,
            "Fuer die Hypothek " + ", ".join(missing) + " ist kein Zinssatz erfasst. Bitte unter "
            "Vermoegen den Zinssatz der Hypothek nachtragen; ohne Zinssatz wird keine Strategie berechnet.",
            extra={"positions": missing},
        )
    return positions


def derive_wealth_cashflows(
    positions: list, *, adjusted_ids=frozenset(), include_adjusted: bool = False,
) -> list[DerivedCashflow]:
    """Erzeugt die abgeleiteten Cashflows für eine Liste von Vermögenspositionen.

    Nur aktive (is_active==1, deleted_at is None) Positionen. Nur Posten mit
    echtem Betrag > 0 werden erzeugt (kein Rauschen).

    H-299 P3: Posten, die eine uebernommene Cashflow-Zeile ersetzt
    (``adjusted_ids``, siehe ``adjusted_derived_ids``), entfallen -- die Zeile
    selbst zaehlt als erfasster Cashflow. ``include_adjusted`` nur fuer die
    Anzeige des automatischen Vorschlags neben der Anpassung."""
    if include_adjusted:
        return _derive_wealth_cashflows_all(positions)
    return [d for d in _derive_wealth_cashflows_all(positions) if d.id not in adjusted_ids]


def _derive_wealth_cashflows_all(positions: list) -> list[DerivedCashflow]:
    out: list[DerivedCashflow] = []
    for pos in positions or []:
        if getattr(pos, "deleted_at", None):
            continue
        if int(getattr(pos, "is_active", 1) or 0) != 1:
            continue
        ptype = str(getattr(pos, "position_type", "") or "")
        pid = str(getattr(pos, "id", "") or "")
        cid = str(getattr(pos, "client_id", "") or "")
        label = str(getattr(pos, "label", "") or "").strip() or ptype or "Position"
        currency = str(getattr(pos, "currency", "") or "CHF")
        value = int(getattr(pos, "current_value_rappen", 0) or 0)
        assignment = str(getattr(pos, "assignment", "") or "").strip() or None

        def _mk(suffix: str, cf_type: str, amount: int, text: str, inflation_linked: int = 0) -> None:
            if amount <= 0:
                return
            out.append(DerivedCashflow(
                id=f"derived:{suffix}:{pid}",
                client_id=cid,
                cashflow_type=cf_type,
                label=text,
                amount_rappen=amount,
                currency=currency,
                # PROPERTY-VALUATION-001 (Audit 2026-09-14): valuation_date war
                # hier bisher als valid_from verdrahtet -- der Bewertungsstichtag
                # (WANN gilt current_value_rappen) wurde damit faelschlich zum
                # Startdatum des abgeleiteten Cashflows (WANN beginnt Zins/Miete/
                # Tilgung zu fliessen). Bei einer zukuenftig datierten Immobilie
                # stand der Principal bereits ab Jahr 0 in der Bilanz
                # (_build_external_foundation_projection zaehlt jede aktive
                # Position unconditional ab Jahr 0), waehrend die Miete erst ab
                # dem zukuenftigen valuation_date einsetzte -- widerspruechliche
                # Wirtschaftlichkeit derselben Position. Es gibt aktuell kein
                # separates Mietbeginn-/Erwerbsdatum-Feld (Fixvertrag Punkt 3,
                # eigene Owner-Decision); bis dahin bleibt der abgeleitete
                # Cashflow ohne kuenstliche Startbeschraenkung, konsistent mit
                # der Bilanzwirkung ab Jahr 0.
                valid_from=None,
                is_inflation_linked=1 if inflation_linked else 0,
                origin_position_id=pid,
                origin_position_type=ptype,
                origin_assignment=assignment,
            ))

        if is_mortgage_position(ptype):
            # K1-Nachtrag 1 (N-913-01): laufende Belastung zum erfassten Satz bzw.
            # Betrag, konstant (Refinanzierung/Schuldabbau bleiben deaktiviert).
            _mk("mortgage_interest", "Expense",
                _rate_amount(value, getattr(pos, "mortgage_interest_rate_bps", 0)),
                f"Hypothekarzins: {label}")
            _mk("mortgage_amortization", "Expense",
                abs(int(getattr(pos, "mortgage_amortization_rappen", 0) or 0)),
                f"Amortisation: {label}")
        elif is_direct_real_estate_position(ptype):
            # Mieteinnahme nur ableiten, wenn die Liegenschaft auch einen Wert > 0 hat.
            # Sonst entstünde Einkommen ohne Substanz (Wert 0 + Miete = Dateneingabe-
            # Fehler / Inkonsistenz): die IST-Cashflow-Projektion zeigte Mieterträge,
            # während Gesamt-/Beratungsvermögen die Liegenschaft mit 0 führen.
            if value > 0:
                _mk("rental_income", "Income",
                    abs(int(getattr(pos, "property_rental_income_rappen", 0) or 0)),
                    f"Mieteinnahmen: {label}",
                    inflation_linked=int(getattr(pos, "property_rental_inflation_linked", 0) or 0))
        elif is_liquidity_position(ptype):
            interest = _rate_amount(value, getattr(pos, "liquidity_interest_rate_bps", 0))
            if interest >= 0:
                _mk("liquidity_interest", "Income", interest,
                    f"Zinsertrag: {label}")
            else:
                # Negativzins / Verwahrungsentgelt (wie 2015-2022 bei CH-Banken auf
                # Bar-/Depotguthaben): ein negativer Satz ist eine Ausgabe, kein Ertrag.
                # Ohne diese Verzweigung wuerde _mk() den negativen Betrag als
                # "Rauschen" (amount <= 0) verwerfen -> Negativzins wuerde nie berechnet.
                _mk("liquidity_interest", "Expense", abs(interest),
                    f"Negativzins: {label}")

    return out


def derive_tax_cashflow(mandate, total_wealth_rappen: int) -> list[DerivedCashflow]:
    """Roadmap #39 (Standpunkt 2026-08-07): geschaetzte Vermoegenssteuer als
    optionale, abgeleitete jaehrliche Ausgabe in der deterministischen
    Cashflow-Projektion/Reserve-Berechnung.

    Opt-in ueber mandate.tax_estimate_in_cashflow_enabled (Default 0 =
    Backwards-Compat, kein Verhalten fuer Bestandsmandate).

    Nutzt DENSELBEN Tax-Regime-Resolver wie der steuer-bewusste Optimizer-
    Solver-Pfad (services.portfolio_engine_optimizer_integration.
    _build_tax_solver_kwargs) -- Kanton-Override (tax_jurisdiction='CH-GE')
    und manuelle tax_overrides_json wirken hier identisch, statt eine
    zweite, potenziell abweichende Resolution-Logik zu bauen.

    Scope bewusst NUR Vermoegenssteuer, NICHT Erwerbseinkommensteuer: das
    CH-Tax-Modul (services/tax/regimes/ch.py) bildet explizit "Pauschal-
    Mittelwerte fuer Asset-Allocation-Wirkung" ab, keine progressive
    Einkommenssteuer-Tabelle -- eine "geschaetzte Einkommensteuer" waere ohne
    echte Tarif-Stufen/Abzuege irrefuehrend genauer als sie tatsaechlich ist.

    Liefert eine leere Liste wenn: Flag aus, kein Vermoegen, keine
    tax_jurisdiction gesetzt oder das explizit konfigurierte Regime keine
    Vermoegenssteuer unterstuetzt. Eine konfigurierte, aber nicht aufloesbare
    Steuerbasis ist dagegen ein Domainfehler und wird bewusst nicht als
    steuerfreier Cashflow verschluckt (identisch zum Solver-Pfad)."""
    if not int(getattr(mandate, "tax_estimate_in_cashflow_enabled", 0) or 0):
        return []
    # Resolve the activated tax basis before wealth-dependent early returns.
    # Zero wealth must not hide a persisted, unusable opt-in configuration.
    tax_kwargs = _mandate_tax_kwargs(mandate)
    wealth = int(total_wealth_rappen or 0)
    if wealth <= 0:
        return []
    regime = tax_kwargs.get("tax_regime")
    if regime is None or not getattr(regime, "supports_wealth_tax", False):
        return []
    # TAX-CONTEXT-PARITY-001: mirror ALL context fields the solver path
    # (services.optimizer.scenario_engine) derives from the same tax_kwargs,
    # not just calendar_year -- the docstring above promises this path and
    # the solver "wirken identisch". age/is_retired feed jurisdiction-specific
    # exemptions (e.g. a future CH-Pillar-3a-aware regime, see base.py); no
    # shipped regime currently branches on them, but leaving them at their
    # dataclass defaults here would silently diverge the moment one does.
    mandate_age_at_start = tax_kwargs.get("mandate_age_at_start")
    ctx = _tax_context(
        year_index=0,
        calendar_year=int(tax_kwargs.get("base_calendar_year", 0)) or 2026,
        wealth_rappen=float(wealth),
        age=int(mandate_age_at_start) if mandate_age_at_start is not None else None,
        is_retired=bool(tax_kwargs.get("is_retired", False)),
    )
    result = regime.annual_wealth_tax(ctx)
    amount = int(round(result.amount_rappen))
    if amount <= 0:
        return []
    mandate_id = str(getattr(mandate, "id", "") or "")
    return [DerivedCashflow(
        id=f"derived:wealth_tax:{mandate_id}",
        client_id=str(getattr(mandate, "client_id", "") or ""),
        cashflow_type="Expense",
        label=f"Vermögenssteuer (geschätzt, {getattr(regime, 'display_name', 'Pauschal')})",
        amount_rappen=amount,
        currency=str(getattr(mandate, "base_currency", "") or "CHF"),
        source="tax_estimate",
        origin_position_id=None,
        origin_position_type="TaxEstimate",
        notes=(
            "Pauschale Schaetzung auf Basis des aktuellen Gesamtvermoegens "
            "(kein progressiver Tarif, keine Erwerbseinkommensteuer). "
            "Kann von der tatsaechlichen Steuerrechnung abweichen."
        ),
    )]


def _mandate_tax_kwargs(mandate) -> dict:
    """Die EINE Steuerbasis des Mandats -- derselbe Resolver wie der Solver
    (``_build_tax_solver_kwargs``; fail-closed bei nicht aufloesbarer Basis)."""
    from services.portfolio_engine_optimizer_integration import _build_tax_solver_kwargs

    return _build_tax_solver_kwargs(mandate)


def _tax_context(**fields):
    from services.tax.base import TaxContext

    return TaxContext(**fields)


@dataclass(frozen=True)
class ReportWealthTaxContract:
    """A-4 (H-283 §3): EIN Steuervertrag fuer Optimierer und Berichts-MC.

    Der Optimierer (``scenario_engine.simulate_wealth_paths``) zieht je Jahr
    nach dem Wachstum und vor dem Cashflow die Dividendensteuer auf den
    Ertragsanteil und die Vermoegenssteuer auf das positive Pfadvermoegen ab
    und ersetzt dafuer die statische Steuerschaetzung im Cashflow
    (``derive_tax_cashflow``) fuer das simulierte Vermoegen. Die
    Berichtssimulation (``_run_allocation_monte_carlo``) rechnete bisher ohne
    diese Steuer: Allokation nach Steuern gewaehlt, Erfolgsquote, Deckungsgrad,
    Faecher und Verzehr vor Steuern ausgewiesen.

    Dieser Vertrag traegt dieselbe Regime-Instanz und dieselben
    ``TaxContext``-Felder wie der Solver (``year_index = t``,
    ``calendar_year = base_calendar_year + t``, ``age = Alter_0 + t``,
    ``is_retired`` je Jahr nach ``retirement_status_series``) sowie die
    statischen Steuerscheiben, die der dynamische Abzug je Pfadfamilie
    ersetzt:

    * ``target_replaced_tax_series_rappen`` -- SOLL-Pfad: dieselbe Scheibe wie
      in der Solver-Serie (investierbares Beratungsvermoegen, ohne externe
      Reserve; TAX-DEDUP-CLAMP-001 auf das Gesamtvermoegen begrenzt);
    * ``current_replaced_tax_series_rappen`` -- IST-Pfad: Scheibe auf dem
      gesamten Beratungsvermoegen (der IST-Pfad simuliert auch die Reserve).

    Die Steuer auf nicht simuliertes (externes) Vermoegen bleibt genau wie im
    Solver als Cashflow stehen.

    Reservekonto (Auflage Abnahme 15.12.): die externe Reserve ``E`` liegt
    neben dem SOLL-Pfad (``A - E`` investiert), ist aber Kundengeld und im
    IST-Pfad mitsimuliert und mitversteuert. Fuer den SOLL-Pfad gilt deshalb
    dieselbe Steuerbasis: die statische Scheibe wird wie im IST fuer das ganze
    Beratungsvermoegen ersetzt, und die Vermoegenssteuer auf den Kontostand
    (``reserve_account_tax_rappen``) geht als Abfluss zulasten des
    investierten Pfads -- siehe ``replaced_tax_rappen(reserve_rappen=...)``.
    Vorher blieb das Reservekonto ohne aktivierte Steuerschaetzung im
    Cashflow unversteuert (ZH 35 bps, 200'000 Reserve: SOLL 997'200 gegen
    IST 996'500 nach einem Jahr).

    Satz-Naeherung: der Solver bestimmt je Jahr EINEN Satz am Median der
    positiven Pfade (``tax_mode="median"``, Performance-Vereinfachung fuer
    zehntausende Zielfunktions-Auswertungen); der Bericht bestimmt den Satz
    je Pfad am eigenen Pfadvermoegen (exakt, ~1.6 us je Aufruf). Fuer die
    ausgelieferten Pauschal-Regime (CH-Kantone, DE, Generic) ist der Satz
    vermoegensunabhaengig -- beide Wege sind dann identisch.

    Progressives Regime (Auflage Codex H-284 / H-287, A-9): haengt der Satz
    vom Vermoegen ab, weichen Median und Quantile des Berichts von der
    Steuerrechnung des Solvers ab. Der Vertrag weist das dann NICHT als
    solveridentisch aus: ``rate_is_wealth_independent()`` prueft das Regime
    selbst (kein Vertrauen in einen Klassennamen), ``basis_id()`` traegt den
    Zusatz ``_rate_differs_from_optimizer`` und ``disclosure()`` nennt die
    Abweichung statt «mit derselben Steuerbasis». Ein gemeinsames Verfahren
    fuer progressive Tarife ist nicht vereinbart.
    """

    tax_regime: object
    base_calendar_year: int
    mandate_age_at_start: int | None
    is_retired_series: tuple[bool, ...]
    target_replaced_tax_series_rappen: tuple[int, ...]
    current_replaced_tax_series_rappen: tuple[int, ...]
    # Dividendenrendite je Bucket in bps -- nur wenn der Solver-Kontext sie
    # fuehrt (heute setzt der Produktionspfad keine, dann None).
    dividend_yield_bps_per_bucket: tuple[tuple[str, float], ...] | None = None
    # B3 (Codex H-285/H-287): Restmonate des Bewertungsjahres (Stichtagsmonat
    # inklusive), derselbe Wert wie im Solver-Kontext
    # (``tax_kwargs["first_year_tax_months"]``) und wie in der statischen
    # Steuerscheibe (H285-01). Im Jahr t = 0 traegt der dynamische Abzug --
    # Pfadsteuer und Steuer auf das Reservekonto -- nur diesen Anteil. 12 =
    # volles Jahr (Stichtag im Januar, Bestand): bitidentisch wie bisher.
    first_year_tax_months: int = 12

    def first_year_tax_share(self, year_index: int) -> float:
        """Zeitanteil des dynamischen Steuerabzugs: Restmonate/12 im Jahr
        t = 0, sonst 1. Planungsannahme, keine Steuerveranlagung."""
        if int(year_index) != 0:
            return 1.0
        months = self.first_year_tax_months
        if isinstance(months, bool) or not isinstance(months, int) or not 0 <= months <= 12:
            raise ValueError(f"first_year_tax_months must be an integer 0..12, got {months!r}")
        return months / 12.0

    def tax_context(self, year_index: int, wealth_rappen: float):
        series = self.is_retired_series
        retired = bool(series[min(max(0, int(year_index)), len(series) - 1)]) if series else False
        return _tax_context(
            year_index=int(year_index),
            calendar_year=int(self.base_calendar_year) + int(year_index),
            wealth_rappen=float(wealth_rappen),
            age=(
                int(self.mandate_age_at_start) + int(year_index)
                if self.mandate_age_at_start is not None else None
            ),
            is_retired=retired,
        )

    def replaced_tax_rappen(self, year_index: int, *, current: bool, reserve_rappen: int = 0) -> int:
        """Was der Pfad im Jahr ``year_index`` vom Cashflow abzieht
        (``Cashflow - Rueckgabe``): die ersetzte statische Scheibe (negativ,
        wird also zurueckgegeben).

        ``reserve_rappen`` > 0 (nur SOLL: Kontostand des Reservekontos zu
        Jahresbeginn): Steuerbasis wie im IST -- die Scheibe des ganzen
        Beratungsvermoegens wird ersetzt und die Vermoegenssteuer auf den
        Kontostand kommt als Abfluss dazu. Ohne Reservekonto unveraendert."""
        if not current and int(reserve_rappen or 0) > 0:
            return self.replaced_tax_rappen(year_index, current=True) + (
                self.reserve_account_tax_rappen(year_index, reserve_rappen)
            )
        series = (
            self.current_replaced_tax_series_rappen if current
            else self.target_replaced_tax_series_rappen
        )
        return int(series[year_index]) if 0 <= year_index < len(series) else 0

    def reserve_account_tax_rappen(self, year_index: int, reserve_rappen: int) -> int:
        """Vermoegenssteuer des Jahres ``year_index`` auf den Kontostand des
        Reservekontos (Bargeld ohne Ertrag: keine Dividendensteuer)."""
        full = reserve_account_wealth_tax_rappen(
            self.tax_regime, self.tax_context(year_index, max(0, int(reserve_rappen or 0))), reserve_rappen,
        )
        share = self.first_year_tax_share(year_index)
        # B3: im Stichtagsjahr derselbe Zeitanteil wie die Pfadsteuer.
        return full if share == 1.0 else int(round(full * share))

    def annual_tax_rappen(self, year_index: int, bucket_values: dict, wealth_rappen: float) -> float:
        """Steuer eines Pfads im Jahr ``year_index`` (Wachstum schon gebucht,
        Cashflow noch nicht), Reihenfolge wie im Solver: Dividendensteuer auf
        den Ertragsanteil, dann Vermoegenssteuer auf das Vermoegen danach.
        Nur positives Vermoegen wird besteuert."""
        wealth = float(wealth_rappen)
        if wealth <= 0:
            return 0.0
        regime = self.tax_regime
        remaining = wealth
        if self.dividend_yield_bps_per_bucket:
            gross = float(sum(max(0, int(v)) for v in bucket_values.values()))
            yields = dict(self.dividend_yield_bps_per_bucket)
            weighted_yield_bps = (
                sum(max(0, int(bucket_values.get(k, 0))) * float(y) for k, y in yields.items()) / gross
                if gross > 0 else 0.0
            )
            if weighted_yield_bps > 0:
                ctx = self.tax_context(year_index, remaining)
                income = remaining * weighted_yield_bps / 10000.0
                div_bps = float(regime.dividend_tax(ctx, income).effective_bps)
                remaining *= 1.0 - (div_bps * weighted_yield_bps / 10000.0) / 10000.0
        if getattr(regime, "supports_wealth_tax", False):
            rate_bps = float(regime.annual_wealth_tax(self.tax_context(year_index, remaining)).effective_bps)
            if rate_bps > 0:
                remaining *= 1.0 - rate_bps / 10000.0
        # B3: im Stichtagsjahr nur der Restjahres-Anteil -- dieselbe Formel
        # wie ``scenario_engine.simulate_wealth_paths`` (grown_before_tax -
        # (grown_before_tax - grown) * Anteil).
        return (wealth - remaining) * self.first_year_tax_share(year_index)

    # Probe-Vermoegen (Rappen) fuer ``rate_is_wealth_independent``: 100'000,
    # 1 Mio., 10 Mio., 100 Mio., 1 Mrd. -- der Bereich, in dem ein Tarif
    # Stufen haben kann.
    _RATE_PROBE_WEALTH_RAPPEN: ClassVar[tuple[int, ...]] = (
        10_000_000, 100_000_000, 1_000_000_000, 10_000_000_000, 100_000_000_000,
    )

    def rate_is_wealth_independent(self) -> bool:
        """Ist der Vermoegenssteuersatz des Regimes in jedem Jahr des Vertrags
        vom Vermoegen unabhaengig (Pauschalsatz)? Nur dann rechnen Bericht
        (Satz je Pfad) und Solver (ein Satz am Median) dieselbe Steuer.

        Geprueft am Regime selbst, je Jahr der Ruhestandsserie bzw. der
        Steuerscheiben, an fuenf Vermoegen. Jeder Fehler der Probe und jede
        Abweichung heisst ``False`` (fail-closed: keine Identitaetsaussage)."""
        regime = self.tax_regime
        if not getattr(regime, "supports_wealth_tax", False):
            return True
        years = max(
            1, len(self.is_retired_series),
            len(self.target_replaced_tax_series_rappen), len(self.current_replaced_tax_series_rappen),
        )
        try:
            for year_index in range(years):
                rates = {
                    round(float(regime.annual_wealth_tax(self.tax_context(year_index, wealth)).effective_bps), 9)
                    for wealth in self._RATE_PROBE_WEALTH_RAPPEN
                }
                if len(rates) != 1:
                    return False
        except Exception:  # noqa: BLE001 -- unpruefbar ist nicht identisch
            return False
        return True

    def basis_id(self) -> str:
        base = f"per_path_rate_{type(self.tax_regime).__name__}"
        return base if self.rate_is_wealth_independent() else f"{base}_rate_differs_from_optimizer"

    def disclosure(self) -> str:
        # Steuersitz-Kennung und Pauschalsatz statt display_name (der ist
        # ASCII-transkribiert, z. B. "Zuerich", und gehoert nicht in Kundentext).
        regime_id = str(getattr(self.tax_regime, "id", "") or "")
        rate = getattr(self.tax_regime, "wealth_tax_bps_pa", None)
        detail = ", ".join(
            part for part in (
                regime_id,
                f"{float(rate) / 100:.2f} % p. a." if isinstance(rate, (int, float)) and rate > 0 else "",
            ) if part
        )
        head = (
            "Erfolgsquoten, Deckungsgrad, Vermögensfächer und Verzehr der "
            "Pfadsimulation verstehen sich nach der modellierten "
            f"Vermögenssteuer{f' ({detail})' if detail else ''}: sie wird jedes "
            "Jahr nach der Wertentwicklung auf dem positiven Vermögen des "
            "jeweiligen Pfads abgezogen"
        )
        tail = " Die Steuer auf Vermögen ausserhalb der Simulation bleibt als Ausgabe im Cashflow."
        if self.first_year_tax_share(0) != 1.0:
            # B3: der Zeitanteil ist eine Projektion, keine Veranlagung.
            tail += (
                " Im laufenden Jahr ist die Steuer anteilig für die verbleibenden "
                f"{int(self.first_year_tax_months)} von 12 Monaten angesetzt – in der "
                "Steuerschätzung des Cashflows und in der Simulation gleich. Das ist "
                "eine Planungsannahme, keine Steuerveranlagung."
            )
        if self.rate_is_wealth_independent():
            return f"{head} – mit derselben Steuerbasis, unter der die Strategie optimiert wurde.{tail}"
        # Progressiver Tarif: keine Identitaetsaussage (Auflage Codex, A-9).
        return (
            f"{head}. Der Steuersatz dieses Tarifs hängt vom Vermögen ab: die "
            "Pfadsimulation bestimmt ihn je Pfad, die Optimierung der Strategie "
            "je Jahr einheitlich am mittleren Pfad. Die Steuerrechnung der "
            "Pfadsimulation ist deshalb nicht mit jener der Optimierung "
            "identisch; Median und Bandbreiten können abweichen."
            f"{tail}"
        )


def reserve_account_wealth_tax_rappen(tax_regime, tax_context, reserve_rappen: int) -> int:
    """Vermoegenssteuer auf den Kontostand des externen Reservekontos.

    EINE Rechnung fuer Berichtssimulation, deterministische Projektion und
    Optimierer: Satz des Regimes im gegebenen ``TaxContext`` mal Kontostand,
    kaufmaennisch auf Rappen gerundet. Der Satz wird am Kontostand selbst
    bestimmt; fuer die ausgelieferten Pauschal-Regime ist er
    vermoegensunabhaengig (siehe ``ReportWealthTaxContract``)."""
    reserve = max(0, int(reserve_rappen or 0))
    if reserve <= 0 or tax_regime is None or not getattr(tax_regime, "supports_wealth_tax", False):
        return 0
    rate_bps = float(tax_regime.annual_wealth_tax(tax_context).effective_bps)
    return int(round(reserve * rate_bps / 10000.0)) if rate_bps > 0 else 0


def report_wealth_tax_contract(
    mandate,
    *,
    target_replaced_tax_series_rappen,
    current_replaced_tax_series_rappen,
) -> ReportWealthTaxContract | None:
    """Steuervertrag der Berichtssimulation aus derselben Steuerbasis wie der
    Solver (``_build_tax_solver_kwargs``); ``None`` ohne effektive Steuer --
    dann rechnet die Berichtssimulation bitidentisch wie bisher.

    Die Scheiben sind die Serien, die der Aufrufer schon fuer den Solver
    gerechnet hat (``_project_estimated_wealth_tax_cashflow``); ``None`` heisst
    keine Scheibe (Steuerschaetzung im Cashflow nicht aktiviert).
    """
    if mandate is None:
        return None
    tax_kwargs = _mandate_tax_kwargs(mandate)
    regime = tax_kwargs.get("tax_regime")
    dividend_yields = tax_kwargs.get("dividend_yield_bps_per_bucket")
    has_dividend_yields = bool(
        dividend_yields is not None and any(float(v or 0) != 0.0 for v in dividend_yields)
    )
    if regime is None or not (getattr(regime, "supports_wealth_tax", False) or has_dividend_yields):
        return None
    target_slice = tuple(int(v) for v in (target_replaced_tax_series_rappen or ()))
    current_slice = tuple(int(v) for v in (current_replaced_tax_series_rappen or ()))
    horizon = max(len(target_slice), len(current_slice))
    base_year = int(tax_kwargs.get("base_calendar_year", 2026))
    retirement_year = tax_kwargs.get("retirement_calendar_year")
    # Solver: build_optimizer_context -> retirement_status_series(base, H,
    # Pensionierungsjahr); ohne Pensionierungsjahr der statische Startstatus.
    # Gleiche Regel ``base + t >= Pensionierungsjahr`` (Paritaetstest
    # test_a4_report_tax_parity). Laenge mindestens 1 -- jenseits der Serie
    # gilt wie in ``is_retired_in_year`` der letzte Wert.
    if retirement_year is not None:
        retired_series = tuple(
            base_year + t >= int(retirement_year) for t in range(max(1, horizon))
        )
    else:
        retired_series = (bool(tax_kwargs.get("is_retired", False)),)
    age = tax_kwargs.get("mandate_age_at_start")
    return ReportWealthTaxContract(
        tax_regime=regime,
        base_calendar_year=base_year,
        mandate_age_at_start=int(age) if age is not None else None,
        is_retired_series=retired_series,
        target_replaced_tax_series_rappen=target_slice,
        current_replaced_tax_series_rappen=current_slice,
        dividend_yield_bps_per_bucket=(
            tuple(zip(("equities", "bonds", "real_estate", "alternatives", "liquidity"),
                      (float(v) for v in dividend_yields)))
            if has_dividend_yields else None
        ),
        # B3: derselbe Wert, den der Solver liest (ein Zeitanteil fuer
        # statische Scheibe, Solver und Bericht).
        first_year_tax_months=int(tax_kwargs.get("first_year_tax_months", 12)),
    )
