"""FXRateSource — liefert Wechselkurse zu CHF (Basis-Waehrung Ares).

Konvention: rate ist 'wie viele CHF pro 1 Einheit Fremdwaehrung'.
- EUR-Rate 0.95 → 1 EUR = 0.95 CHF
- USD-Rate 0.88 → 1 USD = 0.88 CHF

Cross-Rates werden via CHF berechnet (EUR → USD = EUR/CHF / USD/CHF).

Default-Rates sind empirische 2026-Mittelwerte. Phase 2 wird Berater
die Rates pflegen lassen (admin-UI + DB-Persistenz).

Spec: docs/planning/2026-05-17-sprint-9-multi-currency.md
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Mapping

from datetime import date, datetime, timedelta

from sqlalchemy import text

from core.customer_terms import fx_basis_blocked_text  # mcq4 (O1)
from core.evidence import SCHEME_V1_ASCII_STR_DEFAULT, evidence_hash
from core.presentation_rounding import CURRENCY_EXPONENTS, STORAGE_EXPONENT
from core.reason_codes import DomainError, ReasonCode


# Default-Wechselkurse zu CHF (Stand 2026, approximative Mittelwerte).
# Format: {currency: rate_in_chf} d.h. 1 Einheit currency = rate CHF.
DEFAULT_FX_RATES: dict[str, float] = {
    "CHF": 1.0,        # Identity
    "EUR": 0.95,
    "USD": 0.88,
    "GBP": 1.10,
    "JPY": 0.0063,
    "CAD": 0.65,
    "AUD": 0.58,
    "SGD": 0.66,
    "HKD": 0.113,
    "CNY": 0.12,
    "SEK": 0.084,
    "NOK": 0.082,
    "DKK": 0.128,
}

# A hard-coded rate set is only admissible in model calculations if its exact
# version is exposed to (and therefore can be included in) the model-input
# hash.  Changing any default rate requires a new version identifier.
DEFAULT_FX_RATE_SET_VERSION = "default_fx_rates_2026_v1"


RATE_SCALE = 10_000


def half_up_div(numerator: int, denominator: int) -> int:
    """``ares-rounding/1``: half-up symmetrisch vom Nullpunkt weg (exakt)."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    quotient, remainder = divmod(abs(int(numerator)), int(denominator))
    if 2 * remainder >= denominator:
        quotient += 1
    return -quotient if numerator < 0 and quotient else quotient


def currency_exponent(currency: str) -> int:
    """ISO-4217-Minor-Unit-Exponent (G7-Tabelle); unbekannt -> ValueError."""
    code = str(currency or "").upper().strip()
    if code not in CURRENCY_EXPONENTS:
        raise ValueError(f"Kein Minor-Unit-Exponent fuer Waehrung {code or '(leer)'}")
    return CURRENCY_EXPONENTS[code]


# K-25b: Speichermassstab der Kurse. Ein Kurs ist eine exakte Ganzzahl in
# Einheiten von 10^-10 CHF je Einheit Fremdwaehrung (wie Betraege in Rappen:
# Ganzzahl, kein Float). Zehn Dezimalen geben auch fuer JPY (~0.0057) acht
# gueltige Stellen. Das fruehere Format x10000 (vier Dezimalen) liess fuer JPY
# nur 0.0056 oder 0.0057 zu -- bis 0.9 % neben dem Kurs.
RATE_E10_SCALE = 10 ** 10
LEGACY_RATE_STEP = RATE_E10_SCALE // RATE_SCALE  # 10^6: ein Schritt des Altformats
MAX_RATE_X10000 = 10_000_000  # API-Vertrag: Kurs <= 1000
MAX_RATE_E10 = MAX_RATE_X10000 * LEGACY_RATE_STEP


def convert_storage_amount(
    amount_minor: int, *, rate_from: int, rate_to: int, target_currency: str,
) -> int:
    """CCX-P3-FX: Speicherbetrag (Faktor 100) -> Speicherbetrag der Zielwaehrung.

    Exakt ueber das ganzzahlige Kursverhaeltnis ``rate_from / rate_to`` (beide
    Kurse zu CHF im SELBEN ganzzahligen Massstab, K-25b: 10^10); Zielwert in
    ISO-Minor-Units = amount/100 * rate_from/rate_to * 10^e, gerundet nach
    ``ares-rounding/1`` (half-up symmetrisch), dann zurueck auf Exponent 2.
    """
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise ValueError("amount_minor must be an int")
    exponent = currency_exponent(target_currency)
    numerator = int(amount_minor) * int(rate_from) * 10 ** exponent
    denominator = 10 ** STORAGE_EXPONENT * int(rate_to)
    return half_up_div(numerator, denominator) * 10 ** (STORAGE_EXPONENT - exponent)


def rate_x10000(rate: float, currency: str) -> int:
    """Altformat: Kurs als exakte Ganzzahl x10000 (nur fuer Kurse, die auf vier
    Dezimalen belegt sind; sonst ValueError). Neue Leser: ``rate_e10``."""
    from_text = Decimal(repr(float(rate))) * RATE_SCALE
    if from_text != from_text.to_integral_value() or from_text <= 0:
        raise ValueError(f"FX-Kurs fuer {currency} ist nicht auf vier Dezimalen belegt: {rate!r}")
    return int(from_text)


def rate_e10(rate: float, currency: str) -> int:
    """K-25b: Kurs (CHF je Einheit) als exakte Ganzzahl x10^10. Kein stilles
    Runden: mehr als zehn Dezimalen sind in diesem Speicherformat kein
    belegter Kurs (ValueError)."""
    from_text = Decimal(repr(float(rate))) * RATE_E10_SCALE
    if from_text != from_text.to_integral_value() or from_text <= 0:
        raise ValueError(f"FX-Kurs fuer {currency} ist nicht auf zehn Dezimalen belegt: {rate!r}")
    return int(from_text)


def legacy_rate_x10000(value_e10: int) -> int:
    """Gerundeter Altwert (vier Dezimalen, half-up) eines exakten Kurses,
    mindestens 1: eine Nullzeile wird nie gespeichert (FX-REF-001)."""
    return max(1, half_up_div(int(value_e10), LEGACY_RATE_STEP))


def rate_e10_text(value_e10: int) -> str:
    """Exakter Dezimaltext eines Kurses, mindestens vier Dezimalen
    (56780000 -> "0.005678", 8800000000 -> "0.8800")."""
    whole, frac = divmod(int(value_e10), RATE_E10_SCALE)
    digits = f"{frac:010d}".rstrip("0")
    return f"{whole}.{digits.ljust(4, '0')}"


def row_rate_e10(row) -> int | None:
    """K-25b: der EINE Leser einer ``fx_rates``-Zeile. Exakter Kurs x10^10 oder
    ``None``, wenn die Zeile kein gueltiger Kurs ist.

    - ``rate_e10`` gesetzt: massgebend. Der Altwert ``rate_x10000`` muss dazu
      passen (gerundet); widersprechen sich die Spalten (z. B. ein Altschreiber
      hat nur ``rate_x10000`` geaendert), ist die Zeile kein Kurs.
    - ``rate_e10`` leer (Altzeile): ``rate_x10000 * 10^6``.
    """
    legacy = getattr(row, "rate_x10000", None)
    precise = getattr(row, "rate_e10", None)
    legacy_is_int = isinstance(legacy, int) and not isinstance(legacy, bool)
    if precise is None:
        if not legacy_is_int or legacy <= 0 or legacy > MAX_RATE_X10000:
            return None
        return legacy * LEGACY_RATE_STEP
    if isinstance(precise, bool) or not isinstance(precise, int) or precise <= 0 or precise > MAX_RATE_E10:
        return None
    if not legacy_is_int or legacy != legacy_rate_x10000(precise):
        return None
    return precise


def canonical_rate_fields(value_e10: int) -> dict[str, int]:
    """Kursfelder fuer Hash-/Nachweis-Payloads. Ein Kurs, der auf vier
    Dezimalen belegt ist, behaelt die fruehere Form ``{"rate_x10000": n}`` --
    bestehende Basis-Hashes (versiegelte Strategien) bleiben gueltig. Ein
    feinerer Kurs traegt zusaetzlich den exakten Wert ``rate_e10``."""
    fields = {"rate_x10000": legacy_rate_x10000(value_e10)}
    if int(value_e10) % LEGACY_RATE_STEP:
        fields["rate_e10"] = int(value_e10)
    return fields


# CCX-P3-FX (N-909-07): Frische eines Kurses. Default 5 Kalendertage, dieselbe
# Regel wie fuer Marktpreise (price_updater.summarize_price_quality,
# stale_after_days=5); je Tenant ueber ``tenants.fx_max_age_days`` (1..31)
# konfigurierbar.
DEFAULT_FX_MAX_AGE_DAYS = 5
DEFAULT_RATE_SOURCE = "Default"
FX_STATUS_OK = "OK"
FX_STATUS_MISSING = "MISSING"
FX_STATUS_STALE = "STALE"
FX_STATUS_MISMATCH = "MISMATCH"


class FxBasisError(DomainError):
    """Keine gueltige, gebundene FX-Basis (``CCX_FX_BASIS_*``).

    mcq4 (O1): die Antwort traegt den Kundentext (``customer_text``,
    ``core.customer_terms.fx_basis_blocked_text``) -- die App zeigt den Grund der
    Sperre wie Bericht und Anlagestrategie, nie «noch nicht berechnet»."""

    channel = "fx_basis"

    def as_detail(self) -> dict:
        return {**super().as_detail(), "customer_text": fx_basis_blocked_text(self.extra.get("currencies"))}


def fx_status_reason(status: str) -> ReasonCode:
    """Katalogisierter Reason-Code eines Kursstatus (statisch aufloesbar)."""
    if status == FX_STATUS_STALE:
        return ReasonCode.CCX_FX_BASIS_STALE
    if status == FX_STATUS_MISMATCH:
        return ReasonCode.CCX_FX_BASIS_MISMATCH
    return ReasonCode.CCX_FX_BASIS_MISSING


def tenant_fx_max_age_days(db, tenant_id) -> int:
    """Tenant-Policy der Kursfrische; ohne Wert der dokumentierte Default 5."""
    if not tenant_id:
        return DEFAULT_FX_MAX_AGE_DAYS
    try:
        value = db.execute(
            text("SELECT fx_max_age_days FROM tenants WHERE id = :t"), {"t": str(tenant_id)},
        ).scalar()
    except Exception:  # noqa: BLE001 - Spalte fehlt (Altschema): Default
        return DEFAULT_FX_MAX_AGE_DAYS
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 31:
        return value
    return DEFAULT_FX_MAX_AGE_DAYS


def fx_rates_changed_since(db, currencies, since) -> list[str]:
    """K1 / E2E-03: verwendete Waehrungen, deren aktueller Kurs sich seit
    ``since`` geaendert hat -- benennt die wahre Ursache einer Veraltung
    ("Wechselkurs CCY geaendert").

    H285-03: eine nach ``since`` erfasste Zeile mit demselben Kurswert wie die
    zu ``since`` gueltige Zeile (Bestaetigung "Kurs geprueft", Rueckkehr auf
    den alten Wert) ist keine Kursaenderung; der Allokations-Pruefwert bindet
    nur den effektiven Kurs. Ohne Zeile zu ``since`` (vorher Ersatzkurs) bleibt
    eine neue Zeile eine Aenderung."""
    wanted = sorted({str(c or "").upper().strip() for c in currencies or []} - {"", "CHF"})
    if not wanted or not since:
        return []
    since_text = str(since)
    rows = db.execute(text(
        "SELECT currency, created_at, valid_from, rate_x10000, is_current, valid_until FROM fx_rates"
    )).fetchall()
    current: dict[str, tuple[str, int]] = {}
    baseline: dict[str, tuple[str, int]] = {}
    for row in rows:
        code = str(row[0] or "").upper()
        if code not in wanted:
            continue
        stamp = str(row[1] or row[2] or "")
        rate = int(row[3]) if row[3] is not None else None
        if row[4] == 1 and row[5] is None:
            current[code] = (stamp, rate)
        if stamp <= since_text and (code not in baseline or stamp > baseline[code][0]):
            baseline[code] = (stamp, rate)
    return sorted(
        code for code, (stamp, rate) in current.items()
        if stamp > since_text and (code not in baseline or baseline[code][1] != rate)
    )


def is_substitute_source(source) -> bool:
    """Ersatzkurs-Quelle (N-909-14): ``Default`` in jeder Schreibweise
    (Gross-/Kleinschreibung, Leerraum) bzw. leer -- nie ein belegter Kurs."""
    return str(source or "").strip().casefold() in ("", DEFAULT_RATE_SOURCE.casefold())


def observed_day(observed_at) -> date | None:
    """L2d: Kalendertag einer Kursbeobachtung in der Zeitbasis des Stichtags
    (Kalendertag der Prozess-Zeitzone, KN7). Ein Zeitpunkt mit Zone (die API
    schreibt UTC, ``...Z``) wird in die Prozess-Zeitzone umgerechnet; ein reines
    Datum gilt unveraendert. Unlesbar -> ``None``."""
    raw = str(observed_at or "").strip()
    if len(raw) < 10:
        return None
    if len(raw) > 10:
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            stamp = None
        if stamp is not None and stamp.tzinfo is not None:
            return stamp.astimezone().date()
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def quote_status(source, observed_at, *, as_of: date, max_age_days: int) -> str:
    """Status eines beobachteten Kurses: Ersatzkurs/ohne Datum MISSING, nach dem
    Stichtag MISMATCH, aelter als die Frist STALE."""
    if is_substitute_source(source):
        return FX_STATUS_MISSING
    observed = observed_day(observed_at)
    if observed is None:
        return FX_STATUS_MISSING
    if observed > as_of:
        return FX_STATUS_MISMATCH
    if observed < as_of - timedelta(days=int(max_age_days)):
        return FX_STATUS_STALE
    return FX_STATUS_OK


class StrictFXRateSource:
    """Kundenwirksame Kursquelle (CCX-P3-FX, N-909-01): dieselben Kurse wie die
    Modellquelle, aber nur belegte, frische DB-Kurse. Ein Ersatzkurs
    (``DEFAULT_FX_RATES`` bzw. Quelle ``Default``), ein fehlender, abgelaufener
    oder nach dem Stichtag beobachteter Kurs wirft ``FxBasisError`` mit
    ``CCX_FX_BASIS_*`` -- vor jeder Umrechnung, also vor Rendern/Archivieren.

    N-909-16: Kurs und Status stammen aus denselben DB-Zeilen (eine Abfrage in
    ``FXRateSource.from_db_strict_for_model``); ein paralleler Upsert kann
    keinen alten Kurs mit dem Status einer neuen Zeile kombinieren. Die
    Tenant-Frist wird erst bei der ersten echten Fremdwaehrung gelesen.

    N-909-15: die nachsichtige Modellquelle ist privat (``_model``); nach
    aussen gibt es keine Kurse ohne ``require``. Die Modell-Signatur
    (``canonical_model_signature``) bleibt die der Modellquelle, damit
    bestehende Kontext-Hashes stabil bleiben -- sie wird nur fuer strikt
    belegte Waehrungen ausgestellt."""

    def __init__(self, model: "FXRateSource", db, *, tenant_id=None, as_of: date | None = None,
                 observations: Mapping[str, tuple] | None = None) -> None:
        self._model = model
        self._db = db
        self._tenant_id = tenant_id
        self._as_of = as_of
        # currency -> (source, valid_from) bzw. None bei mehrdeutiger Zeile.
        self._observations = dict(observations or {})
        self._statuses: dict[str, str] | None = None

    def __deepcopy__(self, memo):
        """Wertkopie wie bei ``FXRateSource``: Modell, Beobachtungen und Status
        werden kopiert, die DB-Session ist eine Ressource und wird geteilt
        (eine Session ist nicht kopierbar)."""
        import copy as _copy

        clone = StrictFXRateSource(
            _copy.deepcopy(self._model, memo), self._db,
            tenant_id=self._tenant_id, as_of=self._as_of, observations=self._observations,
        )
        clone._statuses = dict(self._statuses) if self._statuses is not None else None
        memo[id(self)] = clone
        return clone

    @property
    def basis_id(self) -> str:
        return self._model.basis_id

    @property
    def uses_versioned_defaults(self) -> bool:
        return self._model.uses_versioned_defaults

    def statuses(self) -> dict[str, str]:
        if self._statuses is None:
            as_of = self._as_of or date.today()
            max_age = tenant_fx_max_age_days(self._db, self._tenant_id)
            statuses: dict[str, str] = {}
            for code, observed in self._observations.items():
                if observed is None:
                    statuses[code] = FX_STATUS_MISMATCH  # mehrere aktive Zeilen
                    continue
                source, valid_from = observed
                statuses[code] = quote_status(source, valid_from, as_of=as_of, max_age_days=max_age)
            self._statuses = statuses
        return self._statuses

    def _known(self, code: str) -> bool:
        return code in self._model.rates_in_chf

    def require(self, currency: str) -> None:
        code = str(currency or "").upper().strip()
        if code == "CHF":
            return
        if code and not self._known(code):
            # Unbekannter Code: wie die Modellquelle ein Eingabefehler (ValueError),
            # nie ein Kurs -- bestehende fail-closed-Pfade bleiben unveraendert.
            raise ValueError(f"Unbekannte Waehrung: {code}")
        status = self.statuses().get(code, FX_STATUS_MISSING) if code else FX_STATUS_MISSING
        if status != FX_STATUS_OK:
            label = code or "(ohne Waehrung)"
            raise FxBasisError(
                fx_status_reason(status),
                f"Fuer {label} liegt kein belegter, aktueller Kurs vor ({status}); "
                "Ersatzkurse werden nie kundenwirksam.",
                extra={"currencies": [code], "fx_status": status},
            )

    def _require_identity_code(self, code: str) -> None:
        """N-909-17: auch eine Identitaet braucht einen bekannten, nicht leeren
        Code (keine geratene Waehrung)."""
        if not code:
            raise FxBasisError(
                fx_status_reason(FX_STATUS_MISSING),
                "Ein Betrag ohne Waehrung kann nicht bewertet werden; Ersatzwerte werden nie kundenwirksam.",
                extra={"currencies": [code], "fx_status": FX_STATUS_MISSING},
            )
        if not self._known(code):
            raise ValueError(f"Unbekannte Waehrung: {code}")

    def rate_to_chf(self, currency: str) -> float:
        self.require(currency)
        return self._model.rate_to_chf(currency)

    def cross_rate(self, from_currency: str, to_currency: str) -> float:
        source = str(from_currency or "").upper().strip()
        target = str(to_currency or "").upper().strip()
        if source == target:
            # Identitaet: keine Umrechnung, also kein Kurs noetig (ein reines
            # EUR-Mandat braucht keinen EUR/CHF-Kurs); der Code muss bekannt sein.
            self._require_identity_code(source)
            return self._model.cross_rate(source, target)
        self.require(source)
        self.require(target)
        return self._model.cross_rate(source, target)

    def convert_storage_amount(self, amount_minor: int, source_currency: str, target_currency: str) -> int:
        source = str(source_currency or "").upper().strip()
        target = str(target_currency or "").upper().strip()
        amount = int(amount_minor or 0)
        if source == target:
            self._require_identity_code(source)
            return amount
        if amount == 0:
            return amount
        self.require(source)
        self.require(target)
        return self._model.convert_storage_amount(amount, source, target)

    def supported_currencies(self) -> tuple[str, ...]:
        return tuple(sorted(c for c, s in self.statuses().items() if s == FX_STATUS_OK) + ["CHF"])

    def canonical_model_signature(self, currencies, *, target_currency: str) -> dict[str, object]:
        target = str(target_currency or "").upper().strip()
        needed = {str(c or "").upper().strip() for c in currencies} | {target}
        if needed - {target}:
            for currency in sorted(needed):
                self.require(currency)
        return self._model.canonical_model_signature(currencies, target_currency=target_currency)


class FXRateLoadError(ValueError):
    """The effective FX basis required by a model run cannot be established."""


def _fingerprint(payload: object) -> str:
    return evidence_hash(payload, scheme=SCHEME_V1_ASCII_STR_DEFAULT)


@dataclass(frozen=True)
class FXRateSource:
    """Quelle fuer FX-Rates. Default: DEFAULT_FX_RATES (Hardcode 2026).

    Phase 2 wird das durch DB-getriebene Quelle ersetzt.
    """

    rates_in_chf: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_FX_RATES))
    """Rate je 1 Einheit Fremdwaehrung in CHF."""

    basis_id: str = ""
    """Stable provenance identifier suitable for model-input hashing."""

    uses_versioned_defaults: bool = False
    """Whether at least one rate originates from the versioned default set."""

    def __post_init__(self) -> None:
        for ccy, rate in self.rates_in_chf.items():
            if not isinstance(ccy, str) or len(ccy) != 3:
                raise ValueError(f"Invalid currency code '{ccy}' (must be 3 chars)")
            if (
                isinstance(rate, bool)
                or not isinstance(rate, (int, float))
                or not math.isfinite(float(rate))
                or rate <= 0
            ):
                raise ValueError(f"Invalid rate for '{ccy}': {rate} (must be > 0)")
        if "CHF" not in self.rates_in_chf or self.rates_in_chf["CHF"] != 1.0:
            raise ValueError("CHF rate must be present and equal to 1.0 (base currency)")
        if not self.basis_id:
            exact_rates = {
                str(currency): float(rate)
                for currency, rate in sorted(self.rates_in_chf.items())
            }
            if exact_rates == DEFAULT_FX_RATES:
                object.__setattr__(self, "basis_id", DEFAULT_FX_RATE_SET_VERSION)
                object.__setattr__(self, "uses_versioned_defaults", True)
            else:
                object.__setattr__(
                    self,
                    "basis_id",
                    f"explicit_fx_rates:{_fingerprint(exact_rates)}",
                )

    def rate_to_chf(self, currency: str) -> float:
        """Returns wie viele CHF 1 Einheit der Fremdwaehrung ist."""
        ccy = currency.upper().strip()
        if ccy not in self.rates_in_chf:
            raise ValueError(
                f"Unknown currency '{currency}'. Supported: {sorted(self.rates_in_chf.keys())}"
            )
        return float(self.rates_in_chf[ccy])

    def cross_rate(self, from_currency: str, to_currency: str) -> float:
        """Cross-Rate: wie viele to_currency-Einheiten ist 1 from_currency-Einheit.

        Formel: cross = rate_from / rate_to (beide in CHF)
        """
        from_chf = self.rate_to_chf(from_currency)
        to_chf = self.rate_to_chf(to_currency)
        return from_chf / to_chf

    def convert_storage_amount(self, amount_minor: int, source_currency: str, target_currency: str) -> int:
        """CCX-P3-FX: exakte Konversion eines Speicherbetrags (gleiche Regel wie
        ``services.fx_basis.FxBasis.convert``); unbekannte Waehrung -> ValueError."""
        source = str(source_currency or "").upper().strip()
        target = str(target_currency or "").upper().strip()
        amount = int(amount_minor or 0)
        if amount == 0 or source == target:
            return amount
        return convert_storage_amount(
            amount,
            rate_from=rate_e10(self.rate_to_chf(source), source),
            rate_to=rate_e10(self.rate_to_chf(target), target),
            target_currency=target,
        )

    def supported_currencies(self) -> tuple[str, ...]:
        return tuple(sorted(self.rates_in_chf.keys()))

    def canonical_model_signature(
        self,
        currencies: list[str] | tuple[str, ...] | set[str],
        *,
        target_currency: str,
    ) -> dict[str, object]:
        """Return provenance plus exact effective cross-rates for hashing.

        The source identifier alone is not sufficient: this signature also
        commits the exact conversion factors used by the requested model
        inputs.  Unknown/non-finite rates fail closed.
        """
        target = str(target_currency or "").upper().strip()
        if not target:
            raise ValueError("Target currency is required for FX signature")
        effective_rates: list[list[object]] = []
        for currency in sorted(
            {str(value or "").upper().strip() for value in currencies} | {target}
        ):
            if not currency:
                raise ValueError("Empty currency cannot be signed")
            rate = float(self.cross_rate(currency, target))
            if not math.isfinite(rate) or rate <= 0.0:
                raise ValueError(
                    f"Invalid effective FX rate for {currency}->{target}: {rate}"
                )
            effective_rates.append(
                [currency, int(round(rate * 100_000_000))]
            )
        return {
            "basis_id": self.basis_id,
            "uses_versioned_defaults": bool(self.uses_versioned_defaults),
            "target_currency": target,
            "effective_rates_x1e8": effective_rates,
        }

    @classmethod
    def from_db_for_model(cls, db) -> "FXRateSource":
        """Load the effective, auditable FX basis for a model calculation.

        Empty tables deliberately use ``DEFAULT_FX_RATE_SET_VERSION``.  A DB
        error, malformed active row, duplicate active currency, or invalid
        rate is a model-input error and is never replaced silently.
        """
        return cls._from_current_rows(cls._load_current_rows(db))

    @staticmethod
    def _load_current_rows(db) -> list:
        try:
            from models.fx_rate import FXRate

            return (
                db.query(FXRate)
                .filter(FXRate.is_current == 1, FXRate.valid_until.is_(None))
                .all()
            )
        except Exception as exc:  # noqa: BLE001 - stable domain translation
            raise FXRateLoadError(
                "Die effektiven FX-Rates konnten nicht aus der Datenbank "
                "geladen werden."
            ) from exc

    @classmethod
    def _from_current_rows(cls, rows) -> "FXRateSource":
        if not rows:
            return cls(
                basis_id=DEFAULT_FX_RATE_SET_VERSION,
                uses_versioned_defaults=True,
            )

        rates = dict(DEFAULT_FX_RATES)
        seen: set[str] = set()
        canonical_rows: list[dict[str, object]] = []
        for row in rows:
            ccy = str(getattr(row, "currency", "") or "").upper().strip()
            raw_rate = row_rate_e10(row)  # K-25b: exakt x10^10, API-Vertrag Kurs <= 1000
            if (
                len(ccy) != 3
                or raw_rate is None
                or (ccy == "CHF" and raw_rate != RATE_E10_SCALE)
            ):
                raise FXRateLoadError(
                    "Eine aktive FX-Rate ist ungueltig; die Modellrechnung "
                    "wird nicht mit einem Default-Kurs fortgesetzt."
                )
            if ccy in seen:
                raise FXRateLoadError(
                    f"Mehrere aktive FX-Rates fuer {ccy}; die effektive "
                    "Modellbasis ist nicht eindeutig."
                )
            seen.add(ccy)
            rates[ccy] = raw_rate / RATE_E10_SCALE
            canonical_rows.append(
                {
                    "id": str(getattr(row, "id", "") or ""),
                    "currency": ccy,
                    **canonical_rate_fields(raw_rate),
                    "valid_from": str(getattr(row, "valid_from", "") or ""),
                    "source": str(getattr(row, "source", "") or ""),
                }
            )
        # CHF is the unit basis and cannot be changed by a market-data row.
        rates["CHF"] = 1.0
        basis_payload = {
            "default_rate_set_version": DEFAULT_FX_RATE_SET_VERSION,
            "active_db_rows": sorted(
                canonical_rows,
                key=lambda row: (str(row["currency"]), str(row["id"])),
            ),
        }
        return cls(
            rates_in_chf=rates,
            basis_id=(
                f"db_current_plus_{DEFAULT_FX_RATE_SET_VERSION}:"
                f"{_fingerprint(basis_payload)}"
            ),
            uses_versioned_defaults=(set(rates) - seen - {"CHF"}) != set(),
        )

    @classmethod
    def from_db_strict_for_model(cls, db, *, tenant_id=None, as_of: date | None = None) -> StrictFXRateSource:
        """Kundenwirksame Modellquelle (siehe ``StrictFXRateSource``). Kurs und
        Status kommen aus denselben Zeilen einer Abfrage (N-909-16)."""
        rows = cls._load_current_rows(db)
        observations: dict[str, tuple | None] = {}
        for row in rows:
            code = str(getattr(row, "currency", "") or "").upper().strip()
            observed = (getattr(row, "source", None), getattr(row, "valid_from", None))
            observations[code] = None if code in observations else observed
        return StrictFXRateSource(
            cls._from_current_rows(rows), db, tenant_id=tenant_id, as_of=as_of, observations=observations,
        )

    @classmethod
    def from_db(cls, db) -> "FXRateSource":
        """Lade FX-Rates aus der DB. Fallback auf Default-Rates wenn DB leer.

        Berater kann via Admin-Endpoint die Rates ueberschreiben — diese
        Klassen-Methode picked die aktuelle Version (is_current=1).
        Fehlt eine Major-Waehrung in der DB, wird der Default genutzt.
        """
        try:
            from models.fx_rate import FXRate
            rows = (
                db.query(FXRate)
                .filter(FXRate.is_current == 1, FXRate.valid_until.is_(None))
                .all()
            )
            if not rows:
                return cls()
            rates = dict(DEFAULT_FX_RATES)
            for row in rows:
                ccy = str(getattr(row, "currency", "") or "").upper().strip()
                if len(ccy) != 3:
                    continue
                value_e10 = row_rate_e10(row)
                if value_e10 is None:
                    continue
                rates[ccy] = value_e10 / RATE_E10_SCALE
            # CHF muss 1.0 bleiben (auch wenn Berater es ueberschrieben hat)
            rates["CHF"] = 1.0
            return cls(rates_in_chf=rates)
        except Exception:
            return cls()
