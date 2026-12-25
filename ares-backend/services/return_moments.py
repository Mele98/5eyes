"""Canonical mapping from arithmetic CMA moments to log-return parameters.

Capital-market assumptions describe simple annual returns: ``mu`` is the
arithmetic expected return and ``sigma`` its standard deviation.  A lognormal
path therefore cannot use ``sigma`` directly as log-volatility.  This module
provides the single mapping consumed by optimizer and reporting simulations.

For Cornish-Fisher tails the polynomial expansion is clipped outside the range
where it is a meaningful approximation.  The resulting bounded innovation is
then calibrated by deterministic Gauss-Hermite quadrature so both requested
simple-return moments remain intact.
"""
from __future__ import annotations

from functools import lru_cache
import math

import numpy as np


RETURN_MOMENT_MODEL_VERSION = "arithmetic_lognormal_cf_v3"
_CF_INNOVATION_CLIP = 8.0
_QUADRATURE_ORDER = 128

# CMA-TAIL-PARAMETER-DOMAIN-PARITY-001 (2026-10-10): kanonische Gueltigkeits-
# domaene der Tail-Momente, EINE Definition fuer alle Konsumenten.
#
# Vorher klammerte nur der Optimizer-Pfad (services/optimizer/distributions.py
# ::_clamp_skew/_clamp_kurt, aufgerufen aus scenario_engine.cornish_fisher_
# array und _log_parameters_for_inputs) auf diese Domaene, BEVOR er
# bounded_cornish_fisher() aufrief. Der Reporting-MC-Pfad
# (portfolio_engine_mc_simulation) gab die rohen CMA-Werte direkt in denselben
# Primitiv. Dieselbe gespeicherte (skew, excess_kurt)-Kombination erzeugte
# dadurch je Konsument eine ANDERE Renditeverteilung.
#
# Die Klammerung sitzt jetzt im Primitiv selbst -- damit ist die Divergenz
# strukturell unmoeglich, und auch die Gauss-Hermite-Rekalibrierung in
# _tail_quadrature() (die denselben Primitiv nutzt) arbeitet garantiert auf
# derselben Domaene wie das Sampling. Fuer Werte INNERHALB der Domaene ist das
# ein No-Op; es aendert nur Konsumenten, die vorher ungeklammerte Werte
# durchliessen. Deshalb auch der Model-Version-Bump auf v3: in-memory
# gecachte Pfade aus der alten Semantik werden so nicht mit neuen vermischt.
MAX_ABS_SKEW = 1.0
MAX_EXCESS_KURTOSIS = 8.0


class ReturnMomentError(ValueError):
    """Raised when a CMA moment cannot define a valid gross-return model."""


def _validated_moments(mu: float, sigma: float) -> tuple[float, float]:
    mean = float(mu)
    volatility = float(sigma)
    if not math.isfinite(mean) or not math.isfinite(volatility):
        raise ReturnMomentError("CMA return moments must be finite.")
    if mean <= -1.0:
        raise ReturnMomentError(
            "CMA expected return must be greater than -100 %."
        )
    if volatility < 0.0:
        raise ReturnMomentError("CMA volatility must not be negative.")
    return mean, volatility


def bounded_cornish_fisher(
    z,
    skew: float,
    excess_kurtosis: float,
):
    """Apply the shared, numerically bounded Cornish-Fisher innovation.

    Die Eingabe-Momente werden auf die kanonische Domaene geklammert
    (MAX_ABS_SKEW / MAX_EXCESS_KURTOSIS) -- siehe deren Kommentar:
    CMA-TAIL-PARAMETER-DOMAIN-PARITY-001. Jeder Konsument erhaelt damit
    zwangslaeufig dieselbe Verteilung fuer dieselben gespeicherten Momente.
    """
    skew_value = np.clip(
        np.asarray(skew, dtype=np.float64), -MAX_ABS_SKEW, MAX_ABS_SKEW,
    )
    kurtosis_value = np.clip(
        np.asarray(excess_kurtosis, dtype=np.float64), 0.0, MAX_EXCESS_KURTOSIS,
    )
    value = (
        z
        + (skew_value / 6.0) * (z * z - 1.0)
        + (kurtosis_value / 24.0) * (z * z * z - 3.0 * z)
        - (skew_value ** 2 / 36.0) * (2.0 * z * z * z - 5.0 * z)
    )
    if np.isscalar(value):
        return max(-_CF_INNOVATION_CLIP, min(_CF_INNOVATION_CLIP, float(value)))
    return np.clip(value, -_CF_INNOVATION_CLIP, _CF_INNOVATION_CLIP)


@lru_cache(maxsize=128)
def _tail_quadrature(skew: float, excess_kurtosis: float) -> tuple[np.ndarray, np.ndarray]:
    nodes, weights = np.polynomial.hermite.hermgauss(_QUADRATURE_ORDER)
    standard_normal_nodes = nodes * math.sqrt(2.0)
    probabilities = weights / math.sqrt(math.pi)
    innovation = np.asarray(
        bounded_cornish_fisher(
            standard_normal_nodes,
            float(skew),
            float(excess_kurtosis),
        ),
        dtype=np.float64,
    )
    innovation.setflags(write=False)
    probabilities = np.asarray(probabilities, dtype=np.float64)
    probabilities.setflags(write=False)
    return innovation, probabilities


def _log_weighted_exp_expectation(
    scale: float,
    innovation: np.ndarray,
    probabilities: np.ndarray,
) -> float:
    exponent = float(scale) * innovation
    maximum = float(np.max(exponent))
    expectation = float(
        np.sum(probabilities * np.exp(exponent - maximum))
    )
    return maximum + math.log(expectation)


@lru_cache(maxsize=2048)
def _tail_log_parameters_cached(
    mu: float,
    sigma: float,
    skew: float,
    excess_kurtosis: float,
) -> tuple[float, float]:
    gross_mean = 1.0 + mu
    if sigma == 0.0:
        return math.log(gross_mean), 0.0

    innovation, probabilities = _tail_quadrature(skew, excess_kurtosis)
    target_cv_squared = (sigma / gross_mean) ** 2

    def _cv_squared(scale: float) -> float:
        log_m1 = _log_weighted_exp_expectation(
            scale,
            innovation,
            probabilities,
        )
        log_m2 = _log_weighted_exp_expectation(
            2.0 * scale,
            innovation,
            probabilities,
        )
        log_ratio = log_m2 - 2.0 * log_m1
        if log_ratio > 700:
            return math.inf
        return math.expm1(log_ratio)

    low = 0.0
    high = max(0.05, sigma / gross_mean)
    while _cv_squared(high) < target_cv_squared and high < 8.0:
        high *= 2.0
    if _cv_squared(high) < target_cv_squared:
        raise ReturnMomentError(
            "Cornish-Fisher calibration cannot reproduce the requested CMA volatility."
        )
    for _ in range(80):
        middle = (low + high) / 2.0
        if _cv_squared(middle) < target_cv_squared:
            low = middle
        else:
            high = middle
    scale = (low + high) / 2.0
    log_mgf = _log_weighted_exp_expectation(
        scale,
        innovation,
        probabilities,
    )
    location = math.log(gross_mean) - log_mgf
    return location, scale


def arithmetic_moments_to_log_parameters(
    mu: float,
    sigma: float,
    *,
    skew: float = 0.0,
    excess_kurtosis: float = 0.0,
    use_cornish_fisher: bool = False,
) -> tuple[float, float]:
    """Return log-location and innovation scale preserving simple moments."""
    mean, volatility = _validated_moments(mu, sigma)
    skew_value = float(skew)
    kurtosis_value = float(excess_kurtosis)
    if not math.isfinite(skew_value) or not math.isfinite(kurtosis_value):
        raise ReturnMomentError("CMA tail moments must be finite.")
    if (
        use_cornish_fisher
        and (abs(skew_value) > 1e-15 or abs(kurtosis_value) > 1e-15)
    ):
        return _tail_log_parameters_cached(
            mean,
            volatility,
            skew_value,
            kurtosis_value,
        )

    gross_mean = 1.0 + mean
    variance_ratio = (volatility / gross_mean) ** 2
    log_variance = math.log1p(variance_ratio)
    log_scale = math.sqrt(log_variance)
    log_location = math.log(gross_mean) - 0.5 * log_variance
    return log_location, log_scale


# H-311 WM-01: welche Verteilungsform die Projektion tatsaechlich rechnet --
# fuer Kundentexte (Glossar, Methodensatz), keine Rechnung. Beide Engines lesen
# Schiefe/Kurtosis als ``getattr(cma, ...) or 0``; Cornish-Fisher greift oben
# nur bei einem Moment != 0, sonst bleibt es lognormal (bitgleich).
TAIL_RISKY_BUCKETS = ("equities", "bonds", "real_estate", "alternatives")


def tail_distribution_state(cma, *, tail_applied: bool | None = None) -> str:
    """``tail`` | ``partial`` | ``lognormal`` | ``unknown``.

    ``cma``: die an die Rechnung gebundene CMA-Zeile; ``tail_applied``: das
    Tail-Flag des Laufs (None = nicht belegt). Liquiditaet bleibt aussen vor
    (sigma 0 in der Projektion). Eine ausdrueckliche 0 rechnet genauso
    lognormal wie ein fehlender Wert."""
    if cma is None:
        return "unknown"
    if tail_applied is False:
        return "lognormal"
    with_tail = [
        bucket for bucket in TAIL_RISKY_BUCKETS
        if any(
            float(getattr(cma, f"{bucket}_{moment}_bps", 0) or 0) != 0.0
            for moment in ("skewness", "excess_kurt")
        )
    ]
    if not with_tail:
        return "lognormal"
    if tail_applied is None:
        return "unknown"
    return "tail" if len(with_tail) == len(TAIL_RISKY_BUCKETS) else "partial"


# K-25a: risikofreier Referenzsatz der Sharpe-Ratio. Er ist ein CMA-Moment wie
# die uebrigen Werte dieses Moduls: die Liquiditaets-/Geldmarktrendite
# ``liquidity_return_bps`` der CMA-Zeile, mit der die Engine die Anlageklasse
# Liquiditaet rechnet. Es gibt keinen Ersatzwert (frueher fest 80 bps in App,
# PDF und Backtest-Rueckfall): fehlt die CMA oder der Wert, wird keine
# Sharpe-Ratio ausgewiesen und der Grund genannt. Hier, weil die Reporting-
# Simulation dieses Modul bereits nutzt (kein neuer Modul-Fan-out);
# DB-Aufloesung je Mandat: services/sharpe_reference.py.
RISK_FREE_CMA_FIELD = "liquidity_return_bps"
REASON_NO_CMA = (
    "Keine wirksamen Kapitalmarktannahmen für die Jurisdiktion des Mandats; "
    "ohne risikofreien Satz wird keine Sharpe-Ratio ausgewiesen."
)
REASON_NO_VALUE = (
    "In den Kapitalmarktannahmen fehlt die Liquiditätsrendite; ohne "
    "risikofreien Satz wird keine Sharpe-Ratio ausgewiesen."
)
REASON_NOT_IN_RUN = (
    "Der Berechnungslauf enthält keinen risikofreien Satz; bitte die Strategie "
    "neu berechnen. Ohne ihn wird keine Sharpe-Ratio ausgewiesen."
)


def risk_free_reference_from_cma(cma) -> dict:
    """Satz, Quelle und (falls er fehlt) Grund aus einer CMA-Zeile.

    Null und negative Saetze sind Werte (Negativzinsphase) und bleiben stehen.
    """
    if cma is None:
        return {"risk_free_bps": None, "risk_free_source": None, "risk_free_missing_reason": REASON_NO_CMA}
    value = getattr(cma, RISK_FREE_CMA_FIELD, None)
    if value is None or isinstance(value, bool):
        return {"risk_free_bps": None, "risk_free_source": None, "risk_free_missing_reason": REASON_NO_VALUE}
    name = str(getattr(cma, "assumption_set_name", "") or "").strip()
    jurisdiction = str(getattr(cma, "jurisdiction", "") or "").strip()
    source = "Liquiditätsrendite der Kapitalmarktannahmen"
    if name:
        source += f" «{name}»"
    if jurisdiction:
        source += f" ({jurisdiction})"
    return {"risk_free_bps": int(value), "risk_free_source": source, "risk_free_missing_reason": None}


def sharpe_ratio(return_bps, vol_bps, risk_free_bps) -> float | None:
    """(Rendite - risikofrei) / Volatilitaet; None, wenn ein Teil fehlt."""
    if return_bps is None or vol_bps is None or risk_free_bps is None:
        return None
    if int(vol_bps) <= 0:
        return None
    return (int(return_bps) - int(risk_free_bps)) / int(vol_bps)
