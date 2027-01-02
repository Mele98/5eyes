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
    "Kosten in der Prognose: Mandatsgebühren und Produktkosten (TER) sind in "
    "Simulation, Endwerten und Erfolgswahrscheinlichkeit nicht abgezogen. Die Werte sind kein Ergebnis nach Abzug aller Kosten."
)
EXPECTED_RETURN_FEE_SCOPE_NOTE = (
    "Erwartete Rendite vor Produktkosten (TER), keine Produktauswahl gebunden, "
    "und vor Mandatsgebühren; kein Ergebnis nach Abzug aller Kosten."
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
    "Mandatsgebühren sind nicht abgezogen; die Werte sind kein Ergebnis nach "
    "Abzug aller Kosten."
)


class FeeAgreementInvalid(ValueError):
    reason_code = "FEE_AGREEMENT_INVALID"


class FeeScheduleInvalid(FeeAgreementInvalid):
    """H-314 W4-3: ungueltige Gebuehrenstaffel -- die Vereinbarung ist wie bei
    ``FeeAgreementInvalid`` nicht aktivierbar."""

    reason_code = "FEE_SCHEDULE_INVALID"


# H-314 W4-3: optionale Gebuehrenstaffel mit Mindest- und Pauschalgebuehr.
# Rechnung: core.fee_schedule (eine Rechenstelle); hier nur Pruefung und
# kanonische Form. Ohne ``schedule`` bleibt alles exakt wie vorher.
SCHEDULE_KEY = "schedule"
SCHEDULE_MODES = ("marginal", "whole")
SCHEDULE_APPLIES_TO = ("management_fee_bps", "default_advisory_fee_bps")
SCHEDULE_FIELDS = ("applies_to", "currency", "flat_fee_rappen", "minimum_fee_rappen", "mode", "tiers")
SCHEDULE_MAX_TIERS = 20
# H-329 N1: die Staffel traegt ihre Waehrung (Schwellen, Minimum, Pauschale sind
# Betraege). Fehlt sie (Altbestand), gilt CHF. Sie wirkt nur bei gleicher
# Referenzwaehrung des Mandats; sonst fail-closed, nie still umgerechnet.
SCHEDULE_DEFAULT_CURRENCY = "CHF"
FEE_SCHEDULE_CURRENCY_MISMATCH = "FEE_SCHEDULE_CURRENCY_MISMATCH"
FEE_SCHEDULE_CURRENCY_MISMATCH_WHY = (
    "Gebührenstaffel in {schedule} erfasst, Referenzwährung des Mandats {mandate}; nicht umgerechnet"
)


def schedule_currency(schedule: Any) -> str:
    """Waehrung der Staffel (Altbestand ohne Angabe: CHF)."""
    raw = schedule.get("currency") if isinstance(schedule, Mapping) else None
    return str(raw or SCHEDULE_DEFAULT_CURRENCY).strip().upper() or SCHEDULE_DEFAULT_CURRENCY


def schedule_currency_mismatch(schedule: Any, reference_currency: Any) -> bool:
    """Wahr, wenn eine Staffel in einer anderen Waehrung als der Referenzwaehrung
    des Mandats vereinbart ist; ohne Referenzwaehrung (unbekannt) ebenfalls wahr."""
    if not isinstance(schedule, Mapping):
        return False
    ref = str(reference_currency or "").strip().upper()
    return ref != schedule_currency(schedule)


def _schedule_currency_value(value: Any) -> str:
    if value is None:
        return SCHEDULE_DEFAULT_CURRENCY
    if not isinstance(value, str) or len(value) != 3 or not ("A" <= value[0] <= "Z" and "A" <= value[1] <= "Z"
                                                              and "A" <= value[2] <= "Z"):
        raise FeeScheduleInvalid("Gebührenstaffel: «currency» muss ein Währungscode aus drei Grossbuchstaben sein (z. B. CHF).")
    return value


def _schedule_int(value: Any, what: str, *, low: int = 0, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        bound = f"{low} bis {high}" if high is not None else f"mindestens {low}"
        raise FeeScheduleInvalid(f"Gebührenstaffel: {what} muss eine ganze Zahl sein ({bound}).")
    return value


def normalize_fee_schedule(data: Any) -> dict[str, Any]:
    """Staffel pruefen: streng monotone Grenzen (Rappen, letzte offen), ganze bp
    0..10000, Betraege >= 0, keine unbekannten Felder."""
    if not isinstance(data, Mapping):
        raise FeeScheduleInvalid("Gebührenstaffel: muss ein Objekt sein.")
    unknown = sorted(set(map(str, data)) - set(SCHEDULE_FIELDS))
    if unknown:
        raise FeeScheduleInvalid(f"Gebührenstaffel: unbekanntes Feld «{unknown[0]}».")
    mode = data.get("mode")
    if mode not in SCHEDULE_MODES:
        raise FeeScheduleInvalid("Gebührenstaffel: «mode» muss «marginal» oder «whole» sein.")
    applies_to = data.get("applies_to")
    if applies_to not in SCHEDULE_APPLIES_TO:
        raise FeeScheduleInvalid(
            "Gebührenstaffel: «applies_to» muss «management_fee_bps» oder «default_advisory_fee_bps» sein.")
    tiers = data.get("tiers")
    if not isinstance(tiers, list) or not 1 <= len(tiers) <= SCHEDULE_MAX_TIERS:
        raise FeeScheduleInvalid(f"Gebührenstaffel: «tiers» braucht 1 bis {SCHEDULE_MAX_TIERS} Stufen.")
    out_tiers: list[list[Any]] = []
    previous = 0
    for index, tier in enumerate(tiers):
        try:
            out_tiers.append(_schedule_tier(tier, index, len(tiers), previous))
        except FeeScheduleInvalid as exc:  # H-329 N5: die Meldung nennt die Stufe
            raise FeeScheduleInvalid(str(exc).replace("Gebührenstaffel:", f"Gebührenstaffel, Stufe {index + 1}:", 1)) from None
        previous = out_tiers[-1][0] if out_tiers[-1][0] is not None else previous
    out: dict[str, Any] = {"applies_to": applies_to, "currency": _schedule_currency_value(data.get("currency")),
                           "mode": mode, "tiers": out_tiers}
    for key in ("minimum_fee_rappen", "flat_fee_rappen"):
        value = data.get(key)
        out[key] = None if value is None else _schedule_int(value, f"«{key}»")
    return out


def _schedule_tier(tier: Any, index: int, count: int, previous: int) -> list[Any]:
    """Eine Stufe ``[bis_rappen | None, bps]`` pruefen (Grenze > ``previous``)."""
    if not isinstance(tier, list) or len(tier) != 2:
        raise FeeScheduleInvalid("Gebührenstaffel: jede Stufe ist [bis_rappen oder null, bps].")
    upper, bps = tier
    last = index == count - 1
    if upper is None:
        if not last:
            raise FeeScheduleInvalid("Gebührenstaffel: nur die letzte Stufe darf offen sein (null).")
    else:
        upper = _schedule_int(upper, "die Stufengrenze", low=1)
        if upper <= previous:
            raise FeeScheduleInvalid("Gebührenstaffel: die Stufengrenzen müssen streng aufsteigen.")
        if last:
            raise FeeScheduleInvalid("Gebührenstaffel: die letzte Stufe muss offen sein (null).")
    return [upper, _schedule_int(bps, "der Satz", high=MAX_BPS)]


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
    schedule: dict[str, Any] | None = None
    for raw_key, value in data.items():
        key = str(raw_key)
        if key == SCHEDULE_KEY:
            schedule = None if value is None else normalize_fee_schedule(value)
            continue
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
    if schedule is not None and (schedule["applies_to"] in rates or schedule["applies_to"] in not_applicable):
        raise FeeScheduleInvalid(
            f"Gebührenstaffel: «{schedule['applies_to']}» ist zugleich als linearer Satz bzw. "
            "«nicht anwendbar» erfasst."
        )
    out = {
        "rates": {key: rates[key] for key in FEE_KEYS if key in rates},
        "not_applicable": [key for key in FEE_KEYS if key in not_applicable],
    }
    if schedule is not None:
        out[SCHEDULE_KEY] = schedule
    return out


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
    schedule = agreement.get(SCHEDULE_KEY)
    if not rates and not not_applicable and not schedule:
        return None
    body: dict[str, Any] = {key: rates[key] for key in FEE_KEYS if key in rates}
    if not_applicable:
        body[NOT_APPLICABLE_KEY] = [key for key in FEE_KEYS if key in not_applicable]
    if schedule:
        # H-314 W4-3: Teil des kanonischen JSON -- der Hash aendert sich nur mit Staffel.
        body[SCHEDULE_KEY] = schedule
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fee_agreement_gaps(agreement: Mapping[str, Any] | None) -> list[str]:
    """Leere Liste = vollstaendig; sonst die fehlenden Angaben (Klartext)."""
    if agreement is None:
        return ["Es ist keine Gebührenvereinbarung erfasst."]
    rates = agreement.get("rates") or {}
    not_applicable = set(agreement.get("not_applicable") or [])
    # H-314 W4-3: ein gestaffelter Satz ist erfasst (als Staffel).
    scheduled = {(agreement.get(SCHEDULE_KEY) or {}).get("applies_to")} - {None}
    gaps = [
        f"{label}: weder Satz noch «nicht anwendbar» erfasst"
        for key, _kind, label in FEE_FIELDS
        if key not in rates and key not in not_applicable and key not in scheduled
    ]
    if not any(key in rates for key in ANNUAL_FEE_KEYS) and not scheduled:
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
# fee6 (H-353 Befund 1, C-H340-05 Folge): abgezogen aus einer Vereinbarung,
# deren Herkunft der Lauf nicht belegt (aeltere Ergebnisse ohne ``fee_source``)
# -- weder Mandat noch Firma behauptet.
FEE_ORIGIN_UNDOCUMENTED = "agreement_origin_undocumented"
# PK-33b (A1197 F1, Lehre A1182b): Mandatstarif intern (Vier-Augen) freigegeben,
# aber KEIN gebundener Kundennachweis -- gerechnet wird mit dem Mandatstarif,
# behauptet wird keine Vereinbarung («Kundenbestätigung ausstehend»).
FEE_ORIGIN_MANDATE_RECORDED = "mandate_recorded"
FEE_ORIGIN_MANDATE_RECORDED_LEAD = "gemäss erfasstem Gebührenmodell des Mandats"
FEE_ORIGIN_MANDATE_RECORDED_PENDING = "Kundenbestätigung ausstehend"
# PK-33c (A1197b P3-3): ohne Klammer -- der Text steht oft selbst in einer
# Klammer («SOLL-Strategie (nach Gebühren …)»); nie geschachtelt.
FEE_ORIGIN_MANDATE_RECORDED_TEXT = f"{FEE_ORIGIN_MANDATE_RECORDED_LEAD}, {FEE_ORIGIN_MANDATE_RECORDED_PENDING}"
# H-340 C-H340-05 (Codex 27.12.): «gemäss Vereinbarung» nur, wenn der Lauf eine
# dokumentierte Mandatsvereinbarung traegt; eine Firmenvorgabe ist keine
# Vereinbarung mit dem Kunden; fehlt die Herkunft, steht genau das. EINE Quelle
# fuer Investitionsansatz, Glossar, Etikett beim Ergebnis und Seitentexte
# (``forecast_fee_origin_phrase``).
FORECAST_ORIGIN_TEXTS = {
    FEE_ORIGIN_AGREED_MANDATE: "gemäss Vereinbarung (Mandat)",
    FEE_ORIGIN_FIRM_POLICY: "gemäss Firmenvorgabe",
    FEE_ORIGIN_MANDATE_RECORDED: FEE_ORIGIN_MANDATE_RECORDED_TEXT,
}
FORECAST_ORIGIN_UNDOCUMENTED = "Herkunft nicht dokumentiert"
# fee6: EINE Herkunftsregel fuer alle Kanaele (Prognose, Backtest-Kopf,
# Legende, Spaltenkopf, Pflichthinweis, Seitengebuehr). «gemäss Vereinbarung»
# nur mit dokumentierter Mandatsvereinbarung; Firmenvorgabe ohne
# Vertragsbehauptung; alles andere «Herkunft nicht dokumentiert». Gespiegelt in
# core.customer_terms (reines Blatt, kein Import; Gleichheit per Test
# tests/test_fee6_fee_origin_channels.py).
FEE_ORIGIN_LEADS = {
    FEE_ORIGIN_AGREED_MANDATE: "gemäss Vereinbarung",
    FEE_ORIGIN_FIRM_POLICY: "gemäss Firmenvorgabe",
    FEE_ORIGIN_MANDATE_RECORDED: FEE_ORIGIN_MANDATE_RECORDED_TEXT,
}
# Fruehere Etikett-Koepfe (beim Lauf eingefroren) -> Herkunft, die ihre Klammer
# belegte; der Kopf ohne Klammer belegt keine Herkunft.
FORECAST_LEGACY_HEADS = (
    ("nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch)",
     FEE_ORIGIN_FIRM_POLICY),
    ("nach Mandatsgebühren gemäss Vereinbarung (Mandat)", FEE_ORIGIN_AGREED_MANDATE),
    ("nach Mandatsgebühren gemäss Vereinbarung", None),
    # fee6b: auch die heutigen Koepfe folgen der belegten Herkunft beim Lesen
    # (die gespeicherte Strategie-Basis traegt ihre Herkunft nicht selbst).
    ("nach Mandatsgebühren gemäss Firmenvorgabe", FEE_ORIGIN_FIRM_POLICY),
    (f"nach Mandatsgebühren {FEE_ORIGIN_MANDATE_RECORDED_LEAD} ({FEE_ORIGIN_MANDATE_RECORDED_PENDING})",
     FEE_ORIGIN_MANDATE_RECORDED),  # PK-33b (Kopf vor PK-33c)
    (f"nach Mandatsgebühren {FEE_ORIGIN_MANDATE_RECORDED_TEXT}", FEE_ORIGIN_MANDATE_RECORDED),  # PK-33c
    (f"nach Mandatsgebühren ({FORECAST_ORIGIN_UNDOCUMENTED})", None),
)


def fee_origin_phrase(fee_origin: Any, *, suffix: str = "") -> str:
    """Herkunft der Mandatsgebuehren im Kundentext: «gemäss Vereinbarung
    (Mandat[; suffix])», «gemäss Firmenvorgabe[ (suffix)]» bzw. «(Herkunft
    nicht dokumentiert[; suffix])»."""
    origin = str(fee_origin or "")
    if origin == FEE_ORIGIN_AGREED_MANDATE:
        lead, parts = FEE_ORIGIN_LEADS[origin], ["Mandat"]
    elif origin == FEE_ORIGIN_FIRM_POLICY:
        lead, parts = FEE_ORIGIN_LEADS[origin], []
    elif origin == FEE_ORIGIN_MANDATE_RECORDED:  # PK-33b
        lead, parts = FEE_ORIGIN_MANDATE_RECORDED_TEXT, []  # PK-33c: ohne geschachtelte Klammer
    else:
        lead, parts = "", [FORECAST_ORIGIN_UNDOCUMENTED]
    if suffix:
        parts.append(suffix)
    bracket = f"({'; '.join(parts)})" if parts else ""
    return " ".join(p for p in (lead, bracket) if p)


forecast_fee_origin_phrase = fee_origin_phrase  # Name der Prognose (H-340)


def with_fee_origin(text: Any, fee_origin: Any) -> str:
    """Kurzform hinter einem Satz oder Begriff (Backtest-Kopf, Legende,
    Spaltenkopf, Pflichthinweis, Seitengebuehr): «… gemäss Vereinbarung» nur
    beim Mandat, «… gemäss Firmenvorgabe», sonst «…, Herkunft nicht
    dokumentiert» (auch fuer jede unbekannte Herkunft: nie eine Behauptung)."""
    lead = FEE_ORIGIN_LEADS.get(str(fee_origin or ""))
    return f"{text} {lead}" if lead else f"{text}, {FORECAST_ORIGIN_UNDOCUMENTED}"


def forecast_cost_head(fee_origin: Any) -> str:
    """Kopf des Netto-Etiketts beim Ergebnis (H-340 C-H340-05)."""
    return f"nach Mandatsgebühren {forecast_fee_origin_phrase(fee_origin)}"


def current_forecast_cost_text(text: Any, fee_origin: Any = None, *, infer: bool = False) -> str:
    """Eingefrorenes Etikett/Notiz eines Laufs mit dem heutigen Herkunftsbegriff.

    ``fee_origin`` = gespeicherte Herkunft des Laufs; ``infer`` liest sie bei
    Snapshots ohne Herkunftsfeld aus der frueheren Klammer. Andere Texte
    (brutto, Altlauf) bleiben unveraendert."""
    text = str(text or "")
    for head, legacy_origin in FORECAST_LEGACY_HEADS:
        if head in text:
            origin = legacy_origin if infer else fee_origin
            return text.replace(head, forecast_cost_head(origin), 1)
    return text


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


FORECAST_FEE_SCHEDULE_NOT_MODELLED = "FORECAST_FEE_SCHEDULE_NOT_MODELLED"
FORECAST_FEE_SCHEDULE_WHY = "Gebührenstaffel in der Prognose noch nicht abgebildet"
# H-324 P1-1 (c), H-314 §0 (b): benannter Ersatzsatz bis zur pfadabhaengigen
# Staffel -- effektiver Satz der Staffel (inkl. Minimum und Pauschale) auf dem
# heutigen Beratungsvermoegen. Texte hier, weil dieses Modul ein Blatt ist
# (keine Projektimporte); Gleichheit mit customer_terms per Test.
FORECAST_FEE_SCHEDULE_PROXY_VERSION = "fee_schedule_effective_rate_on_current_wealth_v1"
FORECAST_FEE_SCHEDULE_PROXY_REASON = "FORECAST_FEE_SCHEDULE_EFFECTIVE_RATE"
FORECAST_FEE_SCHEDULE_PROXY_HEAD = "Gebühr nach Staffel: effektiver Satz auf dem heutigen Vermögen"
FORECAST_FEE_SCHEDULE_PROXY_TEXT = (
    "Gebühr nach Staffel: effektiver Satz {c_eff} % p.a. auf dem heutigen Vermögen; die Staffel "
    "wirkt bei steigendem Vermögen tiefer."
)
FORECAST_FEE_SCHEDULE_PROXY_MINIMUM_TEXT = "Bei sinkendem Vermögen wirkt die Mindestgebühr stärker."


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


def forecast_cost_basis(fee_model_json: Any, vat: Any = None, fee_origin: str | None = None, *,
                        schedule_effective_bps: int | None = None,
                        schedule_basis_rappen: int | None = None,
                        basis_currency: str | None = None) -> dict[str, Any]:
    """Kostenbasis der Prognose aus der Gebuehrenvereinbarung (reine Funktion).

    ``vat``: MWST-Status der Firma, vom Aufrufer uebergeben (siehe
    ``tenant_vat_from_row``); ohne Uebergabe «Mandatsgebühren ohne MWST».

    Mit Staffel: ``schedule_effective_bps`` = effektiver Satz der ganzen
    Vereinbarung (lineare Saetze + Staffel inkl. Minimum und Pauschale, exkl.
    MWST) auf ``schedule_basis_rappen`` (heutiges Beratungsvermoegen), vom
    Aufrufer aus ``core.fee_schedule`` (eine Rechenstelle; siehe
    ``services.portfolio_engine_payload.forecast_cost_basis_for_wealth``).
    Ohne ihn bleibt es fail-closed brutto. ``basis_currency`` (H-329 N1):
    Referenzwaehrung des Vermoegens; weicht die Waehrung der Staffel ab (oder
    fehlt sie), brutto mit ``FEE_SCHEDULE_CURRENCY_MISMATCH``."""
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
    schedule = agreement.get(SCHEDULE_KEY)
    if schedule and schedule_effective_bps is not None and schedule_currency_mismatch(schedule, basis_currency):
        return _forecast_gross(FEE_SCHEDULE_CURRENCY_MISMATCH, FEE_SCHEDULE_CURRENCY_MISMATCH_WHY.format(
            schedule=schedule_currency(schedule), mandate=str(basis_currency or "unbekannt").strip().upper()),
            sha, transaction_bps)
    if schedule and not (isinstance(schedule_effective_bps, int) and not isinstance(schedule_effective_bps, bool)
                         and 0 <= schedule_effective_bps <= MAX_BPS):
        # H-314 W4-3: ohne effektiven Satz auf einem bekannten Vermoegen bleibt
        # die Prognose mit Staffel fail-closed brutto (nie ein stiller linearer Satz).
        return _forecast_gross(
            "FORECAST_FEE_SCHEDULE_NOT_MODELLED", FORECAST_FEE_SCHEDULE_WHY, sha, transaction_bps,
        )
    rates = agreement["rates"]
    labels = {key: label for key, _kind, label in FEE_FIELDS}
    components = [
        {"key": key, "label": labels[key], "rate_bps": int(rates[key])}
        for key in ANNUAL_FEE_KEYS if key in rates
    ]
    schedule_block = None
    if schedule:
        # H-324 P1-1 (c): benannter Ersatzsatz (H-314 §0 b); die Staffelzeile
        # traegt den Rest bis zum effektiven Gesamtsatz (Summe = Gesamtsatz).
        linear_sum = sum(item["rate_bps"] for item in components)
        components.append({"key": str(schedule["applies_to"]),
                           "label": f"{labels[schedule['applies_to']]} (Staffel, effektiv)",
                           "rate_bps": max(0, int(schedule_effective_bps) - linear_sum)})
        schedule_block = {"version": FORECAST_FEE_SCHEDULE_PROXY_VERSION,
                          "reason_code": FORECAST_FEE_SCHEDULE_PROXY_REASON,
                          "basis_rappen": int(schedule_basis_rappen or 0),
                          "effective_bps": int(schedule_effective_bps),
                          "minimum_fee_rappen": schedule.get("minimum_fee_rappen"),
                          "flat_fee_rappen": schedule.get("flat_fee_rappen")}
    annual_bps = min(MAX_BPS, sum(item["rate_bps"] for item in components))
    vat_status, vat_rate = _forecast_vat(vat)
    # Ohne Angabe ist ``fee_model_json`` die Gebuehrenordnung einer Policy
    # (Firmenvorgabe); jeder Lauf mit Kundentext uebergibt seine Herkunft.
    origin = fee_origin if fee_origin in FORECAST_ORIGIN_TEXTS else FEE_ORIGIN_FIRM_POLICY
    head = forecast_cost_head(origin)  # H-340 C-H340-05
    if schedule_block is not None:
        head += f", {FORECAST_FEE_SCHEDULE_PROXY_HEAD}"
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
            f"{_schedule_proxy_note(schedule_block)}{vat_note} {FORECAST_TER_NOTE} {FORECAST_TRANSACTION_NOTE}"
        ),
        # Nur im Staffel-Fall (Hash und Basis ohne Staffel bitgleich).
        **({"fee_schedule": schedule_block} if schedule_block is not None else {}),
    }


# fee6b (Koordinator 29.12.): Herkunft der GESPEICHERTEN Strategie-Kostenbasis
# (``mandate_cost_basis`` der Soll-Allokation) -- EINE Entscheidung fuer
# Prognose und Backtest. Die gespeicherte Herkunft der Basis zaehlt nicht; der
# Beleg wird am Datensatz selbst geprueft (Mandats-ID und Pruefwert der
# kanonischen Vereinbarung):
# - Mandat nur, wenn die Basis auf einen Gebuehrenvereinbarungs-Datensatz
#   DIESES Mandats zeigt (``agreement_record``: Art, Kennung, Mandats-ID), der
#   Datensatz diesem Mandat gehoert und seine Vereinbarung den Pruefwert der
#   Basis traegt;
# - Firmenvorgabe, wenn die Policy-Fassung der Strategie den Pruefwert traegt;
# - sonst (kein Pruefwert, Datensatz fehlt, fremdes Mandat, Pruefwert
#   abweichend) «Herkunft nicht dokumentiert». Brutto: keine Herkunft.
# Der Beleg ist eine Vorbedingung, keine Rangfolge (H-341/H-343).
STRATEGY_BASIS_RECORD_RUN = "recommendation_run"


def agreement_record_sha256(fee_model_json: Any) -> str | None:
    """Pruefwert der kanonischen Vereinbarung eines Datensatzes (wie
    ``forecast_cost_basis``); ohne gueltige Vereinbarung None."""
    basis = forecast_cost_basis(fee_model_json)
    if basis.get("reason_code") in ("FORECAST_FEES_NOT_RECORDED", "FORECAST_FEE_AGREEMENT_INVALID"):
        return None
    return basis.get("fee_agreement_sha256") or None


def policy_basis_origin(policy_fee_model_json: Any) -> str:
    """Herkunft einer Kostenbasis, die beim Speichern aus der Policy-Fassung
    der Strategie gerechnet wird: der Datensatz ist die Firmenvorgabe."""
    return strategy_cost_basis_origin(
        {"status": FORECAST_COST_NET, "fee_agreement_sha256": agreement_record_sha256(policy_fee_model_json)},
        mandate_id=None, policy_fee_model_json=policy_fee_model_json,
    )


def strategy_cost_basis_origin(basis: Any, *, mandate_id: Any, mandate_record: Any = None,
                               policy_fee_model_json: Any = None) -> str:
    """Herkunft der gespeicherten Strategie-Kostenbasis (siehe oben).

    ``mandate_record``: der Datensatz, auf den ``basis["agreement_record"]``
    zeigt, vom Aufrufer gelesen: ``{"kind", "id", "mandate_id",
    "fee_model_json"}``; ``policy_fee_model_json``: Gebuehrenordnung der
    Policy-Fassung der Strategie."""
    if not isinstance(basis, Mapping) or basis.get("status") != FORECAST_COST_NET:
        return FEE_ORIGIN_NONE
    sha = basis.get("fee_agreement_sha256")
    if not isinstance(sha, str) or not sha:
        return FEE_ORIGIN_UNDOCUMENTED
    ref = basis.get("agreement_record")
    mandate = str(mandate_id or "")
    if (
        mandate and isinstance(ref, Mapping) and isinstance(mandate_record, Mapping)
        and ref.get("kind") == STRATEGY_BASIS_RECORD_RUN == mandate_record.get("kind")
        and str(ref.get("id") or "") and str(ref.get("id")) == str(mandate_record.get("id") or "")
        and str(ref.get("mandate_id") or "") == mandate == str(mandate_record.get("mandate_id") or "")
        and agreement_record_sha256(mandate_record.get("fee_model_json")) == sha
        # fee6d: der Lauf ist nur dann ein Vereinbarungsdatensatz dieses
        # Mandats, wenn seine eigene Herkunft belegt Mandat ist (run_fee_origin).
        # PK-33b: Mandat mit bzw. ohne Kundennachweis, wie der Lauf belegt.
        and mandate_record.get("origin") in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_MANDATE_RECORDED)
    ):
        return str(mandate_record["origin"])
    if (  # PK-33: die Basis zeigt direkt auf die freigegebene Vereinbarung des Mandats
        mandate and isinstance(ref, Mapping) and ref.get("kind") == RUN_FEE_SOURCE_MANDATE
        and str(ref.get("mandate_id") or "") == mandate
        and mandate_agreement_backs(mandate_record, record_id=ref.get("id"), mandate_id=mandate, sha=sha,
                                    record_sha256=ref.get("record_sha256"), version=ref.get("version"))
    ):
        return mandate_agreement_origin(mandate_record)  # PK-33b: Kundennachweis entscheidet
    if agreement_record_sha256(policy_fee_model_json) == sha:
        return FEE_ORIGIN_FIRM_POLICY
    return FEE_ORIGIN_UNDOCUMENTED


# fee6d (Koordinator 29.12., Befundklasse C-H340-05/C-H351-03): Herkunft der
# Gebuehren eines EMPFEHLUNGSLAUFS. Der Lauf haelt beim Schreiben fest, woher
# seine ``fee_assumptions_json`` stammt (``fee_origin_json``: Art, Kennung,
# Fassung, Pruefwert); geraten wird nie. Massstab wie
# ``strategy_cost_basis_origin``:
# - Mandat nur mit Beleg auf eine Gebuehrenvereinbarung DIESES Mandats
#   (Art ``mandate_fee_agreement``, Mandats-ID = Lauf = gelesenes Mandat,
#   Pruefwert = Vereinbarung des Laufs). Ares fuehrt heute keine solche
#   Vereinbarung; kein Schreibpfad setzt diese Art.
# - Firmenvorgabe: Beleg auf die Policy des Laufs (Kennung = ``policy_id``)
#   mit dem Pruefwert der Vereinbarung des Laufs (Kopie der Policy).
# - Lauf ohne eigene (gueltige) Vereinbarung: gelesen wird die Policy des
#   Laufs (Kostenausweis, Backtest) -> Firmenvorgabe.
# - sonst «Herkunft nicht dokumentiert»: Altlauf ohne Beleg, Beleg
#   unlesbar, Pruefwert oder Kennung abweichend, freie Eingabe.
RUN_FEE_SOURCE_POLICY = "optimizer_policy"
RUN_FEE_SOURCE_MANDATE = "mandate_fee_agreement"
RUN_FEE_ORIGIN_VERSION = 1


_RECORD_ID_MAX_LEN = 128
# C-H357-05 (Vorarbeit h357c): bekannte Felder eines Laufbelegs; jedes weitere
# Feld macht den Beleg ungueltig.
RUN_FEE_ORIGIN_KEYS = frozenset({"v", "kind", "id", "fee_agreement_sha256", "version", "mandate_id",
                                 "record_sha256"})


def canonical_record_id(value: Any) -> bool:
    """C-H357-05: Kennung im Beleg kanonisch -- Zeichenkette, 1 bis 128
    Zeichen, nur druckbare Zeichen ohne jeden Leerraum (Leerzeichen, Tab, NBSP,
    Nullbreite und andere Format-/Steuerzeichen ausgeschlossen); nie ``str()``
    einer Zahl, nie «  »."""
    return isinstance(value, str) and 0 < len(value) <= _RECORD_ID_MAX_LEN and value.isprintable() \
        and not any(ch.isspace() for ch in value)


def exact_int(value: Any) -> bool:
    """C-H357-05: genau ``int`` (nie ``bool``, nie ``float``)."""
    return type(value) is int


def run_fee_origin_evidence(kind: str, source_id: Any, fee_model_json: Any, *, version: Any = None,
                            mandate_id: Any = None, record_sha256: Any = None) -> str | None:
    """Beleg zum Schreiben des Laufs (kanonisches JSON); ohne gueltige
    Vereinbarung oder Kennung None (der Lauf bleibt «nicht dokumentiert»).
    PK-33: beim Mandat zusaetzlich der Pruefwert des Datensatzes
    (``record_sha256``, Pflicht). C-H357-05: Kennungen kanonisch, Fassung
    genau ``int`` >= 1 -- sonst schreibt der Schreiber keinen Beleg."""
    sha = agreement_record_sha256(fee_model_json)
    if kind not in (RUN_FEE_SOURCE_POLICY, RUN_FEE_SOURCE_MANDATE) or not sha or not canonical_record_id(source_id):
        return None
    body = {"v": RUN_FEE_ORIGIN_VERSION, "kind": kind, "id": source_id, "fee_agreement_sha256": sha}
    if version is not None:
        if not exact_int(version) or version < 1:
            return None
        body["version"] = version
    if kind == RUN_FEE_SOURCE_MANDATE:
        # C-H357-05: Fassung Pflicht (der Leser bindet sie an den Datensatz).
        if not canonical_record_id(mandate_id) or not _is_sha256_hex(record_sha256) or "version" not in body:
            return None
        body["mandate_id"] = str(mandate_id)
        body["record_sha256"] = str(record_sha256)
    out = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    # PK-33d (A1197c P3-8): der Schreiber prueft woertlich mit der Leserregel --
    # was der Leser nicht annaehme, wird nie geschrieben.
    return out if run_fee_origin_evidence_ok(out, json.loads(out), sha) else None


def run_fee_origin_evidence_ok(evidence_json: Any, ev: Any, sha: Any) -> bool:
    """C-H357-05 (eine Formpruefung fuer Leser und Schreiber): ``ev`` (gelesen
    aus ``evidence_json``) ist ein formal gueltiger Laufbeleg der Vereinbarung
    ``sha`` -- ``v`` genau ``int`` 1, bekannte Art, kanonische Kennungen,
    Fassung genau ``int`` >= 1 (beim Mandat Pflicht), Pruefwerte 64 Hexzeichen,
    keine fremden Felder, der Text ist genau die kanonische Serialisierung."""
    if not isinstance(ev, dict) or not isinstance(evidence_json, str) or not set(ev) <= RUN_FEE_ORIGIN_KEYS:
        return False
    if not exact_int(ev.get("v")) or ev["v"] != RUN_FEE_ORIGIN_VERSION or not canonical_record_id(ev.get("id")):
        return False
    if not _is_sha256_hex(sha) or ev.get("fee_agreement_sha256") != sha:
        return False
    if "version" in ev and (not exact_int(ev["version"]) or ev["version"] < 1):
        return False
    kind = ev.get("kind")
    if kind == RUN_FEE_SOURCE_MANDATE:
        if not canonical_record_id(ev.get("mandate_id")) or "version" not in ev \
                or not _is_sha256_hex(ev.get("record_sha256")):
            return False
    elif kind != RUN_FEE_SOURCE_POLICY or "mandate_id" in ev or "record_sha256" in ev:
        return False
    return json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=True) == evidence_json


def run_fee_origin_record_id(evidence_json: Any) -> str | None:
    """PK-33: Kennung der Mandatsvereinbarung, auf die der Beleg eines Laufs
    zeigt (der Aufrufer liest genau diesen Datensatz), sonst None."""
    try:
        ev = json.loads(evidence_json) if isinstance(evidence_json, str) and evidence_json else None
    except ValueError:
        return None
    if isinstance(ev, Mapping) and ev.get("kind") == RUN_FEE_SOURCE_MANDATE and canonical_record_id(ev.get("id")):
        return str(ev["id"])
    return None


def run_fee_origin(evidence_json: Any, fee_model_json: Any, *, run_mandate_id: Any, run_policy_id: Any,
                   mandate_id: Any, mandate_agreement: Any = None) -> str:
    """Herkunft der Gebuehren eines Laufs (siehe oben); ``fee_model_json`` =
    die eigene Vereinbarung des Laufs (``fee_assumptions_json``).
    ``mandate_agreement`` (PK-33): der Datensatz, auf den ein Mandatsbeleg
    zeigt (``mandate_fee_agreement_record``), vom Aufrufer gelesen; ohne ihn
    belegt ein Mandatsbeleg nichts."""
    try:
        ev = json.loads(evidence_json) if isinstance(evidence_json, str) and evidence_json else None
    except ValueError:
        ev = None
    sha = agreement_record_sha256(fee_model_json)
    if not sha:
        # Lauf ohne eigene Vereinbarung: Kostenausweis und Backtest lesen die
        # Gebuehrenordnung der Policy DES LAUFS -- der Datensatz ist die
        # Firmenvorgabe selbst.
        return FEE_ORIGIN_FIRM_POLICY if str(run_policy_id or "") else FEE_ORIGIN_UNDOCUMENTED
    # C-H357-05: Version genau int 1 (nie True, nie 1.0), Kennungen kanonisch,
    # keine fremden Felder, Text = kanonische Serialisierung.
    if not run_fee_origin_evidence_ok(evidence_json, ev, sha):
        return FEE_ORIGIN_UNDOCUMENTED
    mandate = str(mandate_id or "")
    if ev.get("kind") == RUN_FEE_SOURCE_MANDATE:
        if mandate and canonical_record_id(ev.get("mandate_id")) and ev["mandate_id"] == mandate \
                and mandate == str(run_mandate_id or "") \
                and mandate_agreement_backs(mandate_agreement, record_id=ev["id"], mandate_id=mandate, sha=sha,
                                            record_sha256=ev.get("record_sha256"), version=ev.get("version")):
            return mandate_agreement_origin(mandate_agreement)  # PK-33b: Kundennachweis entscheidet
        return FEE_ORIGIN_UNDOCUMENTED
    if ev.get("kind") == RUN_FEE_SOURCE_POLICY and str(ev["id"]) == str(run_policy_id or ""):
        return FEE_ORIGIN_FIRM_POLICY
    return FEE_ORIGIN_UNDOCUMENTED


def recommendation_run_fee_origin(run: Any, mandate_id: Any, mandate_agreement: Any = None) -> str:
    """``run_fee_origin`` fuer eine Lauf-Zeile (Attribute wie
    ``models.review.RecommendationRun``); eine Stelle fuer Backtest,
    Kostenausweis und die Strategie-Kostenbasis. ``mandate_agreement``: der
    Datensatz zu ``run_fee_origin_record_id(run.fee_origin_json)``."""
    return run_fee_origin(getattr(run, "fee_origin_json", None), getattr(run, "fee_assumptions_json", None),
                          run_mandate_id=getattr(run, "mandate_id", None),
                          run_policy_id=getattr(run, "policy_id", None), mandate_id=mandate_id,
                          mandate_agreement=mandate_agreement)


# ---------------------------------------------------------------------------
# PK-33 (H-361, 30.12.): Gebuehrenvereinbarung JE MANDAT als Rechengrundlage.
# ---------------------------------------------------------------------------
# Ares erfasst die mit dem Kunden vereinbarten Konditionen (kein Vertrag, keine
# Vorlage): Tabelle ``mandate_fee_agreements`` (models.mandates), versioniert,
# Vier-Augen-Freigabe, unveraenderlich nach der Freigabe. Die Konditionen
# stehen in derselben kanonischen Form wie die Firmenvorgabe
# (``fee_model_json``: Saetze, «nicht anwendbar», Staffel mit Mindest- und
# Pauschalgebuehr); dieselbe Rechnung (core.fee_schedule) gilt.
#
# Herkunft (PK-33b, A1197 F1 / Lehre A1182b): der gelesene Datensatz belegt
# den Mandatstarif nur, wenn er
# * zum Mandat gehoert, freigegeben ist und unversehrt ist (Pruefwert ueber den
#   kanonischen Inhalt UND Entscheid-Pruefwert beim Lesen neu gerechnet;
#   freigegeben nur mit Entscheider <> Erfasser),
# * dieselbe Vereinbarung traegt wie Lauf bzw. Kostenbasis und
# * der Beleg genau auf diesen Datensatz und Inhalt zeigt.
# Dann rechnet Ares mit dem Mandatstarif. «gemäss Vereinbarung» steht nur mit
# KUNDENNACHWEIS (``client_evidence_ok``: ein vom Kunden unterzeichnetes,
# nicht geloeschtes Archivdokument dieses Mandats, Pruefwert der Bytes
# serverseitig, bei jedem Lesen neu geprueft --
# services.client_signature_evidence); sonst «gemäss erfasstem
# Gebührenmodell des Mandats, Kundenbestätigung ausstehend». Fehlt der Beleg:
# «Herkunft nicht dokumentiert». Eine beschaedigte Fassung sperrt das Mandat
# (``integrity_failed``, fail-closed, kein Rueckfall auf die Firmenvorgabe).
MANDATE_AGREEMENT_FORMAT_VERSION = 2  # PK-33b: + evidence_document_id
MANDATE_AGREEMENT_PENDING = "pending_approval"
MANDATE_AGREEMENT_APPROVED = "approved"
MANDATE_AGREEMENT_REJECTED = "rejected"
MANDATE_AGREEMENT_WITHDRAWN = "withdrawn"
MANDATE_AGREEMENT_STATUSES = (MANDATE_AGREEMENT_PENDING, MANDATE_AGREEMENT_APPROVED,
                              MANDATE_AGREEMENT_REJECTED, MANDATE_AGREEMENT_WITHDRAWN)
# MWST-Behandlung der vereinbarten Saetze. Ares rechnet die MWST aus der
# Firmeneinstellung (wie Kostenausweis und Prognose); die Vereinbarung muss
# dazu passen, sonst gilt sie nicht (``mandate_agreement_vat_conflict``).
MANDATE_VAT_PLUS = "plus_vat"
MANDATE_VAT_NONE = "no_vat"
MANDATE_VAT_TREATMENTS = (MANDATE_VAT_PLUS, MANDATE_VAT_NONE)
MANDATE_BILLING_FREQUENCIES = ("monthly", "quarterly", "semiannual", "annual")
MANDATE_EVIDENCE_SIGNED = "signed_agreement"
MANDATE_EVIDENCE_MINUTES = "meeting_minutes"
MANDATE_EVIDENCE_KINDS = (MANDATE_EVIDENCE_SIGNED, MANDATE_EVIDENCE_MINUTES)
# Inhalt, ueber den der Pruefwert laeuft (Reihenfolge = Spalten der Tabelle).
MANDATE_AGREEMENT_CONTENT_FIELDS = (
    "tenant_id", "mandate_id", "client_id", "version", "supersedes_id", "valid_from", "valid_until",
    "fee_model_json", "vat_treatment", "billing_frequency", "evidence_kind", "evidence_date",
    "evidence_reference", "evidence_document_sha256", "evidence_document_id", "created_by", "created_at",
)
# PK-33b (A1197 F3): der Entscheid ist Teil des Pruefwerts (eigener Wert, beim
# Entscheid geschrieben, beim Lesen neu gerechnet).
MANDATE_AGREEMENT_DECISION_FIELDS = ("id", "content_sha256", "status", "decided_by", "decided_at",
                                     "decision_reason")
MANDATE_AGREEMENT_COLUMNS = (
    "id",
    "status",
    "content_sha256",
    "decision_sha256",
    "decided_by",
    "decided_at",
    "decision_reason",
    "tenant_id",
    "mandate_id",
    "client_id",
    "version",
    "supersedes_id",
    "valid_from",
    "valid_until",
    "fee_model_json",
    "vat_treatment",
    "billing_frequency",
    "evidence_kind",
    "evidence_date",
    "evidence_reference",
    "evidence_document_sha256",
    "evidence_document_id",
    "created_by",
    "created_at",
)
# Eine Abfrage fuer alle Leser (Engine, Backtest, Kostenausweis, Maske); unter
# PostgreSQL-RLS sieht sie nur den Mandanten der Sitzung.
# Spalten = MANDATE_AGREEMENT_COLUMNS (Literal: reines Blatt ohne Modul-Seiteneffekt;
# Gleichheit prueft tests/test_pk33b_a1197.py).
MANDATE_FEE_AGREEMENTS_SQL = (
    'SELECT id, status, content_sha256, decision_sha256, decided_by, decided_at, decision_reason, ten'
    'ant_id, mandate_id, client_id, version, supersedes_id, valid_from, valid_until, fee_model_json, '
    'vat_treatment, billing_frequency, evidence_kind, evidence_date, evidence_reference, evidence_doc'
    'ument_sha256, evidence_document_id, created_by, created_at FROM mandate_fee_agreements WHERE man'
    'date_id = :m ORDER BY version'
)
# Grund, warum am Stichtag keine Vereinbarung gilt (Text: core.customer_terms).
MANDATE_AGREEMENT_NONE = "none_recorded"
MANDATE_AGREEMENT_NOT_YET_VALID = "not_yet_valid"
MANDATE_AGREEMENT_EXPIRED = "expired"
MANDATE_AGREEMENT_CONFLICT = "ambiguous"
MANDATE_AGREEMENT_VAT_CONFLICT = "vat_treatment_conflict"
# PK-33b (A1197 F2): eine Fassung des Mandats ist beschaedigt -> gesperrt.
MANDATE_AGREEMENT_INTEGRITY_FAILED = "integrity_failed"
MANDATE_AGREEMENT_SOURCE = "mandate_fee_agreements.fee_model_json"


def _is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def mandate_agreement_content_sha256(fields: Mapping[str, Any]) -> str:
    """Pruefwert ueber den kanonischen Inhalt einer Mandatsvereinbarung
    (sortiertes JSON der ``MANDATE_AGREEMENT_CONTENT_FIELDS``, Version 2)."""
    body: dict[str, Any] = {"v": MANDATE_AGREEMENT_FORMAT_VERSION}
    for key in MANDATE_AGREEMENT_CONTENT_FIELDS:
        value = fields.get(key)
        body[key] = int(value) if key == "version" and value is not None else (None if value is None else str(value))
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def mandate_agreement_decision_sha256(fields: Mapping[str, Any]) -> str:
    """PK-33b (A1197 F3): Pruefwert des Entscheids ueber Kennung, Inhalts-
    Pruefwert, Stand, Entscheider, Zeitpunkt und Begruendung."""
    body: dict[str, Any] = {"v": 1}
    for key in MANDATE_AGREEMENT_DECISION_FIELDS:
        value = fields.get(key)
        body[key] = None if value is None else str(value)
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# PK-33d (A1197c P3-5): der Leser vergleicht EXAKT wie die DB
# (``lower(trim(x))`` in Modell-CHECK, Migration und SQLite-Trigger): ``trim``
# ohne zweites Argument entfernt nur das Leerzeichen U+0020, ``lower`` in SQLite
# nur A-Z. Ein Tab oder ein NBSP am Rand bleibt also Teil der Kennung -- auf
# beiden Seiten gleich. (``trim(x, zeichen)`` waere in SQLite und PostgreSQL
# verschieden zu schreiben; die Kennungen sind Benutzer-IDs des Systems.)
# PostgreSQL ``lower`` ist strenger (auch Umlaute): der Leser ist dort nie
# strenger als die DB, eine angenommene Zeile gilt nie als beschaedigt.
def canonical_person_id(value: Any) -> str:
    """Kennung wie die DB sie vergleicht: ``lower(trim(x))`` (nur U+0020, nur A-Z)."""
    return "".join(chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch for ch in str(value or "").strip(" "))


def same_person_id(a: Any, b: Any) -> bool:
    """PK-33c/d (A1197b P3-2, A1197c P3-5): dieselbe Person nach
    ``canonical_person_id`` -- exakt wie CHECK und Trigger der DB; fehlt eine
    Seite, gilt es als dieselbe (fail-closed)."""
    left, right = canonical_person_id(a), canonical_person_id(b)
    return not left or not right or left == right


def mandate_agreement_decision_ok(data: Mapping[str, Any]) -> bool:
    """Entscheid unversehrt: offen = ohne Entscheid; entschieden = Entscheider,
    Zeitpunkt und Entscheid-Pruefwert stimmen; freigegeben nie durch die
    erfassende Person (Vier-Augen, auch beim Lesen)."""
    status = data.get("status")
    decided = (data.get("decided_by"), data.get("decided_at"), data.get("decision_sha256"))
    if status == MANDATE_AGREEMENT_PENDING:
        return all(value is None for value in decided) and data.get("decision_reason") is None
    if status not in MANDATE_AGREEMENT_STATUSES or any(not value for value in decided):
        return False
    if status == MANDATE_AGREEMENT_APPROVED and same_person_id(data["decided_by"], data.get("created_by")):
        return False
    stored = data.get("decision_sha256")
    return _is_sha256_hex(stored) and mandate_agreement_decision_sha256(data) == stored


def mandate_fee_agreement_record(row: Any) -> dict[str, Any] | None:
    """Gelesene Zeile (Mapping der ``MANDATE_AGREEMENT_COLUMNS``) als Datensatz
    mit ``content_ok`` (Inhalts-Pruefwert neu gerechnet = gespeichert),
    ``decision_ok`` (Entscheid), ``intact`` (beides) und
    ``fee_agreement_sha256`` (Pruefwert der kanonischen Vereinbarung).
    ``client_evidence_ok`` setzt erst der Leser mit DB-Zugriff (Standard: nein)."""
    if row is None:
        return None
    data = {key: row[key] for key in MANDATE_AGREEMENT_COLUMNS}
    stored = data.get("content_sha256")
    data["content_ok"] = _is_sha256_hex(stored) and mandate_agreement_content_sha256(data) == stored
    data["decision_ok"] = mandate_agreement_decision_ok(data)
    data["intact"] = bool(data["content_ok"] and data["decision_ok"])
    data["client_evidence_ok"] = False
    data["fee_agreement_sha256"] = agreement_record_sha256(data.get("fee_model_json"))
    return data


def mandate_agreement_backs(record: Any, *, record_id: Any, mandate_id: Any, sha: Any,
                            record_sha256: Any = None, version: Any = None) -> bool:
    """Belegt ``record`` die Vereinbarung ``sha`` dieses Mandats? Freigegeben,
    unversehrt (Inhalt und Entscheid), gleiche Kennung, gleiches Mandat, gleiche
    Vereinbarung und gleicher Inhalt (Pruefwert des Datensatzes im Beleg,
    Pflicht). Belegt den Mandatstarif -- die Herkunft («Vereinbarung» oder
    «Kundenbestätigung ausstehend») entscheidet ``mandate_agreement_origin``."""
    return (
        isinstance(record, Mapping) and canonical_record_id(record_id) and canonical_record_id(mandate_id)
        and str(record.get("id") or "") == record_id
        # C-H357-05 (h357c): die Fassung im Beleg ist genau die des Datensatzes.
        and exact_int(version) and exact_int(record.get("version")) and version == record["version"]
        and str(record.get("mandate_id") or "") == str(mandate_id)
        and record.get("status") == MANDATE_AGREEMENT_APPROVED
        and record.get("content_ok") is True and record.get("intact") is True
        and isinstance(sha, str) and bool(sha) and record.get("fee_agreement_sha256") == sha
        and _is_sha256_hex(record_sha256) and record_sha256 == record.get("content_sha256")
    )


def mandate_agreement_origin(record: Mapping[str, Any]) -> str:
    """PK-33b (A1197 F1): «gemäss Vereinbarung» nur mit gebundenem
    Kundennachweis (``client_evidence_ok``, vom Leser mit echten DB-Zeilen
    geprueft), sonst «Kundenbestätigung ausstehend». Nur fuer Datensaetze,
    die ``mandate_agreement_backs`` bzw. ``select_active_mandate_agreement``
    bestanden haben."""
    return FEE_ORIGIN_AGREED_MANDATE if record.get("client_evidence_ok") is True else FEE_ORIGIN_MANDATE_RECORDED


def mandate_agreement_valid_on(record: Mapping[str, Any], day: str) -> bool:
    """Gueltigkeit ``valid_from <= day <= valid_until`` (inklusiv, ISO-Daten;
    ohne Ende offen)."""
    start, end = str(record.get("valid_from") or ""), record.get("valid_until")
    return bool(start) and start <= day and (end is None or day <= str(end))


def mandate_agreements_intact(records: Any) -> bool:
    """PK-33b (A1197 F2): jede Fassung des Mandats unversehrt und die
    Fassungsnummern lueckenlos 1..n (eine geloeschte Fassung faellt auf)."""
    rows = [r for r in (records or ()) if isinstance(r, Mapping)]
    if any(r.get("intact") is not True for r in rows):
        return False
    versions = sorted(int(r.get("version") or 0) for r in rows)
    return versions == list(range(1, len(rows) + 1))


# --- PK-33b (A1197 F1) / PK-33c (A1197b P2-1/P2-2/P2-5): Kundennachweis -------------------
# Lehre A1182b: «vereinbart» nur, wenn der KUNDE nachweislich unterschrieben hat.
# Die Nachweisregel steht EINMAL im reinen Blatt ``core.client_signature_proof``
# (gemeinsam mit pk69e #1182: E-Signing abgeschlossen bzw. Vor-Ort-Nachweis an
# Pruefwert, Version und Identitaet gebunden; Archiv-Bytes bei jedem Lesen neu
# geprueft; ersetzte Dokumente zaehlen nie; Unterschriftstag nach Europe/Zurich).
# Dieses Blatt importiert kein anderes Projektmodul: die Leser bekommen die
# Funktion ``client_signed_document(rows, mandate_id, document_id, *, types)``
# des Nachweisblatts als Argument (``signed_document``).
# Dokumenttypen mit Gebuehrenteil: der Beratungs-/Verwaltungsvertrag. Ein eigener
# Typ «Gebührenanhang» ist Owner-Punkt O-5 (H-361).
FEE_EVIDENCE_DOCUMENT_TYPES = ("Beratungsvertrag",)


def with_client_evidence(rows: Any, record: dict[str, Any] | None, signed_document: Any) -> dict[str, Any] | None:
    """Kundennachweis der Fassung, bei JEDEM Lesen mit echten DB-Zeilen neu
    geprueft: Art «unterzeichnete Vereinbarung» (ein Gesprächsprotokoll zaehlt
    nie), gebundenes Dokument dieses Mandats mit belegter Kundenunterschrift
    (``signed_document``, Regel ``core.client_signature_proof``), sein Pruefwert =
    gebundener Pruefwert, Nachweisdatum = Zuercher Kalendertag der
    Kundenunterschrift, «Gültig ab» nicht davor. Sonst ``client_evidence_ok`` False."""
    if record is None:
        return None
    record["client_evidence_ok"] = False
    record["client_evidence"] = None
    if record.get("evidence_kind") != MANDATE_EVIDENCE_SIGNED or not record.get("evidence_document_id") \
            or not record.get("evidence_document_sha256"):
        return record
    doc = signed_document(rows, record.get("mandate_id"), record["evidence_document_id"],
                          types=FEE_EVIDENCE_DOCUMENT_TYPES)
    if doc is None or doc["checksum_sha256"] != record["evidence_document_sha256"]:
        return record
    signed_day = doc.get("client_signed_day")
    if not signed_day or str(record.get("valid_from") or "") < signed_day \
            or str(record.get("evidence_date") or "") != signed_day:
        return record
    record["client_evidence_ok"] = True
    record["client_evidence"] = doc
    return record


def read_mandate_fee_agreements(rows: Any, mandate_id: Any, signed_document: Any) -> list[dict[str, Any]]:
    """Alle Fassungen des Mandats (Pruefwerte je Datensatz neu gerechnet,
    Kundennachweis neu geprueft). Die EINE Lesestelle fuer Engine, Strategie,
    Prognose, Backtest, Kostenausweis, Freigabe-Frische und Maske -- es gibt
    keinen Leser per Kennung (A1197b P1-1: sonst umginge er die Sperre)."""
    if not mandate_id:
        return []
    return [with_client_evidence(rows, mandate_fee_agreement_record(row), signed_document)
            for row in rows(MANDATE_FEE_AGREEMENTS_SQL, {"m": str(mandate_id)}) or ()]


def mandate_agreements_blocked(records: Any) -> bool:
    """PK-33b (A1197 F2): True, wenn das Mandat Fassungen hat und eine davon
    beschaedigt ist oder fehlt -- Generate, Backtest und Kostenausweis stoppen."""
    return bool(records) and not mandate_agreements_intact(records)


FEE_AGREEMENT_DRIFT_INTEGRITY = "fee_agreement=integrity_failed"
FEE_AGREEMENT_DRIFT_CHANGED = "fee_agreement=changed"
# PK-33d (A1197c P2-2): die Fassung des Laufs gilt nicht mehr und KEINE andere
# gilt (Ablauf ohne Nachfolgerin, MWST-Konflikt) -- es gilt die Firmenvorgabe.
FEE_AGREEMENT_DRIFT_ENDED = "fee_agreement=ended"


def fee_agreement_drift_state(records: Any, bound_record_id: Any, day: str,
                              vat_status: Any) -> dict[str, Any] | None:
    """PK-33b/d (A1197 F5, A1197c P2-2): gilt am Stichtag ``day`` eine ANDERE
    Fassung als die des Laufs? None, wenn nicht; sonst ``{code, bound, current,
    reason, ended_on}``:

    * ``changed``: heute gilt eine Fassung (``current``), aber nicht die des
      Laufs (Abloesung, neue Fassung auf einen Lauf mit Firmenvorgabe);
    * ``ended``: die Fassung des Laufs gilt nicht mehr und keine andere --
      ``reason`` wie ``select_active_mandate_agreement`` (``expired``: Ablauf
      ohne Nachfolgerin, ``ended_on`` = letzter gueltiger Tag) bzw.
      ``vat_treatment_conflict``;
    * ``integrity_failed``: eine Fassung ist beschaedigt (Sperre).

    ``bound`` ist die Fassung des Laufs aus ``records`` (None = Firmenvorgabe)."""
    rows = [r for r in (records or ()) if isinstance(r, Mapping)]
    record, reason = select_active_mandate_agreement(rows, day)
    if reason == MANDATE_AGREEMENT_INTEGRITY_FAILED:
        return {"code": FEE_AGREEMENT_DRIFT_INTEGRITY, "bound": None, "current": None, "reason": reason,
                "ended_on": None}
    if record is not None and mandate_agreement_vat_conflict(record, vat_status):
        record, reason = None, MANDATE_AGREEMENT_VAT_CONFLICT
    current = str(record["id"]) if record is not None else None
    bound_id = str(bound_record_id) if bound_record_id else None
    if current == bound_id:
        return None
    bound = next((r for r in rows if bound_id and str(r.get("id")) == bound_id), None)
    if record is not None:
        return {"code": FEE_AGREEMENT_DRIFT_CHANGED, "bound": bound, "current": record, "reason": "active",
                "ended_on": None}
    return {"code": FEE_AGREEMENT_DRIFT_ENDED, "bound": bound, "current": None, "reason": reason,
            "ended_on": fee_agreement_ended_on(rows, day, reason)}


def fee_agreement_ended_on(records: Any, day: str, reason: Any) -> str | None:
    """Letzter gueltiger Tag nach einem Ablauf ohne Nachfolgerin (``reason``
    ``expired``): das spaeteste «gültig bis» vor ``day`` aller freigegebenen
    Fassungen; sonst None."""
    if reason != MANDATE_AGREEMENT_EXPIRED:
        return None
    ends = [str(r["valid_until"]) for r in records or () if isinstance(r, Mapping)
            and r.get("status") == MANDATE_AGREEMENT_APPROVED and r.get("valid_until") and str(r["valid_until"]) < day]
    return max(ends) if ends else None


# PK-33d (A1197c P2-2): Firmenvorgabe einer Policy (Gebuehrenmodell), ohne Modell-Import.
POLICY_FEE_MODEL_SQL = "SELECT fee_model_json FROM optimizer_policies WHERE id = :id"


def fee_agreement_default_block(records: Any, policy_fee_model_json: Any, day: str, bound: Any,
                                drift: Any = None, run_fee_model_json: Any = ...) -> dict[str, Any] | None:
    """PK-33e (A1197d P1-1/P2-1): DIE Sperre «keine Fassung gilt und keine
    Firmenvorgabe» -- fuer jeden neuen Lauf (``bound`` = die am Stichtag ``day``
    geltende Fassung, ``drift`` None) und jeden Leser eines Laufs bzw. einer
    Strategie (``bound`` = ihre Fassung, ``drift`` = ``fee_agreement_drift_state``
    am Stichtag). Gesperrt ist, wenn das Mandat freigegebene Fassungen hat und

    * heute keine Fassung gilt («es gilt die Firmenvorgabe») und die
      Firmenvorgabe ``policy_fee_model_json`` fehlt oder Luecken hat, oder
    * der Lauf auf keiner Fassung beruht und seine eigenen Gebuehren
      ``run_fee_model_json`` (Kopie der Firmenvorgabe im Lauf; ohne sie liest der
      Kanal die Firmenvorgabe, Standard) fehlen: Gebuehren NULL sind bei einem
      Mandat mit Vereinbarungsverlauf nie «Firmenvorgabe».

    Rueckgabe None (frei) bzw. der Grund fuer den Text
    (``core.customer_terms.fee_agreement_no_default_message``): ``ended_on``
    (Ablauf ohne Nachfolgerin), ``version_today`` (heute gilt eine Fassung, die
    Rechnung beruht aber auf der fehlenden Firmenvorgabe)."""
    today = drift.get("current") if isinstance(drift, Mapping) else bound
    history = any(isinstance(r, Mapping) and r.get("status") == MANDATE_AGREEMENT_APPROVED for r in records or ())
    if not history:
        return None
    if today is None and not firm_default_fee_present(policy_fee_model_json):
        reason = select_active_mandate_agreement(records, day)[1]
        return {"ended_on": fee_agreement_ended_on(records, day, reason), "version_today": False}
    run_fees = policy_fee_model_json if run_fee_model_json is ... else run_fee_model_json
    if bound is None and not firm_default_fee_present(run_fees):
        return {"ended_on": None, "version_today": today is not None}
    return None


def fee_agreement_drift(records: Any, bound_record_id: Any, day: str, vat_status: Any) -> str | None:
    """PK-33b (A1197 F5): Grund der Abweichung (``fee_agreement_drift_state``)
    als Code, sonst None. Eine Fassung mit unpassender MWST gilt nicht."""
    state = fee_agreement_drift_state(records, bound_record_id, day, vat_status)
    return state["code"] if state else None


def firm_default_fee_present(fee_model_json: Any) -> bool:
    """PK-33d (A1197c P2-2): gibt es eine Firmenvorgabe, die nach dem Ende der
    Vereinbarung gilt? Die Gebuehren der Policy sind lesbar und vollstaendig
    (``fee_agreement_gaps`` leer); sonst nicht (fail-closed mit Grund)."""
    try:
        agreement = parse_fee_model_json(fee_model_json, allow_legacy=True)
    except FeeAgreementInvalid:
        return False
    return agreement is not None and not fee_agreement_gaps(agreement)


def select_active_mandate_agreement(records: Any, day: str) -> tuple[dict[str, Any] | None, str]:
    """Die am Stichtag ``day`` (ISO) geltende Vereinbarung und der Grund.

    PK-33b (A1197 F2): zuerst die Unversehrtheit ALLER Fassungen -- eine
    beschaedigte Fassung (Inhalt, Entscheid, Luecke) sperrt das Mandat
    (``integrity_failed``); nie wird sie still weggefiltert (sonst lebte eine
    abgeloeste Fassung wieder auf oder es fiele still auf die Firmenvorgabe
    zurueck). Die Abloesung (``supersedes_id``) wird aus ALLEN freigegebenen
    Fassungen bestimmt, bevor gefiltert wird.

    Gilt: freigegeben, ``day`` im Gueltigkeitsbereich und nicht durch eine
    freigegebene Nachfolgefassung abgeloest, deren Beginn ``<= day`` liegt.
    Mehr als eine Kandidatin -> keine (fail-closed, ``ambiguous``). Ohne
    Kandidatin: ``not_yet_valid`` / ``expired`` bzw. ``none_recorded``."""
    rows = [r for r in (records or ()) if isinstance(r, Mapping)]
    if not mandate_agreements_intact(rows):
        return None, MANDATE_AGREEMENT_INTEGRITY_FAILED
    approved = [r for r in rows if r.get("status") == MANDATE_AGREEMENT_APPROVED]
    successors: dict[str, list[str]] = {}
    for r in approved:
        if r.get("supersedes_id"):
            successors.setdefault(str(r["supersedes_id"]), []).append(str(r.get("valid_from") or ""))
    active = [r for r in approved if mandate_agreement_valid_on(r, day)
              and not any(start and start <= day for start in successors.get(str(r.get("id")), []))]
    if len(active) == 1:
        return dict(active[0]), "active"
    if len(active) > 1:
        return None, MANDATE_AGREEMENT_CONFLICT
    if not approved:
        return None, MANDATE_AGREEMENT_NONE
    if any(str(r.get("valid_from") or "") > day for r in approved):
        return None, MANDATE_AGREEMENT_NOT_YET_VALID
    return None, MANDATE_AGREEMENT_EXPIRED


def mandate_agreement_vat_conflict(record: Mapping[str, Any], vat_status: str) -> bool:
    """MWST-Behandlung der Vereinbarung passt nicht zur Firmeneinstellung:
    «zzgl. MWST» bei einer nicht steuerpflichtigen Firma bzw. «ohne MWST» bei
    einer steuerpflichtigen (``vat_status`` wie ``vat_status_and_rate``)."""
    treatment = record.get("vat_treatment")
    if treatment == MANDATE_VAT_PLUS:
        return vat_status == FORECAST_VAT_NOT_LIABLE
    if treatment == MANDATE_VAT_NONE:
        return vat_status != FORECAST_VAT_NOT_LIABLE
    return True


def mandate_agreement_reference(record: Mapping[str, Any]) -> dict[str, Any]:
    """Verweis der Kostenbasis auf den Datensatz (``agreement_record``)."""
    return {"kind": RUN_FEE_SOURCE_MANDATE, "id": str(record["id"]), "mandate_id": str(record["mandate_id"]),
            "version": int(record["version"]), "record_sha256": str(record["content_sha256"])}


def with_strategy_basis_origin(basis: Any, origin: str) -> dict[str, Any]:
    """Gelesene Basis mit der belegten Herkunft (Etikett und Notiz folgen ihr
    ueber ``forecast_cost_fields``); Zahlen und Pruefwert unveraendert."""
    out = dict(basis) if isinstance(basis, Mapping) else {}
    if out.get("status") == FORECAST_COST_NET:
        out["fee_origin"] = origin
    return out


def _schedule_proxy_note(block: Mapping[str, Any] | None) -> str:
    """Benannter Ersatzsatz der Staffel (H-314 §0 b), sonst leer."""
    if block is None:
        return ""
    whole, frac = divmod(int(block["effective_bps"]), 100)
    text = FORECAST_FEE_SCHEDULE_PROXY_TEXT.format(c_eff=f"{whole}.{frac:02d}")
    if block.get("minimum_fee_rappen") is not None:
        text += " " + FORECAST_FEE_SCHEDULE_PROXY_MINIMUM_TEXT
    return text + " "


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
    # H-340 C-H340-05: eingefrorene Netto-Etiketten mit dem Begriff der
    # gespeicherten Herkunft (ohne Herkunft: «Herkunft nicht dokumentiert»).
    origin = basis.get("fee_origin")
    return {
        "cost_disclosure": current_forecast_cost_text(basis.get("note"), origin),
        "cost_basis_label": current_forecast_cost_text(basis.get("label"), origin),
        "cost_basis_status": str(basis.get("status") or ""),
        "cost_basis_reason_code": basis.get("reason_code"),
        "cost_basis_version": str(basis.get("version") or ""),
        # H-316: IST-Seite und Gleichwertigkeit des Vergleichs IST gegen SOLL.
        "current_cost_basis_label": str((basis.get("current_side") or {}).get("label") or ""),
        "comparison_label": forecast_comparison(basis)["label"],
        "comparison_equivalent": bool(forecast_comparison(basis)["equivalent"]),
    }


# ---------------------------------------------------------------------------
# H-316 (Owner-Konzept H-315, 25.12.): Gebuehr JE VERGLEICHSSEITE -- eine Quelle.
# ---------------------------------------------------------------------------
# Ein Vergleich zweier Seiten ist nur «nach Gebühren beider Seiten», wenn
# beide Seiten ihre eigene Vermoegensverwaltungsgebuehr tragen, dieselbe
# MWST-Logik bestimmt ist und Produktkosten (TER) symmetrisch behandelt sind
# (``comparison_equivalence``). Fehlt eine Seite: «Vergleich nicht
# gleichwertig: <Seite> vor Gebühren» und keine Aussage zu Mehrwert/Outperformance.
#
# Seiten: SOLL (Ares-Strategie, Gebuehrenvereinbarung), IST (heutiges Depot,
# Gebuehr des heutigen Anbieters je Depot: ``wealth_positions.provider_fee_json``),
# Benchmark (Index vor Kosten oder investierbar mit angenommener Gebuehr:
# ``mandates.benchmark_fee_json`` bzw. Backtest-Eingabe), Strategiemodell A/B.
#
# Satz: ``annual_bps`` wie in den Unterlagen; ``plus_vat`` (zzgl.) kostet
# Satz x (1 + MWST), ``incl_vat`` (inkl.) und ``no_vat`` (keine) den Satz.
# Produktkosten (TER) werden nur offengelegt, nie abgezogen (H-316 F5: die
# Renditereihen beider Seiten sind Indexreihen vor Produktkosten; ein Abzug
# nur auf einer Seite waere einseitig).
SIDE_FEE_FORMAT_VERSION = 1
SIDE_SOLL = "soll"
SIDE_IST = "ist"
SIDE_BENCHMARK = "benchmark"
SIDE_POLICY_A = "policy_a"
SIDE_POLICY_B = "policy_b"
SIDE_LABELS = {
    SIDE_SOLL: "Ares-Strategie",
    SIDE_IST: "heutiges Depot",
    SIDE_BENCHMARK: "Benchmark",
    SIDE_POLICY_A: "Strategiemodell A",
    SIDE_POLICY_B: "Strategiemodell B",
}
FEE_ORIGIN_CLIENT_STATEMENT = "client_statement"
FEE_ORIGIN_ASSUMED = "assumed_user_input"
SIDE_VAT_PLUS = "plus_vat"
SIDE_VAT_INCL = "incl_vat"
SIDE_VAT_NONE = "no_vat"
SIDE_VAT_UNDETERMINED = "undetermined"
SIDE_VAT_STATUSES = (SIDE_VAT_PLUS, SIDE_VAT_INCL, SIDE_VAT_NONE)
SIDE_FEE_MAX_BPS = 500
SIDE_FEE_KEYS = ("annual_bps", "as_of", "fee_origin", "product_costs_bps", "v", "vat_rate_bps", "vat_status")
SIDE_FEE_ORIGINS = {
    SIDE_IST: (FEE_ORIGIN_CLIENT_STATEMENT, FEE_ORIGIN_ASSUMED),
    SIDE_BENCHMARK: (FEE_ORIGIN_ASSUMED,),
}
CONVENTION_YEAR_END = "year_end_geometric"
CONVENTION_YEAR_START = "year_start_on_wealth"
CONVENTION_TEXTS = {
    CONVENTION_YEAR_END: (
        "Abzug auf beiden Seiten gleich: (1 + Rendite) × (1 − Satz) je Jahr, am Jahresende."
    ),
    CONVENTION_YEAR_START: (
        "Abzug auf beiden Seiten gleich: Satz auf das Vermögen zu Jahresbeginn."
    ),
}
# Reason-Codes der Eingabe (API 422 und Leser).
SIDE_FEE_INVALID = "SIDE_FEE_INVALID"
SIDE_FEE_RATE_OUT_OF_RANGE = "SIDE_FEE_RATE_OUT_OF_RANGE"
SIDE_FEE_VAT_RATE_REQUIRED = "SIDE_FEE_VAT_RATE_REQUIRED"
SIDE_FEE_VAT_RATE_NOT_ALLOWED = "SIDE_FEE_VAT_RATE_NOT_ALLOWED"
SIDE_FEE_AS_OF_REQUIRED = "SIDE_FEE_AS_OF_REQUIRED"
SIDE_FEE_AS_OF_IN_FUTURE = "SIDE_FEE_AS_OF_IN_FUTURE"
SIDE_FEE_ORIGIN_NOT_ALLOWED = "SIDE_FEE_ORIGIN_NOT_ALLOWED"
SIDE_FEE_PRODUCT_COSTS_NOT_ALLOWED = "SIDE_FEE_PRODUCT_COSTS_NOT_ALLOWED"
NOT_EQUIVALENT_PREFIX = "Vergleich nicht gleichwertig: "
NOT_EQUIVALENT_SUFFIX = " Die Differenz ist kein Ergebnis nach Gebühren beider Seiten."
EQUIVALENT_PREFIX = "Beide Seiten nach Vermögensverwaltungsgebühr: "
# H-316 F1: ohne Gebuehr des heutigen Anbieters traegt IST in der Prognose wie
# bisher die Mandatsgebuehr -- klar benannt, nicht «gleichwertig».
FORECAST_SAME_FEE_TEXT = (
    "IST mit derselben Mandatsgebühr wie SOLL gerechnet; die Vermögensverwaltungsgebühr "
    "des heutigen Anbieters ist nicht erfasst. Der Unterschied zeigt nur die Wirkung der "
    "Anlagestrategie, nicht der Kosten."
)
CURRENT_COST_BASIS_VERSION = "current_cost_basis_v1"
CURRENT_COST_DEDUCTION_RULE = "ist_provider_fee_on_start_of_year_wealth_v1"
IST_STATUS_RECORDED = "recorded"
IST_STATUS_PARTIAL = "partial"
IST_STATUS_NOT_RECORDED = "not_recorded"
IST_STATUS_INVALID = "invalid"
IST_ACCOUNTS_NOTE = "Konten und Liquidität ohne Vermögensverwaltungsgebühr gerechnet."
IST_STALE_MONTHS = 12


def _gcd(a: int, b: int) -> int:
    a, b = abs(a), abs(b)
    while b:
        a, b = b, a % b
    return a or 1


def _q(num: int, den: int = 1) -> tuple[int, int]:
    """Exakter Bruch (Zaehler, Nenner > 0), gekuerzt -- Blatt ohne ``fractions``."""
    if den < 0:
        num, den = -num, -den
    g = _gcd(num, den)
    return num // g, den // g


def q_text(q: tuple[int, int]) -> str:
    """«11891/100» bzw. «95»: kanonische, exakte Textform eines Satzes in bp."""
    num, den = _q(*q)
    return str(num) if den == 1 else f"{num}/{den}"


def q_parse(text: Any) -> tuple[int, int]:
    raw = str(text)
    num, _sep, den = raw.partition("/")
    return _q(int(num), int(den) if den else 1)


def _round_half_up(num: int, den: int) -> int:
    """Kaufmaennisch (Rappen) fuer nicht-negative Werte."""
    return (2 * num + den) // (2 * den)


_DAYS_IN_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def iso_date(value: Any) -> str | None:
    """JJJJ-MM-TT pruefen (Blatt ohne ``datetime``); ungueltig -> None."""
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    y, m, d = value[:4], value[5:7], value[8:]
    if not (y.isdigit() and m.isdigit() and d.isdigit()):
        return None
    year, month, day = int(y), int(m), int(d)
    if not 1 <= month <= 12 or year < 1900:
        return None
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = 29 if month == 2 and leap else _DAYS_IN_MONTH[month - 1]
    return value if 1 <= day <= days else None


class SideFeeInvalid(ValueError):
    """Ungueltige Seitengebuehr (Eingabe oder gespeicherte Fassung)."""

    def __init__(self, reason_code: str, field: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.field = field

    def as_detail(self) -> dict[str, str]:
        return {"reason_code": self.reason_code, "field": self.field, "message": str(self)}


def _side_int(value: Any, field: str, low: int, high: int, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise SideFeeInvalid(code, field, (
            f"«{field}» muss eine ganze Zahl von {low} bis {high} Basispunkten sein."))
    return value


def normalize_side_fee(data: Any, *, side: str, today: str | None = None) -> dict[str, Any]:
    """Pruefen und kanonisch abbilden (IST oder Benchmark). Wirft ``SideFeeInvalid``.
    ``today`` = heutiges Datum (ISO) fuer die Pruefung «nicht in der Zukunft»."""
    if side not in SIDE_FEE_ORIGINS:
        raise SideFeeInvalid(SIDE_FEE_INVALID, "side", f"Unbekannte Vergleichsseite «{side}».")
    if not isinstance(data, Mapping):
        raise SideFeeInvalid(SIDE_FEE_INVALID, "fee", "Die Gebühr muss ein Objekt sein.")
    unknown = sorted(str(k) for k in data if k not in SIDE_FEE_KEYS)
    if unknown:
        raise SideFeeInvalid(SIDE_FEE_INVALID, unknown[0], f"Unbekanntes Feld «{unknown[0]}».")
    if data.get("v", SIDE_FEE_FORMAT_VERSION) != SIDE_FEE_FORMAT_VERSION:
        raise SideFeeInvalid(SIDE_FEE_INVALID, "v", "Unbekannte Formatversion der Gebühr.")
    annual = _side_int(data.get("annual_bps"), "annual_bps", 0, SIDE_FEE_MAX_BPS, SIDE_FEE_RATE_OUT_OF_RANGE)
    vat_status = data.get("vat_status")
    if vat_status not in SIDE_VAT_STATUSES:
        raise SideFeeInvalid(SIDE_FEE_INVALID, "vat_status", "MWST: zzgl., inkl. oder keine angeben.")
    vat_rate = data.get("vat_rate_bps")
    if vat_status == SIDE_VAT_PLUS:
        if valid_vat_rate_bps(vat_rate) is None:
            raise SideFeeInvalid(SIDE_FEE_VAT_RATE_REQUIRED, "vat_rate_bps", (
                "Bei «zzgl. MWST» ist der MWST-Satz anzugeben (1 bis 3000 Basispunkte)."))
    elif vat_status == SIDE_VAT_INCL:
        if vat_rate is not None and valid_vat_rate_bps(vat_rate) is None:
            raise SideFeeInvalid(SIDE_FEE_VAT_RATE_REQUIRED, "vat_rate_bps", (
                "Der MWST-Satz muss 1 bis 3000 Basispunkte betragen."))
    elif vat_rate is not None:
        raise SideFeeInvalid(SIDE_FEE_VAT_RATE_NOT_ALLOWED, "vat_rate_bps", (
            "Ohne MWST ist kein MWST-Satz anzugeben."))
    origin = data.get("fee_origin")
    if origin not in SIDE_FEE_ORIGINS[side]:
        raise SideFeeInvalid(SIDE_FEE_ORIGIN_NOT_ALLOWED, "fee_origin", (
            "Herkunft nicht zulässig: laut Kundenunterlagen oder angenommen."
            if side == SIDE_IST else "Die Benchmark-Gebühr ist immer eine Annahme."))
    as_of = data.get("as_of")
    if as_of is not None:
        parsed = iso_date(as_of)
        if parsed is None:
            raise SideFeeInvalid(SIDE_FEE_INVALID, "as_of", "Datum im Format JJJJ-MM-TT angeben.")
        if today is not None and parsed > str(today):
            raise SideFeeInvalid(SIDE_FEE_AS_OF_IN_FUTURE, "as_of", "Das Datum liegt in der Zukunft.")
        as_of = parsed
    elif origin == FEE_ORIGIN_CLIENT_STATEMENT:
        raise SideFeeInvalid(SIDE_FEE_AS_OF_REQUIRED, "as_of", (
            "«laut Kundenunterlagen» braucht das Datum der Unterlagen."))
    product_costs = data.get("product_costs_bps")
    if product_costs is not None:
        if side != SIDE_BENCHMARK:
            raise SideFeeInvalid(SIDE_FEE_PRODUCT_COSTS_NOT_ALLOWED, "product_costs_bps", (
                "Produktkosten des heutigen Depots stammen aus den Produktdaten, nicht aus einer Eingabe."))
        _side_int(product_costs, "product_costs_bps", 0, SIDE_FEE_MAX_BPS, SIDE_FEE_RATE_OUT_OF_RANGE)
    out: dict[str, Any] = {"v": SIDE_FEE_FORMAT_VERSION, "annual_bps": annual, "vat_status": vat_status,
                           "fee_origin": origin}
    if vat_rate is not None:
        out["vat_rate_bps"] = int(vat_rate)
    if as_of is not None:
        out["as_of"] = as_of
    if product_costs is not None:
        out["product_costs_bps"] = int(product_costs)
    return {key: out[key] for key in sorted(out)}


def side_fee_json(fee: Mapping[str, Any] | None) -> str | None:
    """Kanonischer Text (sortiert, ohne Leerraum) oder ``None``."""
    if fee is None:
        return None
    return json.dumps(dict(fee), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def parse_side_fee_json(raw: Any, *, side: str) -> dict[str, Any] | None:
    """``None`` = nicht erfasst; unlesbar -> ``SideFeeInvalid`` (fail-closed)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        raise SideFeeInvalid(SIDE_FEE_INVALID, "fee", "Gespeicherte Gebühr ist kein JSON-Text.")
    try:
        data = json.loads(raw, parse_float=_reject_side_float, parse_constant=_reject_side_float)
    except SideFeeInvalid:
        raise
    except ValueError as exc:
        raise SideFeeInvalid(SIDE_FEE_INVALID, "fee", "Gespeicherte Gebühr ist kein gültiges JSON.") from exc
    return normalize_side_fee(data, side=side)


def _reject_side_float(_value: str) -> Any:
    raise SideFeeInvalid(SIDE_FEE_INVALID, "fee", "Sätze sind ganze Basispunkte, keine Dezimalzahlen.")


def side_fee(side: str, *, origin: str, annual_bps: int | None = None, vat_status: str | None = None,
             vat_rate_bps: int | None = None, as_of: str | None = None,
             product_costs_bps: int | None = None) -> dict[str, Any]:
    """Aufgeloeste Seitengebuehr fuer Vergleich und Text. ``origin`` ``none`` =
    vor Gebuehren. ``effective_bps`` als exakter Bruch (Text «Zaehler/Nenner»)."""
    recorded = origin != FEE_ORIGIN_NONE
    fee = {
        "side": side, "origin": origin, "recorded": recorded,
        "annual_bps": int(annual_bps) if recorded and annual_bps is not None else (0 if recorded else None),
        "vat_status": vat_status if recorded else None,
        "vat_rate_bps": vat_rate_bps if recorded else None,
        "as_of": as_of, "product_costs_bps": product_costs_bps,
        "product_costs_deducted": False,
    }
    fee["effective_bps"] = q_text(_effective(fee))
    return fee


def _effective(fee: Mapping[str, Any]) -> tuple[int, int]:
    if not fee.get("recorded"):
        return (0, 1)
    annual = int(fee.get("annual_bps") or 0)
    if fee.get("vat_status") == SIDE_VAT_PLUS and valid_vat_rate_bps(fee.get("vat_rate_bps")) is not None:
        return _q(annual * (10_000 + int(fee["vat_rate_bps"])), 10_000)
    return (annual, 1)


def side_effective_q(fee: Mapping[str, Any] | None) -> tuple[int, int]:
    """Abgezogener Satz in bp, exakt als (Zaehler, Nenner)."""
    if not isinstance(fee, Mapping):
        return (0, 1)
    raw = fee.get("effective_bps")
    return q_parse(raw) if raw is not None else _effective(fee)


def side_effective_bps(fee: Mapping[str, Any] | None) -> float:
    """Abgezogener Satz in bp (118.91 = 110 bp zzgl. 8.1 % MWST)."""
    num, den = side_effective_q(fee)
    return num / den


def side_annual_rate(fee: Mapping[str, Any] | None) -> float:
    """Satz als Anteil (0.011891 = 1.1891 % p.a.) fuer den Abzug."""
    num, den = side_effective_q(fee)
    return num / (den * 10_000)


def side_fee_from_canonical(side: str, canonical: Mapping[str, Any] | None) -> dict[str, Any]:
    """Gespeicherte/eingegebene kanonische Fassung -> aufgeloeste Seite."""
    if not canonical:
        return side_fee(side, origin=FEE_ORIGIN_NONE)
    return side_fee(
        side, origin=str(canonical["fee_origin"]), annual_bps=int(canonical["annual_bps"]),
        vat_status=str(canonical["vat_status"]), vat_rate_bps=canonical.get("vat_rate_bps"),
        as_of=canonical.get("as_of"), product_costs_bps=canonical.get("product_costs_bps"),
    )


_AGREEMENT_VAT_TO_SIDE = {
    FORECAST_VAT_INCLUDED: SIDE_VAT_PLUS,
    FORECAST_VAT_NOT_LIABLE: SIDE_VAT_NONE,
    FORECAST_VAT_RATE_MISSING: SIDE_VAT_UNDETERMINED,
    FORECAST_VAT_UNKNOWN: SIDE_VAT_UNDETERMINED,
}


def side_fee_from_agreement(side: str, *, origin: str, annual_bps: int | None, vat_status: str | None,
                            vat_rate_bps: int | None) -> dict[str, Any]:
    """SOLL bzw. Strategiemodell aus der Gebuehrenvereinbarung (MWST-Status
    ``included``/``not_liable``/``rate_missing``/``unknown``). Eine frei
    eingegebene Strategie-Gebuehr (``assumed_user_input``) hat keine MWST-Logik."""
    if origin == FEE_ORIGIN_ASSUMED:
        status = SIDE_VAT_NONE
    else:
        status = _AGREEMENT_VAT_TO_SIDE.get(str(vat_status or ""), SIDE_VAT_UNDETERMINED)
    return side_fee(side, origin=origin, annual_bps=annual_bps, vat_status=status,
                    vat_rate_bps=vat_rate_bps if status == SIDE_VAT_PLUS else None)


def side_fee_from_forecast_basis(basis: Any, side: str = SIDE_SOLL) -> dict[str, Any]:
    """SOLL der Prognose aus ``forecast_cost_basis`` (net/gross)."""
    if not isinstance(basis, Mapping) or basis.get("status") != FORECAST_COST_NET:
        return side_fee(side, origin=FEE_ORIGIN_NONE)
    fee = side_fee_from_agreement(
        side, origin=str(basis.get("fee_origin") or FEE_ORIGIN_UNDOCUMENTED),  # fee6
        annual_bps=int(basis.get("annual_cost_bps") or 0), vat_status=basis.get("vat_status"),
        vat_rate_bps=basis.get("vat_rate_bps"),
    )
    if isinstance(basis.get("fee_schedule"), Mapping):
        # H-324 P1-1 (c): der Ersatzsatz der Staffel ist in jedem Kanal benannt.
        fee["text"] = f"{side_fee_text(fee)}. {_schedule_proxy_note(basis['fee_schedule']).strip()}"
    return fee


def _pct(q: Any, decimals: int = 2) -> str:
    num, den = q if isinstance(q, tuple) else (int(q), 1)
    return f"{num / den / 100:.{decimals}f} %"


def _ch_date(iso: Any) -> str:
    ok = iso_date(iso)
    return f"{ok[8:]}.{ok[5:7]}.{ok[:4]}" if ok else str(iso)


def side_fee_rate_text(fee: Mapping[str, Any]) -> str:
    """«1.10 % p.a. zzgl. MWST 8.1 % = 1.19 % p.a.» / «… inkl. MWST» / «… ohne MWST»."""
    annual = int(fee.get("annual_bps") or 0)
    text = f"{_pct(annual)} p.a."
    status = fee.get("vat_status")
    if status == SIDE_VAT_PLUS and fee.get("vat_rate_bps"):
        text += f" zzgl. MWST {int(fee['vat_rate_bps']) / 100:g} % = {_pct(side_effective_q(fee))} p.a."
    elif status == SIDE_VAT_INCL:
        text += " inkl. MWST"
    elif status == SIDE_VAT_UNDETERMINED:
        text += " ohne MWST"
    return text


def side_fee_text(fee: Mapping[str, Any], *, product_costs: bool = True) -> str:
    """Kundensatz einer Seite (ohne Seitennamen). ``product_costs=False``: ohne
    TER-Satz (der Kostenhinweis nennt ihn einmal, ``with_side_fee_notices``)."""
    if fee.get("text"):
        return str(fee["text"])
    side, origin = fee.get("side"), fee.get("origin")
    if not fee.get("recorded"):
        if side == SIDE_BENCHMARK:
            return "Index vor Kosten"
        if side == SIDE_IST:
            return "Vermögensverwaltungsgebühr nicht erfasst"
        return "vor Gebühren"
    text = side_fee_rate_text(fee)
    if origin == FEE_ORIGIN_CLIENT_STATEMENT:
        text += f" (laut Kundenunterlagen vom {_ch_date(fee.get('as_of'))})"
    elif origin == FEE_ORIGIN_ASSUMED:
        text = "angenommene Gebühr " + text
    elif origin in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_MANDATE_RECORDED, FEE_ORIGIN_FIRM_POLICY,
                    FEE_ORIGIN_UNDOCUMENTED):
        text = with_fee_origin(text, origin)  # fee6: eine Herkunftsregel
    if product_costs and fee.get("product_costs_bps") is not None:
        text += (f"; Produktkosten (TER) {_pct(fee['product_costs_bps'])} p.a. offengelegt, nicht "
                 "abgezogen (beide Reihen sind Indexreihen vor Produktkosten)")
    return text


def comparison_equivalence(left: Mapping[str, Any], right: Mapping[str, Any], *, convention: str) -> dict[str, Any]:
    """Gleichwertigkeit zweier Seiten. Nur bei ``equivalent`` duerfen Kanaele
    «netto», «nach Gebühren beider Seiten», Mehrwert oder Outperformance sagen."""
    if convention not in CONVENTION_TEXTS:
        raise ValueError(f"Unbekannte Abzugskonvention «{convention}».")
    sides = (left, right)
    missing = [str(s.get("side")) for s in sides if not s.get("recorded")]
    vat_open = [str(s.get("side")) for s in sides if s.get("recorded") and s.get("vat_status") == SIDE_VAT_UNDETERMINED]
    asymmetric = bool(left.get("product_costs_deducted")) != bool(right.get("product_costs_deducted"))
    equivalent = not missing and not vat_open and not asymmetric
    if equivalent:
        label = (EQUIVALENT_PREFIX + ", ".join(
            f"{SIDE_LABELS.get(str(s.get('side')), str(s.get('side')))} {side_fee_text(s, product_costs=False)}"
            for s in sides).rstrip(".")
            + ". " + CONVENTION_TEXTS[convention])
    else:
        parts = []
        if missing and len(missing) == len(sides):
            parts.append(" und ".join(SIDE_LABELS.get(s, s) for s in missing) + " vor Gebühren")
        elif missing:
            # H-318a (Abnahmefall Koordinator): beide Seiten benennen -- «Ares-
            # Strategie nach Gebühren, Benchmark vor Gebühren» --, damit die
            # Differenz nie wie Minderleistung der Strategie wirkt.
            parts.append(", ".join(
                SIDE_LABELS.get(str(s.get("side")), str(s.get("side")))
                + (" vor Gebühren" if str(s.get("side")) in missing else " nach Gebühren")
                for s in sides if str(s.get("side")) not in vat_open))
        if vat_open:
            parts.append(" und ".join(SIDE_LABELS.get(s, s) for s in vat_open)
                         + " ohne bestimmte MWST (Satz nicht erfasst)")
        if asymmetric:
            parts.append("Produktkosten nur auf einer Seite abgezogen")
        label = NOT_EQUIVALENT_PREFIX + "; ".join(parts) + "." + NOT_EQUIVALENT_SUFFIX
    return {
        "equivalent": equivalent, "convention": convention, "missing": missing,
        "vat_undetermined": vat_open, "product_costs_asymmetric": asymmetric,
        "allow_net_claim": equivalent, "allow_value_added_claim": equivalent,
        "label": label,
        "sides": {str(s.get("side")): {"origin": s.get("origin"), "effective_bps": s.get("effective_bps"),
                                        "text": side_fee_text(s)} for s in sides},
    }


def blended_ist_fee(depots: list, total_rappen: int) -> dict[str, Any]:
    """IST-Satz eines Mandats aus den Beratungsdepots (H-316 §3.1, F3/F9).

    ``depots``: ``[{"wp_id", "label", "value_rappen", "fee" (kanonisch | None),
    "invalid" (bool)}]``; ``total_rappen``: ganzes Beratungsvermoegen (Konten ohne
    VV-Gebuehr gehen mit 0 ein). Status ``recorded`` nur, wenn jedes Depot eine
    gueltige Gebuehr hat; sonst wird nichts hochgerechnet."""
    rows = []
    amount_num, amount_den = 0, 1  # Summe V_i * e_i in Rappen x bp (exakt)
    depot_value = 0
    for item in depots:
        value = max(0, int(item.get("value_rappen") or 0))
        depot_value += value
        fee = None if item.get("invalid") else item.get("fee")
        side = side_fee_from_canonical(SIDE_IST, fee) if fee else None
        eff = side_effective_q(side) if side else None
        if eff is not None:
            amount_num, amount_den = _q(amount_num * eff[1] + value * eff[0] * amount_den, amount_den * eff[1])
        rows.append({
            "wp_id": str(item.get("wp_id") or ""), "label": str(item.get("label") or ""),
            "value_rappen": value, "fee": dict(fee) if fee else None,
            "invalid": bool(item.get("invalid")),
            "effective_bps": q_text(eff) if eff is not None else None,
            "annual_cost_rappen": _round_half_up(value * eff[0], eff[1] * 10_000) if eff is not None else None,
            "text": side_fee_text(side) if side else None,
        })
    invalid = [r["label"] for r in rows if r["invalid"]]
    missing = [r["label"] for r in rows if r["fee"] is None and not r["invalid"]]
    recorded = len(rows) - len(missing) - len(invalid)
    if invalid:
        status = IST_STATUS_INVALID
    elif not rows or recorded == 0:
        status = IST_STATUS_NOT_RECORDED
    elif missing:
        status = IST_STATUS_PARTIAL
    else:
        status = IST_STATUS_RECORDED
    total = max(0, int(total_rappen or 0))
    usable = status == IST_STATUS_RECORDED and total > 0
    effective = _q(amount_num, amount_den * total) if usable else None
    return {
        "status": status, "depot_count": len(rows), "recorded_count": recorded,
        "missing": missing, "invalid": invalid, "base_rappen": total, "depot_value_rappen": depot_value,
        "accounts_rappen": max(0, total - depot_value),
        "effective_bps": q_text(effective) if effective is not None else None,
        "annual_cost_rappen": _round_half_up(amount_num, amount_den * 10_000) if usable else None,
        "depots": rows,
    }


def blended_ist_status_text(blend: Mapping[str, Any]) -> str:
    """Status der Erfassung (App, Depotcheck, Hinweise)."""
    status = blend.get("status")
    n, k = int(blend.get("depot_count") or 0), int(blend.get("recorded_count") or 0)
    if status == IST_STATUS_RECORDED:
        return f"Vermögensverwaltungsgebühr des heutigen Anbieters erfasst für {k} von {n} Depots."
    if status == IST_STATUS_PARTIAL:
        return (f"Vermögensverwaltungsgebühr des heutigen Anbieters erfasst für {k} von {n} Depots – "
                "nicht verwendet (fehlt: " + ", ".join(blend.get("missing") or []) + ").")
    if status == IST_STATUS_INVALID:
        return ("Vermögensverwaltungsgebühr des heutigen Anbieters unlesbar erfasst ("
                + ", ".join(blend.get("invalid") or []) + ") – nicht verwendet.")
    return "Vermögensverwaltungsgebühr des heutigen Anbieters nicht erfasst."


def blended_ist_side(blend: Mapping[str, Any] | None) -> dict[str, Any]:
    """IST-Seite fuer ``comparison_equivalence`` (nur ``recorded`` ist erfasst)."""
    if not isinstance(blend, Mapping) or blend.get("status") != IST_STATUS_RECORDED or not blend.get("effective_bps"):
        return side_fee(SIDE_IST, origin=FEE_ORIGIN_NONE)
    fees = [r for r in blend.get("depots") or [] if r.get("fee")]
    origins = {str(r["fee"]["fee_origin"]) for r in fees}
    origin = FEE_ORIGIN_CLIENT_STATEMENT if origins == {FEE_ORIGIN_CLIENT_STATEMENT} else FEE_ORIGIN_ASSUMED
    out = side_fee(SIDE_IST, origin=origin, annual_bps=0, vat_status=SIDE_VAT_NONE)
    out["effective_bps"] = str(blend["effective_bps"])
    out["text"] = blended_ist_text(blend)
    return out


def blended_ist_text(blend: Mapping[str, Any]) -> str:
    """«Depot X: 1.10 % p.a. zzgl. MWST 8.1 % = 1.19 % p.a. (laut …); auf das
    Beratungsvermögen gewichtet 1.19 % p.a.»"""
    rows = [r for r in blend.get("depots") or [] if r.get("text")]
    if len(rows) == 1 and not int(blend.get("accounts_rappen") or 0):
        return str(rows[0]["text"])
    parts = "; ".join(f"{r['label'] or 'Depot'}: {r['text']}" for r in rows)
    text = parts
    if blend.get("effective_bps"):
        text += f"; auf das Beratungsvermögen gewichtet {_pct(q_parse(blend['effective_bps']))} p.a."
    if int(blend.get("accounts_rappen") or 0) > 0:
        text += " " + IST_ACCOUNTS_NOTE
    return text


def with_current_side_fee(basis: Mapping[str, Any], blend: Mapping[str, Any] | None) -> dict[str, Any]:
    """Prognose-Kostenbasis um die IST-Seite ergaenzt -- NUR wenn mindestens ein
    Depot eine Gebuehr traegt (sonst unveraendert: Context-Hash, Seed und Zahlen
    aller Laeufe ohne IST-Gebuehr bleiben bitgleich, H-316 §6.1)."""
    out = dict(basis)
    if not isinstance(blend, Mapping) or blend.get("status") == IST_STATUS_NOT_RECORDED:
        return out
    current = {
        "version": CURRENT_COST_BASIS_VERSION, "deduction_rule": CURRENT_COST_DEDUCTION_RULE,
        "status": blend.get("status"), "effective_bps": blend.get("effective_bps"),
        "base_rappen": int(blend.get("base_rappen") or 0),
        "depots": [{"wp_id": r["wp_id"], "label": r["label"], "value_rappen": r["value_rappen"],
                    "fee": r["fee"], "invalid": r["invalid"]} for r in blend.get("depots") or []],
        "status_text": blended_ist_status_text(blend),
    }
    if blend.get("status") == IST_STATUS_RECORDED:
        current["label"] = "nach Vermögensverwaltungsgebühr des heutigen Anbieters: " + blended_ist_text(blend)
        note = str(out.get("note") or "").replace(" (SOLL und IST gleich, wie im Kostenausweis)", "")
        out["note"] = (f"{note} Kostenbasis IST: {current['label']}, jährlich vom IST-Vermögen zu "
                       "Jahresbeginn abgezogen.").strip()
    out["current_side"] = current
    return out


def current_side_rate(basis: Any, default_rate: float) -> float:
    """Kostensatz des IST-Pfads: Gebuehr des heutigen Anbieters (erfasst) oder
    -- heutige Regel, H-316 F1 -- derselbe Satz wie SOLL."""
    current = basis.get("current_side") if isinstance(basis, Mapping) else None
    if isinstance(current, Mapping) and current.get("status") == IST_STATUS_RECORDED and current.get("effective_bps"):
        num, den = q_parse(current["effective_bps"])
        return num / (den * 10_000)
    return default_rate


def forecast_comparison(basis: Any) -> dict[str, Any]:
    """Vergleich IST gegen SOLL der Prognose (App, PDF, Reporting, API)."""
    soll = side_fee_from_forecast_basis(basis)
    current = basis.get("current_side") if isinstance(basis, Mapping) else None
    status = current.get("status") if isinstance(current, Mapping) else IST_STATUS_NOT_RECORDED
    if status == IST_STATUS_RECORDED:
        ist = side_fee(SIDE_IST, origin=FEE_ORIGIN_ASSUMED, annual_bps=0, vat_status=SIDE_VAT_NONE)
        ist["effective_bps"] = str(current["effective_bps"])
        ist["text"] = str(current.get("label") or "").replace(
            "nach Vermögensverwaltungsgebühr des heutigen Anbieters: ", "")
        result = comparison_equivalence(ist, soll, convention=CONVENTION_YEAR_START)
        result["ist_rule"] = "provider_fee"
    else:
        ist = side_fee(SIDE_IST, origin=FEE_ORIGIN_NONE)
        result = comparison_equivalence(ist, soll, convention=CONVENTION_YEAR_START)
        if soll["recorded"]:
            result["label"] = FORECAST_SAME_FEE_TEXT
            result["ist_rule"] = "same_fee_as_soll"
        else:
            result["ist_rule"] = "gross"
    if isinstance(current, Mapping) and status != IST_STATUS_RECORDED:
        result["label"] += " " + str(current.get("status_text") or "")
    return result


# H-316 F7 (N2): Prognose und Lauf lesen die SOLL-Gebuehr aus verschiedenen
# Quellen (Policy beim Generate gegen eingefrorene Vereinbarung des Laufs).
# Nicht umbauen (H-310c-Bindung); weichen sie ab, ist der Vergleich nicht
# gleichwertig und die Strategie ist neu zu berechnen.
FEE_AGREEMENT_CHANGED_TEXT = (
    NOT_EQUIVALENT_PREFIX + "Gebührenvereinbarung seit der Strategieberechnung geändert – "
    "Strategie neu berechnen."
)


def fee_agreement_changed(basis: Any, current_fee_model_json: Any) -> bool:
    """Paritaet ``mandate_cost_basis.fee_agreement_sha256`` gegen die kanonische
    Vereinbarung des aktuellen Laufs. Ohne Lauf-Vereinbarung keine Aussage."""
    if not isinstance(basis, Mapping) or current_fee_model_json in (None, ""):
        return False
    current = forecast_cost_basis(current_fee_model_json)
    return current.get("fee_agreement_sha256") != basis.get("fee_agreement_sha256")


def with_fee_parity(fields: Mapping[str, Any], basis: Any, current_fee_model_json: Any) -> dict[str, Any]:
    """``forecast_cost_fields`` mit Paritaetspruefung (F7)."""
    out = dict(fields)
    if fee_agreement_changed(basis, current_fee_model_json):
        out.update(comparison_label=FEE_AGREEMENT_CHANGED_TEXT, comparison_equivalent=False,
                   fee_agreement_changed=True)
    return out


def side_fee_audit_text(canonical: Mapping[str, Any] | None, side: str) -> str:
    """Kurzsatz fuer das Aenderungsprotokoll (keine Rohdaten)."""
    if not canonical:
        return "Index vor Kosten" if side == SIDE_BENCHMARK else "nicht erfasst"
    return side_fee_text(side_fee_from_canonical(side, canonical))


_ADVISORY_ASSIGNMENTS = ("Beratungsvermögen", "Beratungsvermoegen")  # = core.external_holdings_rule


def is_provider_fee_depot(position: Any) -> bool:
    """Traeger einer IST-Anbietergebuehr: aktives Wertschriftendepot im
    Beratungsvermoegen -- gleiche Regel wie
    ``core.external_holdings_rule.is_advisory_depot`` (Gleichheitstest)."""
    return (
        str(getattr(position, "position_type", "") or "") == "Depot"
        and getattr(position, "deleted_at", None) is None
        and int(getattr(position, "is_active", 1) or 0) == 1
        and str(getattr(position, "assignment", "") or "").strip() in _ADVISORY_ASSIGNMENTS
    )


def provider_fee_of(position: Any) -> tuple[dict[str, Any] | None, bool]:
    """(kanonische Gebuehr | None, unlesbar?) -- unlesbar ist nie «keine Gebuehr»."""
    try:
        return parse_side_fee_json(getattr(position, "provider_fee_json", None), side=SIDE_IST), False
    except SideFeeInvalid:
        return None, True


def provider_fee_hash_part(position: Any) -> tuple:
    """Beitrag zum Input-Snapshot-Hash (``_pos_v2``): leer ohne Gebuehr -- alle
    bestehenden Hashes bleiben bitgleich (H-316 §6.2)."""
    raw = getattr(position, "provider_fee_json", None)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ()
    fee, invalid = provider_fee_of(position)
    return ("provider_fee", "invalid" if invalid else side_fee_json(fee))


def depot_label(position: Any) -> str:
    label = str(getattr(position, "label", "") or "").strip()
    bank = str(getattr(position, "depot_bank", "") or "").strip()
    if label and bank and bank.lower() not in label.lower():
        return f"{label} ({bank})"
    return label or bank or "Depot"


def ist_fee_blend_from_positions(positions: Any, convert: Any, total_rappen: int) -> dict[str, Any]:
    """IST-Satz aus den Positionen des Beratungsvermoegens; ``convert`` rechnet
    einen Positionswert in die Referenzwaehrung (dieselbe Umrechnung wie das
    Beratungsvermoegen der Prognose bzw. des Depotchecks)."""
    depots = []
    for position in positions:
        if not is_provider_fee_depot(position):
            continue
        fee, invalid = provider_fee_of(position)
        depots.append({
            "wp_id": str(getattr(position, "id", "") or ""), "label": depot_label(position),
            "value_rappen": int(convert(position) or 0), "fee": fee, "invalid": invalid,
        })
    return blended_ist_fee(depots, int(total_rappen or 0))


def benchmark_fee_notice_label(annual_label: str | None, canonical: Mapping[str, Any] | None) -> str | None:
    """Backtest-Kostenhinweis: «0.40 %» bzw. «0.40 % zzgl. MWST 8.1 % = 0.43 %»
    (H-316: MWST je Seite). ``annual_label`` = formatierter Satz exkl. MWST."""
    side = canonical or {}
    if annual_label and side.get("vat_status") == SIDE_VAT_PLUS and side.get("vat_rate_bps"):
        q = side_effective_q(side_fee_from_canonical(SIDE_BENCHMARK, side))
        return f"{annual_label} zzgl. MWST {int(side['vat_rate_bps']) / 100:g} % = {_pct(q)}"
    if annual_label and side.get("vat_status") == SIDE_VAT_INCL:
        return f"{annual_label} inkl. MWST"
    return annual_label


def with_side_fee_notices(notices: list, canonical: Mapping[str, Any] | None, equivalence: Any,
                          benchmark_present: bool, fund_basis: str | None = None) -> list:
    """H-316: Satz zur Gleichwertigkeit (nur mit Benchmark) und offengelegte
    Produktkosten des Benchmarks im Kostenhinweis -- API, App und PDF gleich.
    ``fund_basis`` (H-318a F-2, ``core.customer_terms.fund_cost_basis``):
    bei Indexfonds-Reihen sind deren Fondskosten schon enthalten -- die
    Eingabe gilt dann als zusaetzliche Annahme, nie als zweiter Abzug."""
    side = canonical or {}
    extra = []
    if benchmark_present and side.get("product_costs_bps") is not None:
        pct = _pct((int(side["product_costs_bps"]), 1))
        if fund_basis in ("funds", "mixed"):
            extra.append(f"Angegebene Produktkosten (TER) des Benchmarks {pct} p.a.: zusätzliche Annahme, "
                         "nicht abgezogen (die Fondskosten der Indexfonds-Reihen sind bereits enthalten).")
        else:
            extra.append(f"Produktkosten (TER) des Benchmarks {pct} p.a. "
                         "offengelegt, nicht abgezogen (beide Reihen sind Indexreihen vor Produktkosten).")
    if benchmark_present and isinstance(equivalence, Mapping) and equivalence.get("label"):
        extra.append(str(equivalence["label"]))
    if not extra:
        return list(notices)
    return [dict(n, text=f"{n['text']} {' '.join(extra)}") if n.get("key") == "costs" else n for n in notices]



def benchmark_side_fee_query(annual_bps: Any, vat_status: Any, vat_rate_bps: Any, product_costs_bps: Any) -> dict | None:
    """Backtest-Eingabe (JSON- und PDF-Route) -> rohe Benchmark-Gebuehr; ohne
    MWST-/Produktkosten-Angabe ``None`` (dann gilt ``benchmark_fee_bps`` wie bisher)."""
    if vat_status is None and vat_rate_bps is None and product_costs_bps is None:
        return None
    raw: dict[str, Any] = {"annual_bps": int(annual_bps or 0), "vat_status": vat_status or "no_vat",
           "fee_origin": "assumed_user_input"}
    if vat_rate_bps is not None:
        raw["vat_rate_bps"] = int(vat_rate_bps)
    if product_costs_bps is not None:
        raw["product_costs_bps"] = int(product_costs_bps)
    return raw

COST_COMPARISON_VERSION = "depot_cost_comparison_v1"
SOLL_SERVICE_CATEGORY = "Dienstleistungskosten"
COST_COMPARISON_TER_NOTE = (
    "Produktkosten (TER) beider Seiten sind nicht enthalten; die Produktkosten der Strategie "
    "stehen im Kostenausweis."
)


def soll_annual_service_cost(cost_disclosure: Any) -> tuple[int | None, str]:
    """Jaehrliche Dienstleistungskosten der Strategie aus dem Kostenausweis
    (eine Quelle mit dem FIDLEG-Ausweis): inkl. MWST, wenn die Firma
    steuerpflichtig ist (``vat.annual.gross_rappen``). Rueckgabe (Rappen |
    None, MWST-Status der Seite)."""
    if not isinstance(cost_disclosure, Mapping) or not cost_disclosure.get("cost_items"):
        return None, SIDE_VAT_UNDETERMINED
    vat = cost_disclosure.get("vat")
    if isinstance(vat, Mapping):
        annual = vat.get("annual") if vat.get("complete") else None
        if not isinstance(annual, Mapping):
            return None, SIDE_VAT_UNDETERMINED
        return int(annual.get("gross_rappen") or 0), SIDE_VAT_PLUS
    net = sum(int(item.get("amount_rappen") or 0) for item in cost_disclosure.get("cost_items") or []
              if isinstance(item, Mapping) and item.get("category") == SOLL_SERVICE_CATEGORY
              and str(item.get("frequency") or "") in ("jährlich", "jaehrlich", "annual"))
    return net, SIDE_VAT_NONE


def depot_cost_comparison(provider_depots: list, cost_disclosure: Any) -> dict[str, Any]:
    """H-316 §5.1: laufende Vermoegensverwaltungskosten heute (IST, Gebuehr des
    heutigen Anbieters je Depot) gegen vorgeschlagen (SOLL, Dienstleistungs-
    kosten des Kostenausweises) -- in CHF p.a. und % p.a. auf EINER Basis, dem
    Beratungsvermoegen des Kostenausweises. Differenz nur bei Gleichwertigkeit."""
    base = int((cost_disclosure or {}).get("advisory_wealth_rappen") or 0) if isinstance(cost_disclosure, Mapping) else 0
    blend = blended_ist_fee(list(provider_depots or []), base)
    soll_rappen, soll_vat = soll_annual_service_cost(cost_disclosure)
    if soll_rappen is None or base <= 0:
        soll = side_fee(SIDE_SOLL, origin=FEE_ORIGIN_NONE)
    else:
        soll = side_fee(SIDE_SOLL, origin=FEE_ORIGIN_AGREED_MANDATE, annual_bps=0, vat_status=soll_vat)
        soll["effective_bps"] = q_text(_q(soll_rappen * 10_000, base))
        soll["text"] = "Dienstleistungskosten gemäss Kostenausweis" + (
            " inkl. MWST" if soll_vat == SIDE_VAT_PLUS else "")
    ist = blended_ist_side(blend)
    equivalence = comparison_equivalence(ist, soll, convention=CONVENTION_YEAR_START)
    if equivalence["equivalent"]:
        label = ("Laufende Vermögensverwaltungskosten beider Seiten auf derselben Basis "
                 "(Beratungsvermögen gemäss Kostenausweis).")
    else:
        label = equivalence["label"]
    ist_rappen = blend.get("annual_cost_rappen")
    return {
        "version": COST_COMPARISON_VERSION,
        "base_rappen": base,
        "equivalent": bool(equivalence["equivalent"]),
        "label": label,
        "status_text": blended_ist_status_text(blend),
        "ter_note": COST_COMPARISON_TER_NOTE,
        "ist": {
            "annual_cost_rappen": ist_rappen,
            "effective_bps": blend.get("effective_bps"),
            "pct_text": _pct(q_parse(blend["effective_bps"])) + " p.a." if blend.get("effective_bps") else None,
            "text": blended_ist_text(blend) if blend.get("status") == IST_STATUS_RECORDED else None,
            "status": blend.get("status"),
            "depots": blend.get("depots") or [],
        },
        "soll": {
            "annual_cost_rappen": soll_rappen if soll.get("recorded") else None,
            "effective_bps": soll.get("effective_bps") if soll.get("recorded") else None,
            "pct_text": _pct(q_parse(soll["effective_bps"])) + " p.a." if soll.get("recorded") else None,
            "text": soll.get("text"),
            "vat_status": soll_vat,
        },
        "difference_rappen": (int(ist_rappen) - int(soll_rappen)) if equivalence["equivalent"] else None,
        "equivalence": equivalence,
    }



def _round_half_even(num: int, den: int) -> int:
    """Halb-auf-gerade wie ``round`` (Darstellung in ganzen bp)."""
    q, r = divmod(num, den)
    if 2 * r > den or (2 * r == den and q % 2 == 1):
        q += 1
    return q


def policy_net_return(policy_side: str, fee_model_json: Any, vat: Any, expected_return_bps: int, *,
                      schedule_effective_bps: int | None = None,
                      schedule_basis_rappen: int | None = None,
                      basis_currency: str | None = None) -> dict[str, Any]:
    """H-316 §5.4: erwartete Rendite einer Policy nach ihrer EIGENEN
    Gebuehrenvereinbarung (Konvention wie Prognose: Satz auf Vermoegen zu
    Jahresbeginn, ein Jahr: r - c). Ohne gueltige Vereinbarung: kein Nettowert.
    Mit Staffel (H-324 P1-1 b): der benannte Ersatzsatz wie in der Prognose."""
    # fee6: die eigene Gebuehrenordnung einer Policy ist eine Firmenvorgabe.
    basis = forecast_cost_basis(fee_model_json, vat, FEE_ORIGIN_FIRM_POLICY,
                                schedule_effective_bps=schedule_effective_bps,
                                schedule_basis_rappen=schedule_basis_rappen, basis_currency=basis_currency)
    side = side_fee_from_forecast_basis(basis, policy_side)
    out: dict[str, Any] = {"fee_side": side, "fee_text": side_fee_text(side), "expected_return_net_bps": None}
    if basis.get("reason_code") == FEE_SCHEDULE_CURRENCY_MISMATCH:
        # H-329 N1: Staffel in anderer Waehrung -- kein Nettowert, Grund benannt.
        out["fee_reason_code"] = FEE_SCHEDULE_CURRENCY_MISMATCH
        out["fee_text"] = f"{side_fee_text(side)} ({basis['label']})"
    if side.get("recorded"):
        num, den = side_effective_q(side)
        out["expected_return_net_bps"] = _round_half_even(int(expected_return_bps) * den - num, den)
    return out


def policy_comparison(view_a: Mapping[str, Any], view_b: Mapping[str, Any]) -> dict[str, Any]:
    """Gleichwertigkeit A gegen B und Delta nach Gebuehren (nur gleichwertig)."""
    eq = comparison_equivalence(view_a["fee_side"], view_b["fee_side"], convention=CONVENTION_YEAR_START)
    a, b = view_a.get("expected_return_net_bps"), view_b.get("expected_return_net_bps")
    return {"fee_equivalence": eq,
            "expected_return_net_delta_bps": (int(b) - int(a)) if eq["equivalent"] and a is not None and b is not None else None}


__all__ = [
    "FEE_AGREEMENT_DRIFT_CHANGED", "FEE_AGREEMENT_DRIFT_ENDED", "FEE_AGREEMENT_DRIFT_INTEGRITY",
    "fee_agreement_ended_on", "fee_agreement_default_block",
    "POLICY_FEE_MODEL_SQL",
    "FEE_EVIDENCE_DOCUMENT_TYPES", "canonical_person_id", "fee_agreement_drift", "fee_agreement_drift_state",
    "firm_default_fee_present", "mandate_agreements_blocked", "read_mandate_fee_agreements", "with_client_evidence",
    "FEE_AGREEMENT_CHANGED_TEXT",
    "fee_agreement_changed",
    "with_fee_parity",
    "policy_comparison",
    "policy_net_return",
    "depot_cost_comparison",
    "soll_annual_service_cost",
    "benchmark_side_fee_query",
    "benchmark_fee_notice_label",
    "with_side_fee_notices",
    "CONVENTION_YEAR_END",
    "CONVENTION_YEAR_START",
    "SideFeeInvalid",
    "blended_ist_fee",
    "blended_ist_side",
    "blended_ist_status_text",
    "comparison_equivalence",
    "current_side_rate",
    "forecast_comparison",
    "normalize_side_fee",
    "parse_side_fee_json",
    "side_annual_rate",
    "depot_label",
    "is_provider_fee_depot",
    "ist_fee_blend_from_positions",
    "iso_date",
    "provider_fee_hash_part",
    "provider_fee_of",
    "q_parse",
    "q_text",
    "side_effective_bps",
    "side_effective_q",
    "side_fee",
    "side_fee_from_agreement",
    "side_fee_from_canonical",
    "side_fee_from_forecast_basis",
    "side_fee_audit_text",
    "side_fee_json",
    "side_fee_text",
    "FORECAST_ORIGIN_TEXTS",
    "FORECAST_ORIGIN_UNDOCUMENTED",
    "FORECAST_LEGACY_HEADS",
    "forecast_fee_origin_phrase",
    "fee_origin_phrase",
    "with_fee_origin",
    "FEE_ORIGIN_LEADS",
    "FEE_ORIGIN_MANDATE_RECORDED_TEXT",
    "RUN_FEE_ORIGIN_KEYS",
    "run_fee_origin_evidence_ok",
    "FEE_ORIGIN_UNDOCUMENTED",
    "forecast_cost_head",
    "current_forecast_cost_text",
    "with_current_side_fee",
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
    "STRATEGY_BASIS_RECORD_RUN",
    "agreement_record_sha256",
    "policy_basis_origin",
    "strategy_cost_basis_origin",
    "with_strategy_basis_origin",
    "RUN_FEE_SOURCE_POLICY",
    "RUN_FEE_SOURCE_MANDATE",
    "RUN_FEE_ORIGIN_VERSION",
    "run_fee_origin_evidence",
    "run_fee_origin",
    "recommendation_run_fee_origin",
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
    "normalize_fee_schedule",
    "FEE_SCHEDULE_CURRENCY_MISMATCH",
    "FEE_SCHEDULE_CURRENCY_MISMATCH_WHY",
    "SCHEDULE_DEFAULT_CURRENCY",
    "schedule_currency",
    "schedule_currency_mismatch",
    "FeeScheduleInvalid",
    "parse_fee_model_json",
    "MANDATE_AGREEMENT_FORMAT_VERSION",
    "MANDATE_AGREEMENT_PENDING",
    "MANDATE_AGREEMENT_APPROVED",
    "MANDATE_AGREEMENT_REJECTED",
    "MANDATE_AGREEMENT_WITHDRAWN",
    "MANDATE_AGREEMENT_STATUSES",
    "MANDATE_VAT_PLUS",
    "MANDATE_VAT_NONE",
    "MANDATE_VAT_TREATMENTS",
    "MANDATE_BILLING_FREQUENCIES",
    "MANDATE_EVIDENCE_KINDS",
    "MANDATE_AGREEMENT_CONTENT_FIELDS",
    "MANDATE_AGREEMENT_COLUMNS",
    "MANDATE_FEE_AGREEMENTS_SQL",
    "MANDATE_AGREEMENT_NONE",
    "MANDATE_AGREEMENT_NOT_YET_VALID",
    "MANDATE_AGREEMENT_EXPIRED",
    "MANDATE_AGREEMENT_CONFLICT",
    "MANDATE_AGREEMENT_VAT_CONFLICT",
    "MANDATE_AGREEMENT_INTEGRITY_FAILED",
    "MANDATE_AGREEMENT_DECISION_FIELDS",
    "MANDATE_EVIDENCE_SIGNED",
    "MANDATE_EVIDENCE_MINUTES",
    "FEE_ORIGIN_MANDATE_RECORDED",
    "mandate_agreement_decision_sha256",
    "mandate_agreement_decision_ok",
    "mandate_agreement_origin",
    "mandate_agreements_intact",
    "MANDATE_AGREEMENT_SOURCE",
    "mandate_agreement_content_sha256",
    "mandate_fee_agreement_record",
    "mandate_agreement_backs",
    "mandate_agreement_valid_on",
    "select_active_mandate_agreement",
    "mandate_agreement_vat_conflict",
    "mandate_agreement_reference",
    "run_fee_origin_record_id",
]
