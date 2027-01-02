"""Deterministic mortality-derived horizon (Kontrollrunde 2026-09-19).

Kontrollrunde 2026-09-21/23 (Phase 1, Mortalitaetsmodell-Vereinheitlichung)
----------------------------------------------------------------------------
Ein Audit fand ZWEI unabhaengige, um bis zu 6 Jahre voneinander abweichende
Lebenserwartungs-Modelle im selben Bericht fuer denselben Mandanten:
services.planning_horizon (flach: Geburtsjahr + fixe Konstante 83/85 Jahre,
KEIN Alters-Bezug) und dieses Modul (amtliche BFS-Sterbetafel, alters-
bedingte Median-Restlebenserwartung). Das flache Modell unterschaetzt die
Restlaufzeit ausgerechnet bei aelteren Klienten am staerksten -- die
falsche Richtung fuer ein Entnahme-/Drawdown-Tool (laengerer Horizont =
konservativer, nie kuerzerer).

Phase 1 (diese Aenderung): expected_death_year_offset_from_mandate() nimmt
jetzt optional ein `client`-Objekt entgegen und deckt damit die beiden
Faehigkeiten ab, die services.planning_horizon bisher exklusiv hatte:
- Tagesgenaues Geburtsdatum (client.date_of_birth) statt nur
  mandate.client_birth_year (Jahresgenauigkeit) -- Bevorzugt, faellt aber
  weiterhin auf client_birth_year zurueck, wenn date_of_birth fehlt.
- Partner-Beruecksichtigung (client.partner_date_of_birth/
  partner_salutation) -- Haushalts-Horizont bis zum Tod der letzten
  ueberlebenden Person (Codex-Auflage #1135: Median des letzten
  Ueberlebenden, vorher das SPAETERE der beiden Einzel-Sterbejahre).

Vollstaendig rueckwaertskompatibel: `client` defaultet auf None, jeder
bestehende Aufruf (services/portfolio_engine_payload.py,
services/mandate_model_inputs.py) verhaelt sich exakt wie vorher. Der
CH-Jurisdiktions-Gate bleibt unveraendert (siehe Kommentar unten) -- ein
Client-only-Aufruf OHNE Mandat (routers/clients.py hat einen solchen Pfad)
bleibt bewusst AUSSERHALB des Scopes dieser Funktion: ohne Mandat gibt es
keine jurisdiction, kein Mandats-Stichtag (Soll-Allokation) -- dieser
eine Aufrufer bleibt dauerhaft bei services.planning_horizon (siehe dortige
Kontrollrunde-2026-09-21-Analyse).

Vorgeschichte: services.optimizer.solver sampelte bisher pro Monte-Carlo-Pfad
ein STOCHASTISCHES Sterbealter (services.mortality.sampler.sample_age_at_death).
Nach dem simulierten Tod wurde der Cashflow eines Pfads auf 0 gesetzt, das
Vermoegen wuchs aber unveraendert weiter (Erbschafts-Fiktion). Fuer
outflow_stream/cashflow_in_year-Ziele ("reicht das Geld fuer die geplanten
Entnahmen") genuegt seither jeder fruehe simulierte Tod automatisch als
Zielerreichung -- ein Pfad der bei Jahr 2 "stirbt" endet zwangslaeufig
nicht-negativ, unabhaengig davon ob der Entnahmeplan tatsaechlich trug. Der
Zielerreichungs-Score im Report erklaerte diese Bedeutung nirgends.

User-Entscheid (Kontrollrunde 2026-09-19): die Sterbetafel dient dazu, einen
DEFAULT-Zeitpunkt zu liefern; der Berater kann ihn manuell verkuerzen/
verlaengern (Mandate.life_expectancy_year), und die Zielerreichung soll sich
mit diesem Zeitpunkt aendern (bis 70 vs. bis 100 -> unterschiedliches
Ergebnis). Das entspricht KEINER Pfad-individuellen Zufallsstreuung, sondern
EINEM einzigen, fuer alle Pfade identischen Horizont -- exakt das Modell, das
_expected_death_year_offset_from_mandate (services/portfolio_engine_payload.py)
fuer die Report-Chart-Markierung bereits nutzte, nur bisher nie an die
tatsaechliche Solver-Rechnung gekoppelt war (Divergenz Report vs. Rechnung).

Diese Datei ist die EINE Quelle fuer beide Konsumenten (Report-Anzeige UND
Solver-Rechnung), um genau diese Divergenz-Bugklasse zu vermeiden.
"""
from __future__ import annotations

import json
from datetime import date as _date
from typing import TYPE_CHECKING, Any, Sequence

from core.presentation_rounding import probability_pct  # mcq4: eine Prozentregel
from core.customer_terms import (
    LONGEVITY_QUANTILE_CONFLICT_TEXT,
    LONGEVITY_QUANTILE_STALE_CAUSE_TEXT,
    LONGEVITY_TABLE_UNVERIFIED_TEXT,
    longevity_quantile_label,
)
from core.longevity_policy import (
    DEFAULT_LONGEVITY_QUANTILE_BPS,
    LONGEVITY_POLICY_VERSION,
    LONGEVITY_QUANTILE_MEDIAN_BPS,
    LONGEVITY_QUANTILE_P80_BPS,
    comparison_quantile_bps,
    normalized_quantile_bps,
    quantile_fraction,
)
from services.mortality.bfs import BFS_PERIOD_TABLE as _BFS_TABLE
from services.mortality.bfs import BFS_TABLE_KIND, BFS_TABLE_PERIOD_LABEL, BFS_TABLE_VERIFIED, BFS_TABLE_VERSION

if TYPE_CHECKING:  # nur Annotation; zaehlt nicht als Laufzeit-Import (Ratsche)
    from config import RunContext


# MORTALITY-HORIZON-P80-LS-001 (CIO-Entscheid 2026-10-18), Version
# "2026-10-18.v1": Planungshorizont bei aktivierter Mortalitaets-Simulation
# (Mandate.use_mortality_simulation) = 80-%-Quantil der Lebensdauer, d.h.
# kleinstes t mit S(t) <= 1 - 0.80 = 0.20 -- nur 20 % der Personen (bzw.
# Paare) leben laenger als der Plan. Vorher: Median (50 % leben laenger), fuer
# einen Vermoegensverzehr die falsche, langlebigkeits-unterschaetzende
# Richtung. Bei einem Paar gilt das Quantil fuer den Tod der
# LETZTVERSTERBENDEN Person (joint-life last-survivor). Eine Aenderung dieses
# Werts ist ein Methodik-Entscheid (CIO/Data-Owner) und verlangt eine neue
# Version. Ein mandats-individuelles Quantil-Feld gibt es nicht; der
# Berater-Override bleibt Mandate.life_expectancy_year (absolutes Jahr).
# Ist die Mortalitaets-Simulation AUS, gilt der Median (siehe unten).
MORTALITY_PLANNING_QUANTILE: float = 0.80
MORTALITY_PLANNING_QUANTILE_VERSION: str = "2026-10-18.v1"

# Codex-Auflage #1135 (H-305, 24.12.2026): Median-Horizont eines PAARES =
# Median der Verteilung des Todes der LETZTVERSTERBENDEN Person, nicht das
# Maximum zweier Einzelmediane. Unter Unabhaengigkeit der beiden
# Sterblichkeiten gilt P(beide verstorben bis t) = F1(t) * F2(t); der Median
# ist das kleinste t >= 1 mit F1(t) * F2(t) >= 0.5 (S_LS(t) <= 0.5), dieselbe
# Kurve wie das 80-%-Quantil (last_survivor_survival). Einzelpersonen
# unveraendert (_bfs_death_age_offset). Das Ergebnis ist nie kuerzer als das
# Maximum der Einzelmediane (S_LS(t) >= max_i S_i(t)).
HOUSEHOLD_MEDIAN_QUANTILE: float = 0.50


# W4-4 (H-314): Planungsquantil der Lebensdauer als Firmeneinstellung
# (``Tenant.longevity_planning_quantile_bps``, erlaubt 5000/8000/9000, Standard
# der Migration = bisheriger Median, core.longevity_policy). Gilt fuer
# Einzelpersonen und Paare (Paar immer als letzte ueberlebende Person) und
# ist von der Todesmaske des Solvers (use_mortality_simulation) entkoppelt.
def planning_quantile_bps_for(mandate) -> int:
    """Planungsquantil (bp) der Firma des Mandats; ohne Mandat bzw. Firma der
    Standard der Migration. Gelesen ueber ``mandate.tenant`` (keine eigene
    Query hier; ein ungueltiger Wert ist ein Fehler, nie ein stiller Ersatz)."""
    tenant = getattr(mandate, "tenant", None) if mandate is not None else None
    value = getattr(tenant, "longevity_planning_quantile_bps", None) if tenant is not None else None
    return normalized_quantile_bps(value)


def planning_quantile_for(mandate) -> float:
    """Planungsquantil als Anteil (0.5 / 0.8 / 0.9), siehe planning_quantile_bps_for."""
    return quantile_fraction(planning_quantile_bps_for(mandate))


def longevity_quantile_conflict(mandate) -> str | None:
    """Kundentext des Konflikts, oder None. Ein Planungsstandard bis 80 % ist
    mit der Simulation vereinbar (sie rechnet mit 80 % und ist damit nie
    kuerzer); 90 % waere laenger als die Todesmaske."""
    if not mortality_simulation_enabled(mandate):
        return None
    firm = planning_quantile_bps_for(mandate)
    if firm <= LONGEVITY_QUANTILE_P80_BPS:
        return None
    return LONGEVITY_QUANTILE_CONFLICT_TEXT.format(firm=longevity_quantile_label(firm))


def _assert_no_quantile_conflict(mandate) -> None:
    """W4-4: Mortalitaets-Simulation (Todesmaske, fest 80 %) und ein laengerer
    Planungsstandard der Firma (90 %): typisiert abgelehnt
    (``LONGEVITY_QUANTILE_CONFLICT``), statt still kuerzer zu planen als die
    Firma vorgibt. Solver-Pfad: mandate_model_inputs -> fail-closed."""
    conflict = longevity_quantile_conflict(mandate)
    if conflict:
        raise LifeExpectancyUnavailableError(LONGEVITY_QUANTILE_CONFLICT, conflict)


def mandate_reference_year(mandate) -> int:
    """Das Bewertungsjahr des Laufs (t = 0 der Steuer-, Alters- und
    Mortalitaetsachse).

    GOAL-AXIS-VALUATION-YEAR-001 (CIO-Entscheid a, konsistent zu ADR-2): das
    Jahr des gebundenen Bewertungsstichtags (``services.valuation_clock``),
    dieselbe Uhr wie Cashflow-, Ziel- und Reserve-Achse; Reload, Replay und
    Bericht lesen damit den gespeicherten Stichtag. Vorher galt
    ``mandate.opened_at``: bei einem Mandat aus einem Vorjahr lagen Steuerjahr,
    Alter und Sterbe-Cutoff um (Bewertungsjahr - Eroeffnungsjahr) Jahre
    versetzt zur Spalte t. ``mandate`` bleibt Parameter der Aufrufer-Signatur.
    """
    return _bound_valuation_date().year


def _bound_valuation_date():
    """Der gebundene Bewertungsstichtag -- die eine Uhr dieses Moduls."""
    from services.valuation_clock import valuation_date

    return valuation_date()


def mandate_reference_year_remaining_months(mandate) -> int:
    """B3 (Codex H-285/H-287): Restmonate des Bewertungsjahres, Stichtagsmonat
    mitgezaehlt (14.12. -> 1, 27.03. -> 10, 01.01. -> 12).

    Dieselbe Uhr wie ``mandate_reference_year`` und dieselbe Zahl wie
    ``cashflow_timeline.valuation_year_months(Bewertungsjahr)`` (H285-01,
    Budgetkonvention fuer undatierte Jahresposten; Gleichheit fuer jeden
    Kalendertag per Test gepinnt). Der Steuerkontext des Solvers liest sie als
    Zeitanteil des dynamischen Steuerabzugs im Jahr t = 0. Hier statt als
    Import von ``cashflow_timeline``, weil die Architektur-Ratsche dem
    Aufrufer keinen weiteren Projektimport erlaubt."""
    return 13 - int(_bound_valuation_date().month)


def _normalize_bfs_sex(value: Any) -> str | None:
    """Bildet sowohl mandate.client_sex ("M"/"F") als auch
    client.salutation/partner_salutation ("Herr"/"Frau"-Freitext, siehe
    services.planning_horizon._is_male) auf das von BFS_PERIOD_TABLE.qx()
    erwartete "M"/"F" ab. Unbekannt/leer -> None (kein Cutoff fuer diese
    Person statt einer geratenen Annahme)."""
    normalized = str(value or "").strip().casefold()
    if normalized in ("m", "herr") or normalized.startswith("herr "):
        return "M"
    if normalized in ("f", "w", "frau") or normalized.startswith("frau "):
        return "F"
    return None


def _bfs_death_age_offset(current_age: int, sex: str) -> int:
    """BFS-Periodentafel MEDIAN-Restlebenserwartung: kleinste Anzahl weiterer
    Jahre, bei der die kumulierte Ueberlebenswahrscheinlichkeit auf hoechstens 50 %
    faellt.

    H-299 (Owner-Frage Q7): Untergrenze mindestens 1 Jahr Restlaufzeit, auch
    am bzw. jenseits des Tafelendes (Schluss-Tafel q(max_age) = 1: spaetestens
    im Jahr max_age stirbt jede Person). Vorher None ("kein Cutoff") ab
    Alter 119 -- ein unbefristeter Horizont fuer die aelteste Person.

    H-321 P2-6: dieselbe Grenzregel wie das Quantil und der Paar-Median
    (``quantile_offset_from_survival``: S(t) <= 0.5 mit Toleranz) statt eines
    eigenen strikten ``< 0.5``; auf der hinterlegten Tafel bitgleich (kein
    Wert liegt exakt auf 0.5, Test)."""
    return quantile_offset_from_survival(person_survival_curve(current_age, sex), HOUSEHOLD_MEDIAN_QUANTILE)


# H-318c P1-1: hoechstes plausibles Alter eines erfassten Geburtsdatums,
# dieselbe Grenze wie die Eingabepruefung (schemas/clients.py, 120 Jahre).
MAX_PLAUSIBLE_AGE_YEARS = 120


def _plausible_birth_year(date_of_birth: Any, reference_year: int | None) -> tuple[int | None, bool]:
    """(Geburtsjahr, unplausibel) eines erfassten Geburtsdatums.

    H-318c P1-1: ein Datum in der Zukunft (Geburtsjahr nach dem Bezugsjahr)
    oder ein Alter ueber MAX_PLAUSIBLE_AGE_YEARS ist kein Geburtsdatum: es wird
    nicht verwendet (kein Horizont aus einem Tippfehler wie «2064»), sondern
    als unplausibel gemeldet. Bestandsdaten vor der Eingabepruefung koennen
    solche Werte enthalten. Leer/anderes Format: (None, False) wie bisher."""
    dob = str(date_of_birth or "").strip()
    if not (len(dob) >= 4 and dob[:4].isdigit()):
        return None, False
    year = int(dob[:4])
    if reference_year is None:
        reference_year = _bound_valuation_date().year
    if year > int(reference_year) or int(reference_year) - year > MAX_PLAUSIBLE_AGE_YEARS:
        return None, True
    return year, False


def _person_birth_year_and_sex(
    *, date_of_birth: Any, salutation: Any, fallback_birth_year: Any,
    fallback_sex: Any, reference_year: int | None = None, partner: bool = False,
) -> tuple[int | None, str | None]:
    """Tagesgenaues client.date_of_birth wird bevorzugt, faellt aber auf
    mandate.client_birth_year zurueck (Jahresgenauigkeit) -- identische
    Prioritaet wie services.planning_horizon._person_life_expectancy_year.
    Analog fuer salutation vs. client_sex. Beim Partner (``partner=True``)
    zaehlt ein unplausibles Geburtsdatum (H-318c P1-1, ``_plausible_birth_year``)
    als nicht erfasst; die Hauptperson bleibt unveraendert (ihr Datum ist seit
    VALID-01 geprueft, Altbestand ueber 120 Jahre greift die Tafel-Untergrenze)."""
    if partner:
        birth_year, _ = _plausible_birth_year(date_of_birth, reference_year)
    else:
        dob = str(date_of_birth or "").strip()
        birth_year = int(dob[:4]) if len(dob) >= 4 and dob[:4].isdigit() else None
    if birth_year is None:
        fb = int(fallback_birth_year or 0)
        birth_year = fb if fb > 0 else None

    sex = _normalize_bfs_sex(salutation)
    if sex is None:
        sex = _normalize_bfs_sex(fallback_sex)
    return birth_year, sex


def _mandate_jurisdiction_outside_run(mandate) -> str:
    """Jurisdiktion des Mandats ausserhalb eines Engine-Laufs (ohne RunContext).

    [INT] 2026-12-22b: eine Stelle fuer den bisherigen Fallback (Ratsche
    test_jurisdiction_single_resolution, Inline-Fallbacks duerfen nur sinken);
    H-299 (#1135) nutzt denselben Zweig fuer die Lebenserwartungs-Quelle."""
    return str(getattr(mandate, "jurisdiction", None) or "CH")


def expected_death_year_offset_from_mandate(
    mandate, *, reference_year: int | None = None, client: Any = None,
    run_context: RunContext | None = None,
) -> int | None:
    """Erwartete Jahre-ab-reference_year bis zum Tod, oder None (kein Cutoff).

    Prioritaet 1: mandate.life_expectancy_year (Berater-Override, absolutes
        Kalenderjahr) -- muss nach reference_year liegen.
    Prioritaet 2: BFS-Periodentafel MEDIAN-Restlebenserwartung (erstes Alter, bei
        dem die Ueberlebenswahrscheinlichkeit unter 50% faellt) fuer
        CH-Mandate mit gueltigem client_birth_year/client_sex (bzw., wenn
        `client` uebergeben wird, client.date_of_birth/salutation
        bevorzugt, siehe _person_birth_year_and_sex). Ist zusaetzlich ein
        Partner erfasst (client.partner_date_of_birth/partner_salutation),
        ist das Ergebnis der Median der Lebensdauer des LETZTEN
        UEBERLEBENDEN (Codex-Auflage #1135: kleinstes t mit
        F1(t) * F2(t) >= 0.5 unter Unabhaengigkeit; vorher das Maximum der
        beiden Einzelmediane, das den Haushaltshorizont unterschaetzt).
        NUR bei Mandate.use_mortality_simulation AUS. Ist sie AN, gilt
        stattdessen MORTALITY_PLANNING_QUANTILE (80 %) der Lebensdauer, fuer
        Paare joint-life last-survivor, Partner auch via mandate.client
        (MORTALITY-HORIZON-P80-LS-001).
    Sonst: None (kein Cutoff -- konservativ unbefristeter Horizont).

    reference_year defaultet auf mandate_reference_year(mandate) wenn nicht
    explizit gesetzt. `client` ist optional und vollstaendig
    rueckwaertskompatibel (Default None: identisches Verhalten wie vor
    Kontrollrunde 2026-09-21).

    Wirft Exceptions durch statt sie zu verschlucken (Bugfix 2026-09-19: die
    vorherige Implementierung fing pauschal `except Exception: pass` und gab
    bei JEDEM Fehler still None zurueck -- fuer die reine Report-Anzeige ein
    akzeptabler konservativer Fallback, aber fuer den Solver-Pfad ein
    Fail-Open-Risiko, wenn ein aktiviertes, bereits validiertes
    Mortalitaets-Feature durch einen unerwarteten Fehler still auf
    "kein Cutoff" zurueckfaellt. Aufrufer, die den alten Report-Fallback
    wollen, faengen die Exception selbst (siehe portfolio_engine_payload.py).
    """
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)

    life_expectancy_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    if life_expectancy_year and life_expectancy_year > reference_year:
        return life_expectancy_year - reference_year

    # X2b: im Engine-Lauf kommt die Jurisdiktion aus dem RunContext
    # (== mandate.jurisdiction or "CH"); ausserhalb eines Laufs Fallback.
    if run_context is not None:
        jurisdiction = str(run_context.ensure_bound_to(mandate).jurisdiction)
    else:
        jurisdiction = _mandate_jurisdiction_outside_run(mandate)
    if jurisdiction != "CH":
        return None

    if mortality_simulation_enabled(mandate):
        # MORTALITY-HORIZON-P80-LS-001: aktiviertes Feature -> 80-%-Quantil,
        # Paar als last survivor. Der Partner wird auch ohne explizites
        # `client`-Argument ueber mandate.client gelesen, damit Solver-Cutoff
        # (mandate_model_inputs), Report-Marker (portfolio_engine_payload) und
        # Projektionshorizont (portfolio_engine_mc_simulation) identisch sind.
        _assert_no_quantile_conflict(mandate)
        return _planning_quantile_offset(
            mandate, reference_year=reference_year,
            client=_resolve_client(mandate, client),
        )

    # Dieselbe Personenauswahl wie der 80-%-Pfad (_planning_persons): Haupt-
    # person mit Rueckfall auf client_birth_year/client_sex, Partner nur aus
    # dem uebergebenen `client` und nur mit Geburtsjahr UND Geschlecht.
    # W4-4: Quantil = Planungsstandard der Firma (Standard Median, bitgleich).
    persons, _ = _planning_persons(
        mandate, reference_year=reference_year, client=client,
    )
    return _household_offset(persons, planning_quantile_bps_for(mandate))


def _household_offset(persons: Sequence[tuple[int, str]], quantile_bps: int) -> int | None:
    """Restlaufzeit des Haushalts zum Quantil ``quantile_bps``: Median exakt
    wie bisher (_median_household_offset, bitgleich), sonst kleinstes t >= 1
    mit S(t) <= 1 - p (Paar: letzte ueberlebende Person)."""
    if int(quantile_bps) == LONGEVITY_QUANTILE_MEDIAN_BPS:
        return _median_household_offset(persons)
    if not persons:
        return None
    curves = [person_survival_curve(age, sex) for age, sex in persons]
    return quantile_offset_from_survival(last_survivor_survival(curves), quantile_fraction(quantile_bps))


def _median_household_offset(persons: Sequence[tuple[int, str]]) -> int | None:
    """Median-Restlaufzeit des Haushalts: Einzelperson unveraendert
    (_bfs_death_age_offset), Paar = Median des letzten Ueberlebenden
    (Codex-Auflage #1135, siehe HOUSEHOLD_MEDIAN_QUANTILE)."""
    if not persons:
        return None
    if len(persons) == 1:
        age, sex = persons[0]
        return _bfs_death_age_offset(age, sex)
    curves = [person_survival_curve(age, sex) for age, sex in persons]
    return quantile_offset_from_survival(
        last_survivor_survival(curves), HOUSEHOLD_MEDIAN_QUANTILE,
    )


MORTALITY_MODE_DISABLED = "disabled"
MORTALITY_MODE_FIXED_OVERRIDE = "fixed_override"
MORTALITY_MODE_PLANNING_QUANTILE = "planning_quantile"


def resolve_mortality_cutoff(
    mandate, *, reference_year: int | None = None, client: Any = None,
    run_context: RunContext | None = None,
) -> tuple[str, int | None]:
    """MORT-CHANNEL-001 (Codex-Review PR #644, Vertrag 2): EINE Entscheidung
    ueber den Mortalitaets-Cutoff fuer alle Consumer.

    Rueckgabe ``(mode, offset_years)``:

    * ``("disabled", None)`` -- Mortalitaets-Simulation aus. Der Solver
      (``mortality_solver_kwargs_from_mandate`` -> ``{}``) wendet dann KEINE
      Todesmaske an; deterministische Zielanalyse, Report-MC, API und PDF
      duerfen deshalb ebenfalls keinen Cutoff anwenden -- auch nicht den
      BFS-Median oder einen gepflegten ``life_expectancy_year``. Frueher
      schnitt die Report-Zielanalyse hier am Median ab (zwei Modelle fuer
      denselben Mandatszustand).
    * ``("fixed_override", n)`` -- aktiviert, Berater-Vorgabe
      ``life_expectancy_year``.
    * ``("planning_quantile", n | None)`` -- aktiviert, 80-%-Quantil /
      Last-Survivor (MORTALITY-HORIZON-P80-LS-001).

    Der Offset ist exakt der Wert, den der Solver als
    ``mortality_fixed_offset_years`` erhaelt (gleicher Resolver, Partner via
    ``mandate.client``). Fehler propagieren (Solver-Semantik); Report-
    Aufrufer fangen sie selbst.
    """
    if not mortality_simulation_enabled(mandate):
        return MORTALITY_MODE_DISABLED, None
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    offset = expected_death_year_offset_from_mandate(
        mandate, reference_year=reference_year,
        client=_resolve_client(mandate, client), run_context=run_context,
    )
    life_expectancy_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    if life_expectancy_year and life_expectancy_year > reference_year:
        return MORTALITY_MODE_FIXED_OVERRIDE, offset
    return MORTALITY_MODE_PLANNING_QUANTILE, offset


def mortality_simulation_enabled(mandate) -> bool:
    """True nur fuer den exakt persistierten Ein-Wert (1/True), identisch zur
    True-Branch von services.mandate_model_inputs._feature_enabled. Alles
    andere behaelt das unveraenderte Legacy-Verhalten; die fail-closed-
    Validierung ungueltiger Werte bleibt in mandate_model_inputs."""
    value = getattr(mandate, "use_mortality_simulation", 0)
    return value is True or (type(value) is int and value == 1)


def _resolve_client(mandate, client: Any) -> Any:
    return client if client is not None else getattr(mandate, "client", None)


def person_survival_curve(current_age: int, sex: str) -> list[float]:
    """Diskrete Ueberlebensfunktion S(t), t = 0..(max_age - current_age + 1).

    S(0) = 1, S(t) = prod_{k<t} (1 - q(current_age + k)). Der letzte Punkt
    liegt nach der Schluss-Tafel (q(max_age) = 1) und ist damit 0 -- jedes
    Quantil existiert also innerhalb der Kurve."""
    from services.mortality.bfs import BFS_PERIOD_TABLE

    max_age = int(BFS_PERIOD_TABLE.max_age)
    age = max(0, min(int(current_age), max_age))
    survival = [1.0]
    for k in range(max_age - age + 1):
        q = float(BFS_PERIOD_TABLE.qx(age + k, sex))
        survival.append(survival[-1] * max(0.0, 1.0 - q))
    return survival


def last_survivor_survival(curves: Sequence[Sequence[float]]) -> list[float]:
    """Joint-life last-survivor: P(mindestens eine Person lebt in t).

    S_LS(t) = 1 - prod_i (1 - S_i(t)). ANNAHME: die Sterblichkeiten der
    Personen sind UNABHAENGIG (je Person die BFS-Periodentafel ihres
    Geschlechts; keine Paar-Abhaengigkeit wie gemeinsamer Lebensstil oder
    erhoehte Sterblichkeit nach Verwitwung modelliert). Kuerzere Kurven
    werden nach ihrem Ende mit 0 fortgesetzt."""
    if not curves:
        return []
    length = max(len(curve) for curve in curves)
    combined: list[float] = []
    for t in range(length):
        p_all_dead = 1.0
        for curve in curves:
            s = float(curve[t]) if t < len(curve) else 0.0
            p_all_dead *= 1.0 - s
        combined.append(1.0 - p_all_dead)
    return combined


def quantile_offset_from_survival(
    survival: Sequence[float], quantile: float = MORTALITY_PLANNING_QUANTILE,
) -> int:
    """Kleinstes t >= 1 mit S(t) <= 1 - quantile (Quantil der Lebensdauer).

    Erreicht die Kurve die Schwelle nie, ist das Ergebnis len(survival) --
    das erste Jahr nach dem letzten tabellierten Punkt (konservativ lang)."""
    threshold = 1.0 - float(quantile)
    for t in range(1, len(survival)):
        if float(survival[t]) <= threshold + 1e-12:
            return t
    return max(1, len(survival))


def primary_planning_person(
    mandate, *, reference_year: int | None = None, client: Any = None,
) -> tuple[int | None, str | None]:
    """(Geburtsjahr, Geschlecht M/F) der Hauptperson -- dieselbe Prioritaet
    wie der Horizont (client.date_of_birth/salutation vor mandate.client_birth_year/
    client_sex). H-318c P2-10: die Validierung der Mortalitaets-Simulation
    liest dieselbe Person wie der Horizont, nicht nur das Mandatsfeld."""
    if client is None:
        client = getattr(mandate, "client", None)
    return _person_birth_year_and_sex(
        date_of_birth=getattr(client, "date_of_birth", None) if client is not None else None,
        salutation=getattr(client, "salutation", None) if client is not None else None,
        fallback_birth_year=getattr(mandate, "client_birth_year", None),
        fallback_sex=getattr(mandate, "client_sex", None), reference_year=reference_year,
    )


def _planning_person_birth_years(
    mandate, *, reference_year: int, client: Any,
) -> tuple[list[tuple[int, str]], bool]:
    """(Personen als (Geburtsjahr, Geschlecht), partner_incomplete).

    partner_incomplete: es gibt Hinweise auf einen Partner (Name, Anrede oder
    Geburtsdatum), aber Geburtsjahr oder Geschlecht fehlen bzw. das
    Geburtsdatum ist unplausibel (H-318c P1-1). Der Horizont faellt dann auf
    die Einzelperson zurueck (CIO-Entscheid) und das Reasoning sagt es
    (mortality_planning_horizon_note)."""
    persons: list[tuple[int, str]] = []
    primary_birth_year, primary_sex = _person_birth_year_and_sex(
        date_of_birth=getattr(client, "date_of_birth", None) if client is not None else None,
        salutation=getattr(client, "salutation", None) if client is not None else None,
        fallback_birth_year=getattr(mandate, "client_birth_year", None),
        fallback_sex=getattr(mandate, "client_sex", None), reference_year=reference_year,
    )
    if primary_birth_year is not None and primary_sex is not None:
        persons.append((primary_birth_year, primary_sex))

    partner_incomplete = False
    if client is not None:
        partner_birth_year, partner_sex = _person_birth_year_and_sex(
            date_of_birth=getattr(client, "partner_date_of_birth", None),
            salutation=getattr(client, "partner_salutation", None),
            fallback_birth_year=None,
            fallback_sex=None, reference_year=reference_year, partner=True,
        )
        if partner_birth_year is not None and partner_sex is not None:
            persons.append((partner_birth_year, partner_sex))
        else:
            partner_incomplete = any(
                str(getattr(client, field, None) or "").strip()
                for field in (
                    "partner_date_of_birth", "partner_salutation",
                    "partner_first_name", "partner_last_name",
                )
            )
    return persons, partner_incomplete


def _planning_persons(
    mandate, *, reference_year: int, client: Any,
) -> tuple[list[tuple[int, str]], bool]:
    """(Personen als (Alter, Geschlecht), partner_incomplete) -- siehe
    ``_planning_person_birth_years``."""
    persons, partner_incomplete = _planning_person_birth_years(
        mandate, reference_year=reference_year, client=client,
    )
    return [(max(0, reference_year - year), sex) for year, sex in persons], partner_incomplete


def partner_birth_date_implausible(
    mandate=None, *, client: Any = None, reference_year: int | None = None,
) -> bool:
    """H-318c P1-1: erfasstes Partner-Geburtsdatum in der Zukunft oder mit
    Alter ueber MAX_PLAUSIBLE_AGE_YEARS (Bestandsdaten vor der Eingabepruefung).
    Der Horizont rechnet dann ohne Partner und sagt es (nie still)."""
    client = _resolve_client(mandate, client)
    if client is None:
        return False
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    return _plausible_birth_year(getattr(client, "partner_date_of_birth", None), reference_year)[1]


PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE = (
    "Geburtsdatum des Partners unplausibel (in der Zukunft oder Alter über "
    f"{MAX_PLAUSIBLE_AGE_YEARS} Jahre): Planungshorizont ohne Partner gerechnet – "
    "bitte Stammdaten korrigieren."
)


def household_horizon_note(mandate, *, client: Any = None) -> str | None:
    """Kundentext zum Haushalt des Horizonts, oder None: derzeit nur der
    Hinweis auf ein unplausibles Partner-Geburtsdatum (H-318c P1-1)."""
    if partner_birth_date_implausible(mandate, client=client):
        return PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE
    return None


def _planning_quantile_offset(
    mandate, *, reference_year: int, client: Any,
    quantile: float = MORTALITY_PLANNING_QUANTILE,
) -> int | None:
    persons, _ = _planning_persons(
        mandate, reference_year=reference_year, client=client,
    )
    if not persons:
        return None
    curves = [person_survival_curve(age, sex) for age, sex in persons]
    return quantile_offset_from_survival(
        last_survivor_survival(curves), quantile,
    )


def mortality_planning_horizon_note(
    mandate, *, reference_year: int | None = None, client: Any = None,
) -> str | None:
    """Erklaerender Reasoning-Satz zum Mortalitaets-Horizont, oder None wenn
    die Mortalitaets-Simulation nicht aktiv ist (kein Cutoff, kein Hinweis)."""
    if not mortality_simulation_enabled(mandate):
        return None
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    client = _resolve_client(mandate, client)
    offset = expected_death_year_offset_from_mandate(
        mandate, reference_year=reference_year, client=client,
    )
    consequence = (
        "Cashflows und Ausgabenziele enden danach; Vermögensziele werden "
        "weiter bewertet."
    )
    if offset is None:
        return (
            "Mortalitäts-Horizont: keine Sterbetafel anwendbar – kein "
            "Cutoff (unbefristeter Horizont)."
        )
    end_year = reference_year + offset
    life_expectancy_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    if life_expectancy_year and life_expectancy_year > reference_year:
        return (
            f"Mortalitäts-Horizont bis {end_year}: Berater-Vorgabe "
            f"(Mandat-Lebenserwartung). {consequence}"
        )
    quantile_pct = int(round(MORTALITY_PLANNING_QUANTILE * 100))
    persons, partner_incomplete = _planning_persons(
        mandate, reference_year=reference_year, client=client,
    )
    if len(persons) >= 2:
        basis = (
            f"{quantile_pct}-%-Quantil bis zum Tod der Letztversterbenden "
            f"Person des Paares (BFS {BFS_TABLE_PERIOD_LABEL}, Unabhängigkeitsannahme "
            "zwischen den beiden Sterblichkeiten)"
        )
    else:
        basis = (
            f"{quantile_pct}-%-Quantil der Lebensdauer, Einzelperson "
            f"(BFS {BFS_TABLE_PERIOD_LABEL})"
        )
        if partner_birth_date_implausible(mandate, client=client, reference_year=reference_year):
            basis += "; " + PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE.rstrip(".")
        elif partner_incomplete:
            basis += (
                "; Partner erfasst, aber ohne vollständiges Geburtsdatum/"
                "Anrede – Horizont ohne Partner gerechnet"
            )
    return (
        f"Mortalitäts-Horizont bis {end_year}: {basis} "
        f"[{MORTALITY_PLANNING_QUANTILE_VERSION}]. {consequence}"
    )


class LifeExpectancyUnavailableError(ValueError):
    """H-299: Person erfasst, aber keine amtliche Sterbetafel anwendbar.

    Typisiert statt still ``Geburtsjahr + 83/85`` (frueheres flaches Modell in
    services.planning_horizon). ``reason_code`` ist maschinenlesbar."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


LIFE_EXPECTANCY_TABLE_UNAVAILABLE = "LIFE_EXPECTANCY_TABLE_UNAVAILABLE"
LIFE_EXPECTANCY_SEX_UNKNOWN = "LIFE_EXPECTANCY_SEX_UNKNOWN"
# W4-4: Simulation (80 %) und laengerer Planungsstandard der Firma (90 %).
LONGEVITY_QUANTILE_CONFLICT = "LONGEVITY_QUANTILE_CONFLICT"
# W4-4: Tafel nicht gegen die amtliche Quelle geprueft -- Hinweis, keine Sperre.
LONGEVITY_TABLE_UNVERIFIED = "LONGEVITY_TABLE_UNVERIFIED"
# H-321 P2-8: Mandat ohne Firma -> Planungsstandard der Migration (Median),
# sichtbar als Herkunft «Standard (keine Firmeneinstellung)», nie still.
LONGEVITY_QUANTILE_DEFAULT_NO_FIRM = "LONGEVITY_QUANTILE_DEFAULT_NO_FIRM"
# Jurisdiktionen mit amtlicher Sterbetafel (BFS-Periodentafel); gleiche Regel wie
# expected_death_year_offset_from_mandate (dort: nur CH). Eine benannte Menge
# statt eines weiteren Inline-Vergleichs (Ratsche test_jurisdiction_single_resolution).
_BFS_TABLE_JURISDICTIONS = frozenset({"CH"})


def planning_life_expectancy_year(
    mandate=None, *, client: Any = None, reference_year: int | None = None,
) -> int | None:
    """H-299 (Owner-Frage Q7): EINE Quelle fuer das Lebensende-Kalenderjahr
    aller Horizonte -- Anzeige «auto» und Cashflow-/IST-Projektion
    (routers/clients.py ueber services.planning_horizon), Monte Carlo
    (portfolio_engine_mc_simulation), Solver-Cutoff und Bericht (alle ueber
    expected_death_year_offset_from_mandate).

    Rechnet exakt wie life_expectancy_year_from_mandate (Engine): Berater-
    Override > BFS-Periodentafel bedingt auf das heutige Alter (Median; bei
    aktiver Mortalitaets-Simulation 80-%-Quantil); Paar: Quantil des letzten
    Ueberlebenden (Codex-Auflage #1135); mindestens 1 Jahr Restlaufzeit.

    None nur, wenn keine Person mit Geburtsjahr erfasst ist. Ist eine Person
    erfasst, aber keine Tafel anwendbar (Jurisdiktion ohne amtliche Tafel,
    Geschlecht unbekannt), wird LifeExpectancyUnavailableError geworfen --
    kein still angenommenes Alter."""
    client = _resolve_client(mandate, client)
    year = life_expectancy_year_from_mandate(
        mandate, client=client, reference_year=reference_year,
    )
    if year is not None:
        return year
    birth_years = [
        _person_birth_year_and_sex(
            date_of_birth=getattr(client, dob, None),
            salutation=None,
            fallback_birth_year=fallback,
            fallback_sex=None,
            partner=dob == "partner_date_of_birth",
        )[0]
        for dob, fallback in (
            ("date_of_birth", getattr(mandate, "client_birth_year", None)),
            ("partner_date_of_birth", None),
        )
    ]
    if not any(birth_years):
        return None
    jurisdiction = _mandate_jurisdiction_outside_run(mandate)
    if jurisdiction not in _BFS_TABLE_JURISDICTIONS:
        raise LifeExpectancyUnavailableError(
            LIFE_EXPECTANCY_TABLE_UNAVAILABLE,
            f"Für die Jurisdiktion {jurisdiction} ist keine amtliche "
            "Sterbetafel hinterlegt; die Lebenserwartung wird nicht geschätzt.",
        )
    raise LifeExpectancyUnavailableError(
        LIFE_EXPECTANCY_SEX_UNKNOWN,
        "Anrede/Geschlecht fehlt; ohne Angabe wird keine Lebenserwartung "
        "aus der Sterbetafel abgeleitet.",
    )


# Versions-Schluessel des Horizontdatensatzes: Methode UND Tafelversion. Eine
# neue Sterbetafel (BFS_TABLE_VERSION) aendert damit den Schluessel, auch wenn
# die Methode gleich bleibt (H-310 «bfs»: 2020-2022-Naeherung -> BFS 2025).
# W4-4 (H-314 §7): v3 -- Planungsquantil als Firmeneinstellung, Vergleichsjahr,
# Tafelpruefung (neue Felder des Datensatzes).
PLANNING_HORIZON_METHOD_VERSION = "2026-12-26.planungsquantil-firma.v3"
PLANNING_HORIZON_DATASET_VERSION = f"{PLANNING_HORIZON_METHOD_VERSION}+{BFS_TABLE_VERSION}"


def planning_horizon_basis(
    mandate=None, *, client: Any = None, reference_year: int | None = None,
) -> dict | None:
    """H300-03 (Codex H-300): versionierter Horizontdatensatz zum Lebensende-
    Jahr -- Bezugsjahr, Quelle, Methode, Quantil, Paarannahme, Override und
    zum Vergleich der laengere Planungshorizont (80-%-Quantil, Paar: letzte
    ueberlebende Person). Rechnet nichts Eigenes: Jahr aus
    planning_life_expectancy_year, P80 aus _planning_quantile_offset. Kein
    stiller Zuschlag -- der laengere Horizont wird nur ausgewiesen.
    None ohne Geburtsjahr; LifeExpectancyUnavailableError wie die Quelle."""
    client = _resolve_client(mandate, client)
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    year = planning_life_expectancy_year(mandate, client=client, reference_year=reference_year)
    if year is None:
        return None
    override_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    override = bool(override_year and override_year > reference_year)
    simulation = mortality_simulation_enabled(mandate)
    persons, partner_incomplete = _planning_persons(
        mandate, reference_year=reference_year, client=client,
    )
    couple = len(persons) >= 2
    summary = longevity_planning_summary(mandate, client=client, reference_year=reference_year)
    p80 = None
    if persons:
        p80 = reference_year + _planning_quantile_offset(
            mandate, reference_year=reference_year, client=client,
        )
    p80_text = None
    planning_bps = (summary or {}).get("planning_quantile_bps")
    # W4-4: Planungsstandard der Firma ausserhalb der Simulation (nicht Median).
    firm_quantile = (not override and not simulation and planning_bps is not None
                     and planning_bps != LONGEVITY_QUANTILE_MEDIAN_BPS)
    if override:
        method, quantile = "override", None
        label = f"Ende {year} (Berater-Vorgabe im Mandat)"
        text = f"Lebensende {year}: Berater-Vorgabe im Mandat."
    elif firm_quantile:
        quantile = quantile_fraction(planning_bps)
        quantile_label = longevity_quantile_label(planning_bps)
        comparison = summary["comparison_year"]
        table = (
            f"Quelle: BFS, Sterbetafel {BFS_TABLE_PERIOD_LABEL}, Periodentafel "
            f"(konstantes Sterblichkeitsniveau), Bezugsjahr {reference_year}"
        )
        if couple:
            method = "quantile_last_survivor"
            label = f"Lebenserwartung Haushalt (letzter Überlebender, {quantile_label}) Ende {year}"
            text = (
                f"{label}. Methode: {quantile_label} der Lebensdauer der zuletzt versterbenden "
                "Person (Planungsstandard der Firma); P(beide verstorben bis t) = F₁(t)·F₂(t) "
                f"unter Unabhängigkeit der beiden Sterblichkeiten; {table}."
            )
        else:
            method = "quantile_single_person"
            label = f"Ende {year} (Lebenserwartung BFS-Sterbetafel, {quantile_label})"
            text = f"Lebensende {year}: {quantile_label} der Lebensdauer (Planungsstandard der Firma), Einzelperson; {table}."
        text += f" Zum Vergleich (Median): Ende {comparison}."
    else:
        quantile = MORTALITY_PLANNING_QUANTILE if simulation else HOUSEHOLD_MEDIAN_QUANTILE
        quantile_label = (
            f"{int(round(MORTALITY_PLANNING_QUANTILE * 100))}-%-Quantil" if simulation else "Median"
        )
        table = (
            f"Quelle: BFS, Sterbetafel {BFS_TABLE_PERIOD_LABEL}, Periodentafel "
            f"(konstantes Sterblichkeitsniveau), Bezugsjahr {reference_year}"
        )
        if couple:
            # Codex-Auflage #1135: Verteilung des letzten Ueberlebenden.
            method = "quantile_last_survivor" if simulation else "median_last_survivor"
            label = f"Lebenserwartung Haushalt (letzter Überlebender, {quantile_label}) Ende {year}"
            text = (
                f"{label}. Methode: {quantile_label} der Lebensdauer der zuletzt "
                "versterbenden Person; P(beide verstorben bis t) = F₁(t)·F₂(t) "
                "unter Unabhängigkeit der beiden Sterblichkeiten"
                + (" (Mortalitäts-Simulation aktiv)" if simulation else "")
                + f"; {table}."
            )
            p80_text = f" Längerer Planungshorizont (80-%-Quantil, letzter Überlebender): Ende {p80}."
        else:
            # H-318c P2-8: Einzelperson nie «last_survivor».
            method = "quantile_single_person" if simulation else "median_longer_living_person"
            label = f"Ende {year} (Lebenserwartung BFS-Sterbetafel)"
            how = (
                f"{quantile_label} (Mortalitäts-Simulation aktiv)"
                if simulation else "Median der Restlebenserwartung"
            )
            text = f"Lebensende {year}: {how}, Einzelperson; {table}."
            p80_text = f" Längerer Planungshorizont (80-%-Quantil): {p80}."
    if p80 is not None and p80_text:
        text += p80_text
    if summary is not None and summary.get("table_verified") is False:
        text += " " + LONGEVITY_TABLE_UNVERIFIED_TEXT
    partner_implausible = partner_birth_date_implausible(mandate, client=client, reference_year=reference_year)
    if partner_implausible:
        text += " " + PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE
    elif partner_incomplete:
        text += " Partner ohne vollständiges Geburtsdatum/Anrede: ohne Partner gerechnet."
    return {
        "version": PLANNING_HORIZON_DATASET_VERSION,
        "reference_year": reference_year,
        "source": _BFS_TABLE.name,
        "table_version": BFS_TABLE_VERSION,
        "table_period": BFS_TABLE_PERIOD_LABEL,
        "method": method,
        "quantile": quantile,
        "couple": couple,
        "partner_incomplete": partner_incomplete,
        "partner_birth_date_implausible": partner_implausible,
        "override": override,
        "year": year,
        "longevity_year_p80": p80,
        # W4-4: Planungsquantil (bp), Vergleichsjahr und -quantil, Firmen-
        # standard, Tafelpruefung (eine Quelle: longevity_planning_summary).
        **_basis_longevity_fields(summary),
        "label": label,
        "text": text,
    }


def _basis_longevity_fields(summary: dict | None) -> dict:
    keys = ("planning_quantile_bps", "planning_basis", "comparison_year", "comparison_quantile_bps",
            "firm_quantile_bps", "table_kind", "table_verified", "reason_codes")
    summary = summary or {}
    return {key: summary.get(key) for key in keys}


def longevity_planning_summary(
    mandate=None, *, client: Any = None, reference_year: int | None = None,
) -> dict | None:
    """W4-4 (H-314 §2): Planungsjahr (gewaehltes Quantil) und Vergleichsjahr
    (das jeweils andere von Median und 80-%-Wert) samt Grundlage -- die EINE
    Quelle fuer Datensatz, Payload, App, PDF und Reporting.

    Planungsjahr = ``life_expectancy_year_from_mandate`` (dieselbe Zahl wie
    Monte Carlo, Solver-Cutoff und Cashflow-Horizont). Grundlage:
    ``override`` (Berater-Vorgabe; Vergleich = Tafeljahr zum Firmenstandard),
    ``mortality_simulation`` (fest 80 %, Vergleich Median) oder ``firm``
    (Planungsstandard der Firma). None ohne Person mit Tafelbezug und ohne
    Vorgabe; der Konflikt Simulation/90 % wirft LifeExpectancyUnavailableError
    (``LONGEVITY_QUANTILE_CONFLICT``)."""
    client = _resolve_client(mandate, client)
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    if _mandate_jurisdiction_outside_run(mandate) not in _BFS_TABLE_JURISDICTIONS:
        return None
    year = life_expectancy_year_from_mandate(mandate, client=client, reference_year=reference_year)
    if year is None:
        return None
    persons, _ = _planning_persons(mandate, reference_year=reference_year, client=client)
    firm = planning_quantile_bps_for(mandate)
    override_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    if override_year and override_year > reference_year:
        basis, planning_bps, comparison_bps = "override", None, firm
    elif mortality_simulation_enabled(mandate):
        basis, planning_bps = "mortality_simulation", LONGEVITY_QUANTILE_P80_BPS
        comparison_bps = comparison_quantile_bps(planning_bps)
    else:
        basis, planning_bps = "firm", firm
        comparison_bps = comparison_quantile_bps(planning_bps)
    comparison_year = None
    if persons:
        comparison_year = reference_year + _household_offset(persons, comparison_bps)
    firm_source = "firm" if getattr(mandate, "tenant", None) is not None else "default"
    reason_codes = [] if BFS_TABLE_VERIFIED else [LONGEVITY_TABLE_UNVERIFIED]
    if firm_source == "default":
        reason_codes.append(LONGEVITY_QUANTILE_DEFAULT_NO_FIRM)
    return {
        "version": LONGEVITY_POLICY_VERSION,
        "reference_year": int(reference_year),
        "planning_year": int(year),
        "planning_quantile_bps": planning_bps,
        "planning_basis": basis,
        "comparison_year": comparison_year,
        "comparison_quantile_bps": comparison_bps if comparison_year is not None else None,
        "firm_quantile_bps": firm,
        "firm_quantile_source": firm_source,
        # H-321 P2-4: Anteil «lebt laenger» am Planungs- und Vergleichsjahr aus
        # derselben Ueberlebenskurve (ganzzahlig gerundet, Paar: letzte Person).
        "planning_share_longer_pct": _household_share_longer_pct(persons, int(year) - int(reference_year)),
        "comparison_share_longer_pct": (
            _household_share_longer_pct(persons, comparison_year - int(reference_year))
            if comparison_year is not None else None
        ),
        "couple": len(persons) >= 2,
        # H-330 H1: Alter der Personen im Bezugsjahr (Kalenderjahr minus
        # Geburtsjahr, wie S(t)) -- der Satz nennt das Alter im Jahr.
        "ages_at_reference": [int(age) for age, _sex in persons],
        "table_version": BFS_TABLE_VERSION,
        "table_period": BFS_TABLE_PERIOD_LABEL,
        "table_kind": BFS_TABLE_KIND,
        "table_verified": bool(BFS_TABLE_VERIFIED),
        "reason_code": (
            LONGEVITY_TABLE_UNVERIFIED if not BFS_TABLE_VERIFIED
            else LONGEVITY_QUANTILE_DEFAULT_NO_FIRM if firm_source == "default" else None
        ),
        "reason_codes": reason_codes,
    }


def household_survival(persons: Sequence[tuple[int, str]]) -> list[float]:
    """S(t) des Haushalts (Einzelperson: eigene Kurve, Paar: letzte ueberlebende
    Person) -- dieselbe Kurve wie die Quantile."""
    curves = [person_survival_curve(age, sex) for age, sex in persons]
    return curves[0] if len(curves) == 1 else last_survivor_survival(curves)


def _household_share_longer_pct(persons: Sequence[tuple[int, str]], offset: int) -> int | None:
    """H-321 P2-4: von 100 Personen (Paaren) gleichen Alters und Geschlechts
    leben so viele (lebt mindestens eine Person) nach ``offset`` Jahren noch:
    100 * S(offset), kaufmaennisch auf ganze Zahlen gerundet.

    mcq4: ueber DIE Prozentregel der Wahrscheinlichkeiten
    (``core.presentation_rounding.probability_pct``: HALF_UP direkt aus dem
    exakten Wert, ohne Float-Multiplikation davor -- 0.285 ergab 28 statt 29)."""
    if not persons or offset is None or offset < 0:
        return None
    survival = household_survival(persons)
    value = float(survival[offset]) if offset < len(survival) else 0.0
    return probability_pct(value)


def _table_horizon_persons(mandate) -> list[tuple[int, str]] | None:
    """Personen (Geburtsjahr, Geschlecht) des Tafel-Horizonts, oder None ohne
    Tafelbezug (kein Mandat, Berater-Override, Ausland, keine Person)."""
    if mandate is None:
        return None
    reference_year = mandate_reference_year(mandate)
    override_year = int(getattr(mandate, "life_expectancy_year", 0) or 0)
    if override_year and override_year > reference_year:
        return None
    if _mandate_jurisdiction_outside_run(mandate) not in _BFS_TABLE_JURISDICTIONS:
        return None
    persons, _ = _planning_person_birth_years(
        mandate, reference_year=reference_year,
        client=_resolve_client(mandate, None),
    )
    return persons or None


def mortality_table_snapshot_fields(mandate) -> dict:
    """Beitrag zum Input-Snapshot-Hash (H-310 «bfs», analog
    retirement_phase_snapshot_fields): die Tafelversion, NUR wenn der
    Horizont des Mandats aus der BFS-Tafel kommt (CH, Person mit Geburtsjahr
    und Geschlecht, kein Berater-Override). Ein Tafelwechsel macht damit jede
    so berechnete Empfehlung "Neuberechnung noetig", auch wenn die laengere
    Lebenserwartung die Laenge der Cashflow-Serie nicht aendert (Horizont vom
    Risikoprofil oder von Zielen bestimmt, Solver-Cutoff bei aktiver
    Mortalitaets-Simulation). Mandate ohne Tafelbezug behalten ihren Hash.

    H-318c P1-2: zusaetzlich die Personen des Horizonts (``mortality_household``:
    Geburtsjahr und Geschlecht je Person, Hauptperson zuerst, Partner danach),
    sobald sie nicht schon ueber ``mandate.client_birth_year/client_sex`` im
    Hash stehen -- der Horizont bevorzugt Geburtsdatum/Anrede des Kunden und
    rechnet den Partner mit. Vorher machte eine Aenderung von
    Partner-Geburtsdatum, Partner-Anrede oder Anrede der Hauptperson die
    Empfehlung nicht veraltet. Einzelpersonen, deren Kundendaten dem Mandat
    entsprechen, behalten ihren Hash."""
    persons = _table_horizon_persons(mandate)
    if not persons:
        return {}
    fields: dict = {"mortality_table": BFS_TABLE_VERSION}
    baseline = [(int(getattr(mandate, "client_birth_year", 0) or 0), _normalize_bfs_sex(getattr(mandate, "client_sex", None)))]
    if persons != baseline:
        fields["mortality_household"] = [list(person) for person in persons]
    fields.update(_longevity_quantile_field(mandate))
    return fields


# W4-4: Schluessel des Planungsstandards im Pruefwert und in
# ``effective_constraints_json``. Nur geschrieben, wenn der Standard den
# Horizont bestimmt und vom bisherigen Standard (Median) abweicht -- damit
# bleiben Pruefwert und Constraints aller bestehenden Laeufe bitgleich; ein
# fehlender Schluessel heisst Median (vor W4-4 gab es nur ihn).
LONGEVITY_QUANTILE_KEY = "longevity_planning_quantile_bps"


def _longevity_quantile_field(mandate) -> dict:
    if mortality_simulation_enabled(mandate):
        return {}
    firm = planning_quantile_bps_for(mandate)
    return {} if firm == DEFAULT_LONGEVITY_QUANTILE_BPS else {LONGEVITY_QUANTILE_KEY: firm}


def mortality_table_constraint_fields(mandate) -> dict:
    """Tafelversion und Personen der Allokation fuer ``effective_constraints_json``
    (H-310, H-318c): immer geschrieben, None = ohne Tafelbezug berechnet.
    Grundlage von ``mortality_table_stale_cause`` und
    ``mortality_household_stale_cause``."""
    persons = _table_horizon_persons(mandate)
    return {
        "mortality_table": BFS_TABLE_VERSION if persons else None,
        "mortality_household": [list(person) for person in persons] if persons else None,
        **(_longevity_quantile_field(mandate) if persons else {}),
    }


# H-310 «bfs» (Trockenlauf 3d): typisierter Veraltet-Grund. Wird eine
# Empfehlung wegen einer neuen Tafelversion veraltet, ist der pauschale Satz
# "Vermögen, Cashflows oder Ziele haben sich geändert" falsch.
MORTALITY_TABLE_STALE_CAUSE = (
    f"Sterbetafel aktualisiert (BFS {BFS_TABLE_PERIOD_LABEL}) – Planungshorizont neu berechnen"
)
# H-318c P1-2: typisierter Grund, wenn sich die Personen des Horizonts
# geaendert haben (Geburtsdatum oder Anrede von Hauptperson oder Partner).
HOUSEHOLD_STALE_CAUSE = (
    "Personen- oder Partnerdaten geändert (Geburtsdatum, Anrede) – Planungshorizont neu berechnen"
)
# Allokation vor H-318c (ohne gespeicherte Personen), deren Pruefwert nur
# wegen der neu gebundenen Personen nicht mehr passt: keine Aenderung
# behaupten, aber nie still frisch.
HOUSEHOLD_UNBOUND_CAUSE = (
    "Planungshorizont: Personen- und Partnerdaten neu in die Prüfung aufgenommen – "
    "Planungshorizont neu berechnen"
)


def _allocation_constraints(allocation) -> dict | None:
    try:
        constraints = json.loads(getattr(allocation, "effective_constraints_json", None) or "")
    except (TypeError, ValueError):
        return None
    return constraints if isinstance(constraints, dict) else None


def mortality_table_stale_cause(mandate, allocation) -> str | None:
    """Ursachentext, wenn die Soll-Allokation mit einer anderen Tafelversion
    berechnet wurde, als das Mandat heute nutzt; sonst None.

    Die Allokation fuehrt die Tafelversion ihres Ankers unter
    ``effective_constraints_json["mortality_table"]`` (seit H-310 immer
    geschrieben, None = ohne Tafelbezug berechnet). Fehlt der Schluessel,
    stammt sie von vor H-310 und damit aus der Vorgaengertafel. Ohne
    Tafelbezug heute (Override, Ausland, ohne Person) gibt es keinen
    Tafelgrund. Reine Lesung, keine Query."""
    current = mortality_table_snapshot_fields(mandate).get("mortality_table")
    if current is None or allocation is None:
        return None
    constraints = _allocation_constraints(allocation)
    if constraints is None:
        return None
    if "mortality_table" in constraints and constraints["mortality_table"] in (None, current):
        return None
    return MORTALITY_TABLE_STALE_CAUSE


def mortality_household_stale_cause(mandate, allocation) -> str | None:
    """H-318c P1-2: Ursachentext, wenn die Personen des Horizonts (Geburtsjahr,
    Geschlecht von Hauptperson und Partner) seit der Berechnung geaendert
    haben; sonst None. Nur mit Tafelbezug damals und heute (sonst bestimmt
    die Tafel den Horizont nicht, ein Personenwechsel ist dann kein
    Horizontgrund). Fehlt der Schluessel (vor H-318c) und bindet der
    Pruefwert heute die Personen: ``HOUSEHOLD_UNBOUND_CAUSE``."""
    if allocation is None:
        return None
    current = mortality_table_constraint_fields(mandate)["mortality_household"]
    constraints = _allocation_constraints(allocation)
    if current is None or constraints is None:
        return None
    if "mortality_household" not in constraints:
        return HOUSEHOLD_UNBOUND_CAUSE if "mortality_household" in mortality_table_snapshot_fields(mandate) else None
    stored = constraints["mortality_household"]
    if stored is None or stored == current:
        return None
    return HOUSEHOLD_STALE_CAUSE


def longevity_quantile_stale_cause(mandate, allocation) -> str | None:
    """W4-4: Ursachentext, wenn der Planungsstandard der Firma seit der
    Berechnung gewechselt hat (Muster Tafel-/Personengrund); sonst None.

    Nur mit Tafelbezug heute und damals und ohne Mortalitaets-Simulation
    (diese rechnet fest mit 80 %). Ein fehlender Schluessel ist der bisherige
    Standard (Median). Reine Lesung, keine Query."""
    if allocation is None or mortality_simulation_enabled(mandate):
        return None
    if not _table_horizon_persons(mandate):
        return None
    constraints = _allocation_constraints(allocation)
    if constraints is None or ("mortality_table" in constraints and constraints["mortality_table"] is None):
        return None
    stored = constraints.get(LONGEVITY_QUANTILE_KEY, DEFAULT_LONGEVITY_QUANTILE_BPS)
    current = planning_quantile_bps_for(mandate)
    if stored == current:
        return None
    return LONGEVITY_QUANTILE_STALE_CAUSE_TEXT.format(
        old=longevity_quantile_label(stored), new=longevity_quantile_label(current),
    )


def horizon_stale_causes(mandate, allocation) -> list[tuple[str, str]]:
    """Typisierte Horizont-Gruende einer Veraltung als ``[(kind, text)]``:
    Tafel (``mortality_table``) und Personen (``household``). Der Hinweis
    «neu in die Pruefung aufgenommen» entfaellt neben dem Tafelgrund (der
    Tafelgrund verlangt die Neuberechnung des Horizonts ohnehin)."""
    causes: list[tuple[str, str]] = []
    table = mortality_table_stale_cause(mandate, allocation)
    if table:
        causes.append(("mortality_table", table))
    household = mortality_household_stale_cause(mandate, allocation)
    if household and not (table and household == HOUSEHOLD_UNBOUND_CAUSE):
        causes.append(("household", household))
    quantile = longevity_quantile_stale_cause(mandate, allocation)
    if quantile:
        causes.append(("longevity_quantile", quantile))
    return causes


def life_expectancy_year_from_mandate(
    mandate, *, client: Any = None, reference_year: int | None = None,
) -> int | None:
    """Kontrollrunde 2026-09-23 (Phase 2, Mortalitaetsmodell-Vereinheitlichung):
    liefert dasselbe Rueckgabe-Format wie services.planning_horizon.
    life_expectancy_year_for() (absolutes Kalenderjahr statt Offset-ab-
    reference_year), damit interne Aufrufer, die bisher planning_horizon
    nutzten, per Drop-in auf die genauere BFS-Sterbetafel umgestellt werden
    koennen. Duenner Wrapper um expected_death_year_offset_from_mandate() --
    keine eigene Logik, kein Verhaltensunterschied ausser der Rueckgabeform."""
    if reference_year is None:
        reference_year = mandate_reference_year(mandate)
    offset = expected_death_year_offset_from_mandate(
        mandate, reference_year=reference_year, client=client,
    )
    return reference_year + offset if offset is not None else None
