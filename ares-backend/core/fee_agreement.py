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

import hashlib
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
#   ist vor TER und vor Gebuehren. R-00c Nachtrag: _expected_metrics zieht die
#   TER nur bei gebundener Produktauswahl ab (``products``); kein Aufrufer
#   bindet eine (Strategie vor Produktauswahl) -- der Waechter
#   tests/test_r00c_ter_claim_guard.py haelt «nach TER» aus allen Kanaelen,
#   solange das so ist.
# Die App fuehrt denselben Wortlaut (ares-desktop/frontend/
# goal-analysis-integrity.js); test_h291_forecast_fee_scope haelt beide gleich.
FORECAST_FEE_SCOPE_NOTE = (
    "Kosten in der Prognose: Mandats- und Beratungsgebühren sowie Produktkosten "
    "(TER) sind in Simulation, Endwerten und Erfolgswahrscheinlichkeit nicht "
    "abgezogen. Die Werte sind kein Ergebnis nach Abzug aller Kosten."
)
EXPECTED_RETURN_FEE_SCOPE_NOTE = (
    "Erwartete Rendite vor Produktkosten (TER), keine Produktauswahl gebunden, "
    "und vor Mandats- und Beratungsgebühren; kein Ergebnis nach Abzug aller Kosten."
)
# R-00c Nachtrag: Stress-Szenarien (historischer Stress-Replay, Optimizer-
# Stresstests) rechnen brutto -- sichtbar beschriftet, Rechnung unveraendert.
STRESS_FEE_SCOPE_NOTE = (
    "Stress-Szenarien vor Gebühren: Mandatsgebühren und Produktkosten (TER) "
    "sind nicht abgezogen."
)
# R-00c Nachtrag: TER nur bei gebundener Produktauswahl; sonst kein Wert (nie 0
# als Ersatz), sondern «nicht gebunden» mit Grund (A/B-Vergleich: API, PDF, App).
TER_NOT_BOUND_LABEL = "nicht gebunden"
TER_NOT_BOUND_REASON = "keine Produktauswahl gebunden"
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


# ---------------------------------------------------------------------------
# R-00c (H-307 Q2): Kostenbasis der Prognose -- EIN Kostenvektor je Mandat.
# ---------------------------------------------------------------------------
# Befund: Prognose, Monte-Carlo-Simulation und Optimierer-Zielfunktion
# rechneten mit Bruttorenditen der Kapitalmarktannahmen; die Mandatsgebuehren
# der Gebuehrenvereinbarung fehlten (Erfolgswahrscheinlichkeiten und
# Endvermoegen zu optimistisch), waehrend der Backtest sie abzog.
#
# Quelle: dieselbe wie Kostenausweis und Backtest -- die Gebuehrenvereinbarung
# der Policy (``optimizer_policies.fee_model_json``), beim Empfehlungslauf
# unveraendert als ``RecommendationRun.fee_assumptions_json`` eingefroren.
# Jaehrlich sind die vier Dienstleistungssaetze (ANNUAL_FEE_KEYS), Summe wie
# im Backtest (``backtest_data.fee_agreement_annual_bps``), ohne MWST (die
# MWST weist der Kostenausweis separat aus; der Hinweis sagt es).
#
# Abzug: jaehrlich, geometrisch verkettet, Satz auf das Vermoegen zu
# Jahresbeginn: W[t+1] = W[t] * (1 + r[t] - c) + Cashflow. Orakel: sigma = 0,
# mu = 3 %, c = 1.2 % -> Jahresfaktor 1.018, Endwert W0 * 1.018**T.
#
# Nicht abgezogen und sichtbar ausgewiesen: Produktkosten (TER; die
# Strategie-Simulation laeuft vor der Produktauswahl, belegte TER gibt es erst
# im Empfehlungslauf) und Transaktionskosten der Umsetzung (einmalig, kein
# Jahressatz). Ohne vollstaendige, gueltige Vereinbarung wird nichts erfunden:
# brutto, sichtbar «vor Mandatsgebühren (...)» mit Reason-Code.
FORECAST_COST_BASIS_VERSION = "mandate_cost_basis_v1"
# H-310c (6.3): v2 -- der Satz gilt auf das ganze Beratungsvermoegen zu
# Jahresbeginn, im SOLL also Strategiepfad PLUS Reservekonto (dieselbe Basis
# wie der Kostenausweis). v1 (nur Strategiepfad) bleibt fuer gespeicherte
# Laeufe lesbar und wird beim Lesen unveraendert nachgerechnet.
FORECAST_COST_DEDUCTION_RULE_V1 = "annual_rate_on_start_of_year_wealth_geometric_v1"
FORECAST_COST_DEDUCTION_RULE = "annual_rate_on_start_of_year_advisory_wealth_incl_reserve_geometric_v2"
FORECAST_COST_NET = "net_of_mandate_fees"
FORECAST_COST_GROSS = "gross_before_mandate_fees"
FORECAST_COST_SOURCE = "optimizer_policy.fee_model_json (= RecommendationRun.fee_assumptions_json)"
# Schluessel, die der Kostenausweis neben den Gebuehrensaetzen liest
# (Transaktionskosten der Umsetzung, einmalig) -- kein Satz der Vereinbarung.
FORECAST_TRANSACTION_KEYS = ("transaction_cost_bps", "estimated_transaction_cost_bps")
FORECAST_TER_NOTE = (
    "Produktkosten (TER) sind nicht abgezogen: die Strategie-Simulation läuft vor "
    "der Produktauswahl; belegte Produktkosten stehen im Kostenausweis."
)
FORECAST_TRANSACTION_NOTE = (
    "Transaktionskosten der Umsetzung fallen einmalig an, stehen im Kostenausweis "
    "und sind nicht abgezogen."
)
# R-00c Nachtrag (MWST): Saetze der Vereinbarung sind NETTO (exkl. MWST), wie
# im Kostenausweis (services/cost_disclosure.py, K-25c). Ist die Firma
# mehrwertsteuerpflichtig mit gueltigem Satz, kostet das Mandat Satz x (1+MWST).
# Der MWST-Status kommt per Uebergabe vom Aufrufer (gleiche Quelle wie der
# Kostenausweis: tenants.vat_liable/vat_rate_bps ueber TENANT_VAT_SQL und
# tenant_vat_from_row); das Blatt liest keine Datenbank.
TENANT_VAT_SQL = "SELECT vat_liable, vat_rate_bps FROM tenants WHERE id = :t"
TENANT_VAT_DEFAULT_ID = "main"
VAT_MAX_RATE_BPS = 3000
FORECAST_VAT_INCLUDED = "included"
FORECAST_VAT_NOT_LIABLE = "not_liable"
FORECAST_VAT_RATE_MISSING = "rate_missing"
FORECAST_VAT_UNKNOWN = "unknown"
FORECAST_VAT_NOTES = {
    FORECAST_VAT_NOT_LIABLE: "Keine Mehrwertsteuer: die Firma ist nicht mehrwertsteuerpflichtig.",
    FORECAST_VAT_RATE_MISSING: (
        "Mandatsgebühren ohne MWST: die Firma ist mehrwertsteuerpflichtig, aber ohne "
        "gültigen MWST-Satz erfasst (wie im Kostenausweis nicht enthalten)."
    ),
    FORECAST_VAT_UNKNOWN: "Mandatsgebühren ohne MWST: MWST-Status der Firma nicht übergeben.",
}


def tenant_vat_id(tenant_id: Any) -> str:
    """Tenant-Schluessel der MWST-Abfrage (NULL -> Standardfirma)."""
    return str(tenant_id or TENANT_VAT_DEFAULT_ID)


def tenant_vat_from_row(row: Any) -> dict[str, Any] | None:
    """Zeile (vat_liable, vat_rate_bps) -> MWST-Status; None = nicht steuerpflichtig."""
    if row is None or row[0] != 1:
        return None
    return {"liable": True, "rate_bps": row[1]}


def valid_vat_rate_bps(value: Any) -> int | None:
    """Satz in Basispunkten (1..3000) oder None. Bool/Float/0 sind kein Satz."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= VAT_MAX_RATE_BPS else None


# C305-01 (Koordinator 24.12.): Herkunft der Vereinbarung im Text der
# Kostenbasis -- dieselben Werte wie core.customer_terms.FEE_ORIGIN_* (beide
# reine Stdlib-Blaetter, daher gespiegelt; tests/test_c305_fee_origin.py haelt
# sie gleich).
FEE_ORIGIN_AGREED_MANDATE = "agreed_mandate"
FEE_ORIGIN_FIRM_POLICY = "firm_policy_not_mandate_specific"
FEE_ORIGIN_NONE = "none"
FORECAST_ORIGIN_TEXTS = {
    FEE_ORIGIN_AGREED_MANDATE: "Mandat",
    FEE_ORIGIN_FIRM_POLICY: "Firmen-Policy, nicht mandatsspezifisch",
}


def vat_status_and_rate(vat: Any) -> tuple[str, int | None]:
    """Oeffentlich fuer Backtest und Prognose: (MWST-Status, Satz | None)."""
    return _forecast_vat(vat)


def _forecast_vat(vat: Any) -> tuple[str, int | None]:
    """Uebergabe ``vat``: None = unbekannt, {"liable": False} = nicht pflichtig,
    {"liable": True, "rate_bps": n} = pflichtig (Satz ungueltig -> ohne MWST)."""
    if not isinstance(vat, Mapping):
        return FORECAST_VAT_UNKNOWN, None
    if vat.get("liable") is not True:
        return FORECAST_VAT_NOT_LIABLE, None
    rate = valid_vat_rate_bps(vat.get("rate_bps"))
    return (FORECAST_VAT_INCLUDED, rate) if rate is not None else (FORECAST_VAT_RATE_MISSING, None)


def _forecast_gross(reason_code: str, why: str, sha: str | None, transaction_bps: int | None) -> dict[str, Any]:
    label = f"vor Mandatsgebühren ({why})"
    return {
        "version": FORECAST_COST_BASIS_VERSION,
        "status": FORECAST_COST_GROSS,
        "fee_origin": FEE_ORIGIN_NONE,
        "reason_code": reason_code,
        "source": FORECAST_COST_SOURCE,
        "fee_agreement_sha256": sha,
        # Brutto zieht nichts ab; die Regelkennung bleibt v1 (Basen und
        # Context-Hashes der Bruttolaeufe bleiben bitgleich).
        "deduction_rule": FORECAST_COST_DEDUCTION_RULE_V1,
        "annual_cost_bps": 0,
        "components": [],
        "vat_included": False,
        "vat_status": None,
        "vat_rate_bps": None,
        "product_ter_included": False,
        "transaction_cost_bps": transaction_bps,
        "transaction_costs_included": False,
        "label": label,
        "note": (
            f"Kostenbasis der Prognose: {label}. Simulation, Endwerte und "
            "Erfolgswahrscheinlichkeit sind ohne Mandatsgebühren und ohne "
            "Produktkosten (TER) gerechnet; die Werte sind kein Ergebnis nach "
            "Abzug aller Kosten."
        ),
    }


def _forecast_transaction_bps(data: dict) -> int | None:
    found = None
    for key in FORECAST_TRANSACTION_KEYS:
        value = data.pop(key, None)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_BPS:
            raise FeeAgreementInvalid(f"Transaktionskostensatz «{key}» ist ungültig.")
        if found is None:
            found = value
    return found


# H-310c (6.5): Lauf ohne gespeicherte Kostenbasis = vor R-00c gerechnet
# (brutto). Er wird beim Lesen brutto nachgerechnet, nie mit der heutigen Policy.
FORECAST_COST_BASIS_NOT_RECORDED = "FORECAST_COST_BASIS_NOT_RECORDED"
LEGACY_COST_BASIS_WHY = "Lauf vor Einführung der Kostenbasis berechnet"


def legacy_forecast_cost_basis() -> dict[str, Any]:
    """Kostenbasis eines gespeicherten Laufs ohne ``mandate_cost_basis``."""
    basis = _forecast_gross(FORECAST_COST_BASIS_NOT_RECORDED, LEGACY_COST_BASIS_WHY, None, None)
    basis["note"] = (
        f"Kostenbasis der Prognose: {LEGACY_COST_BASIS_WHY} – vor Mandatsgebühren. "
        "Simulation, Endwerte und Erfolgswahrscheinlichkeit sind wie damals ohne "
        "Mandatsgebühren und ohne Produktkosten (TER) gerechnet; für Werte nach "
        "Mandatsgebühren die Strategie neu berechnen."
    )
    return basis


def stored_forecast_cost_basis(stored_constraints: Any) -> dict[str, Any]:
    """Kostenbasis eines gespeicherten Laufs: die gespeicherte oder (Altlauf)
    die Bruttobasis -- nie die heutige Gebührenvereinbarung."""
    stored = stored_constraints.get("mandate_cost_basis") if isinstance(stored_constraints, Mapping) else None
    return dict(stored) if isinstance(stored, Mapping) and stored else legacy_forecast_cost_basis()


def forecast_fee_on_reserve(basis: Any) -> bool:
    """H-310c (6.3): zahlt das Reservekonto die Mandatskosten mit (Regel v2)?"""
    return (
        isinstance(basis, Mapping) and basis.get("status") == FORECAST_COST_NET
        and basis.get("deduction_rule") == FORECAST_COST_DEDUCTION_RULE
    )


def forecast_cost_basis(fee_model_json: Any, vat: Any = None, fee_origin: str | None = None) -> dict[str, Any]:
    """Kostenbasis der Prognose aus der Gebuehrenvereinbarung (reine Funktion).

    ``vat``: MWST-Status der Firma, vom Aufrufer uebergeben (siehe
    ``tenant_vat_from_row``); ohne Uebergabe «Mandatsgebühren ohne MWST»."""
    if fee_model_json is None or (isinstance(fee_model_json, str) and not fee_model_json.strip()):
        return _forecast_gross("FORECAST_FEES_NOT_RECORDED", "keine Gebührenvereinbarung erfasst", None, None)
    raw = fee_model_json if isinstance(fee_model_json, str) else repr(fee_model_json)
    raw_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    transaction_bps = None
    try:
        if not isinstance(fee_model_json, str):
            raise FeeAgreementInvalid("Die Gebührenvereinbarung muss als JSON-Text gespeichert sein.")
        data = json.loads(fee_model_json, parse_float=_reject_float, parse_constant=_reject_float)
        if not isinstance(data, dict):
            raise FeeAgreementInvalid("Die Gebührenvereinbarung muss ein Objekt sein.")
        transaction_bps = _forecast_transaction_bps(data)
        agreement = normalize_fee_agreement(data, allow_legacy=True)
    except (FeeAgreementInvalid, ValueError):
        return _forecast_gross("FORECAST_FEE_AGREEMENT_INVALID", "Gebührenvereinbarung ungültig", raw_sha, None)
    canonical = fee_model_json_from_agreement(agreement)
    if canonical is None:
        return _forecast_gross(
            "FORECAST_FEES_NOT_RECORDED", "keine Gebührenvereinbarung erfasst", None, transaction_bps,
        )
    sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if fee_agreement_gaps(agreement):
        # Wie Backtest und Aktivierung: nur eine vollstaendige Vereinbarung.
        return _forecast_gross(
            "FORECAST_FEE_AGREEMENT_INCOMPLETE", "Gebührenvereinbarung unvollständig", sha, transaction_bps,
        )
    rates = agreement["rates"]
    labels = {key: label for key, _kind, label in FEE_FIELDS}
    components = [
        {"key": key, "label": labels[key], "rate_bps": int(rates[key])}
        for key in ANNUAL_FEE_KEYS if key in rates
    ]
    annual_bps = min(MAX_BPS, sum(item["rate_bps"] for item in components))
    vat_status, vat_rate = _forecast_vat(vat)
    origin = fee_origin if fee_origin in FORECAST_ORIGIN_TEXTS else FEE_ORIGIN_FIRM_POLICY
    head = f"nach Mandatsgebühren gemäss Vereinbarung ({FORECAST_ORIGIN_TEXTS[origin]})"
    if vat_rate is not None:
        effective = annual_bps * (10_000 + vat_rate) / 10_000
        label = (
            f"{head} {annual_bps / 100:.2f} % p.a. zzgl. MWST "
            f"{vat_rate / 100:g} % = {effective / 100:.2f} % p.a."
        )
        vat_note = "Die Mehrwertsteuer ist wie im Kostenausweis enthalten."
    else:
        label = f"{head} {annual_bps / 100:.2f} % p.a."
        if vat_status != FORECAST_VAT_NOT_LIABLE:
            label += " ohne MWST"
        vat_note = FORECAST_VAT_NOTES[vat_status]
    return {
        "version": FORECAST_COST_BASIS_VERSION,
        "status": FORECAST_COST_NET,
        "fee_origin": origin,
        "reason_code": None,
        "source": FORECAST_COST_SOURCE,
        "fee_agreement_sha256": sha,
        "deduction_rule": FORECAST_COST_DEDUCTION_RULE,
        "annual_cost_bps": int(annual_bps),
        "components": components,
        "vat_included": vat_rate is not None,
        "vat_status": vat_status,
        "vat_rate_bps": vat_rate,
        "product_ter_included": False,
        "transaction_cost_bps": transaction_bps,
        "transaction_costs_included": False,
        "label": label,
        "note": (
            f"Kostenbasis der Prognose: {label}, jährlich "
            "vom ganzen Beratungsvermögen zu Jahresbeginn abgezogen, im SOLL "
            "einschliesslich Reservekonto (SOLL und IST gleich, wie im Kostenausweis). "
            f"{vat_note} {FORECAST_TER_NOTE} {FORECAST_TRANSACTION_NOTE}"
        ),
    }


def forecast_annual_cost_rate(basis: Any) -> float:
    """Jaehrlicher Kostensatz als Anteil (0.012 = 1.2 % p.a.); 0.0 = brutto."""
    if not isinstance(basis, Mapping) or basis.get("status") != FORECAST_COST_NET:
        return 0.0
    value = basis.get("annual_cost_bps")
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_BPS:
        raise FeeAgreementInvalid("Kostenbasis: annual_cost_bps muss 0 bis 10000 sein.")
    if basis.get("vat_included") is True:
        vat_rate = valid_vat_rate_bps(basis.get("vat_rate_bps"))
        if vat_rate is None:
            raise FeeAgreementInvalid("Kostenbasis: MWST enthalten, aber ohne gültigen Satz.")
        return value * (10_000 + vat_rate) / 100_000_000.0
    return value / 10_000.0


def forecast_cost_fields(basis: Any) -> dict[str, Any]:
    """Felder fuer Bericht und PDF (gleicher Text wie die App)."""
    if not isinstance(basis, Mapping):
        return {}
    return {
        "cost_disclosure": str(basis.get("note") or ""),
        "cost_basis_label": str(basis.get("label") or ""),
        "cost_basis_status": str(basis.get("status") or ""),
        "cost_basis_reason_code": basis.get("reason_code"),
        "cost_basis_version": str(basis.get("version") or ""),
    }


__all__ = [
    "ANNUAL_FEE_KEYS",
    "FEE_FIELDS",
    "FEE_KEYS",
    "EXPECTED_RETURN_FEE_SCOPE_NOTE",
    "FEE_SCOPE_NOTE",
    "FORECAST_COST_BASIS_VERSION",
    "FORECAST_COST_BASIS_NOT_RECORDED",
    "FORECAST_COST_DEDUCTION_RULE",
    "FORECAST_COST_DEDUCTION_RULE_V1",
    "forecast_fee_on_reserve",
    "legacy_forecast_cost_basis",
    "stored_forecast_cost_basis",
    "STRESS_FEE_SCOPE_NOTE",
    "TER_NOT_BOUND_LABEL",
    "TER_NOT_BOUND_REASON",
    "FORECAST_VAT_INCLUDED",
    "FORECAST_VAT_NOT_LIABLE",
    "FORECAST_VAT_RATE_MISSING",
    "FORECAST_VAT_UNKNOWN",
    "TENANT_VAT_SQL",
    "tenant_vat_from_row",
    "tenant_vat_id",
    "valid_vat_rate_bps",
    "FORECAST_COST_GROSS",
    "FORECAST_COST_NET",
    "FORECAST_FEE_SCOPE_NOTE",
    "FeeAgreementInvalid",
    "LEGACY_ALIASES",
    "NOT_APPLICABLE_KEY",
    "fee_agreement_gaps",
    "forecast_annual_cost_rate",
    "forecast_cost_basis",
    "forecast_cost_fields",
    "fee_model_json_from_agreement",
    "normalize_fee_agreement",
    "parse_fee_model_json",
]
