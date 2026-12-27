"""H-314 W4-3: Jahresgebuehr mit Gebuehrenstaffel, Mindest- und Pauschalgebuehr.

Reines Blatt (nur Standardbibliothek der Blatt-Positivliste): EINE
Rechenstelle fuer die Jahresgebuehr F(B) bei der Basis B (Rappen) und den
effektiven Satz c_eff(B). Kostenausweis, Kostenwirkung ueber die Zeit
(``core.cost_impact``) und Backtest netto rechnen nur hiermit.

Die Staffel steht in der kanonischen Gebuehrenvereinbarung
(``core.fee_agreement.normalize_fee_agreement``, Schluessel ``schedule``)::

    {"mode": "marginal" | "whole",
     "tiers": [[bis_rappen | None, bps], ...],   # aufsteigend, letzte offen
     "minimum_fee_rappen": int | None,
     "flat_fee_rappen": int | None,
     "currency": "CHF" | ...,                     # H-329 N1: Waehrung der Betraege
     "applies_to": "management_fee_bps" | "default_advisory_fee_bps"}

Formeln (H-314 W4-3 §2):
* marginal: F_tier(B) = sum_k bps_k/10000 * max(0, min(B, hi_k) - lo_k)
* whole:    F_tier(B) = bps_k*/10000 * B, Stufe k* mit lo_k* < B <= hi_k*
* F(B) = max(minimum, F_tier(B)) + flat + (uebrige lineare Jahressaetze) * B
* F_MWST = F * (1 + v)
* c_eff(B) = F_MWST(B) / B (bp; gerundet nur fuer die Anzeige)

Bei ganzzahliger Basis rechnet ``annual_fee_exact`` exakt in ganzen Zahlen
(Zaehler ueber 10^8); gerundet wird erst bei der Ausgabe. Fuer Pfade mit
Gleitkomma-Vermoegen (Backtest, Kostenwirkung) gilt dieselbe Formel in
``annual_fee_float``.
"""
from __future__ import annotations

from typing import Any, Mapping

ANNUAL_LINEAR_KEYS: tuple[str, ...] = (
    "default_advisory_fee_bps", "management_fee_bps", "custody_fee_bps", "platform_fee_bps",
)
SCHEDULE_KEY = "schedule"
MODE_MARGINAL = "marginal"
MODE_WHOLE = "whole"
#: Nenner von ``annual_fee_exact``: bp (10^4) mal MWST-Faktor (10^4).
EXACT_DENOMINATOR = 100_000_000


def has_schedule(agreement: Mapping[str, Any] | None) -> bool:
    return bool(agreement) and isinstance(agreement.get(SCHEDULE_KEY), Mapping)


def _tiers(schedule: Mapping[str, Any]) -> list[tuple[int | None, int]]:
    return [(None if hi is None else int(hi), int(bps)) for hi, bps in schedule["tiers"]]


def _tier_bps_times_basis(schedule: Mapping[str, Any], basis: Any) -> Any:
    """sum_k bps_k * Breite_k (bzw. bps_k* * B): Staffelgebuehr mal 10^4.
    Ganzzahlig bei ganzzahliger Basis, sonst Gleitkomma."""
    if basis <= 0:
        return 0
    tiers = _tiers(schedule)
    if schedule["mode"] == MODE_WHOLE:
        for hi, bps in tiers:
            if hi is None or basis <= hi:
                return bps * basis
        return tiers[-1][1] * basis
    total: Any = 0
    low: Any = 0
    for hi, bps in tiers:
        top = basis if hi is None else min(basis, hi)
        if top > low:
            total += bps * (top - low)
        if hi is None or basis <= hi:
            break
        low = hi
    return total


def _fee_times_1e4(agreement: Mapping[str, Any] | None, basis: Any) -> Any:
    """F(B) mal 10^4 (ohne MWST)."""
    rates = (agreement or {}).get("rates") or {}
    linear_bps = sum(int(rates.get(key) or 0) for key in ANNUAL_LINEAR_KEYS)
    fee = linear_bps * basis
    schedule = (agreement or {}).get(SCHEDULE_KEY)
    if isinstance(schedule, Mapping):
        tier = _tier_bps_times_basis(schedule, basis)
        minimum = schedule.get("minimum_fee_rappen")
        if minimum is not None:
            tier = max(int(minimum) * 10_000, tier)  # Minimum NACH der Staffel (Maximum, nicht Summe)
        fee += tier + int(schedule.get("flat_fee_rappen") or 0) * 10_000
    return fee


def annual_fee_exact(agreement: Mapping[str, Any] | None, basis_rappen: int,
                     vat_rate_bps: int | None = None) -> int:
    """F_MWST(B) * 10^8 als ganze Zahl (exakt; ``basis_rappen`` ganzzahlig)."""
    if isinstance(basis_rappen, bool) or not isinstance(basis_rappen, int):
        raise TypeError("basis_rappen muss eine ganze Zahl (Rappen) sein.")
    return _fee_times_1e4(agreement, basis_rappen) * (10_000 + int(vat_rate_bps or 0))


def annual_fee_float(agreement: Mapping[str, Any] | None, basis_rappen: float,
                     vat_rate_bps: int | None = None) -> float:
    """F_MWST(B) in Rappen fuer Gleitkomma-Vermoegen (dieselbe Formel)."""
    return float(_fee_times_1e4(agreement, float(basis_rappen))) * (10_000 + int(vat_rate_bps or 0)) / 1e8


def _round_half_up(num: int, den: int) -> int:
    if num < 0:
        return -_round_half_up(-num, den)
    return (2 * num + den) // (2 * den)


def annual_fee_rappen(agreement: Mapping[str, Any] | None, basis_rappen: int,
                      vat_rate_bps: int | None = None) -> int:
    """F(B) bzw. F_MWST(B), auf Rappen gerundet (kaufmaennisch)."""
    return _round_half_up(annual_fee_exact(agreement, basis_rappen, vat_rate_bps), EXACT_DENOMINATOR)


def effective_fee_bps(agreement: Mapping[str, Any] | None, basis_rappen: int,
                      vat_rate_bps: int | None = None, *, decimals: int = 0) -> int | float | None:
    """c_eff(B) in bp; ``decimals=0`` -> ganzzahlig gerundet (Anzeige)."""
    if basis_rappen <= 0:
        return None
    num = annual_fee_exact(agreement, basis_rappen, vat_rate_bps) * 10_000 * 10 ** decimals
    den = EXACT_DENOMINATOR * basis_rappen
    value = _round_half_up(num, den)
    return value if decimals == 0 else value / 10 ** decimals


class WealthFee:
    """Gebuehr als Funktion des Vermoegens fuer den Backtest netto
    (``services.backtest_strategy``: ``annual_fee_rappen(value)``,
    ``audit_bps``). Ohne Staffel ist sie linear."""

    __slots__ = ("agreement", "vat_rate_bps", "audit_bps")

    def __init__(self, agreement: Mapping[str, Any], vat_rate_bps: int | None = None, audit_bps: Any = None):
        self.agreement = agreement
        self.vat_rate_bps = vat_rate_bps
        self.audit_bps = audit_bps

    def annual_fee_rappen(self, value_rappen: float) -> float:
        return annual_fee_float(self.agreement, value_rappen, self.vat_rate_bps)


def schedule_amount_text(rappen: int, currency: str) -> str:
    """Betrag in der Waehrung der Staffel: «EUR 1'000'000», Rappen nur wenn
    vorhanden («CHF 5'000'000.50»; H-329: nie abgeschnitten)."""
    whole, rest = divmod(int(rappen), 100)
    return f"{currency} " + f"{whole:,}".replace(",", "'") + (f".{rest:02d}" if rest else "")


def _ccy(schedule: Mapping[str, Any]) -> str:
    return str(schedule.get("currency") or "CHF").upper()


def whole_mode_drops(schedule: Mapping[str, Any], linear_rates: Mapping[str, Any] | None = None,
                     ) -> list[tuple[int, int, int]]:
    """H-340 C-H340-02: (Grenze, Gebuehr bei der Grenze, Gebuehr einen Rappen/Cent
    darueber) fuer jede Stufengrenze, an der die EFFEKTIVE Gebuehr wirklich sinkt.

    Effektiv heisst: Staffel inkl. Minimum und Pauschale, auf Rappen gerundet
    (ohne MWST, wie die Kostenzeile). Mit ``linear_rates`` (sonstige lineare
    Jahressaetze der Vereinbarung) muss zusaetzlich die Summe aller Jahres-
    gebuehren sinken. Ein Satzwechsel, den das Minimum auffaengt, ist kein
    Gebuehrensprung. Marginal: nie (stetig).
    """
    if not isinstance(schedule, Mapping) or schedule.get("mode") == MODE_MARGINAL:
        return []
    tiers = _tiers(schedule)
    only = {"rates": {}, SCHEDULE_KEY: schedule}
    full = {"rates": dict(linear_rates or {}), SCHEDULE_KEY: schedule}
    drops = []
    for (hi, bps), (_nhi, nbps) in zip(tiers, tiers[1:]):
        if hi is None or nbps >= bps:
            continue
        at, above = annual_fee_rappen(only, int(hi)), annual_fee_rappen(only, int(hi) + 1)
        if above < at and annual_fee_rappen(full, int(hi) + 1) < annual_fee_rappen(full, int(hi)):
            drops.append((int(hi), at, above))
    return drops


def whole_mode_drop_limits(schedule: Mapping[str, Any], linear_rates: Mapping[str, Any] | None = None,
                           ) -> list[int]:
    """H-324 P2-7 / H-340: Grenzen (Rappen), an denen die effektive Gebuehr sinkt."""
    return [limit for limit, _at, _above in whole_mode_drops(schedule, linear_rates)]


def schedule_tiers_text(schedule: Mapping[str, Any]) -> str:
    """«bis CHF 1'000'000 1.00 %, CHF 1'000'000 bis CHF 5'000'000 0.80 %, darüber 0.60 %»
    (Waehrung der Staffel, H-329 N1)."""
    ccy = _ccy(schedule)
    parts = []
    low = None
    for hi, bps in _tiers(schedule):
        rate = f"{bps / 100:.2f} %"
        if hi is None:
            parts.append(f"darüber {rate}" if low is not None else rate)
        elif low is None:
            parts.append(f"bis {schedule_amount_text(hi, ccy)} {rate}")
        else:
            parts.append(f"{schedule_amount_text(low, ccy)} bis {schedule_amount_text(hi, ccy)} {rate}")
        low = hi
    mode = "je Stufe durchgerechnet" if schedule["mode"] == MODE_MARGINAL else "Satz der Stufe auf das ganze Vermögen"
    return ", ".join(parts) + f" ({mode})"


__all__ = [
    "whole_mode_drop_limits",
    "whole_mode_drops",
    "ANNUAL_LINEAR_KEYS",
    "EXACT_DENOMINATOR",
    "MODE_MARGINAL",
    "MODE_WHOLE",
    "SCHEDULE_KEY",
    "WealthFee",
    "annual_fee_exact",
    "annual_fee_float",
    "annual_fee_rappen",
    "effective_fee_bps",
    "has_schedule",
    "schedule_amount_text",
    "schedule_tiers_text",
]
