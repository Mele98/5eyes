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
from fractions import Fraction
from datetime import date as Date
from fractions import Fraction
from typing import Any, Mapping

from sqlalchemy.orm import Session

from core.customer_terms import (  # STRESS_RECOVERY_LABEL: Re-Export (H-292 BT-15)
    STRESS_FX_DAILY_LABEL,
    STRESS_FX_SNB_MONTHLY_LABEL,
    STRESS_RECOVERY_DETAIL,
    stress_note,
    STRESS_RETURN_CURRENCY_BASIS,
    stress_source_note,
    STRESS_RECOVERY_LABEL,  # noqa: F401
    STRESS_RECOVERY_STATUS_NOT_COMPUTED,
    STRESS_REFERENCE_PROXY_SUFFIX,
    SUB_ASSET_CLASS_LABELS,
    stress_recovery_status,
    stress_recovery_text,
    stress_reference_series_missing_text,
)
from core.evidence import SCHEME_V1_ASCII, evidence_hash
from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct  # H-314 W4-1
from core.stress_catalog import STRESS_CATALOG, STRESS_CATALOG_CURRENCY, fx_windows  # noqa: F401 (Re-Export)
from core.stress_catalog import is_year_end_boundary  # A1199-01
from core.stress_catalog import STRESS_CATALOG_PROXY_NAMES, scenario_period  # H-311 WM-03, H-317
from core.reason_codes import ReasonCode
from core.fee_agreement import STRESS_FEE_SCOPE_NOTE  # R-00c: brutto, sichtbar
from models.allocation import TargetAllocation
# H-306 Rest 1: Kurse aus derselben Quelle/Praezisionsgrenze wie der Backtest;
# das Mandat nur als Duck-Type (Fan-out-Ratsche bleibt bei 3 Modulkanten).
from services.backtest_data import BacktestBlocked, _fx_missing, _load_fx_to_chf, _precise_rate
from services.backtest_data import (  # H-314 W4-1 (E1/E2)
    EVENT_CARRIED_TEXT, EVENT_CAUSE_CARRIED, EVENT_CAUSE_CONFLICT, EVENT_CAUSE_CONSTANT, EVENT_CAUSE_MISSING,
    EVENT_CAUSE_NO_SINGLE_SOURCE, EVENT_CAUSE_UNKNOWN, EVENT_OBSERVATION_RULE_VERSION, EVENT_OBSERVED,
    EVENT_UNKNOWN_TEXT, PRICE_SOURCE_PRIORITY_VERSION, load_event_closes, load_event_fx_full, price_source_key,
)
from services.backtest_data import reference_bucket_annual_bps  # d1chf2 (H-354 P2-D)
from services.backtest_data import round_bps  # d1chf3 (H-354 B-1)
# A1210-02 (H-380): Freigabe als DB-Datensatz, gelesen beim Aufbau der Kursbasis
# (StressFx) -- die eine Lesestelle aller Kanaele (ueber backtest_data, Fan-out).
from services.backtest_data import current_stress_bond_model, released_model, stress_model_release_status
from services.backtest_data import (  # noqa: F401 (A1210-02/05: Re-Export fuer die Administration)
    decide_stress_model_release, gate_stored_solver_stress_json, propose_stress_model_release,
    revoke_stress_model_release, stress_model_admin_view, stored_solver_reasoning, without_solver_stress_lines,
)
from core import customer_terms as _terms  # H-314 W4-1: Texte der CHF-Ereignisse
from core.customer_terms import STRESS_BOND_MODEL_NOTE, STRESS_BOND_MODEL_REST_NOTE  # d1chf3 (H-354 B-1)
from core.customer_terms import (  # A1210-07: Kurzgruende der Tabellenzeilen «nicht berechnet»
    STRESS_TABLE_NOT_COMPUTED_TEXT, STRESS_TABLE_REASON_FX, STRESS_TABLE_REASON_MODEL, STRESS_TABLE_REASON_SERIES,
)
from core.customer_terms import STRESS_REFERENCE_MODEL_SUFFIX  # d1chf3 (H-354 B-1)
from core.customer_terms import stress_model_not_released_text  # h357b (Codex C-H357-04)
from core.stress_chf_events import (
    CHF_EVENT_REFERENCE_CURRENCY,
    CHF_EVENT_WINDOWS,
    CHF_EVENT_WINDOWS_VERSION,
    chf_event_dates,
)


# H-306 rest2 (Zusatzpunkt 6): der versionierte Replay-Katalog liegt als reines
# Blatt in core.stress_catalog -- EINE Quelle fuer Backtest-/Depotcheck-Stress
# und das Optimierer-Stresspanel (services.optimizer.stress_scenarios).
# ``_SCENARIOS`` bleibt der Name hier (Katalog-Hash unveraendert).
_SCENARIOS = STRESS_CATALOG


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
            # d1chf2: Zelle aus der Reihe der Referenzwaehrung (bereits in ihr notiert).
            ccy = (year_entry.get("return_currency") or {}).get(bucket) or STRESS_CATALOG_CURRENCY[bucket]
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
        "period": scenario_period(scenario),  # H-311 WM-03: Rechenbasis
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
    if max_drawdown_bps > 0 and scenario.get("recovery_basis") != STRESS_RECOVERY_TOTAL_RETURN:
        # D1-8 (H-328 P1-1): nur Kursindex belegt -> nicht berechnet.
        out["recovery_status"] = STRESS_RECOVERY_STATUS_NOT_COMPUTED
    else:
        out["recovery_status"] = stress_recovery_status(out)
    out["recovery_text"] = stress_recovery_text(out)
    return out


# H-292 BT-15 / D6: Herkunft und Spaltenbezeichnung der Erholungsdauer.
# Die Zahl stammt aus dem Szenariokatalog (Markt-Leitindex des Ereignisses),
# nicht aus dem Portfoliopfad; jede Oberflaeche (App, PDF) nennt sie so.
STRESS_RECOVERY_BASIS = "reference_event_market"
STRESS_RECOVERY_SOURCE = "ares_stress_catalog"


# Kurs am Stichtag = letzte Beobachtung bis zum Stichtag; am Jahresende wie
# im Backtest hoechstens 10 Kalendertage alt (31.12. oft ohne Handel).
# Codex H-356 (Auflage zu #1179): Eine unterjaehrige Phasengrenze ist ein
# Ereignistag (Covid-Tief 23.3.2020); dort zaehlt nur die EIGENE Beobachtung
# genau an diesem Tag -- eine aeltere Beobachtung «innerhalb der Altersgrenze»
# ist kein Ereigniskurs, und kein Kurs einer anderen Reihe legitimiert sie.
# Fortgeschriebene Zeilen (``observation = carried``) zaehlen nie.
# A1199-01 (Paritaet mit E1/E2): am Ereignistag zaehlt nur eine Tageszeile mit
# Status ``observed``; Altbestand ohne Status (NULL) sperrt, bis der Nachlauf
# (``pending_event_observation``, Stichtage aus ``stress_event_dates``) ihn
# bestaetigt. Jahresende und amtliche SNB-Monatszeilen bleiben kalenderbasiert.
STRESS_FX_MAX_STALENESS_YEAR_END_DAYS = 10
STRESS_FX_MAX_STALENESS_DAYS = 0


# H-317b: Kursquelle je Szenario. Massgebend ist die Tagesreihe des
# Kursspeichers; die amtliche Monatsendreihe der SNB (``reference``, nur
# Stichtage vor dem ersten Tageskurs) springt nur ein, wenn die Tagesreihe ein
# Szenario nicht ganz traegt. Ein Szenario wird immer vollstaendig aus EINER
# Quelle gerechnet -- traegt keine Quelle alle Phasengrenzen, wird es nicht
# ausgewiesen (keine Mischung innerhalb eines Stressfensters).
STRESS_FX_SOURCE_DAILY = "daily"
STRESS_FX_SOURCE_SNB_MONTHLY = "snb_monthly"


_UNREAD = object()


class StressFx:
    """Kurse ``<ccy> -> Referenzwaehrung`` an den Phasengrenzen des Katalogs,
    aus ``asset_class_fx_history`` (dieselbe Quelle, Quellenprioritaet und
    Kurspraezisionsgrenze wie der Backtest; H-317b: dazu die amtliche
    Monatsendreihe fuer die Zeit vor der Tagesreihe, je Szenario eine Quelle)."""

    def __init__(self, db: Session, reference_currency: str | None):
        self.reference_currency = str(reference_currency or "CHF").upper().strip() or "CHF"
        needed = (set(STRESS_CATALOG_CURRENCY.values()) | {self.reference_currency}) - {"CHF"}
        self._needed = sorted(needed)
        loaded = _load_fx_to_chf(db, needed, monthly_reference=True, exclude_carried=True)
        # (Reihe, Quellen, Status je Stichtag); die amtliche Monatsendreihe hat
        # keinen Beobachtungsstatus (None = keine Statusforderung).
        self._tiers = {
            STRESS_FX_SOURCE_DAILY: (loaded, getattr(loaded, "sources", {}), getattr(loaded, "observations", {})),
            STRESS_FX_SOURCE_SNB_MONTHLY: (getattr(loaded, "reference", {}),
                                           getattr(loaded, "reference_sources", {}), None),
        }
        self._tier = STRESS_FX_SOURCE_DAILY
        self._series, self._sources, self._observations = self._tiers[self._tier]
        self.used: dict[tuple[str, str], dict] = {}
        # A1210-02: Freigabestand der Modellreihe aus der DB, je Kursbasis neu
        # gelesen (Widerruf wirkt ab der naechsten Rechnung, ohne Neustart) --
        # erst beim ersten Bedarf (nur wenn eine Klasse die Modellreihe nutzt).
        self._db = db
        self._model_release = _UNREAD

    @property
    def model_release(self) -> dict:
        if self._model_release is _UNREAD:
            self._model_release = stress_model_release_status(self._db, customer=True)
        return self._model_release

    def reference_stress_catalog(self) -> dict | None:
        """d1chf2: Referenzreihen-Zellen fuer das Optimierer-Panel (Duck-Type,
        keine Kante Optimierer -> Backtest-Service)."""
        return reference_stress_catalog(self.reference_currency, release=lambda: self.model_release)

    @staticmethod
    def _observed(series, ccy: str, iso: str, observations=None) -> str | None:
        if ccy == "CHF":
            return iso
        found = series.get(ccy)
        if found is None:
            return None
        dates, _rates = found
        idx = bisect_right(dates, iso) - 1
        year_end = is_year_end_boundary(iso)
        limit = STRESS_FX_MAX_STALENESS_YEAR_END_DAYS if year_end else STRESS_FX_MAX_STALENESS_DAYS
        if idx < 0 or (Date.fromisoformat(iso) - Date.fromisoformat(dates[idx])).days > limit:
            return None
        # A1199-01: am Ereignistag nur eine Zeile mit eigenem Status ``observed``
        # (wie E1/E2); ohne Status (Altbestand) ist es kein Ereigniskurs.
        if (not year_end and observations is not None
                and observations.get(ccy, {}).get(dates[idx]) != EVENT_OBSERVED):
            return None
        return dates[idx]

    def select_source(self, scenario: Mapping) -> dict:
        """Waehlt die EINE Kursquelle fuer ``scenario``: die Tagesreihe, wenn sie
        alle Phasengrenzen traegt, sonst die Monatsendreihe, wenn diese alle
        traegt, sonst die Tagesreihe (das Szenario faellt dann typisiert aus)."""
        dates = sorted({d for window in fx_windows(scenario) for d in window})
        chosen = STRESS_FX_SOURCE_DAILY
        for tier in (STRESS_FX_SOURCE_DAILY, STRESS_FX_SOURCE_SNB_MONTHLY):
            series, _sources, observations = self._tiers[tier]
            if all(self._observed(series, c, d, observations) is not None for c in self._needed for d in dates):
                chosen = tier
                break
        self._tier = chosen
        self._series, self._sources, self._observations = self._tiers[chosen]
        return self.source_info()

    def source_info(self, used: Mapping[tuple[str, str], dict] | None = None) -> dict:
        """Provenienz der gewaehlten Quelle; ``used``: die Kurse des Szenarios
        (Quellenkennung und Ausgabe stehen in der Zeile, z. B.
        ``reference:snb-devkum-m1@2026-12-01``)."""
        if self._tier == STRESS_FX_SOURCE_SNB_MONTHLY:
            sources = sorted({str(u.get("source")) for u in (used or {}).values() if u.get("source")})
            source = sources[-1] if sources else None
            return {"kind": STRESS_FX_SOURCE_SNB_MONTHLY, "label": STRESS_FX_SNB_MONTHLY_LABEL,
                    "source": source, "fixing": "month_end",
                    "as_of": source.rsplit("@", 1)[1] if source and "@" in source else None}
        sources = sorted({
            self._sources.get(u["currency"], {}).get(u["observed"], "")
            for u in (used or {}).values()} - {""})
        return {"kind": STRESS_FX_SOURCE_DAILY, "label": STRESS_FX_DAILY_LABEL,
                "source": ", ".join(sources) or None, "fixing": "daily_close", "as_of": None}

    def _to_chf(self, ccy: str, iso: str) -> float:
        if ccy == "CHF":
            return 1.0
        series = self._series.get(ccy)
        if series is None:
            raise _fx_missing(ccy, self.reference_currency, f"keine Kursreihe {ccy}/CHF")
        dates, rate_by_date = series
        observed = self._observed(self._series, ccy, iso, self._observations)
        if observed is None:
            raise _fx_missing(ccy, self.reference_currency, f"Kurs {ccy}/CHF per {iso}")
        rate = _precise_rate(ccy, rate_by_date[observed], observed)
        entry = {"currency": ccy, "date": iso, "observed": observed, "rate_to_chf": rate}
        if self._tier == STRESS_FX_SOURCE_SNB_MONTHLY:
            entry["source"] = self._sources.get(ccy, {}).get(observed)
        self.used[(ccy, iso)] = entry
        return rate

    def rate(self, ccy: str, iso: str) -> float:
        """1 ``ccy`` = x Referenzwaehrung am Stichtag ``iso``."""
        return self._to_chf(ccy, iso) / self._to_chf(self.reference_currency, iso)

    def ratio(self, ccy: str, start: str, end: str) -> float:
        return self.rate(ccy, end) / self.rate(ccy, start)


def reset_stress_fx_usage(fx: Any) -> None:
    """Codex C-H333-06: jede Rechnung beginnt mit einer leeren Verwendungsliste.
    ``StressFx`` darf mehrfach rechnen (A/B teilt eine Instanz); die Kurse einer
    frueheren Rechnung gehoeren nie zur naechsten."""
    if hasattr(fx, "used"):
        fx.used = {}


def select_stress_fx_source(fx: Any, scenario: Mapping) -> dict | None:
    """H-317b: Kursquelle fuer ein Szenario festlegen (Testhilfen ohne Quellen: None)."""
    select = getattr(fx, "select_source", None)
    return select(scenario) if callable(select) else None


# D1-8 (H-328 P1-1): Katalogwert der Erholungsdauer nur, wenn sie aus der
# Gesamtrendite-Reihe des Referenzereignisses stammt (Katalogfeld
# ``recovery_basis``); aus einem Kursindex -> None, Status «nicht berechnet».
STRESS_RECOVERY_TOTAL_RETURN = "total_return"


def _recovery_months(scenario: Mapping, max_drawdown_bps: int) -> int | None:
    """Katalogwert nur bei Verlust, beobachteter Erholung (> 0 Monate) und
    Gesamtrendite-Basis des Referenzereignisses."""
    if max_drawdown_bps <= 0 or scenario.get("recovery_basis") != STRESS_RECOVERY_TOTAL_RETURN:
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


# d1chf2 (H-354 P2-D): Klassen, deren Stresszelle fuer die Referenzwaehrung
# aus derselben Reihe kommt wie im Backtest (CHF: Obligationen = Anleihen
# Schweiz, Referenzpaket). Immobilien bleiben hier Katalogwert (offener Punkt,
# keine belegte Jahresreihe fuer die Katalogjahre).
STRESS_REFERENCE_BUCKETS = ("bonds",)


def stress_reference_overlays(weights_bps: Mapping[str, int], reference_currency: str,
                              release: Mapping | None = None) -> dict[str, dict]:
    """Je gewichteter Klasse aus ``STRESS_REFERENCE_BUCKETS`` die Jahreswerte der
    Referenzreihe (``reference_bucket_annual_bps``) -- leer fuer EUR/USD.
    d1chf3 (H-354 B-1): dazu die kalibrierte Modellreihe derselben Klasse
    (``model``: bp je Fenster), falls vorhanden; sonst ``None``.
    h357b (Codex C-H357-04) / A1210-02: ``model`` nur mit gueltiger Freigabe
    (``release`` = ``stress_model_release_status`` der Kursbasis, aus der DB);
    ohne Freigabestand gilt «nicht freigegeben». Eine gueltige, aber nicht
    freigegebene Reihe steht nur in ``model_pending`` -- sie rechnet nie eine
    Kundenzahl, sie begruendet nur «Modell nicht freigegeben»."""
    ref = str(reference_currency or "CHF").upper()
    out = {}
    for bucket in STRESS_REFERENCE_BUCKETS:
        if int(weights_bps.get(bucket, 0) or 0) <= 0:
            continue
        found = reference_bucket_annual_bps(ref, bucket)
        if found is not None:
            current = current_stress_bond_model()
            candidate = current if (current is not None and current["series_key"] == found["series_key"]) else None
            granted = released_model(release() if callable(release) else release) if candidate is not None else None
            model = candidate if (candidate is not None and granted is not None
                                  and granted["sha256"] == candidate["sha256"]
                                  and granted["version"] == candidate["version"]) else None
            out[bucket] = {**found, "currency": ref, "model": model,
                           "model_pending": candidate if model is None else None}
    return out


def _reference_cell(overlay: Mapping, year: int, window: tuple[str, str],
                    earlier: list[tuple[int, int, bool]]) -> tuple[int, dict, bool] | None:
    """(bp, Quelle, modelliert?) einer Phase aus der Referenzreihe der Klasse,
    sonst ``None``:

    1. ganzes Kalenderjahr mit veroeffentlichtem Wert -> Indexwert;
    2. Fenster der kalibrierten Modellreihe -> Modellwert;
    3. letzte Phase eines Jahres mit Indexwert, dessen fruehere Phasen
       modelliert sind -> Rest bis zum Jahreswert ((1 + Jahr) / Produkt - 1),
       wie der Katalog die Covid-Erholung aus der Jahresrendite ableitet."""
    name = SUB_ASSET_CLASS_LABELS[overlay["series_key"]]
    proxy = {"name": name, "currency": overlay["currency"], "hedged": False}
    annual = overlay["bps"].get(year)
    if tuple(window) == (f"{year - 1:04d}-12-31", f"{year:04d}-12-31") and annual is not None:
        return int(annual), {"proxy": {**proxy, "window": f"Kalenderjahr {year}"},
                             "source": f"Referenzpaket {overlay['version']} {year}",
                             "source_quality": "primary"}, False
    model = overlay.get("model")
    if not model:
        return None
    window_text = f"{window[0]} bis {window[1]}"
    if tuple(window) in model["windows"]:
        return int(model["windows"][tuple(window)]), {
            "proxy": {**proxy, "window": window_text},
            "source": f"Modellreihe {model['version']} {window_text}", "source_quality": "primary",
            "note": STRESS_BOND_MODEL_NOTE}, True
    same_year = [(bps, modelled) for y, bps, modelled in earlier if y == year]
    if (annual is not None and window[1] == f"{year:04d}-12-31" and same_year
            and all(modelled for _bps, modelled in same_year)):
        product = Fraction(1)
        for bps, _modelled in same_year:
            product *= 1 + Fraction(bps, 10000)
        rest = (1 + Fraction(int(annual), 10000)) / product - 1
        return round_bps(rest), {
            "proxy": {**proxy, "window": window_text},
            "source": f"Referenzpaket {overlay['version']} {year} und Modellreihe {model['version']}",
            "source_quality": "primary", "note": STRESS_BOND_MODEL_REST_NOTE}, True
    return None


def scenario_with_reference_series(scenario: Mapping, overlays: Mapping[str, Mapping]) -> dict | None:
    """Kopie von ``scenario`` mit den Zellen der Referenzreihen; ``None``, wenn
    eine Phase weder einen veroeffentlichten Jahreswert noch einen Wert der
    kalibrierten Modellreihe hat (dann nicht berechnet -- nie die Katalogzelle
    in Fremdwaehrung)."""
    windows = fx_windows(scenario)
    entries = []
    earlier: dict[str, list[tuple[int, int, bool]]] = {b: [] for b in overlays}
    for idx, entry in enumerate(scenario.get("annual_returns_bps", [])):
        year = int(entry.get("year", 0))
        cell = dict(entry)
        sources = dict(entry.get("sources") or {})
        currencies = dict(entry.get("return_currency") or {})
        for bucket, overlay in overlays.items():
            found = _reference_cell(overlay, year, tuple(windows[idx]), earlier[bucket])
            if found is None:
                return None
            bps, source, modelled = found
            earlier[bucket].append((year, int(bps), modelled))
            cell[bucket] = int(bps)
            currencies[bucket] = overlay["currency"]
            sources[bucket] = source
        cell["sources"], cell["return_currency"] = sources, currencies
        entries.append(cell)
    return {**dict(scenario), "annual_returns_bps": entries}


def stress_table_reason(code_of_item) -> str:
    """A1210-07: Kurzgrund je Reason-Code (eine Quelle fuer App und PDF)."""
    code = str(code_of_item or "")
    if code == ReasonCode.STRESS_MODEL_NOT_RELEASED:
        return STRESS_TABLE_REASON_MODEL
    if code == ReasonCode.STRESS_REFERENCE_SERIES_MISSING:
        return STRESS_TABLE_REASON_SERIES
    return STRESS_TABLE_REASON_FX


def _model_gaps(scenario: Mapping, pending: Mapping[str, Mapping]) -> list[tuple[int, str, bool, bool]]:
    """A1210-06: Phasen, die nur die (nicht freigegebene) Naeherung traegt:
    ``(Jahr, Fensterende, Jahreswert vorhanden, ganzes Kalenderjahr)``."""
    windows = fx_windows(scenario)
    gaps = []
    for idx, entry in enumerate(scenario.get("annual_returns_bps", [])):
        year, window = int(entry.get("year", 0)), tuple(windows[idx])
        for overlay in pending.values():
            if window in (overlay.get("model") or {}).get("windows", {}):
                gaps.append((year, window[1], overlay["bps"].get(year) is not None,
                             window == (f"{year - 1:04d}-12-31", f"{year:04d}-12-31")))
                break
    return gaps


def _model_binding(release: Mapping | None) -> dict:
    """A1210-05: Bindung eines Modellwerts an Fassung und Freigabe (H-396,
    A1210c-01: ohne Siegel -- die Freigabe-ID genuegt, das Register prueft)."""
    rel = (release or {}).get("release") or {}
    return {"model_version": (release or {}).get("model_version"), "model_sha256": (release or {}).get("model_sha256"),
            "release_id": rel.get("id")}


def reference_stress_catalog(reference_currency: str, weights_bps: Mapping[str, int] | None = None, *,
                             release: Mapping | None = None) -> dict | None:
    """d1chf2 (H-354 P2-D): EINE Definition der Stresszellen aus Referenzreihen
    fuer Backtest-Stress (``compute_stress_bundle``) und Optimierer-Panel
    (``convert_stress_scenarios`` ueber ``fx.reference_stress_catalog``).

    ``weights_bps=None``: alle Klassen aus ``STRESS_REFERENCE_BUCKETS`` (der
    Optimierer waehlt erst mit den Gewichten). ``None`` ohne Referenzreihe
    (EUR/USD oder Klasse ungewichtet). Sonst: ersetzte Szenarien je Id
    (``None`` = nicht berechnet), Waehrung je Klasse, Namen, Hinweise."""
    ref = str(reference_currency or "CHF").upper()
    weights = weights_bps if weights_bps is not None else {b: 1 for b in STRESS_REFERENCE_BUCKETS}
    resolved: dict = {}

    def _release():  # A1210-02: Freigabestand nur lesen, wenn eine Klasse die Modellreihe nutzt
        if "value" not in resolved:
            resolved["value"] = release() if callable(release) else release
        return resolved["value"]

    overlays = stress_reference_overlays(weights, ref, _release)
    if not overlays:
        return None
    names = [SUB_ASSET_CLASS_LABELS[o["series_key"]] for o in overlays.values()]
    scenarios = {sc["id"]: scenario_with_reference_series(sc, overlays) for sc in _SCENARIOS}
    # h357b: nicht berechnet, weil nur die nicht freigegebene Modellreihe die Phase traegt
    # (die Probe rechnet nur den Grund, nie eine ausgewiesene Zahl).
    pending = {b: {**o, "model": o["model_pending"]} for b, o in overlays.items() if o.get("model_pending")}
    not_released = {sc["id"] for sc in _SCENARIOS if pending and scenarios[sc["id"]] is None
                    and scenario_with_reference_series(sc, {**overlays, **pending}) is not None}
    by_id = {sc["id"]: sc for sc in _SCENARIOS}
    used = [sc for sc in scenarios.values() if sc is not None]
    modelled = {b for b in overlays for sc in used for e in sc["annual_returns_bps"]
                if "Modellreihe" in str(((e.get("sources") or {}).get(b) or {}).get("source", ""))}
    proxy_names = {**STRESS_CATALOG_PROXY_NAMES, **{
        b: (f"{SUB_ASSET_CLASS_LABELS[o['series_key']]}, {STRESS_REFERENCE_PROXY_SUFFIX.format(ccy=o['currency'])}"
            + (f"; {STRESS_REFERENCE_MODEL_SUFFIX}" if b in modelled else ""))
        for b, o in overlays.items()}}
    return {
        "buckets": tuple(overlays),
        "overlays": overlays,
        "series_names": names,
        "scenarios": scenarios,
        "catalog_currency": {**STRESS_CATALOG_CURRENCY, **{b: o["currency"] for b, o in overlays.items()}},
        "proxy_names": proxy_names,
        "source_note": stress_source_note(used, proxy_names),
        "missing_message": stress_reference_series_missing_text(names, ref),
        # A1210-05: Fassung und Freigabe je Szenario, das die Modellreihe nutzt --
        # eine gespeicherte Solver-Auswertung traegt sie und wird beim Lesen
        # gegen den heutigen Freigabestand geprueft.
        "modelled_scenarios": {
            sid: _model_binding(_release()) for sid, sc in scenarios.items() if sc is not None and any(
                "Modellreihe" in str(((e.get("sources") or {}).get(b) or {}).get("source", ""))
                for e in sc["annual_returns_bps"] for b in overlays)},
        # h357b: Grund je nicht berechnetem Szenario (Reihe fehlt / Modell nicht freigegeben).
        "missing_reasons": {
            sid: ({"reason_code": ReasonCode.STRESS_MODEL_NOT_RELEASED,
                   "message": stress_model_not_released_text(names, _model_gaps(by_id[sid], pending)),
                   "gaps": _model_gaps(by_id[sid], pending)} if sid in not_released else
                  {"reason_code": ReasonCode.STRESS_REFERENCE_SERIES_MISSING,
                   "message": stress_reference_series_missing_text(names, ref)})
            for sid, sc in scenarios.items() if sc is None},
    }


def compute_stress_bundle(weights_bps: Mapping[str, int], fx: StressFx) -> dict:
    """Stress-Replay einer Bucket-Gewichtung in der Referenzwaehrung von ``fx``.

    ``scenarios``: umgerechnete Szenarien. ``unavailable_scenarios``: Szenarien,
    fuer deren Zeitraum ein Kurs fehlt (bzw. zu grob ist) -- mit Reason-Code und
    Grund, ohne Zahlen (H-306 Rest 1: nie ein stiller Lokalwert). Dazu die
    Waehrungsbasis (``reference_currency``, ``currency_note``, ``fx_basis``)."""
    scenarios: list[dict] = []
    unavailable: list[dict] = []
    fx_sources: list[tuple[str, str]] = []
    bundle_used: dict[tuple[str, str], dict] = {}
    reference_currency = str(getattr(fx, "reference_currency", None) or "CHF").upper()
    ref_catalog = reference_stress_catalog(reference_currency, weights_bps,
                                           release=lambda: getattr(fx, "model_release", None))
    overlays = ref_catalog["overlays"] if ref_catalog else {}
    overlay_names = ref_catalog["series_names"] if ref_catalog else []
    used_catalog: list[dict] = []
    reference_missing: list[dict] = []
    for catalog_scenario in _SCENARIOS:
        scenario = catalog_scenario
        if ref_catalog:
            scenario = ref_catalog["scenarios"][catalog_scenario["id"]]
            if scenario is None:
                reference_missing.append({
                    "id": catalog_scenario["id"], "label": catalog_scenario["label"],
                    "period": catalog_scenario["period"],
                    **ref_catalog["missing_reasons"][catalog_scenario["id"]],
                })
                continue
        used_catalog.append(scenario)
        # Codex C-H333-06: eigene Verwendungsliste je Aufruf UND Szenario -- nie
        # Eintraege einer frueheren Rechnung derselben Instanz (A/B, B/A).
        reset_stress_fx_usage(fx)
        # H-317b: EINE Kursquelle je Szenario (Tagesreihe, sonst SNB-Monatsende).
        selected = select_stress_fx_source(fx, scenario)
        try:
            path = _compute_scenario_path(scenario, weights_bps, fx)
            used = dict(getattr(fx, "used", {}) or {})
            bundle_used.update(used)
            if selected is not None and used:
                # Kursquelle nur, wenn dieses Szenario tatsaechlich umgerechnet hat.
                path["fx_source"] = fx.source_info(used)
                fx_sources.append((scenario["label"], path["fx_source"]["kind"]))
            scenarios.append(path)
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
    catalog_currency = ref_catalog["catalog_currency"] if ref_catalog else None
    proxy_names = ref_catalog["proxy_names"] if ref_catalog else None
    for item in unavailable + reference_missing:
        # A1210-07: Kurzgrund fuer die Tabellenzeile «nicht berechnet» (App = PDF).
        item["table_reason"] = stress_table_reason(item["reason_code"])
        item["table_text"] = f"{STRESS_TABLE_NOT_COMPUTED_TEXT}: {item['table_reason']}"
    out = {
        "scenarios": scenarios,
        "unavailable_scenarios": unavailable + reference_missing,
        **stress_currency_context(
            reference_currency, unavailable, fx_sources or None,
            catalog=used_catalog if overlays else None, proxy_names=proxy_names,
            catalog_currency=catalog_currency,
            reference_unavailable=([u["label"] for u in reference_missing
                                    if u["reason_code"] != ReasonCode.STRESS_MODEL_NOT_RELEASED], overlay_names),
            model_not_released=[u["label"] for u in reference_missing
                                if u["reason_code"] == ReasonCode.STRESS_MODEL_NOT_RELEASED],
            model_gaps={u["label"]: u.get("gaps") or [] for u in reference_missing
                        if u["reason_code"] == ReasonCode.STRESS_MODEL_NOT_RELEASED}),
        "fx_basis": [bundle_used[k] for k in sorted(bundle_used)],
    }
    if overlays:
        # d1chf2: Herkunft der ersetzten Stresszellen (gebunden mit dem Ergebnis).
        out["reference_series"] = {b: {"series_key": o["series_key"], "version": o["version"],
                                       "currency": o["currency"]} for b, o in overlays.items()}
    return out


# --- H-314 W4-1: CHF-historische Ereignisse E1/E2 (datengetrieben) ----------

_EVENT_BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
EVENT_BETA_ORIGIN_DEPOT = "depot"
EVENT_BETA_ORIGIN_CLASS = "anlageklasse"


def chf_event_windows_hash() -> str:
    """SHA-256 ueber die Fenster (bindet E1/E2-Ergebnisse an ihre Stichtage)."""
    return evidence_hash(
        {"version": CHF_EVENT_WINDOWS_VERSION, "reference_currency": CHF_EVENT_REFERENCE_CURRENCY,
         "windows": [{"id": w["id"], "phases": [dict(p) for p in w["phases"]]} for w in CHF_EVENT_WINDOWS]},
        scheme=SCHEME_V1_ASCII,
    )


class _EventDataMissing(Exception):
    """Ereignis ohne Zahl; ``cause`` (w41b2) waehlt den Kundengrund
    (``CHF_EVENT_CAUSE_TEXTS``), die Meldung bleibt technisch (Beratung/Log)."""

    def __init__(self, message: str, cause: str = EVENT_CAUSE_MISSING):
        super().__init__(message)
        self.cause = cause


#: H-332: Wahl EINER Wechselkursquelle je Ereignis und Waehrung -- dieselbe
#: Rangfolge wie die Kurse (``PRICE_SOURCE_PRIORITY_VERSION``: nachgefuehrt vor
#: taeglich vor anderen, dann die meisten Beobachtungen, dann der Name); eine
#: Quelle mit konstantem Kurs an allen Stichtagen (z. B. ein Platzhalter 1.0000)
#: ist unplausibel und wird nie gewaehlt. Steht im Ergebnis (``fx_source_priority``).
CHF_EVENT_FX_PRIORITY_VERSION = (
    # v2 (H-342 N-P1-1): Konstanz auf den Stichtagen DIESES Ereignisses geprueft.
    # v3 (w41b, Codex C-H351-04): nur beobachtete Kurse zaehlen (fortgeschriebene
    # und solche ohne Status nie; Gleichheit zweier Kurse ist kein Fuellbeleg);
    # widersprechen sich zwei vollstaendige Quellen um mehr als 1 % an einem
    # Stichtag, wird gesperrt statt gewaehlt. Gebundene v2-Staende bleiben.
    "fx-event-source-priority.v3:observed-only,all-event-dates,constant-on-event-dates-excluded,"
    "conflict-over-100bp-blocked,backfill>daily>other,most-observations,alpha"
)
#: w41b: Widerspruchsgrenze zweier Quellen am selben Stichtag (exakt, ganzzahlig:
#: 10000 * |a - b| > CHF_EVENT_FX_CONFLICT_BPS * min(a, b)).
CHF_EVENT_FX_CONFLICT_BPS = 100


def _fx_conflict(a: float, b: float) -> bool:
    fa, fb = Fraction(str(a)), Fraction(str(b))
    return 10000 * abs(fa - fb) > CHF_EVENT_FX_CONFLICT_BPS * min(fa, fb)


def _constant_rate(rates: Mapping[str, float]) -> bool:
    """Alle uebergebenen Stichtagskurse gleich (mindestens zwei); der Aufrufer
    uebergibt nur die Stichtage eines Ereignisses."""
    return len(rates) >= 2 and len(set(rates.values())) == 1


class ChfEventFx:
    """Tageskurse ``<ccy> -> CHF`` genau an den Stichtagen der Ereignisse.

    Eine Kursquelle je Ereignis und Waehrung (#1171, H-322 P1-2): fuer jedes
    Ereignis gilt je Waehrung genau EINE Quelle, die ALLE seine Stichtage
    traegt (bei mehreren nach ``CHF_EVENT_FX_PRIORITY_VERSION``, H-332);
    traegt keine einzelne plausible Quelle alle Stichtage, wird das Ereignis
    nicht ausgewiesen -- nie ein Mix je Tag. Anders als ``StressFx`` (bis 7
    Tage alt) muss der Kurs genau am Stichtag beobachtet sein. Die amtliche
    Monatsendreihe traegt keinen der Stichtage und wird nicht verwendet."""

    def __init__(self, db: Session, currencies):
        # w41b: nur beobachtete Kurse; die uebrigen mit Grund (fuer die Meldung).
        self._by_source, self._excluded, self._unknown = load_event_fx_full(db, currencies, chf_event_dates())

    def window(self, dates) -> "_ChfEventWindowFx":
        return _ChfEventWindowFx(self, tuple(sorted(set(dates))))

    def source_for(self, ccy: str, dates) -> str:
        sources = self._by_source.get(ccy) or {}
        covering = {src: rates for src, rates in sources.items() if all(d in rates for d in dates)}
        if not covering:
            excluded = (getattr(self, "_excluded", None) or {}).get(ccy) or {}
            notes = sorted(f"{src} {d}: {why}" for src, by_date in excluded.items()
                           for d, why in by_date.items() if d in dates)
            reasons = {why for by_date in excluded.values() for d, why in by_date.items() if d in dates}
            # w41b2: der zutreffende Grund -- Herkunft unbekannt vor fortgeschrieben
            # vor «mehrere Quellen noetig» vor «Kurs fehlt».
            if EVENT_UNKNOWN_TEXT in reasons:
                cause = EVENT_CAUSE_UNKNOWN
            elif EVENT_CARRIED_TEXT in reasons:
                cause = EVENT_CAUSE_CARRIED
            elif all(any(d in rates for rates in sources.values()) for d in dates):
                cause = EVENT_CAUSE_NO_SINGLE_SOURCE
            else:
                cause = EVENT_CAUSE_MISSING
            raise _EventDataMissing(f"keine einzelne Kursquelle {ccy}/CHF mit beobachtetem Kurs fuer alle "
                                    f"Stichtage {', '.join(dates)}" + (f" ({'; '.join(notes)})" if notes else ""),
                                    cause)
        # H-342 N-P1-1: konstant auf den Stichtagen dieses Ereignisses (etwa vorwaerts
        # gefuellt: 16.1. = 14.1.) schliesst aus, auch wenn andere Ereignisse variieren.
        plausible = [src for src, rates in covering.items()
                     if not _constant_rate({d: rates[d] for d in dates})]
        if not plausible:
            raise _EventDataMissing(f"nur Kursquellen {ccy}/CHF mit konstantem Kurs fuer die Stichtage "
                                    f"{', '.join(dates)}", EVENT_CAUSE_CONSTANT)
        # w41b (C-H351-04): widersprechen sich zwei beobachtete Quellen, sperren statt waehlen.
        for d in dates:
            for i, a in enumerate(plausible):
                for b in plausible[i + 1:]:
                    if _fx_conflict(covering[a][d], covering[b][d]):
                        raise _EventDataMissing(f"Kursquellen {a} und {b} {ccy}/CHF widersprechen sich am {d}",
                                                EVENT_CAUSE_CONFLICT)
        chosen = min(plausible, key=lambda src: price_source_key(src, len(covering[src])))
        # w41b3 (A1190-02, «unknown-blocked»): ein Kurs ohne Status (beliebige
        # Quelle), der dem gewaehlten am Stichtag um mehr als 1 % widerspricht,
        # sperrt -- unbekannte Herkunft mit Widerspruch wird nie uebergangen.
        unknown = (getattr(self, "_unknown", None) or {}).get(ccy) or {}
        for d in dates:
            for src in sorted(unknown):
                if d in unknown[src] and _fx_conflict(unknown[src][d], covering[chosen][d]):
                    raise _EventDataMissing(f"Kurs ohne Beobachtungsstatus {src} {ccy}/CHF widerspricht {chosen} "
                                            f"am {d}", EVENT_CAUSE_UNKNOWN)
        return chosen

    def rate(self, ccy: str, source: str, iso: str) -> float:
        return _precise_rate(ccy, self._by_source[ccy][source][iso], iso)


class _ChfEventWindowFx:
    """Sicht von ``ChfEventFx`` auf EIN Ereignis (alle Stichtage seiner Phasen)."""

    def __init__(self, parent: ChfEventFx, dates: tuple[str, ...]):
        self._parent, self._dates = parent, dates
        self.used: dict[tuple[str, str], dict] = {}  # nur Kurse dieses Ereignisses

    def to_chf(self, ccy: str, iso: str) -> float:
        if ccy == "CHF":
            return 1.0
        source = self._parent.source_for(ccy, self._dates)
        rate = self._parent.rate(ccy, source, iso)
        self.used[(ccy, iso)] = {"currency": ccy, "date": iso, "observed": iso, "rate_to_chf": rate,
                                 "source": source}
        return rate


def _event_unavailable(window: Mapping, reason_code: str, message: str, *, cause: str | None = None) -> dict:
    """w41b2: mit ``cause`` steht der zutreffende Kundengrund (CHF_EVENT_CAUSE_TEXTS)
    und fuer die Beratung der Behebungsweg (``berater_hinweis``, nie im PDF)."""
    wid = window["id"]
    out = {"id": wid, "label": _terms.CHF_EVENT_LABELS[wid], "period": _terms.CHF_EVENT_PERIODS[wid],
           "reason_code": reason_code, "grund": _terms.HYPO_STRESS_REASON_TEXTS[reason_code], "message": message}
    if cause is not None:
        out.update(cause=cause, grund=_terms.CHF_EVENT_CAUSE_TEXTS[cause],
                   berater_hinweis=_terms.CHF_EVENT_ADVISOR_HINTS[cause])
    return out


def compute_chf_event_bundle(weights_bps: Mapping[str, int], fx: ChfEventFx | None, prices: Mapping | None,
                             *, reference_currency: str, equity_beta_x10000: int | None = None,
                             side: str = "soll", basis: str | None = None) -> dict:
    """E1/E2 auf eine Gewichtung je Anlageklasse (H-314 §2).

    Je Phase und Klasse: r = Schluss_Ende / Schluss_Beginn - 1 (Notierungs-
    waehrung der Reihe), auf Aktien mal Beta (Titelstress), dann wie
    ``StressFx``: (1 + r) * FX_Ende / FX_Beginn - 1. Das Portfolio wie
    ``_compute_scenario_path``: Gewichte x Phasenrendite, kumuliert,
    Hoch-Tief ueber die Phasen. Fehlt ein Kurs genau am Stichtag oder traegt
    keine einzelne Quelle alle Stichtage: ``STRESS_HISTORY_DATA_MISSING`` (nie
    ein Ersatzwert). ``side``: «ist»/«soll» (Beta-Satz); ``basis``: Bezugsgroesse
    des Vorschlags (``CHF_EVENT_BASIS_TEXTS``), beim IST ``None``.

    w41b3 (A1190-08) Rangfolge der Gruende: je Ereignis zaehlt der ERSTE Grund
    in Rechenreihenfolge -- Phase fuer Phase, darin Klasse fuer Klasse
    (``_EVENT_BUCKETS``), je Klasse zuerst der Tageskurs (Grund der Kurszeile:
    fortgeschrieben, Herkunft unbekannt, ohne Gesamtrendite, sonst Kurs fehlt),
    dann die Waehrung, dann der Wechselkurs fuer alle Stichtage des Ereignisses
    (``ChfEventFx.source_for``: ohne deckende Quelle Herkunft unbekannt vor
    fortgeschrieben vor «keine einzelne Quelle» vor «Kurs fehlt»; dann konstant;
    dann Widerspruch beobachteter Quellen; dann Widerspruch eines Kurses ohne
    Status)."""
    ref = str(reference_currency or "CHF").upper()
    beta = int(equity_beta_x10000) if equity_beta_x10000 is not None else 10000
    out = {
        "titel": _terms.CHF_EVENTS_TITLE, "einleitung": _terms.CHF_EVENTS_INTRO,
        # H-332: Ueberschrift der Hinweise (App wie PDF: Ueberschrift, dann
        # Einleitung und Saetze als Punkte).
        "hinweis_titel": _terms.CHF_EVENTS_NOTE_HEADING,
        "windows_version": CHF_EVENT_WINDOWS_VERSION, "windows_hash": chf_event_windows_hash(),
        "reference_currency": ref, "weights_bps": {b: int(weights_bps.get(b, 0) or 0) for b in _EVENT_BUCKETS},
        "equity_beta_x10000": beta,
        "equity_beta_origin": EVENT_BETA_ORIGIN_DEPOT if equity_beta_x10000 is not None else EVENT_BETA_ORIGIN_CLASS,
        "side": side, "basis": basis,
        # H-332: Quellenwahl offengelegt und versioniert (gebunden mit dem Ergebnis).
        "price_source_priority": PRICE_SOURCE_PRIORITY_VERSION,
        "fx_source_priority": CHF_EVENT_FX_PRIORITY_VERSION,
        # w41b (C-H351-04): nur beobachtete Stichtagskurse (versioniert, gebunden).
        "observation_rule": EVENT_OBSERVATION_RULE_VERSION,
        "scenarios": [], "unavailable_scenarios": [], "fx_basis": [], "price_basis": [],
    }
    if ref != CHF_EVENT_REFERENCE_CURRENCY:
        out["unavailable_scenarios"] = [
            _event_unavailable(w, ReasonCode.STRESS_HYPO_REFERENCE_CURRENCY_UNSUPPORTED.value,
                               f"Referenzwaehrung {ref}") for w in CHF_EVENT_WINDOWS]
        return _with_event_texts(out)
    prices = prices or {}
    used_prices: dict[tuple[str, str], dict] = {}
    used_fx: dict[tuple[str, str], dict] = {}
    for window in CHF_EVENT_WINDOWS:
        cumulative, peak, max_dd = 1.0, 1.0, 0.0
        phases = []
        window_prices: dict[tuple[str, str], dict] = {}
        try:
            wfx = fx.window([d for p in window["phases"] for d in (p["start"], p["end"])]) if fx is not None else None
            for phase in window["phases"]:
                start, end = phase["start"], phase["end"]
                portfolio = 0.0
                for bucket in _EVENT_BUCKETS:
                    weight = max(0, int(weights_bps.get(bucket, 0) or 0)) / 10000.0
                    if weight <= 0:
                        continue
                    series = prices.get(bucket) or {}
                    closes = series.get("closes") or {}
                    if start not in closes or end not in closes:
                        day = start if start not in closes else end
                        why = (series.get("excluded") or {}).get(day)
                        raise _EventDataMissing(f"Tageskurs {bucket} am {day}" + (f": {why}" if why else ""),
                                                (series.get("excluded_cause") or {}).get(day) or EVENT_CAUSE_MISSING)
                    ccy = str(series.get("currency") or "")
                    if not ccy:
                        raise _EventDataMissing(f"Waehrung der Tageskurse {bucket}", EVENT_CAUSE_UNKNOWN)
                    r = closes[end] / closes[start] - 1.0
                    if bucket == "equities":
                        r *= beta / 10000.0
                    if ccy != ref:
                        if wfx is None:
                            raise _EventDataMissing(f"Wechselkurs {ccy}/CHF")
                        r = (1.0 + r) * (wfx.to_chf(ccy, end) / wfx.to_chf(ccy, start)) - 1.0
                    for d in (start, end):
                        window_prices[(bucket, d)] = {"asset_class": bucket, "date": d, "close": closes[d],
                                                    "currency": ccy, "source": series.get("source")}
                    portfolio += weight * r
                cumulative *= 1.0 + portfolio
                peak = max(peak, cumulative)
                max_dd = max(max_dd, (peak - cumulative) / peak if peak > 0 else 0.0)
                phases.append({"key": phase["key"], "label": _terms.CHF_EVENT_PHASE_LABELS[(window["id"], phase["key"])],
                               "start": start, "end": end, "return_bps": int(round(portfolio * 10000))})
        except _EventDataMissing as exc:
            out["unavailable_scenarios"].append(
                _event_unavailable(window, ReasonCode.STRESS_HISTORY_DATA_MISSING.value, str(exc), cause=exc.cause))
            continue
        except BacktestBlocked as exc:  # Kurspraezision (AUD-BT-06): typisiert, ohne Zahl
            out["unavailable_scenarios"].append(
                _event_unavailable(window, ReasonCode.STRESS_HISTORY_DATA_MISSING.value, exc.message))
            continue
        used_prices.update(window_prices)
        # H-332 (N-P2-8): Kurse nur der ausgewiesenen Ereignisse.
        used_fx.update(getattr(wfx, "used", None) or {})
        out["scenarios"].append({
            "id": window["id"], "label": _terms.CHF_EVENT_LABELS[window["id"]],
            "period": _terms.CHF_EVENT_PERIODS[window["id"]], "phases": phases,
            "cumulative_return_bps": int(round((cumulative - 1.0) * 10000)),
            "max_drawdown_bps": int(round(max_dd * 10000)),
        })
        last = out["scenarios"][-1]
        # Anzeige aus den bp (eine Formatierung fuer App und PDF).
        last["rendite_text"] = format_bps_signed_pct(last["cumulative_return_bps"], decimals=1)
        last["max_verlust_text"] = format_bps_loss_pct(last["max_drawdown_bps"], decimals=1)
    out["fx_basis"] = [used_fx[k] for k in sorted(used_fx)]
    out["price_basis"] = [used_prices[k] for k in sorted(used_prices)]
    return _with_event_texts(out)


def _with_event_texts(out: dict) -> dict:
    beta = out["equity_beta_x10000"]
    with_depot_beta = out["equity_beta_origin"] == EVENT_BETA_ORIGIN_DEPOT
    basis = out.get("basis")
    lines = [_terms.CHF_EVENT_BASIS_TEXTS[basis]] if basis and not (basis == "zielbetraege" and with_depot_beta) else []
    lines += [_terms.CHF_EVENT_BETA_TEXT.format(beta=f"{beta / 10000:.2f}",
                                                wovon=_terms.CHF_EVENT_BETA_OF[out.get("side") or "soll"])
              if out["equity_beta_origin"] == EVENT_BETA_ORIGIN_DEPOT else _terms.CHF_EVENT_BETA_CLASS_TEXT,
              _terms.CHF_EVENT_SOURCE_TEXT, _terms.CHF_EVENT_HEDGE_TEXT, _terms.CHF_EVENT_LIMIT_TEXT]
    if not out["scenarios"]:
        lines = []  # keine Zahl gezeigt: nur der Grund, keine Methodensaetze
    # Nicht ausgewiesene Ereignisse mit demselben Grund in einem Satz.
    by_reason: dict[str, list[str]] = {}
    for u in out["unavailable_scenarios"]:
        by_reason.setdefault(u["grund"], []).append(u["label"])
    lines.extend(f"{' und '.join(labels)}: {grund}." for grund, labels in by_reason.items())
    out["texte"] = lines
    # w41b2: Behebungsweg nur fuer die Beratung (App), nie im Kundendokument.
    hints: dict[str, list[str]] = {}
    for u in out["unavailable_scenarios"]:
        if u.get("berater_hinweis"):
            hints.setdefault(u["berater_hinweis"], []).append(u["label"])
    if hints:
        out["berater_titel"] = _terms.CHF_EVENT_ADVISOR_TITLE
        out["berater_hinweise"] = [f"{' und '.join(labels)}: {hint}" for hint, labels in hints.items()]
    return out


#: w41b3 (A1190-04): Felder eines E1/E2-Blocks, die der Kundenkanal zeigt.
_CUSTOMER_EVENT_KEYS = ("titel", "einleitung", "hinweis_titel", "reference_currency", "side", "basis",
                        "scenarios", "unavailable_scenarios", "texte")
_CUSTOMER_UNAVAILABLE_KEYS = ("id", "label", "period", "reason_code", "grund")


def customer_chf_events(bundle):
    """w41b3 (A1190-04): E1/E2 fuer den Kundenkanal -- nur Zahlen, Bezeichnungen
    und der neutrale Kundengrund; kein Beraterhinweis (``berater_*``), keine
    technische Meldung (``message``), keine Quellen oder Stichtagskurse."""
    if not isinstance(bundle, Mapping):
        return bundle
    out = {k: bundle[k] for k in _CUSTOMER_EVENT_KEYS if k in bundle}
    out["unavailable_scenarios"] = [{k: u[k] for k in _CUSTOMER_UNAVAILABLE_KEYS if k in u}
                                    for u in bundle.get("unavailable_scenarios") or [] if isinstance(u, Mapping)]
    return out


def customer_chf_events_in(payload):
    """Wendet ``customer_chf_events`` auf jeden E1/E2-Block (``chf_events``,
    ``ist_chf_events``) einer verschachtelten Nutzlast an; liefert eine Kopie."""
    if isinstance(payload, Mapping):
        return {k: (customer_chf_events(v) if k in ("chf_events", "ist_chf_events") and isinstance(v, Mapping)
                    else customer_chf_events_in(v)) for k, v in payload.items()}
    if isinstance(payload, list):
        return [customer_chf_events_in(v) for v in payload]
    return payload


def chf_event_bundle_for(db: Session, weights_bps: Mapping[str, int], reference_currency: str,
                         *, equity_beta_x10000: int | None = None, side: str = "soll",
                         basis: str | None = None) -> dict:
    """E1/E2 mit den Kursen aus der DB (Preise je Klasse, Tageskurse genau am Stichtag)."""
    ref = str(reference_currency or "CHF").upper()
    kw = {"reference_currency": ref, "equity_beta_x10000": equity_beta_x10000, "side": side, "basis": basis}
    if ref != CHF_EVENT_REFERENCE_CURRENCY:
        return compute_chf_event_bundle(weights_bps, None, None, **kw)
    prices = load_event_closes(db, chf_event_dates())
    fx = ChfEventFx(db, {str(p.get("currency") or "") for p in prices.values()})
    return compute_chf_event_bundle(weights_bps, fx, prices, **kw)


def compute_stress_for_weights(weights_bps: Mapping[str, int], fx: StressFx) -> list[dict]:
    """Sprint U-P15 (2026-05-21): reine Stress-Replay-Berechnung für eine
    gegebene Bucket-Gewichtung (nur die umrechenbaren Szenarien; Aufrufer mit
    Kundenausgabe nehmen ``compute_stress_bundle`` und zeigen die nicht
    ausgewiesenen Szenarien mit Grund)."""
    return compute_stress_bundle(weights_bps, fx)["scenarios"]


_LOAD_TA = object()


def compute_stress_replays(db: Session, mandate: Any, *, current_ta: Any = _LOAD_TA,
                           event_basis: Mapping | None = None) -> dict:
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
            "fee_scope_note": STRESS_FEE_SCOPE_NOTE,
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
        "fee_scope_note": STRESS_FEE_SCOPE_NOTE,
        "recovery_detail": STRESS_RECOVERY_DETAIL,
        "note": "Nachrechnung mit historischen Jahresrenditen je Anlageklasse für fest definierte historische Krisenphasen.",
        **_bundle_with_warning(compute_stress_bundle(weights_bps, StressFx(db, _mandate_currency(mandate)))),
        # H-314 W4-1 / H-322 P2: CHF-Ereignisse E1/E2 auf die Zielbetraege des
        # Laufs (Gewichte und Beta wie H1-H6, ``event_basis`` vom Aufrufer);
        # ohne Lauf auf die Strategie-Gewichte, mit diesem Hinweis.
        "chf_events": chf_event_bundle_for(
            db, (event_basis or {}).get("weights_bps") or weights_bps, _mandate_currency(mandate),
            equity_beta_x10000=(event_basis or {}).get("equity_beta_x10000"), side="soll",
            basis="zielbetraege" if (event_basis or {}).get("weights_bps") else "strategie"),
    }


def _mandate_currency(mandate: Any) -> str:
    return str(getattr(mandate, "base_currency", None) or "CHF").upper()


def _bundle_with_warning(bundle: dict) -> dict:
    """Kein Szenario umrechenbar -> Warnung mit Grund statt leerer Tabelle."""
    if not bundle["scenarios"] and bundle["unavailable_scenarios"]:
        bundle["warning"] = bundle["currency_note"]
    return bundle


def stress_currency_context(reference_currency: str, unavailable: list[dict] = (),
                            fx_sources: list[tuple[str, str]] | None = None, *,
                            catalog: list[dict] | None = None, proxy_names: Mapping | None = None,
                            catalog_currency: Mapping | None = None,
                            reference_unavailable=None, model_not_released=(), model_gaps=None) -> dict:
    """H-306 AUD-BT-11 / Rest 1: Waehrungsbasis der Szenariozahlen. Die
    Katalogwerte sind in die Referenzwaehrung umgerechnet (ungesichert);
    ``unavailable`` sind die mangels Kursen nicht ausgewiesenen Szenarien.
    H-317b: ``currency_note`` ist gegliedert (``core.customer_terms.stress_note``)
    und nennt mit ``fx_sources`` die Kursquelle je ausgewiesenem Szenario."""
    ccy = str(reference_currency or "CHF").upper()
    # H-317: Datengrundlage (Proxy je Anlageklasse, Sekundaerquellen, Ableitungen,
    # Erholungsdefinition) haengt am Waehrungshinweis, den jeder Stress-Kanal
    # (App, PDF, A/B, Depotcheck, Beratungsbericht) bereits zeigt.
    # d1chf2 (H-354 P2-D): mit Referenzreihen der Katalog der gerechneten
    # Szenarien, ihre Notierungswaehrung und Bezeichnung (sonst der Katalog).
    used = catalog if catalog is not None else _SCENARIOS
    names = proxy_names if proxy_names is not None else STRESS_CATALOG_PROXY_NAMES
    currencies = dict(catalog_currency if catalog_currency is not None else STRESS_CATALOG_CURRENCY)
    source_note = stress_source_note(used, names)
    return {
        "reference_currency": ccy,
        "scenario_return_currency": STRESS_RETURN_CURRENCY_BASIS,
        "currency_converted": True,
        "catalog_currency": currencies,
        "source_note": source_note,
        "currency_note": stress_note(
            ccy, currencies, used, names,
            [u["label"] for u in unavailable], fx_sources, reference_unavailable=reference_unavailable,
            model_not_released=(model_not_released, (reference_unavailable or ((), ()))[1], model_gaps or {})),
    }


def event_basis_of(block: Mapping | None, side: str) -> dict | None:
    """Bezugsgrösse von E1/E2 aus einem gerechneten Faktorschock-Block (gleiche
    Zahlen wie ``services.depot_check.soll_event_basis``; gebunden, wenn der Block gebunden ist)."""
    scope = (block or {}).get(side)
    if not scope:
        return None
    cov = scope["coverage"]
    return {"weights_bps": dict(cov.get("bucket_weights_bps") or {}), "equity_beta_x10000": cov.get("equity_beta_x10000")}


def gated_stress_replays(db: Session, mandate: Any, gate=None, *, event_basis: Mapping | None = None) -> dict:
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
            "fee_scope_note": STRESS_FEE_SCOPE_NOTE,
            "recovery_detail": STRESS_RECOVERY_DETAIL,
            "projection_gate": gate.to_payload(),
        }
    # H-314 W4-1: Bezugsgroesse von E1/E2 (Zielbetraege des Laufs) vom Aufrufer
    # (services.depot_check.soll_event_basis; keine Kante hierher).
    result = compute_stress_replays(db, mandate, event_basis=event_basis)
    result["projection_gate"] = gate.to_payload()
    return result
