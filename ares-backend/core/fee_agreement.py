"""H-206 S3: Gebuehrenvereinbarung der Firma (typisiert, ohne Defaults).

Stdlib-Blatt: eine Regel fuer API-Validierung, Aktivierung und Editor.
Gespeichert wird weiterhin ``optimizer_policies.fee_model_json``; der
Kostenausweis (services/cost_disclosure.py) liest dieselben kanonischen
Schluessel.

Regeln:
* Jeder der sechs Saetze ist eine ganze Zahl in Basispunkten 0..10000 oder
  fehlt. ``0`` ist eine bewusste Eingabe ("kostet nichts"), nicht dasselbe
  wie "nicht erfasst".
* "Nicht anwendbar" wird ausdruecklich unter ``not_applicable`` gefuehrt und
  nie still als 0 interpretiert. Ein Satz kann nicht zugleich einen Wert
  haben und nicht anwendbar sein.
* Keine unbekannten Schluessel, keine Fliesskommazahlen, keine Strings,
  keine Wahrheitswerte.
* Alte Schluessel (Aliase) werden nur beim LESEN bestehender Fassungen
  kontrolliert auf den kanonischen Schluessel abgebildet; neue Fassungen
  schreiben ausschliesslich kanonisch.
* Vollstaendig (Voraussetzung fuer die Aktivierung in Produktion) ist eine
  Vereinbarung, wenn jeder Satz entweder einen Wert hat oder ausdruecklich
  nicht anwendbar ist und mindestens ein jaehrlicher Dienstleistungssatz
  einen Wert hat (sonst waere jeder Kostenausweis ein Entwurf).
"""
from __future__ import annotations

import json
from typing import Any, Mapping

FEE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("default_advisory_fee_bps", "annual", "Beratungsgebühr"),
    ("management_fee_bps", "annual", "Vermögensverwaltungsgebühr"),
    ("custody_fee_bps", "annual", "Depot-/Verwahrgebühr"),
    ("platform_fee_bps", "annual", "Plattformgebühr"),
    ("onboarding_fee_bps", "one_time", "Einrichtungsgebühr"),
    ("entry_fee_bps", "one_time", "Einstiegsgebühr"),
)
FEE_KEYS: tuple[str, ...] = tuple(key for key, _kind, _label in FEE_FIELDS)
ANNUAL_FEE_KEYS: tuple[str, ...] = tuple(key for key, kind, _label in FEE_FIELDS if kind == "annual")
LEGACY_ALIASES: Mapping[str, str] = {
    "advisory_fee_bps": "default_advisory_fee_bps",
    "portfolio_management_fee_bps": "management_fee_bps",
    "depot_fee_bps": "custody_fee_bps",
    "setup_fee_bps": "onboarding_fee_bps",
    "initial_fee_bps": "onboarding_fee_bps",
}
NOT_APPLICABLE_KEY = "not_applicable"
MAX_BPS = 10_000


# H-291 §4 (Codex): "Eine Prognose ohne Gebuehren darf nicht als Nettoergebnis
# erscheinen." Kostenbasis der Kundenprognosen, solange Gebuehren nicht
# modelliert sind (reine Transparenz, keine Rechenaenderung):
# * Monte-Carlo-Simulation (Endwerte, Median-Rendite, Erfolgswahrscheinlichkeit)
#   und Zielbewertung des Optimizers rechnen mit den Renditen der
#   Kapitalmarktannahmen: weder Gebuehren noch Produktkosten (TER) abgezogen.
# * Die erwartete Rendite p.a. (services/portfolio_engine_cma._expected_metrics)
#   ist nach TER, aber vor Gebuehren.
# Die App fuehrt denselben Wortlaut (ares-desktop/frontend/
# goal-analysis-integrity.js); test_h291_forecast_fee_scope haelt beide gleich.
FORECAST_FEE_SCOPE_NOTE = (
    "Kosten in der Prognose: Mandats- und Beratungsgebühren sowie Produktkosten "
    "(TER) sind in Simulation, Endwerten und Erfolgswahrscheinlichkeit nicht "
    "abgezogen. Die Werte sind kein Ergebnis nach Abzug aller Kosten."
)
EXPECTED_RETURN_FEE_SCOPE_NOTE = (
    "Erwartete Rendite nach Produktkosten (TER), vor Mandats- und "
    "Beratungsgebühren; kein Ergebnis nach Abzug aller Kosten."
)
FEE_SCOPE_NOTE = (
    "Mandats- und Beratungsgebühren sind nicht abgezogen; die Werte sind kein "
    "Ergebnis nach Abzug aller Kosten."
)


class FeeAgreementInvalid(ValueError):
    reason_code = "FEE_AGREEMENT_INVALID"


def _rate(key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FeeAgreementInvalid(
            f"Gebührensatz «{key}» muss eine ganze Zahl in Basispunkten sein (0 bis {MAX_BPS})."
        )
    if not 0 <= value <= MAX_BPS:
        raise FeeAgreementInvalid(
            f"Gebührensatz «{key}» liegt ausserhalb von 0 bis {MAX_BPS} Basispunkten."
        )
    return value


def normalize_fee_agreement(
    data: Mapping[str, Any], *, allow_legacy: bool = False,
) -> dict[str, Any]:
    """Pruefen und kanonisch abbilden: ``{"rates": {key: int}, "not_applicable": [key]}``."""
    if not isinstance(data, Mapping):
        raise FeeAgreementInvalid("Die Gebührenvereinbarung muss ein Objekt sein.")
    rates: dict[str, int] = {}
    not_applicable: list[str] = []
    for raw_key, value in data.items():
        key = str(raw_key)
        if key == NOT_APPLICABLE_KEY:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise FeeAgreementInvalid("«not_applicable» muss eine Liste von Gebührenschlüsseln sein.")
            for item in value:
                if item not in FEE_KEYS:
                    raise FeeAgreementInvalid(f"Unbekannter Gebührenschlüssel «{item}».")
                if item in not_applicable:
                    raise FeeAgreementInvalid(f"Gebührenschlüssel «{item}» ist doppelt als nicht anwendbar markiert.")
                not_applicable.append(item)
            continue
        canonical = key if key in FEE_KEYS else (LEGACY_ALIASES.get(key) if allow_legacy else None)
        if canonical is None:
            raise FeeAgreementInvalid(f"Unbekannter Gebührenschlüssel «{key}».")
        if value is None:
            continue
        if canonical in rates:
            raise FeeAgreementInvalid(f"Gebührensatz «{canonical}» ist mehrfach angegeben.")
        rates[canonical] = _rate(canonical, value)
    both = sorted(set(rates) & set(not_applicable))
    if both:
        raise FeeAgreementInvalid(
            "Ein Gebührensatz kann nicht zugleich einen Wert haben und nicht anwendbar sein: "
            + ", ".join(both) + "."
        )
    return {
        "rates": {key: rates[key] for key in FEE_KEYS if key in rates},
        "not_applicable": [key for key in FEE_KEYS if key in not_applicable],
    }


def parse_fee_model_json(raw: Any, *, allow_legacy: bool = False) -> dict[str, Any] | None:
    """``None`` bei fehlender Vereinbarung, sonst die kanonische Form."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise FeeAgreementInvalid("Die Gebührenvereinbarung muss als JSON-Text gespeichert sein.")
    if not raw.strip():
        return None
    try:
        data = json.loads(raw, parse_float=_reject_float, parse_constant=_reject_float)
    except FeeAgreementInvalid:
        raise
    except ValueError as exc:
        raise FeeAgreementInvalid("Die Gebührenvereinbarung ist kein gültiges JSON.") from exc
    return normalize_fee_agreement(data, allow_legacy=allow_legacy)


def _reject_float(_value: str) -> Any:
    raise FeeAgreementInvalid("Gebührensätze sind ganze Basispunkte, keine Dezimalzahlen.")


def fee_model_json_from_agreement(agreement: Mapping[str, Any] | None) -> str | None:
    """Kanonischer JSON-Text (sortiert, nur kanonische Schluessel) oder ``None``
    fuer eine leere Vereinbarung."""
    if agreement is None:
        return None
    rates = dict(agreement.get("rates") or {})
    not_applicable = list(agreement.get("not_applicable") or [])
    if not rates and not not_applicable:
        return None
    body: dict[str, Any] = {key: rates[key] for key in FEE_KEYS if key in rates}
    if not_applicable:
        body[NOT_APPLICABLE_KEY] = [key for key in FEE_KEYS if key in not_applicable]
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fee_agreement_gaps(agreement: Mapping[str, Any] | None) -> list[str]:
    """Leere Liste = vollstaendig; sonst die fehlenden Angaben (Klartext)."""
    if agreement is None:
        return ["Es ist keine Gebührenvereinbarung erfasst."]
    rates = agreement.get("rates") or {}
    not_applicable = set(agreement.get("not_applicable") or [])
    gaps = [
        f"{label}: weder Satz noch «nicht anwendbar» erfasst"
        for key, _kind, label in FEE_FIELDS
        if key not in rates and key not in not_applicable
    ]
    if not any(key in rates for key in ANNUAL_FEE_KEYS):
        gaps.append("Mindestens ein jährlicher Dienstleistungssatz braucht einen Wert (0 ist zulässig).")
    return gaps


__all__ = [
    "ANNUAL_FEE_KEYS",
    "FEE_FIELDS",
    "FEE_KEYS",
    "EXPECTED_RETURN_FEE_SCOPE_NOTE",
    "FEE_SCOPE_NOTE",
    "FORECAST_FEE_SCOPE_NOTE",
    "FeeAgreementInvalid",
    "LEGACY_ALIASES",
    "NOT_APPLICABLE_KEY",
    "fee_agreement_gaps",
    "fee_model_json_from_agreement",
    "normalize_fee_agreement",
    "parse_fee_model_json",
]
