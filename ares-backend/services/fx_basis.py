"""CCX-P3-FX: eine gebundene FX-Basis je Berechnung (Vertrag 2026-11-13 §6 Nachtrag P3-FX).

Grundregeln
-----------
* Betrag und Waehrung bleiben untrennbar. Eine Summe ueber Betraege
  verschiedener Waehrungen entsteht nur aus zeilenweise konvertierten
  Minor-Unit-Werten derselben Basis (``FxBasis.convert``) -- nie vor der
  Konversion.
* Die Basis ist unveraenderlich: Zielwaehrung, Bewertungsstichtag und je
  benoetigter Waehrung Kurs (exakt x10^10 zu CHF, K-25b), Quelle, Beobachtungs-
  zeitpunkt und Kurs-ID. ``fx_basis_hash`` ist der domaenenseparierte
  Kind-Hash (``.../fx-basis``) ueber genau diese Felder.
* Fehlend ist fehlend: keine aktive Zeile **oder** eine Zeile mit Quelle
  ``Default`` (Ersatzkurs, ``DEFAULT_FX_RATES``) ergibt
  ``CCX_FX_BASIS_MISSING`` -- ein Ersatzkurs wird nie kundenwirksam.
  Ein Kurs, der nach dem Stichtag beobachtet wurde, ist eine zeitlich
  inkonsistente Basis (``CCX_FX_BASIS_MISMATCH``); ein Kurs, der aelter als
  ``MARKET_DATA_STALE_AFTER_DAYS`` Kalendertage vor dem Stichtag ist,
  ist abgelaufen (``CCX_FX_BASIS_STALE``).
* Konversion exakt mit Ganzzahl-Arithmetik ueber das rationale
  Kursverhaeltnis ``rate_from / rate_to`` (beide x10^10 zu CHF, also
  verlustfrei aus der DB), Rundung nach ``ares-rounding/1`` (half-up,
  symmetrisch vom Nullpunkt weg) auf den ISO-Exponenten der Zielwaehrung
  (JPY 0, sonst 2) und Rueckskalierung auf den Speicher-Exponenten 2.

Die Kurse in Tests sind synthetische Testvektoren, keine Fachwerte.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any, Iterable, Mapping

from core.advisory_envelope_codec import child_hash
from core.presentation_rounding import CURRENCY_EXPONENTS
from core.reason_codes import DomainError, ReasonCode
from models.fx_rate import FXRate
from services.currency.fx_rates import (
    DEFAULT_FX_MAX_AGE_DAYS,
    FxBasisError,
    FXRateSource,
    LEGACY_RATE_STEP,
    MAX_RATE_E10,
    RATE_E10_SCALE,
    convert_storage_amount,
    half_up_div,
    legacy_rate_x10000,
    quote_status,
    row_rate_e10,
    tenant_fx_max_age_days,
)

FX_BASIS_KIND = "fx-basis"
FX_BASIS_SCHEMA = "ares/fx-basis/1"
FX_BASE_CURRENCY = "CHF"
DEFAULT_SOURCE = "Default"

# Dieselbe Frischeregel wie fuer Marktpreise (price_updater.summarize_price_quality,
# stale_after_days=5; Handelsliste/Depot-Snapshot): ein Kurs, der mehr als fuenf
# Kalendertage vor dem Bewertungsstichtag beobachtet wurde, ist abgelaufen.
MARKET_DATA_STALE_AFTER_DAYS = DEFAULT_FX_MAX_AGE_DAYS  # Tenant-Policy, Default 5

STATUS_OK = "OK"
STATUS_MISSING = "MISSING"
STATUS_STALE = "STALE"
STATUS_MISMATCH = "MISMATCH"



def status_reason(status: str) -> ReasonCode:
    """Katalogisierter Reason-Code eines Kursstatus (statisch aufloesbar)."""
    if status == STATUS_STALE:
        return ReasonCode.CCX_FX_BASIS_STALE
    if status == STATUS_MISMATCH:
        return ReasonCode.CCX_FX_BASIS_MISMATCH
    return ReasonCode.CCX_FX_BASIS_MISSING


# FxBasisError lebt in services.currency.fx_rates (auch die strikte
# Engine-Quelle wirft ihn) und wird hier re-exportiert.


def normalize_currency(value: Any) -> str:
    return str(value or "").upper().strip()


def currency_exponent(currency: str) -> int:
    """ISO-4217-Minor-Unit-Exponent; unbekannte Waehrung ist kein Rechenfall."""
    code = normalize_currency(currency)
    if code not in CURRENCY_EXPONENTS:
        raise FxBasisError(
            ReasonCode.CCX_FX_BASIS_MISSING,
            f"Fuer die Waehrung {code or '(leer)'} ist kein Minor-Unit-Exponent hinterlegt.",
            extra={"currencies": [code]},
        )
    return CURRENCY_EXPONENTS[code]


def _rate_text(numerator: int, denominator: int) -> str:
    with localcontext() as ctx:
        ctx.prec = 34
        value = Decimal(numerator) / Decimal(denominator)
        return format(value.quantize(Decimal("0.000000000001")), "f")


def _date_part(value: Any) -> date | None:
    raw = str(value or "").strip()
    if len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class FxQuote:
    """Ein beobachteter Kurs: 1 Einheit ``currency`` = ``exact_rate_e10``/10^10 CHF.

    K-25b: ``rate_x10000`` ist der Altwert auf vier Dezimalen. Ist der Kurs
    feiner belegt, traegt ``rate_e10`` den exakten Wert (x10^10) und
    ``rate_x10000`` dessen Rundung. Ein auf vier Dezimalen belegter Kurs hat
    ``rate_e10 = None`` und exakt die fruehere Form -- Basis-Hashes bereits
    versiegelter Strategien bleiben unveraendert.
    """

    currency: str
    rate_x10000: int
    source: str
    observed_at: str
    rate_id: str
    rate_e10: int | None = None

    def __post_init__(self) -> None:
        precise = self.rate_e10
        if precise is None:
            return
        if isinstance(precise, bool) or not isinstance(precise, int) or precise <= 0:
            raise ValueError("FxQuote.rate_e10 muss eine positive Ganzzahl sein")
        if int(self.rate_x10000) != legacy_rate_x10000(precise):
            raise ValueError("FxQuote: rate_x10000 passt nicht zum exakten Kurs rate_e10")
        if precise % LEGACY_RATE_STEP == 0:
            object.__setattr__(self, "rate_e10", None)  # kanonische Form

    @classmethod
    def from_rate_e10(cls, currency: str, value_e10: int, source: str, observed_at: str, rate_id: str) -> "FxQuote":
        return cls(currency, legacy_rate_x10000(value_e10), source, observed_at, rate_id, int(value_e10))

    @property
    def exact_rate_e10(self) -> int:
        """Der Kurs, mit dem gerechnet wird (x10^10, exakt)."""
        if self.rate_e10 is not None:
            return int(self.rate_e10)
        return int(self.rate_x10000) * LEGACY_RATE_STEP

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "currency": self.currency,
            "rate_x10000": int(self.rate_x10000),
            "source": self.source,
            "observed_at": self.observed_at,
            "rate_id": self.rate_id,
        }
        if self.rate_e10 is not None:
            out["rate_e10"] = int(self.rate_e10)
        return out


def bound_quote_rate_e10(quote: Any) -> int | None:
    """Exakter Kurs (x10^10) aus einem gespeicherten Quote-Dict einer gebundenen
    Basis (``fx_basis_json``); ``None``, wenn kein gueltiger Kurs. Alt-Basen
    tragen nur ``rate_x10000``."""
    if not isinstance(quote, Mapping):
        return None
    legacy, precise = quote.get("rate_x10000"), quote.get("rate_e10")
    if isinstance(legacy, bool) or not isinstance(legacy, int) or legacy <= 0:
        return None
    if precise is None:
        return legacy * LEGACY_RATE_STEP
    if isinstance(precise, bool) or not isinstance(precise, int) or not 0 < precise <= MAX_RATE_E10:
        return None
    return precise if legacy == legacy_rate_x10000(precise) else None


def _ratio_terms(rate_from: int, rate_to: int) -> tuple[int, int]:
    """Kursverhaeltnis fuer den Nachweistext: sind beide Kurse auf vier
    Dezimalen belegt, in der frueheren Form x10000 (unveraenderte Nachweise)."""
    if rate_from % LEGACY_RATE_STEP == 0 and rate_to % LEGACY_RATE_STEP == 0:
        return rate_from // LEGACY_RATE_STEP, rate_to // LEGACY_RATE_STEP
    return rate_from, rate_to


@dataclass(frozen=True)
class ConversionLine:
    """Provenienz je Originalbetrag (Vertrag P3-FX)."""

    source_currency: str
    source_amount_minor: int
    target_currency: str
    converted_amount_minor: int
    fx_rate: str
    fx_rate_ratio: str
    fx_rate_ppm: int
    fx_source: str
    source_observed_at: str | None
    fx_basis_hash: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_currency": self.source_currency,
            "source_amount_minor": self.source_amount_minor,
            "target_currency": self.target_currency,
            "converted_amount_minor": self.converted_amount_minor,
            "fx_rate": self.fx_rate,
            "fx_rate_ratio": self.fx_rate_ratio,
            "fx_rate_ppm": self.fx_rate_ppm,
            "fx_source": self.fx_source,
            "source_observed_at": self.source_observed_at,
            "fx_basis_hash": self.fx_basis_hash,
        }


def _canonical_basis_bytes(target_currency: str, as_of: str, quotes: Iterable[FxQuote]) -> bytes:
    body = {
        "schema": FX_BASIS_SCHEMA,
        "target_currency": target_currency,
        "as_of": as_of,
        "base_currency": FX_BASE_CURRENCY,
        "quotes": [q.as_dict() for q in sorted(quotes, key=lambda q: q.currency)],
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def compute_fx_basis_hash(target_currency: str, as_of: str, quotes: Iterable[FxQuote]) -> str:
    return child_hash(FX_BASIS_KIND, _canonical_basis_bytes(target_currency, as_of, quotes))


@dataclass(frozen=True)
class FxBasis:
    """Unveraenderliche FX-Basis einer Berechnung (genau eine Zielwaehrung)."""

    target_currency: str
    as_of: str
    quotes: tuple[FxQuote, ...]
    fx_basis_hash: str
    statuses: Mapping[str, str] = field(default_factory=dict)

    def quote(self, currency: str) -> FxQuote | None:
        code = normalize_currency(currency)
        for item in self.quotes:
            if item.currency == code:
                return item
        return None

    def status(self, currency: str) -> str:
        """Status des Kurses von ``currency`` (CHF ist die Einheit). Die
        Zielwaehrung hat einen eigenen Status (N-909-04): ein abgelaufener
        EUR-Kurs eines EUR-Mandats ist STALE, nicht MISSING."""
        code = normalize_currency(currency)
        if code == FX_BASE_CURRENCY:
            return STATUS_OK
        if code == self.target_currency and code not in self.statuses:
            return STATUS_OK  # nur Basiswaehrung im Spiel: kein Kurs noetig
        return self.statuses.get(code, STATUS_MISSING)

    def _rate_e10(self, currency: str) -> int:
        """Exakter Kurs x10^10 zu CHF (K-25b)."""
        if currency == FX_BASE_CURRENCY:
            return RATE_E10_SCALE
        quote = self.quote(currency)
        if quote is None:
            raise FxBasisError(
                ReasonCode.CCX_FX_BASIS_MISSING,
                f"Fuer {currency} liegt kein belegter Kurs vor; ohne Kurs wird nicht addiert.",
                extra={"currencies": [currency], "fx_basis_hash": self.fx_basis_hash},
            )
        return quote.exact_rate_e10

    def convert(self, amount_minor: int, source_currency: Any) -> ConversionLine:
        """Konvertiert genau einen Originalbetrag in die Zielwaehrung (fail-closed)."""
        source = normalize_currency(source_currency)
        target = self.target_currency
        if not source:
            raise FxBasisError(
                ReasonCode.CCX_FX_BASIS_MISSING,
                "Ein Betrag ohne Waehrung kann nicht umgerechnet werden; die Waehrung wird nie geraten.",
                extra={"currencies": [""], "fx_basis_hash": self.fx_basis_hash},
            )
        amount = int(amount_minor or 0)
        if source == target:
            currency_exponent(source)
            return ConversionLine(
                source, amount, target, amount, "1.000000000000", "1/1", 1_000_000,
                "identity", None, self.fx_basis_hash,
            )
        status = self.status(source)
        if status != STATUS_OK:
            raise FxBasisError(
                status_reason(status),
                f"Der Kurs {source}/{target} ist nicht verwendbar ({status}).",
                extra={"currencies": [source], "fx_basis_hash": self.fx_basis_hash},
            )
        if target != FX_BASE_CURRENCY and self.statuses.get(target, STATUS_MISSING) != STATUS_OK:
            pivot = self.statuses.get(target, STATUS_MISSING)
            raise FxBasisError(
                status_reason(pivot),
                f"Der Kurs der Zielwaehrung {target} ist nicht verwendbar ({pivot}).",
                extra={"currencies": [target], "fx_basis_hash": self.fx_basis_hash},
            )
        rate_from = self._rate_e10(source)
        rate_to = self._rate_e10(target)
        converted = convert_storage_amount(
            amount, rate_from=rate_from, rate_to=rate_to, target_currency=target,
        )
        quotes = [q for q in (self.quote(source), self.quote(target)) if q is not None]
        observed = min(q.observed_at for q in quotes) if quotes else None
        return ConversionLine(
            source_currency=source,
            source_amount_minor=amount,
            target_currency=target,
            converted_amount_minor=converted,
            fx_rate=_rate_text(rate_from, rate_to),
            fx_rate_ratio="{}/{}".format(*_ratio_terms(rate_from, rate_to)),
            fx_rate_ppm=half_up_div(rate_from * 1_000_000, rate_to),
            fx_source=",".join(sorted({q.source for q in quotes})) or "identity",
            source_observed_at=observed,
            fx_basis_hash=self.fx_basis_hash,
        )

    def require_convertible(self, currencies: Iterable[Any]) -> None:
        """Jede Waehrung ist in die Zielwaehrung konvertierbar -- sonst EIN
        typisierter ``FxBasisError``, der ALLE blockierten Waehrungen nennt
        (KN4-B / E2E4-07: vorher nur die erste; die zweite fehlende Waehrung
        erfuhr der Berater erst nach dem Erfassen der ersten)."""
        blocked: list[tuple[str, FxBasisError]] = []
        for currency in sorted({normalize_currency(c) for c in currencies}):
            try:
                self.convert(0, currency)
            except FxBasisError as exc:
                blocked.append((currency, exc))
        if not blocked:
            return
        if len(blocked) == 1:
            raise blocked[0][1]
        names = sorted({c for currency, exc in blocked
                        for c in ((getattr(exc, "extra", None) or {}).get("currencies") or [currency])})
        shown = ", ".join(name or "(ohne Währung)" for name in names)
        raise FxBasisError(
            status_reason(self.status(blocked[0][0])),
            f"Für {shown} liegt kein verwendbarer Kurs vor; ohne Kurs wird nicht umgerechnet.",
            extra={"currencies": names, "fx_basis_hash": self.fx_basis_hash},
        )

    # Duck-Typing als strikte ``FXRateSource`` fuer bestehende Engine-Helfer
    # (``convert_with_source``): nur verwendbare, gebundene Kurse.
    def rate_to_chf(self, currency: str) -> float:
        code = normalize_currency(currency)
        if code == FX_BASE_CURRENCY:
            return 1.0
        if code != self.target_currency and self.status(code) != STATUS_OK:
            raise ValueError(f"Kein verwendbarer Kurs fuer {code} ({self.status(code)}).")
        return self._rate_e10(code) / RATE_E10_SCALE

    def cross_rate(self, from_currency: str, to_currency: str) -> float:
        return self.rate_to_chf(from_currency) / self.rate_to_chf(to_currency)

    def convert_storage_amount(self, amount_minor: int, source_currency: str, target_currency: str) -> int:
        """Duck-Typing zu ``FXRateSource.convert_storage_amount`` (strikt)."""
        if normalize_currency(target_currency) != self.target_currency:
            raise ValueError("FxBasis: andere Zielwaehrung als die gebundene Basis")
        try:
            return self.convert(int(amount_minor or 0), source_currency).converted_amount_minor
        except FxBasisError as exc:
            raise ValueError(exc.message) from exc

    def canonical_model_signature(self, currencies: Iterable[Any], *, target_currency: str) -> dict[str, Any]:
        """Wie ``FXRateSource.canonical_model_signature`` -- Provenienz ist hier
        die gebundene Basis (``fx_basis_hash``), nie ein Ersatzkurs."""
        target = normalize_currency(target_currency)
        effective: list[list[Any]] = []
        for currency in sorted({normalize_currency(c) for c in currencies} | {target}):
            self.require_convertible([currency, target])
            effective.append([
                currency,
                half_up_div(self._rate_e10(currency) * 100_000_000, self._rate_e10(target)),
            ])
        return {
            "basis_id": f"ccx_fx_basis:{self.fx_basis_hash}",
            "uses_versioned_defaults": False,
            "target_currency": target,
            "effective_rates_x1e8": effective,
        }

    def blocked_currencies(self, currencies: Iterable[Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for currency in currencies:
            code = normalize_currency(currency)
            if not code:
                out[""] = STATUS_MISSING
                continue
            if code == self.target_currency:
                continue
            for needed in (code, self.target_currency):
                if needed == FX_BASE_CURRENCY:
                    continue
                status = self.status(needed) if needed != self.target_currency else self.statuses.get(
                    needed, STATUS_MISSING)
                if status != STATUS_OK:
                    out[needed] = status
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": FX_BASIS_SCHEMA,
            "target_currency": self.target_currency,
            "as_of": self.as_of,
            "fx_basis_hash": self.fx_basis_hash,
            "quotes": [q.as_dict() for q in self.quotes],
            "statuses": dict(sorted(self.statuses.items())),
        }


def _quote_status(quote: FxQuote | None, as_of: date, max_age_days: int = MARKET_DATA_STALE_AFTER_DAYS) -> str:
    if quote is None:
        return STATUS_MISSING
    return quote_status(quote.source, quote.observed_at, as_of=as_of, max_age_days=max_age_days)


def build_fx_basis(
    target_currency: Any,
    needed_currencies: Iterable[Any],
    quotes_by_currency: Mapping[str, FxQuote | None],
    *,
    as_of: date,
    max_age_days: int = MARKET_DATA_STALE_AFTER_DAYS,
) -> FxBasis:
    """Basis ueber alle benoetigten Waehrungen. Nicht verwendbare Kurse werden
    nicht verworfen, sondern mit Status gefuehrt -- ``convert`` blockiert dann
    typisiert. Nur verwendbare Kurse gehen in den Hash ein."""
    target = normalize_currency(target_currency)
    currency_exponent(target)
    needed = {normalize_currency(c) for c in needed_currencies if normalize_currency(c)}
    pivots = (needed | {target}) - {FX_BASE_CURRENCY}
    if needed <= {target}:
        pivots = set()
    statuses: dict[str, str] = {}
    usable: list[FxQuote] = []
    for currency in sorted(pivots):
        quote = quotes_by_currency.get(currency)
        status = _quote_status(quote, as_of, max_age_days)
        statuses[currency] = status
        if status == STATUS_OK and quote is not None:
            usable.append(quote)
    as_of_text = as_of.isoformat()
    return FxBasis(
        target_currency=target,
        as_of=as_of_text,
        quotes=tuple(sorted(usable, key=lambda q: q.currency)),
        fx_basis_hash=compute_fx_basis_hash(target, as_of_text, usable),
        statuses=statuses,
    )


def load_quotes(db: Any, currencies: Iterable[Any]) -> dict[str, FxQuote | None]:
    """Aktive FX-Zeilen je Waehrung; mehrere aktive Zeilen sind keine Basis."""
    wanted = sorted({normalize_currency(c) for c in currencies} - {"", FX_BASE_CURRENCY})
    if not wanted:
        return {}
    rows = (
        db.query(FXRate)
        .filter(FXRate.currency.in_(wanted), FXRate.is_current == 1, FXRate.valid_until.is_(None))
        .all()
    )
    out: dict[str, FxQuote | None] = {currency: None for currency in wanted}
    seen: set[str] = set()
    for row in rows:
        currency = normalize_currency(row.currency)
        rate = row_rate_e10(row)  # K-25b: exakt x10^10; ungueltig/widerspruechlich -> None
        if currency in seen:
            raise FxBasisError(
                ReasonCode.CCX_FX_BASIS_MISMATCH,
                f"Mehrere aktive Kurse fuer {currency}; die FX-Basis ist nicht eindeutig.",
                extra={"currencies": [currency]},
            )
        seen.add(currency)
        if rate is None:
            continue
        out[currency] = FxQuote.from_rate_e10(
            currency,
            rate,
            str(getattr(row, "source", "") or DEFAULT_SOURCE),
            str(getattr(row, "valid_from", "") or ""),
            str(getattr(row, "id", "") or ""),
        )
    return out


def resolve_as_of(as_of: date | datetime | str | None = None) -> date:
    if isinstance(as_of, datetime):
        return as_of.date()
    if isinstance(as_of, date):
        return as_of
    parsed = _date_part(as_of)
    if parsed is not None:
        return parsed
    # Bewusst die Wanduhr (nicht der gebundene Strategie-Stichtag): die
    # aktiven Kurse gelten heute; ein Reprint mit altem Stichtag waere sonst
    # gegen jeden spaeter erfassten Kurs "zeitlich inkonsistent".
    return date.today()


def load_fx_basis(
    db: Any, target_currency: Any, needed_currencies: Iterable[Any], *, as_of: Any = None,
    tenant_id: Any = None,
) -> FxBasis:
    """Strikte Basis; die Kursfrische folgt der Tenant-Policy (Default 5 Tage).
    Ohne Fremdwaehrung keine Query."""
    needed = [normalize_currency(c) for c in needed_currencies]
    target = normalize_currency(target_currency)
    foreign = (set(needed) | {target}) - {"", FX_BASE_CURRENCY}
    if set(needed) - {""} <= {target}:
        foreign = set()
    max_age = tenant_fx_max_age_days(db, tenant_id) if foreign else DEFAULT_FX_MAX_AGE_DAYS
    return build_fx_basis(
        target, needed, load_quotes(db, set(needed) | {target}), as_of=resolve_as_of(as_of),
        max_age_days=max_age,
    )


def assert_same_fx_basis(expected_hash: str | None, basis: FxBasis) -> None:
    """Eine Aussage darf nur eine Basis tragen: abweichend -> MISMATCH."""
    if expected_hash and expected_hash != basis.fx_basis_hash:
        raise FxBasisError(
            ReasonCode.CCX_FX_BASIS_MISMATCH,
            "Die FX-Basis hat sich gegenueber der gebundenen Basis geaendert.",
            extra={"expected_fx_basis_hash": expected_hash, "fx_basis_hash": basis.fx_basis_hash},
        )


def convert_sum(basis: FxBasis, items: Iterable[tuple[int, Any]]) -> tuple[int, list[ConversionLine]]:
    """Zeilenweise konvertieren, erst danach summieren. Vorab alle Waehrungen
    pruefen: eine Sperre nennt alle fehlenden Kurse (KN4-B / E2E4-07)."""
    items = list(items)
    basis.require_convertible(currency for _amount, currency in items)
    lines = [basis.convert(int(amount or 0), currency) for amount, currency in items]
    return sum(line.converted_amount_minor for line in lines), lines


__all__ = [
    "ConversionLine",
    "FxBasis",
    "FxBasisError",
    "FxQuote",
    "MARKET_DATA_STALE_AFTER_DAYS",
    "assert_same_fx_basis",
    "build_fx_basis",
    "compute_fx_basis_hash",
    "convert_storage_amount",
    "convert_sum",
    "convert_with_source",
    "strict_model_fx_source",
    "load_fx_basis",
    "load_quotes",
]



def convert_with_source(amount_minor: int, source_currency: Any, target_currency: Any, fx_source: Any) -> int:
    """Konversion ueber eine Kursquelle (Modell-``FXRateSource`` oder strikte
    ``FxBasis``) -- dieselbe exakte Regel."""
    return fx_source.convert_storage_amount(
        int(amount_minor or 0), normalize_currency(source_currency), normalize_currency(target_currency),
    )


def strict_model_fx_source(db: Any, *, tenant_id: Any = None):
    """Kundenwirksame Kursquelle fuer Engine-Spiegel im Bericht (strikt, typisiert)."""
    return FXRateSource.from_db_strict_for_model(db, tenant_id=tenant_id)


# ── K1 / CK-01: Kundensummen des Vermoegens ueber die strikte FX-Basis ────────
# K1 / CK-01: Kundensummen des Vermoegens ueber die strikte P3-FX-Basis.
#
# Vorher summierte ``v_client_wealth_summary`` die Positionsbetraege nominal ueber
# alle Waehrungen (CHF 400'000 + USD 100'000 = "500'000" unter ``*_chf``). Die
# Summen entstehen jetzt im Python-Pfad: jede aktive Position wird zeilenweise
# mit EINER gebundenen, strikten FX-Basis (``services.fx_basis``, dieselbe Quelle
# wie Cashflow-Summary, Allokation und PDF) in die Zielwaehrung konvertiert und
# erst danach addiert. Die View bleibt unveraendert bestehen (keine
# Schemaaenderung); sie wird fuer Betraege nicht mehr gelesen.
#
# Zielwaehrung (nie still CHF, nie geraten):
#
# 1. ``mandate_id`` -> Mandatswaehrung (Mandat muss zum Kunden gehoeren);
# 2. ``target_currency`` -> diese Waehrung;
# 3. alle aktiven Positionen in derselben belegten Waehrung -> diese Waehrung,
#    ohne Umrechnung (Einwaehrungsfall unveraendert);
# 4. gemischte Waehrungen -> Kunden-Basiswaehrung = die eindeutige
#    Basiswaehrung der (aktiven) Mandate des Kunden;
# 5. sonst ``CCX_FX_BASIS_MISMATCH`` (Mandatskontext/Zielwaehrung noetig).
#
# Fehlt ein belegter Kurs, ist er abgelaufen oder ein Ersatzkurs (Quelle
# ``Default``), endet der Aufruf typisiert (``CCX_FX_BASIS_MISSING|STALE``). Ein
# Nominalwert gemischter Waehrungen wird nie ausgegeben.
#
# Klassifikation identisch zur bisherigen View: Verbindlichkeit genau bei
# ``assignment = 'Verbindlichkeit'``, Beratungsvermoegen genau bei
# ``assignment = 'Beratungsvermögen'``, Brutto = alle uebrigen Positionen mit
# gesetzter Zuordnung.

LIABILITY_ASSIGNMENT = "Verbindlichkeit"
ADVISORY_ASSIGNMENT = "Beratungsvermögen"
ACTIVE_MANDATE_STATUS = "Aktiv"


@dataclass(frozen=True)
class WealthTotals:
    gross_wealth_rappen: int
    liabilities_rappen: int
    advisory_wealth_rappen: int
    amount_currency: str | None
    fx_basis_hash: str
    valuation_as_of: str

    @property
    def net_worth_rappen(self) -> int:
        return self.gross_wealth_rappen - self.liabilities_rappen


def active_position_currencies(positions: Iterable[Any]) -> set[str]:
    return {normalize_currency(getattr(p, "currency", None)) for p in positions}


def client_base_currency(mandates: Iterable[Any]) -> str:
    """Eindeutige Basiswaehrung der Mandate eines Kunden (aktive bevorzugt).

    Kein Mandat oder mehrere Basiswaehrungen -> ``CCX_FX_BASIS_MISMATCH``: die
    Summe braucht dann einen ausdruecklichen Mandatskontext."""
    rows = [m for m in mandates if not getattr(m, "deleted_at", None)]
    active = [m for m in rows if str(getattr(m, "status", "") or "") == ACTIVE_MANDATE_STATUS]
    pool = active or rows
    currencies = {normalize_currency(getattr(m, "base_currency", None)) for m in pool} - {""}
    if len(currencies) != 1:
        raise DomainError(
            ReasonCode.CCX_FX_BASIS_MISMATCH,
            "Die Vermoegenspositionen liegen in verschiedenen Waehrungen vor und der Kunde hat "
            "keine eindeutige Mandatswaehrung; fuer eine Summe ist ein Mandatskontext "
            "(mandate_id) oder eine Zielwaehrung (target_currency) erforderlich.",
            extra={"currencies": sorted(currencies)},
        )
    return next(iter(currencies))


def resolve_summary_currency(
    positions: list[Any],
    mandates: Iterable[Any],
    *,
    mandate_currency: str | None = None,
    target_currency: str | None = None,
) -> str:
    """Zielwaehrung nach der Rangfolge im Modul-Docstring."""
    if mandate_currency:
        return normalize_currency(mandate_currency)
    if target_currency:
        return normalize_currency(target_currency)
    currencies = active_position_currencies(positions)
    if len(currencies) <= 1 and "" not in currencies:
        if currencies:
            return next(iter(currencies))
        return client_base_currency_or_none(mandates) or "CHF"
    return client_base_currency(mandates)


def client_base_currency_or_none(mandates: Iterable[Any]) -> str | None:
    try:
        return client_base_currency(mandates)
    except DomainError:
        return None


def summarize_positions(positions: Iterable[Any], basis: FxBasis) -> WealthTotals:
    """Zeilenweise konvertieren, erst danach summieren (fail-closed)."""
    gross = liabilities = advisory = 0
    for position in positions:
        assignment = getattr(position, "assignment", None)
        if assignment is None:
            continue  # wie die View: NULL-Zuordnung zaehlt nirgends
        amount = basis.convert(
            int(getattr(position, "current_value_rappen", 0) or 0),
            getattr(position, "currency", None),
        ).converted_amount_minor
        if assignment == LIABILITY_ASSIGNMENT:
            liabilities += amount
        else:
            gross += amount
            if assignment == ADVISORY_ASSIGNMENT:
                advisory += amount
    return WealthTotals(
        gross_wealth_rappen=gross,
        liabilities_rappen=liabilities,
        advisory_wealth_rappen=advisory,
        amount_currency=basis.target_currency,
        fx_basis_hash=basis.fx_basis_hash,
        valuation_as_of=basis.as_of,
    )


def compute_wealth_totals(
    db: Any,
    positions: list[Any],
    mandates: Iterable[Any],
    *,
    mandate_currency: str | None = None,
    target_currency: str | None = None,
    tenant_id: Any = None,
) -> WealthTotals:
    """Kundensummen in der aufgeloesten Zielwaehrung (typisierter Block bei
    fehlender/abgelaufener/ersetzter FX-Basis)."""
    mandates = list(mandates)
    summary_currency = resolve_summary_currency(
        positions, mandates, mandate_currency=mandate_currency, target_currency=target_currency,
    )
    currencies = active_position_currencies(positions)
    basis = load_fx_basis(db, summary_currency, currencies - {""}, tenant_id=tenant_id)
    basis.require_convertible(currencies)
    totals = summarize_positions(positions, basis)
    if not positions and not mandate_currency and not target_currency:
        # Ohne Positionen gibt es keine Betragswaehrung (wie bisher: Anzeige "—").
        return WealthTotals(0, 0, 0, None, totals.fx_basis_hash, totals.valuation_as_of)
    return totals
