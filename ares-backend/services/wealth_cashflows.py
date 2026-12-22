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
from typing import Optional

from core.property_gate import mortgage_projection_enabled, mortgages_without_interest_rate
from core.reason_codes import DomainError, ReasonCode
from services.wealth_position_semantics import (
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
    Jahres deshalb ebenso. Default 12 (Kalenderjahr-Ansicht): ganzes Jahr."""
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
      bleibt in der Bilanz konstant (konservativ, bis Property-P1).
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


def derive_wealth_cashflows(positions: list) -> list[DerivedCashflow]:
    """Erzeugt die abgeleiteten Cashflows für eine Liste von Vermögenspositionen.

    Nur aktive (is_active==1, deleted_at is None) Positionen. Nur Posten mit
    echtem Betrag > 0 werden erzeugt (kein Rauschen)."""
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
    from services.portfolio_engine_optimizer_integration import _build_tax_solver_kwargs

    tax_kwargs = _build_tax_solver_kwargs(mandate)
    wealth = int(total_wealth_rappen or 0)
    if wealth <= 0:
        return []
    regime = tax_kwargs.get("tax_regime")
    if regime is None or not getattr(regime, "supports_wealth_tax", False):
        return []
    from services.tax.base import TaxContext

    # TAX-CONTEXT-PARITY-001: mirror ALL context fields the solver path
    # (services.optimizer.scenario_engine) derives from the same tax_kwargs,
    # not just calendar_year -- the docstring above promises this path and
    # the solver "wirken identisch". age/is_retired feed jurisdiction-specific
    # exemptions (e.g. a future CH-Pillar-3a-aware regime, see base.py); no
    # shipped regime currently branches on them, but leaving them at their
    # dataclass defaults here would silently diverge the moment one does.
    mandate_age_at_start = tax_kwargs.get("mandate_age_at_start")
    ctx = TaxContext(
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
