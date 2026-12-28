"""Canonical domain rules for wealth-position classification.

The investable real-estate bucket represents listed funds/companies and REITs.
A ``WealthPosition`` with ``position_type='Immobilien'`` is instead a direct
property: it belongs to total wealth, has its own price-appreciation input and
may emit a separate rent cashflow.  Treating it as advised/investable wealth
would apply the listed-real-estate total return and the explicit rent at the
same time.
"""
from __future__ import annotations

import unicodedata

from sqlalchemy import text

from core.presentation_rounding import CURRENCY_EXPONENTS


DIRECT_REAL_ESTATE_POSITION_TYPE = "Immobilien"
EXTERNAL_WEALTH_ASSIGNMENT = "Anderes Vermögen"
MORTGAGE_POSITION_TYPE = "Hypothek"
LIABILITY_ASSIGNMENT = "Verbindlichkeit"
LIQUIDITY_POSITION_TYPE = "Liquidität"

# Historical fixtures and early SQLite installations used these labels before
# the v4 API vocabulary was frozen.  They are accepted only as explicit,
# one-way read aliases; new API writes remain constrained to the canonical
# values in ``schemas/wealth.py``.
LEGACY_DIRECT_REAL_ESTATE_POSITION_TYPES = frozenset(
    {"Immobilie", "Liegenschaft"}
)
LEGACY_LIQUIDITY_POSITION_TYPES = frozenset(
    {"Bankkonto", "Konto", "Liquiditaet"}
)
LEGACY_DEPOT_POSITION_TYPES = frozenset(
    {"Aktienportfolio", "Wertschriftendepot"}
)
LEGACY_PENSION_POSITION_TYPES = frozenset({"Pensionskasse"})
LEGACY_ADVISORY_WEALTH_ASSIGNMENTS = frozenset({"Beratungsvermoegen"})
LEGACY_EXTERNAL_WEALTH_ASSIGNMENTS = frozenset(
    {"Eigenvermögen", "Gesamtvermögen", "Vorsorge"}
)

SUPPORTED_POSITION_TYPES = frozenset(
    {
        "Depot",
        LIQUIDITY_POSITION_TYPE,
        DIRECT_REAL_ESTATE_POSITION_TYPE,
        "Vorsorge",
        "Alternative",
        MORTGAGE_POSITION_TYPE,
        "Custom",
    }
)
SUPPORTED_ASSIGNMENTS = frozenset(
    {"Beratungsvermögen", EXTERNAL_WEALTH_ASSIGNMENT, LIABILITY_ASSIGNMENT}
)


class WealthPositionSemanticsError(ValueError):
    """Raised when a position classification contradicts the model contract."""


def _canonical_text(value) -> str:
    return unicodedata.normalize("NFC", str(value or "")).strip().casefold()


def _require_exact_supported(value, supported: frozenset[str], label: str) -> str:
    raw = unicodedata.normalize("NFC", str(value or "")).strip()
    if raw not in supported:
        allowed = ", ".join(sorted(supported))
        raise WealthPositionSemanticsError(
            f"Ungültige {label} {value!r}; erlaubt sind: {allowed}."
        )
    return raw


def canonical_position_type(value) -> str:
    """Return the canonical engine type for an explicitly known legacy label."""
    raw = unicodedata.normalize("NFC", str(value or "")).strip()
    if raw in LEGACY_DIRECT_REAL_ESTATE_POSITION_TYPES:
        return DIRECT_REAL_ESTATE_POSITION_TYPE
    if raw in LEGACY_LIQUIDITY_POSITION_TYPES:
        return LIQUIDITY_POSITION_TYPE
    if raw in LEGACY_DEPOT_POSITION_TYPES:
        return "Depot"
    if raw in LEGACY_PENSION_POSITION_TYPES:
        return "Vorsorge"
    return raw


def canonical_assignment(value) -> str:
    """Return the canonical engine assignment for a known historical label."""
    raw = unicodedata.normalize("NFC", str(value or "")).strip()
    if raw in LEGACY_ADVISORY_WEALTH_ASSIGNMENTS:
        return "Beratungsvermögen"
    if raw in LEGACY_EXTERNAL_WEALTH_ASSIGNMENTS:
        return EXTERNAL_WEALTH_ASSIGNMENT
    return raw


def is_direct_real_estate_position(position_type) -> bool:
    return canonical_position_type(position_type) == DIRECT_REAL_ESTATE_POSITION_TYPE


def is_mortgage_position(position_type) -> bool:
    return _canonical_text(position_type) == _canonical_text(
        MORTGAGE_POSITION_TYPE
    )


def is_liquidity_position(position_type) -> bool:
    return canonical_position_type(position_type) == LIQUIDITY_POSITION_TYPE


def is_external_wealth_assignment(assignment) -> bool:
    return canonical_assignment(assignment) == EXTERNAL_WEALTH_ASSIGNMENT


def is_liability_assignment(assignment) -> bool:
    return _canonical_text(assignment) == _canonical_text(LIABILITY_ASSIGNMENT)


def mortgage_amortization_mode(value) -> str:
    """Return the only amortization modes the projection can account for."""
    raw = _canonical_text(value)
    if raw in {"", "keine", "none"}:
        return "none"
    if "indirekt" in raw or "indirect" in raw:
        return "indirect"
    if "direkt" in raw or "direct" in raw:
        return "direct"
    raise WealthPositionSemanticsError(
        "Unbekannter Amortisationstyp. Erlaubt sind 'Direkt', "
        "'Indirekt (Säule 3a)' oder 'Keine'."
    )


def require_supported_mortgage_amortization(
    position_type,
    amount_rappen,
    amortization_type,
) -> None:
    if not is_mortgage_position(position_type):
        return
    try:
        amount = int(amount_rappen or 0)
    except (TypeError, ValueError) as exc:
        raise WealthPositionSemanticsError(
            "Amortisation muss als ganzzahliger Rappenbetrag erfasst werden."
        ) from exc
    if amount < 0:
        raise WealthPositionSemanticsError(
            "Amortisation darf nicht negativ sein."
        )
    mode = mortgage_amortization_mode(amortization_type)
    if amount > 0 and mode == "none":
        raise WealthPositionSemanticsError(
            "Bei positiver Amortisation muss der Typ 'Direkt' oder "
            "'Indirekt (Säule 3a)' gewählt werden."
        )


# PROPERTY-RISK-MODEL-001 (Audit 2026-09-14): asset_expected_return_bps ist
# ein geteiltes Feld (schemas/wealth.py: Field(gt=-10_000, le=100_000) --
# bis 1000%/Jahr), das fuer "Alternative"-Positionen (Private Equity,
# Venture Capital etc.) bewusst weit gefasst bleibt. Fuer Direktimmobilien
# ("Immobilien") ist eine derart offene Domain nicht plausibel und wurde
# vom Audit konkret reproduziert (1000% p.a. wurde klaglos akzeptiert und
# von der Engine exponentiell fortgeschrieben).
#
# Fachentscheid (User, 2026-09-16): Direktimmobilien bleiben in der Monte-
# Carlo-Simulation bewusst DETERMINISTISCH (nur "eine Indexierung oder
# keine", keine Marktvolatilitaet) -- eine selbstbewohnte/direkt gehaltene
# Liegenschaft wird nicht wie ein kotierter Index (SXI Real Estate,
# 8.2% Vola in der bestehenden CMA-Korrelationsmatrix) gehandelt und
# schwankt nicht wie eine Aktie. Dieser Vertrag bleibt unveraendert (siehe
# services/portfolio_engine_mc_simulation.py: "Direct property and
# mortgage principal are deterministic additions ... outside CMA and
# rebalancing"). Diese Konstante schliesst nur die konkret reproduzierte
# Extremwert-Luecke der EINGABE, baut kein neues Risikomodell.
PROPERTY_EXPECTED_RETURN_BPS_MIN = -2_000  # -20% p.a.
PROPERTY_EXPECTED_RETURN_BPS_MAX = 2_000  # +20% p.a.


def require_plausible_property_expected_return(position_type, value) -> None:
    if value is None:
        return
    if canonical_position_type(position_type) != DIRECT_REAL_ESTATE_POSITION_TYPE:
        return
    if not (PROPERTY_EXPECTED_RETURN_BPS_MIN <= int(value) <= PROPERTY_EXPECTED_RETURN_BPS_MAX):
        raise WealthPositionSemanticsError(
            "asset_expected_return_bps fuer Direktimmobilien muss zwischen "
            f"{PROPERTY_EXPECTED_RETURN_BPS_MIN} und {PROPERTY_EXPECTED_RETURN_BPS_MAX} "
            "bps liegen (-20% bis +20% p.a.) -- Immobilien werden deterministisch "
            "indexiert, keine kotierte Marktschwankung."
        )


def require_supported_position_assignment(position_type, assignment) -> None:
    """Fail closed for classifications the allocation engine cannot model.

    Listed real-estate exposure belongs in a depot allocation.  The dedicated
    ``Immobilien`` position type is a direct property and must remain outside
    the tradable/advised SAA.
    """
    supported_type = _require_exact_supported(
        canonical_position_type(position_type),
        SUPPORTED_POSITION_TYPES,
        "Positionsart",
    )
    supported_assignment = _require_exact_supported(
        canonical_assignment(assignment),
        SUPPORTED_ASSIGNMENTS,
        "Zuordnung",
    )
    if (
        supported_type == DIRECT_REAL_ESTATE_POSITION_TYPE
        and supported_assignment != EXTERNAL_WEALTH_ASSIGNMENT
    ):
        raise WealthPositionSemanticsError(
            "Direktimmobilien müssen als 'Anderes Vermögen' geführt werden. "
            "Kotierte Immobilienfonds oder REITs bitte als Depot-Exposure "
            "in der Anlageklasse Immobilien erfassen."
        )
    if (
        supported_type == MORTGAGE_POSITION_TYPE
        and supported_assignment != LIABILITY_ASSIGNMENT
    ):
        raise WealthPositionSemanticsError(
            "Hypotheken müssen als 'Verbindlichkeit' geführt werden."
        )


# --- H285-15: Eingabepruefung beim Schreiben (nicht beim Lesen) ---------------
# Gleiche Regeln fuer Vermoegenspositionen, Zahlungsstroeme und Ziele; alte
# Zeilen mit solchen Werten bleiben lesbar (Response-Schemas pruefen nicht).

# Hoechstbetrag je Betrag (CHF 100 Mia.) -- dieselbe Grenze wie
# current_value_rappen der Vermoegensposition (Tippfehler mit Zusatznullen).
MAX_INPUT_AMOUNT_RAPPEN = 10_000_000_000_000
# Renditeziel hoechstens 20 % p.a.; kein Anlagemix der Hausmatrix erwartet
# auch nur annaehernd so viel.
MAX_TARGET_RETURN_BPS = 2_000
# Zeithorizont eines Ziels: DB-CHECK goals.horizon_years BETWEEN 0 AND 100.
MAX_GOAL_HORIZON_YEARS = 100


def require_label(value, *, required: bool = True):
    """Bezeichnung ohne Leerraum am Rand; leer ist nicht zulaessig."""
    if value is None and not required:
        return None
    text = str(value or "").strip()
    if not text:
        raise WealthPositionSemanticsError("Bitte eine Bezeichnung eingeben.")
    return text


def require_currency_format(value):
    """Dreistelliger ISO-Waehrungscode in Grossbuchstaben (wie die Auswahl der
    Oberflaeche); ``None`` bleibt ``None`` (Teil-Update)."""
    if value is None:
        return None
    text = str(value)
    if len(text) != 3 or not ("A" <= text[0] <= "Z" and "A" <= text[1] <= "Z" and "A" <= text[2] <= "Z"):
        raise WealthPositionSemanticsError(
            f"Ungültige Währung {value!r}: bitte einen dreistelligen ISO-Code in Grossbuchstaben "
            "angeben (z. B. CHF, EUR, USD)."
        )
    return text


def require_known_currency(db, value) -> None:
    """Waehrung muss eine von Ares gefuehrte Waehrung sein: eine ISO-Waehrung
    der Rundungstabelle (``CURRENCY_EXPONENTS``) oder eine Waehrung mit aktuell
    erfasstem Kurs. Bewusst nicht die Ersatzkurse (``DEFAULT_FX_RATES``):
    lenient FX bleibt auf Nicht-Kundenmodule beschraenkt (N-909-01)."""
    if value is None:
        return
    code = require_currency_format(value)
    if code in CURRENCY_EXPONENTS:
        return
    found = db.execute(
        text("SELECT 1 FROM fx_rates WHERE currency = :c AND is_current = 1 LIMIT 1"), {"c": code},
    ).first()
    if found is None:
        raise WealthPositionSemanticsError(
            f"Die Währung {code} ist in Ares nicht erfasst. Bitte eine angebotene Währung wählen "
            "oder zuerst einen Wechselkurs für diese Währung erfassen lassen."
        )


def require_amount_in_range(value, *, label: str = "Der Betrag"):
    if value is None:
        return None
    if int(value) > MAX_INPUT_AMOUNT_RAPPEN:
        raise WealthPositionSemanticsError(f"{label} darf höchstens 100 Milliarden betragen.")
    return value


def require_target_return_in_range(value):
    if value is None:
        return None
    if int(value) > MAX_TARGET_RETURN_BPS:
        raise WealthPositionSemanticsError(
            f"Die Zielrendite darf höchstens {MAX_TARGET_RETURN_BPS // 100} % p.a. betragen."
        )
    return value


def require_goal_horizon_in_range(value):
    if value is None:
        return None
    if int(value) > MAX_GOAL_HORIZON_YEARS:
        raise WealthPositionSemanticsError(
            f"Der Zeithorizont darf höchstens {MAX_GOAL_HORIZON_YEARS} Jahre betragen."
        )
    return value


# Auflage der unabhaengigen Abnahme 15.12.2026: die Masken senden beim
# Speichern immer alle Felder (auch unveraenderte). Eine Update-Route prueft
# die Eingaberegeln deshalb nur fuer Felder, deren Wert sich gegenueber der
# gespeicherten Zeile aendert -- ein unveraenderter Altwert (z. B. Waehrung
# HKD ohne erfassten Kurs) sperrt das Bearbeiten der uebrigen Felder nicht.
_CHANGED_INPUT_RULES = {
    "position": {},
    "cashflow": {
        "amount_rappen": require_amount_in_range,
        "gross_amount_rappen": require_amount_in_range,
        "tax_amount_rappen": require_amount_in_range,
    },
    "goal": {
        "target_return_bps": require_target_return_in_range,
        "horizon_years": require_goal_horizon_in_range,
    },
}


def require_valid_changed_inputs(db, existing, updates: dict, *, kind: str) -> None:
    """Eingaberegeln eines Updates (``kind``: position, cashflow, goal) nur auf
    den Feldern, die sich gegenueber ``existing`` aendern."""
    def changed(field: str) -> bool:
        return updates.get(field) is not None and updates[field] != getattr(existing, field, None)

    if updates.get("label") is not None and (
        str(updates["label"]).strip() != str(getattr(existing, "label", None) or "").strip()
    ):
        require_label(updates["label"])
    if kind != "goal" and changed("currency"):
        require_known_currency(db, updates["currency"])
    for field, rule in _CHANGED_INPUT_RULES[kind].items():
        if changed(field):
            rule(updates[field])


# H-299 P3 (Owner-Test 21.12.2026): automatisch abgeleitete Cashflows anpassen.
# Der Berater uebernimmt einen abgeleiteten Posten als eigene Cashflow-Zeile
# (Tabelle ``cashflows``); deren Id traegt die Herkunft strukturiert:
#     auto.<art>.<positions-id>.<token>  ->  derived:<art>:<positions-id>
# Solange diese Zeile aktiv ist (is_active=1, nicht geloescht -- unabhaengig
# vom Ein-/Ausschluss-Schalter), entfaellt der abgeleitete Posten in JEDEM Pfad
# (Liste, IST-Tabelle, Engine, Bericht, Risikofaehigkeit) samt seiner
# Projektions-Korrektur. Damit zaehlt der Betrag genau einmal. Zuruecksetzen =
# die Zeile loeschen; dann gilt wieder der automatische Vorschlag.
# Amortisation bleibt an der Quelle (Tilgungslogik der Hypothek), ebenso die
# Vermoegenssteuer-Schaetzung und die Vorsorgebezuege (Ledger).
ADJUSTABLE_DERIVED_KINDS = ("mortgage_interest", "rental_income", "liquidity_interest")
ADJUSTED_CASHFLOW_PREFIX = "auto."


def adjusted_cashflow_id(derived_id: str, token: str) -> str:
    """Id der uebernommenen Zeile fuer ``derived:<art>:<pos>``."""
    parts = str(derived_id or "").split(":")
    if len(parts) != 3 or parts[0] != "derived" or parts[1] not in ADJUSTABLE_DERIVED_KINDS or not parts[2]:
        raise ValueError(f"nicht anpassbarer abgeleiteter Cashflow: {derived_id!r}")
    if "." in parts[2] or not token or "." in token:
        raise ValueError("ungueltige Id-Bestandteile")
    return f"{ADJUSTED_CASHFLOW_PREFIX}{parts[1]}.{parts[2]}.{token}"


def adjusted_derived_target(cashflow_id) -> str | None:
    """``derived:<art>:<pos>`` fuer eine uebernommene Zeile, sonst None."""
    s = str(cashflow_id or "")
    if not s.startswith(ADJUSTED_CASHFLOW_PREFIX):
        return None
    parts = s.split(".")
    if len(parts) != 4 or parts[1] not in ADJUSTABLE_DERIVED_KINDS or not parts[2] or not parts[3]:
        return None
    return f"derived:{parts[1]}:{parts[2]}"


def adjusted_derived_ids(cashflow_rows) -> frozenset:
    """Abgeleitete Ids, die eine aktive uebernommene Zeile ersetzt. Der
    Ein-/Ausschluss-Schalter (is_included) zaehlt bewusst NICHT: auch eine
    voruebergehend ausgeschlossene Anpassung ersetzt den Vorschlag."""
    out = set()
    for cf in cashflow_rows or []:
        if getattr(cf, "deleted_at", None):
            continue
        if int(getattr(cf, "is_active", 1) or 0) != 1:
            continue
        target = adjusted_derived_target(getattr(cf, "id", None))
        if target:
            out.add(target)
    return frozenset(out)
