"""Sprint U-P13 (2026-05-20): Historische Stress-Szenarien als Backtest-Replay.

Wendet historische Returns je Asset-Klasse auf die aktuelle Bucket-Gewichtung
eines Mandates an und liefert: cumulative_return, max_drawdown, recovery_months.

Foundation-Variante: hartcodierte Szenarien aus echten historischen Drawdowns
(Referenzreihen: globaler Aktienindex der Industrielaender, Schweizer Aktienindex,
globaler Obligationenindex, Schweizer Bundesobligationen).
Voll-Pipeline mit Live-Marktdaten kommt in Sprint U-P11.

KEINE Datenmodell-Änderungen. Reiner Service auf existierender TargetAllocation.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import date as Date
from typing import Any, Mapping

from sqlalchemy.orm import Session

from core.customer_terms import (  # STRESS_RECOVERY_LABEL: Re-Export (H-292 BT-15)
    STRESS_RECOVERY_DETAIL,
    STRESS_RETURN_CURRENCY_BASIS,
    stress_currency_note,
    STRESS_RECOVERY_LABEL,  # noqa: F401
    stress_recovery_status,
    stress_recovery_text,
)
from core.evidence import SCHEME_V1_ASCII, evidence_hash
from core.reason_codes import ReasonCode
from models.allocation import TargetAllocation
# H-306 Rest 1: Kurse aus derselben Quelle/Praezisionsgrenze wie der Backtest;
# das Mandat nur als Duck-Type (Fan-out-Ratsche bleibt bei 3 Modulkanten).
from services.backtest_data import BacktestBlocked, _fx_missing, _load_fx_to_chf, _precise_rate


# Historische jährliche Returns pro Asset-Klasse während echter Drawdown-Perioden.
# Quellen:
# - Equity: globaler Aktienindex der Industrielaender (Total Return, netto)
# - Bonds: globaler Obligationenindex (Aggregate, abgesichert)
# - Real Estate: Schweizer Immobilienfonds-Index / globaler Index boersenkotierter Immobilien
# - Alternatives: globaler Hedge-Fund-Index
# - Liquidity: Geldmarkt-Referenzsatz CHF bzw. EUR (1 Monat)
#
# Format: jeder scenario hat eine years-Liste mit (jahr, dict(bucket → return_bps)).
# Engine multipliziert mit aktuellen Bucket-Weights, kumuliert.
_SCENARIOS: list[dict] = [
    {
        "id": "dotcom_2000_2002",
        "label": "Dotcom-Crash 2000-2002",
        "period": "März 2000 – Okt 2002 (31 Monate)",
        "recovery_months": 56,  # bis die Aktien-Leitindizes das Vorkrisenniveau wieder erreichten
        "annual_returns_bps": [
            # equities, bonds, real_estate, alternatives, liquidity (bps)
            {"year": 2000, "equities": -1300, "bonds": 1100, "real_estate": 500, "alternatives": 800, "liquidity": 350},
            {"year": 2001, "equities": -1700, "bonds": 800, "real_estate": -100, "alternatives": 200, "liquidity": 300},
            {"year": 2002, "equities": -2000, "bonds": 950, "real_estate": 400, "alternatives": -150, "liquidity": 200},
        ],
    },
    {
        "id": "global_financial_crisis_2008",
        "label": "Globale Finanzkrise 2008",
        "period": "Jan 2008 – Mär 2009 (15 Monate)",
        "recovery_months": 36,
        "annual_returns_bps": [
            {"year": 2008, "equities": -4200, "bonds": 1000, "real_estate": -3700, "alternatives": -2300, "liquidity": 200},
            {"year": 2009, "equities": 3000, "bonds": 700, "real_estate": 3500, "alternatives": 1600, "liquidity": 50},
        ],
    },
    {
        "id": "covid_2020",
        "label": "Covid-Crash 2020",
        "period": "Feb 2020 – Mär 2020 (5 Wochen) + Erholung",
        "recovery_months": 5,
        # Kontrollrunde 2026-09-24: vorher EIN einziger volljaehriger Netto-
        # Eintrag (Crash+Erholung bereits zusammengefasst). _compute_scenario_
        # path() vergleicht Peak/Trough nur ZWISCHEN den Eintraegen dieser
        # Liste, nie innerhalb eines einzelnen Eintrags -- ein "Crash"-
        # Szenario, dessen einziger Eintrag per saldo bereits positiv war
        # (Vollerholung binnen desselben Kalenderjahres), zeigte dadurch
        # max_drawdown_bps=0. Fuer ein Szenario, das explizit als "Crash"
        # beworben wird (und in Beratungsgespraechen zur Risikoaufklaerung
        # dient), fachlich irrefuehrend -- live reproduziert.
        #
        # Fix: in zwei Phasen aufgeteilt (Peak-to-Trough Feb-Maerz, dann
        # Erholung bis Jahresende), damit der tatsaechliche Tiefpunkt erfasst
        # wird. Die Crash-Phase nutzt oeffentlich dokumentierte Peak-to-
        # Trough-Groessenordnungen (Equities: globale bzw. US-Aktien-Leitindizes
        # ca. -34% vom 19.2. bis 23.3.2020; kotierte Immobilien wurden ueberdurch-
        # schnittlich hart getroffen, ca. -35%; Bonds/globaler Obligationenindex (abgesichert) nur
        # moderat, ca. -3%; Alternatives/Hedge-Fund-Index ca. -10%; Liquiditaet ~0%).
        # Die Erholungsphase wird daraus RECHNERISCH abgeleitet, sodass der
        # bereits zuvor bestehende (und nicht neu zu verifizierende)
        # Jahresend-Nettostand JEDER Asset-Klasse exakt erhalten bleibt --
        # nur der bisher unsichtbare Tiefpunkt waehrend des Jahres wird jetzt
        # korrekt erfasst. Empfehlung: Crash-Phase-Werte vor produktivem
        # Einsatz in echten Kundengespraechen gegen die eigene Datenquelle
        # verifizieren.
        "annual_returns_bps": [
            {
                "year": 2020,
                "period_label": "Feb–Mär 2020 (Crash, Peak-to-Trough)",
                "equities": -3400, "bonds": -300, "real_estate": -3500,
                "alternatives": -1000, "liquidity": -5,
            },
            {
                "year": 2020,
                "period_label": "Apr–Dez 2020 (Erholung)",
                "equities": 7424, "bonds": 1082, "real_estate": 4154,
                "alternatives": 1889, "liquidity": -5,
            },
        ],
    },
    {
        "id": "bonds_crash_2022",
        "label": "Bond-Crash + Equity-Bear 2022",
        "period": "Jan 2022 – Okt 2022 (10 Monate)",
        "recovery_months": 14,
        "annual_returns_bps": [
            {"year": 2022, "equities": -1800, "bonds": -1300, "real_estate": -2400, "alternatives": -400, "liquidity": 100},
        ],
    },
    {
        "id": "stagflation_1973_1974",
        "label": "Ölkrise + Stagflation 1973-1974",
        "period": "Jan 1973 – Dez 1974 (24 Monate)",
        "recovery_months": 84,  # langer Bear-Markt
        "annual_returns_bps": [
            {"year": 1973, "equities": -1700, "bonds": -300, "real_estate": -700, "alternatives": 4000, "liquidity": 750},  # alts = Gold-Boom
            {"year": 1974, "equities": -2800, "bonds": 100, "real_estate": -1700, "alternatives": 6500, "liquidity": 800},
        ],
    },
]


def stress_catalog_hash() -> str:
    """SHA-256 ueber den kanonischen Szenariokatalog (bindet ein Stress-
    Resultat an die Szenario-Parameter, mit denen es gerechnet wurde)."""
    return evidence_hash(_SCENARIOS, scheme=SCHEME_V1_ASCII)


def _compute_scenario_path(
    scenario: dict,
    weights_bps: Mapping[str, int],
    fx: "StressFx",
) -> dict:
    """Wendet die jährlichen Returns auf die Bucket-Gewichtung an und
    liefert cumulative_return + max_drawdown in der Referenzwaehrung von
    ``fx`` (H-306 Rest 1: jede Katalogrendite, deren Notierungswaehrung von der
    Referenzwaehrung abweicht, wird mit den Kursen des Phasenbeginns und
    -endes umgerechnet: (1 + r) * FX_Ende / FX_Beginn - 1). Fehlt ein Kurs,
    wirft ``fx`` ``BacktestBlocked`` (typisiert, nie ein Lokalwert)."""
    cumulative = 1.0
    peak = 1.0
    max_dd = 0.0
    years_in_period = []
    entries = scenario.get("annual_returns_bps", [])
    windows = fx_windows(scenario)
    for idx, year_entry in enumerate(entries):
        start, end = windows[idx]
        portfolio_return = 0.0
        for bucket in ("equities", "bonds", "real_estate", "alternatives", "liquidity"):
            w = float(max(0, int(weights_bps.get(bucket, 0) or 0))) / 10000.0
            if w <= 0:
                continue
            r = float(year_entry.get(bucket, 0) or 0) / 10000.0
            ccy = STRESS_CATALOG_CURRENCY[bucket]
            if ccy != fx.reference_currency:
                r = (1.0 + r) * fx.ratio(ccy, start, end) - 1.0
            portfolio_return += w * r
        annual_return = portfolio_return
        cumulative *= (1.0 + annual_return)
        peak = max(peak, cumulative)
        drawdown = (peak - cumulative) / peak if peak > 0 else 0.0
        if drawdown > max_dd:
            max_dd = drawdown
        years_in_period.append({
            "year": int(year_entry.get("year", 0)),
            "period_label": year_entry.get("period_label") or str(int(year_entry.get("year", 0))),
            "return_bps": int(round(annual_return * 10000)),
            "wealth_index": round(cumulative, 4),
        })
    max_drawdown_bps = int(round(max_dd * 10000))
    out = {
        "id": scenario["id"],
        "label": scenario["label"],
        "period": scenario["period"],
        "cumulative_return_bps": int(round((cumulative - 1.0) * 10000)),
        "max_drawdown_bps": max_drawdown_bps,
        # H-292 BT-15 / D6: die Monatszahl ist die Erholungsdauer des
        # Referenzereignisses am Markt (Katalogwert), NICHT aus dem Pfad des
        # Portfolios berechnet. Ohne Verlust im Szenario (kein Exposure zur
        # gestressten Anlageklasse, z. B. 100 % Liquiditaet) gibt es nichts zu
        # erholen -> None (Anzeige «—»), keine Katalogzahl.
        "recovery_months": _recovery_months(scenario, max_drawdown_bps),
        "recovery_basis": STRESS_RECOVERY_BASIS,
        # H-294 (D6): Status statt «0 Monate»; Referenzereignis, Aufloesung
        # und Quelle benannt.
        "recovery_reference": {
            "event": scenario["label"], "resolution": "monthly", "source": STRESS_RECOVERY_SOURCE,
        },
        "annual_breakdown": years_in_period,
    }
    out["recovery_status"] = stress_recovery_status(out)
    out["recovery_text"] = stress_recovery_text(out)
    return out


# H-292 BT-15 / D6: Herkunft und Spaltenbezeichnung der Erholungsdauer.
# Die Zahl stammt aus dem Szenariokatalog (Markt-Leitindex des Ereignisses),
# nicht aus dem Portfoliopfad; jede Oberflaeche (App, PDF) nennt sie so.
STRESS_RECOVERY_BASIS = "reference_event_market"
STRESS_RECOVERY_SOURCE = "ares_stress_catalog"


# H-306 Rest 1: Notierungswaehrung der Katalogwerte je Anlageklasse (die
# Referenzreihen oben: globale Aktien-, Obligationen-, Immobilien- und
# Hedge-Fund-Indizes in USD, Geldmarkt in CHF). Annahme laut Quellenangabe des
# Katalogs, Bestaetigung gegen die Datenquelle ist Owner-/IC-Punkt. Bewusst
# ausserhalb von ``_SCENARIOS`` (Katalog-Hash unveraendert); das Ergebnis traegt
# Waehrungen und verwendete Kurse (``fx_basis``) und bindet sie so in jeden
# Ergebnis-Hash.
STRESS_CATALOG_CURRENCY: dict[str, str] = {
    "equities": "USD",
    "bonds": "USD",
    "real_estate": "USD",
    "alternatives": "USD",
    "liquidity": "CHF",
}
# Phasengrenzen fuer die Umrechnung: Kalenderjahr = Jahresende Vorjahr bis
# Jahresende; Covid in zwei Phasen bis zum Tiefpunkt 23.3.2020 und danach
# (das Produkt beider Phasen ergibt die Jahresrendite, ebenso die Kurse).
_FX_WINDOWS: dict[str, tuple[tuple[str, str], ...]] = {
    "covid_2020": (("2019-12-31", "2020-03-23"), ("2020-03-23", "2020-12-31")),
}
# Kurs am Stichtag = letzte Beobachtung bis zum Stichtag; am Jahresende wie
# im Backtest hoechstens 10 Kalendertage alt, unterjaehrig hoechstens 7.
STRESS_FX_MAX_STALENESS_YEAR_END_DAYS = 10
STRESS_FX_MAX_STALENESS_DAYS = 7


def fx_windows(scenario: Mapping) -> tuple[tuple[str, str], ...]:
    """Beginn/Ende (ISO) jeder Katalogphase fuer die Kursumrechnung."""
    if scenario.get("id") in _FX_WINDOWS:
        return _FX_WINDOWS[scenario["id"]]
    return tuple(
        (f"{int(e['year']) - 1:04d}-12-31", f"{int(e['year']):04d}-12-31")
        for e in scenario.get("annual_returns_bps", [])
    )


class StressFx:
    """Kurse ``<ccy> -> Referenzwaehrung`` an den Phasengrenzen des Katalogs,
    aus ``asset_class_fx_history`` (dieselbe Quelle, Quellenprioritaet und
    Kurspraezisionsgrenze wie der Backtest)."""

    def __init__(self, db: Session, reference_currency: str | None):
        self.reference_currency = str(reference_currency or "CHF").upper().strip() or "CHF"
        needed = (set(STRESS_CATALOG_CURRENCY.values()) | {self.reference_currency}) - {"CHF"}
        self._series = _load_fx_to_chf(db, needed)
        self.used: dict[tuple[str, str], dict] = {}

    def _to_chf(self, ccy: str, iso: str) -> float:
        if ccy == "CHF":
            return 1.0
        series = self._series.get(ccy)
        if series is None:
            raise _fx_missing(ccy, self.reference_currency, f"keine Kursreihe {ccy}/CHF")
        dates, rate_by_date = series
        idx = bisect_right(dates, iso) - 1
        limit = (STRESS_FX_MAX_STALENESS_YEAR_END_DAYS if iso.endswith("-12-31")
                 else STRESS_FX_MAX_STALENESS_DAYS)
        if idx < 0 or (Date.fromisoformat(iso) - Date.fromisoformat(dates[idx])).days > limit:
            raise _fx_missing(ccy, self.reference_currency, f"Kurs {ccy}/CHF per {iso}")
        rate = _precise_rate(ccy, rate_by_date[dates[idx]], dates[idx])
        self.used[(ccy, iso)] = {"currency": ccy, "date": iso, "observed": dates[idx], "rate_to_chf": rate}
        return rate

    def rate(self, ccy: str, iso: str) -> float:
        """1 ``ccy`` = x Referenzwaehrung am Stichtag ``iso``."""
        return self._to_chf(ccy, iso) / self._to_chf(self.reference_currency, iso)

    def ratio(self, ccy: str, start: str, end: str) -> float:
        return self.rate(ccy, end) / self.rate(ccy, start)


def _recovery_months(scenario: Mapping, max_drawdown_bps: int) -> int | None:
    """Katalogwert nur bei Verlust und beobachteter Erholung (> 0 Monate)."""
    if max_drawdown_bps <= 0:
        return None
    months = scenario.get("recovery_months")
    return int(months) if isinstance(months, int) and not isinstance(months, bool) and months > 0 else None
# Bezeichnung: core.customer_terms.STRESS_RECOVERY_LABEL (oben re-exportiert).


# DEPOT-E2E-STRESS-001 (Option 1): der Stress-Replay rechnet ausschliesslich
# auf der SOLL-Gewichtung der aktuellen TargetAllocation, nie auf IST-
# Bestaenden. Jede Oberflaeche (Modal, PDF, API) benennt das mit diesem Label.
STRESS_REPLAY_SCOPE = "approved_target_allocation"
STRESS_REPLAY_SCOPE_LABEL = (
    "Stress-Replay der empfohlenen SOLL-Allokation (nicht des aktuellen Depots)"
)


def compute_stress_bundle(weights_bps: Mapping[str, int], fx: StressFx) -> dict:
    """Stress-Replay einer Bucket-Gewichtung in der Referenzwaehrung von ``fx``.

    ``scenarios``: umgerechnete Szenarien. ``unavailable_scenarios``: Szenarien,
    fuer deren Zeitraum ein Kurs fehlt (bzw. zu grob ist) -- mit Reason-Code und
    Grund, ohne Zahlen (H-306 Rest 1: nie ein stiller Lokalwert). Dazu die
    Waehrungsbasis (``reference_currency``, ``currency_note``, ``fx_basis``)."""
    scenarios: list[dict] = []
    unavailable: list[dict] = []
    for scenario in _SCENARIOS:
        try:
            scenarios.append(_compute_scenario_path(scenario, weights_bps, fx))
        except BacktestBlocked as exc:
            unavailable.append({
                "id": scenario["id"],
                "label": scenario["label"],
                "period": scenario["period"],
                # nur Kursgruende (StressFx); statisch aufloesbar fuer den Katalogvertrag
                "reason_code": (
                    ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT
                    if exc.reason_code == ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT
                    else ReasonCode.BACKTEST_FX_RATE_MISSING
                ),
                "message": exc.message,
            })
    return {
        "scenarios": scenarios,
        "unavailable_scenarios": unavailable,
        **stress_currency_context(fx.reference_currency, unavailable),
        "fx_basis": [fx.used[k] for k in sorted(fx.used)],
    }


def compute_stress_for_weights(weights_bps: Mapping[str, int], fx: StressFx) -> list[dict]:
    """Sprint U-P15 (2026-05-21): reine Stress-Replay-Berechnung für eine
    gegebene Bucket-Gewichtung (nur die umrechenbaren Szenarien; Aufrufer mit
    Kundenausgabe nehmen ``compute_stress_bundle`` und zeigen die nicht
    ausgewiesenen Szenarien mit Grund)."""
    return compute_stress_bundle(weights_bps, fx)["scenarios"]


_LOAD_TA = object()


def compute_stress_replays(db: Session, mandate: Any, *, current_ta: Any = _LOAD_TA) -> dict:
    """Liefert für das Mandat ein Stress-Replay-Ergebnis: pro Szenario
    cumulative_return, max_drawdown, recovery, Jahres-Aufschlüsselung.

    Nutzt die aktuelle TargetAllocation als Gewichtung (Soll-Mix) — kein
    Backtest auf realer Position-History und keine IST-Bestaende
    (``scope``/``scope_label`` machen das maschinen- und menschenlesbar).
    ``current_ta``: bereits geladene aktuelle Soll-Allokation (Beratungsbericht,
    call-scoped Cache); sonst wird sie hier geladen.
    """
    ta = current_ta if current_ta is not _LOAD_TA else (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )
    if not ta:
        return {
            "mandate_id": str(getattr(mandate, "id", "") or ""),
            "scenarios": [],
            "warning": "Keine aktive Target-Allocation gefunden. Bitte erst Strategie berechnen.",
            "scope": STRESS_REPLAY_SCOPE,
            "scope_label": STRESS_REPLAY_SCOPE_LABEL,
            "recovery_detail": STRESS_RECOVERY_DETAIL,
        }

    weights_bps = {
        "equities": int(getattr(ta, "target_equities_bps", 0) or 0),
        "bonds": int(getattr(ta, "target_bonds_bps", 0) or 0),
        "real_estate": int(getattr(ta, "target_real_estate_bps", 0) or 0),
        "alternatives": int(getattr(ta, "target_alternatives_bps", 0) or 0),
        "liquidity": int(getattr(ta, "target_liquidity_bps", 0) or 0),
    }
    return {
        "mandate_id": str(getattr(mandate, "id", "") or ""),
        "weights_bps": weights_bps,
        "scope": STRESS_REPLAY_SCOPE,
        "scope_label": STRESS_REPLAY_SCOPE_LABEL,
        "recovery_detail": STRESS_RECOVERY_DETAIL,
        "note": "Nachrechnung mit historischen Jahresrenditen je Anlageklasse für fest definierte historische Krisenphasen.",
        **_bundle_with_warning(compute_stress_bundle(weights_bps, StressFx(db, _mandate_currency(mandate)))),
    }


def _mandate_currency(mandate: Any) -> str:
    return str(getattr(mandate, "base_currency", None) or "CHF").upper()


def _bundle_with_warning(bundle: dict) -> dict:
    """Kein Szenario umrechenbar -> Warnung mit Grund statt leerer Tabelle."""
    if not bundle["scenarios"] and bundle["unavailable_scenarios"]:
        bundle["warning"] = bundle["currency_note"]
    return bundle


def stress_currency_context(reference_currency: str, unavailable: list[dict] = ()) -> dict:
    """H-306 AUD-BT-11 / Rest 1: Waehrungsbasis der Szenariozahlen. Die
    Katalogwerte sind in die Referenzwaehrung umgerechnet (ungesichert);
    ``unavailable`` sind die mangels Kursen nicht ausgewiesenen Szenarien."""
    ccy = str(reference_currency or "CHF").upper()
    return {
        "reference_currency": ccy,
        "scenario_return_currency": STRESS_RETURN_CURRENCY_BASIS,
        "currency_converted": True,
        "catalog_currency": dict(STRESS_CATALOG_CURRENCY),
        "currency_note": stress_currency_note(
            ccy, STRESS_CATALOG_CURRENCY, [u["label"] for u in unavailable]),
    }


def gated_stress_replays(db: Session, mandate: Any, gate=None) -> dict:
    """MC-CONTEXT-001: Stress-Replays NUR fuer eine projizierbare Soll-
    Allokation (derselbe Gate-Entscheid wie Advisory-Report/Backtest).

    Bei ``stale``/``blocked`` (fail-closed) keine Szenariozahlen und keine
    Soll-Gewichte, sondern der Berater-Hinweis; ``projection_gate`` traegt
    den maschinenlesbaren Kontext. ``gate`` kann von einem Aufrufer, der
    bereits geurteilt hat, durchgereicht werden.
    """
    from services.report_projection_gate import (
        resolve_current_allocation_projection_gate,
    )

    if gate is None:
        gate = resolve_current_allocation_projection_gate(db, mandate)
    if gate.is_hidden:
        return {
            "mandate_id": str(getattr(mandate, "id", "") or ""),
            "weights_bps": {},
            "scenarios": [],
            "warning": gate.advisor_message,
            "scope": STRESS_REPLAY_SCOPE,
            "scope_label": STRESS_REPLAY_SCOPE_LABEL,
            "recovery_detail": STRESS_RECOVERY_DETAIL,
            "projection_gate": gate.to_payload(),
        }
    result = compute_stress_replays(db, mandate)
    result["projection_gate"] = gate.to_payload()
    return result
