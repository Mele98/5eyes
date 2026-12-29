"""H-292 BT-01: Datenquelle des Strategie-Backtests (aus backtest_strategy).

Jahres- und Tagesrenditen je Anlageklasse bzw. Sub-Anlageklasse, mit Waehrung
und Basis je Renditezeile (``services.market_data.return_provenance``), und die
Umrechnung in die Referenzwaehrung des Mandats ueber die CHF-Kreuzkurse aus
``asset_class_fx_history``. Fehlende Waehrung oder fehlender Wechselkurs ->
``BacktestBlocked`` mit Reason-Code (fail-closed, nie Verhaeltnis 1, nie
«als CHF»). ``services.backtest_strategy`` exportiert die Namen weiter.
"""
from __future__ import annotations

import sys
from bisect import bisect_right
from datetime import date as Date
from typing import Any, Iterable, Mapping

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.fee_agreement import (
    ANNUAL_FEE_KEYS,
    FEE_FIELDS,
    TENANT_VAT_SQL,
    FeeAgreementInvalid,
    fee_agreement_gaps,
    parse_fee_model_json,
    tenant_vat_from_row,
    tenant_vat_id,
    vat_status_and_rate,
)
from core.customer_terms import year_end_unproven_text
from core.reason_codes import DomainError, ReasonCode
from core.risk_parameter_set import ReferenceDataPackageMissing
from models.allocation import OptimizerPolicy, TargetAllocation
from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory, AssetClassPriceHistory
from services.market_data.return_provenance import (
    RETURN_BASIS_MODEL_ACCRUAL,
    proxy_neutral_name,
    proxy_series_kind,
    is_trading_day,
    resolve_row_provenance,
    series_calendar,
    series_label,
    year_end_unproven,
)
# Codex H-333 C-H333-02: Jahresentscheidung aus dem Handelskalender; ueber
# dieses Modul fuer services.backtest_strategy verfuegbar.
from services.backtest_year_coverage import calendar_blocked_years as coverage_calendar_blocked_years  # noqa: F401
from services.backtest_year_coverage import daily_year_coverage  # noqa: F401
from services.backtest_year_coverage import full_years as coverage_full_years  # noqa: F401
from services.backtest_year_coverage import metrics_block_cause as coverage_metrics_block_cause  # noqa: F401
from services.backtest_year_coverage import partial_years as coverage_partial_years  # noqa: F401
from services.backtest_year_coverage import series_year_ends
from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
from services.recommendation_run_resolver import resolve_current_recommendation_run


BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")

# Annual-Returns-Tabelle nutzt deutsche Asset-Klassen-Namen; Engine + UI
# verwenden englische Bucket-Keys.
ASSET_CLASS_DE_TO_EN: dict[str, str] = {
    "Aktien": "equities",
    "Obligationen": "bonds",
    "Immobilien": "real_estate",
    "Alternative": "alternatives",
    "Liquiditaet": "liquidity",
}
ASSET_CLASS_EN_TO_DE: dict[str, str] = {v: k for k, v in ASSET_CLASS_DE_TO_EN.items()}

BUCKET_LABELS_DE = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative Anlagen",
    "liquidity": "Liquidität",
}


# ---------------------------------------------------------------------------
# Datenquelle
# ---------------------------------------------------------------------------


CHF = "CHF"

# H-292 BT-01 (D1): Jede Renditezeile traegt ihre Waehrung (``return_currency``)
# und ihre Basis (``return_basis``, siehe services.market_data.return_provenance).
# Der Backtest rechnet jede Reihe in die Referenzwaehrung des Mandats um; fehlt eine
# Waehrung oder ein Wechselkurs, lehnt er typisiert ab (kein Verhaeltnis 1, kein
# «als CHF»).
# Jahresauflösung: Wechselkurs per Jahresende = letzte Beobachtung in den
# letzten Kalendertagen des Dezembers (sonst kein Jahresendkurs, Ablehnung).
FX_YEAR_END_WINDOW_DAYS = 10
# H-292 BT-14: Tagesauflösung -- der letzte Kurs wird nur ueber kurze Luecken
# (Wochenende, Feiertage) vorgetragen; ein aelterer Kurs gilt als fehlend.
FX_DAILY_MAX_STALENESS_DAYS = 7
# H-294 / H-310a: hoechstens so viele Kalendertage zwischen zwei Beobachtungen
# der gemeinsamen Tagesachse, damit ein Schritt als Tagesrendite gilt. 7 Tage
# decken Wochenende plus die laengsten regulaeren Feiertagsbloecke der CH-, EU-
# und US-Boersen ab (Ostern Fr-Mo: 4 Tage; Weihnachten/Neujahr: hoechstens 5
# Tage ohne gemeinsamen Handelstag) und sind dieselbe Grenze wie fuer den
# Kursvortrag der Wechselkurse (FX_DAILY_MAX_STALENESS_DAYS). Ein laengerer
# Abstand ist eine Luecke: keine Annualisierung als Tagesrendite (Vol/Sharpe)
# und im Backtest eine typisierte Ablehnung bzw. Kuerzung (BACKTEST_DATA_GAP).
DAILY_MAX_GAP_DAYS = 7

# H-306 AUD-BT-01: Renditen werden im Rechenkern nicht auf ganze bps gerundet
# (eine Liquiditaetsreihe mit 1 % p.a. hat ~0.4 bp je Tag und wuerde zu 0).
# Sie bleiben Gleitkomma-bps; auf 1e-6 bp gerundet nur, damit dieselbe Rechnung
# auf jeder Plattform dieselben Ziffern liefert (Fehler < 1e-10 relativ). Ganze
# bps entstehen erst in der Ausgabe der Kennzahlen.
RETURN_BPS_DECIMALS = 6


# H-306 AUD-BT-06: ``rate_to_chf_x10000`` speichert 4 Dezimalen. Fuer Kurse ab
# 0.5 CHF ist der Rundungsschritt hoechstens 1e-4 relativ (USD, EUR, GBP: die
# Marktquotierung selbst hat 4 Dezimalen); darunter (JPY ~0.006 CHF: Schritt bis
# ~1 %) waeren Renditen um bis zu 117 bp falsch. Solche Kurse lehnt der Backtest
# typisiert ab, statt mit ihnen zu rechnen. Eine feinere Speicherung (eigene
# Spalte, Migration) ist erst noetig, wenn eine solche Waehrung als Mandats- oder
# Reihenwaehrung gebraucht wird; der Proxy-/Sub-Asset-Katalog kennt nur CHF/EUR/USD.
FX_RATE_SCALE = 10000
FX_MAX_RELATIVE_QUANTIZATION = 1e-4
FX_MIN_PRECISE_RATE_TO_CHF = 0.5 / (FX_RATE_SCALE * FX_MAX_RELATIVE_QUANTIZATION)  # 0.5 CHF


def exact_bps(fraction: float) -> float:
    """Rendite als Bruch (0.0123) -> Gleitkomma-bps (123.0), ohne bp-Rundung."""
    return round(float(fraction) * 10000.0, RETURN_BPS_DECIMALS)


class BacktestBlocked(DomainError):
    """Fail-closed-Zustand des Backtests (fehlende Waehrung/Wechselkurse).

    Der Service gibt ihn als Ergebnis ohne Kennzahlen mit ``blocked`` zurueck
    (wie die uebrigen Leerzustaende), nicht als HTTP-Fehler."""

def load_annual_return_rows(
    db: Session, *, production_mode: bool | None = None, sub_assets: bool = False,
) -> dict[int, dict[str, dict[str, Any]]]:
    """{year: {key: {"bps", "currency", "basis"}}}; key = Bucket (Top-Level)
    bzw. Sub-Asset-Schluessel. Top-Level: nur vollstaendige Jahre (alle 5
    Klassen), wie ``load_annual_returns_matrix``."""
    if production_mode is None:
        production_mode = bool(getattr(sys, "frozen", False))
    column = AssetClassAnnualReturn.sub_asset_class
    query = db.query(AssetClassAnnualReturn).filter(column.isnot(None) if sub_assets else column.is_(None))
    if production_mode:
        query = query.filter(_released_annual_return_source())
    rows = query.order_by(AssetClassAnnualReturn.year, AssetClassAnnualReturn.asset_class).all()
    by_year: dict[int, dict[str, dict[str, Any]]] = {}
    for row in rows:
        if sub_assets:
            key = str(row.sub_asset_class or "").strip() or None
        else:
            key = ASSET_CLASS_DE_TO_EN.get(str(row.asset_class or "").strip())
        if not key:
            continue
        try:
            year = int(row.year)
            bps = int(row.return_bps)
        except (TypeError, ValueError):
            continue
        # BT-01: Waehrung/Basis je Zeile (explizite Spalten, sonst eindeutige
        # Ableitung aus der Quelle; unbekannt -> None -> Ablehnung).
        currency, basis = resolve_row_provenance(row)
        source = str(row.source or "")
        by_year.setdefault(year, {})[key] = {
            "bps": bps, "currency": currency, "basis": basis, "source": source,
            # H-341 P2-D: automatisch abgerufene Zeile ohne Kalendernachweis
            # (vor D1-12 mit der Datumsfaustregel geschrieben) -> unbelegt.
            "year_end_unproven": year_end_unproven(source, getattr(row, "calendar_version", None)),
        }
    if sub_assets:
        return by_year
    # Filter: nur vollständige Jahre (alle 5 Buckets vorhanden)
    complete = {y: m for y, m in by_year.items() if all(b in m for b in BUCKETS)}
    # N-935-05 (H-187): in Produktion bzw. der gepackten EXE gibt es kein
    # Start-Seeding der Jahresrenditen; ohne freigegebene Daten typisierte
    # Ablehnung (REFERENCE_DATA_PACKAGE_MISSING, 409) statt eines leeren Backtests.
    # ``production_mode`` reicht der Aufrufer herein (``settings.production_mode``);
    # ohne Angabe gilt die gepackte EXE (``sys.frozen``) immer als Produktion.
    if not complete and production_mode:
        raise ReferenceDataPackageMissing(
            "Es fehlen freigegebene historische Jahresrenditen (Backtest). Die installierte "
            "Version legt keine Referenzdaten automatisch an; sie kommen nur aus einem "
            "freigegebenen Paket."
        )
    return complete


class _FxTable:
    """FX-Reihen ``1 <ccy> = rate CHF`` aus ``asset_class_fx_history``; liefert
    Kurse ``<ccy> -> <Referenzwaehrung>`` (CHF hat implizit Kurs 1)."""

    def __init__(self, db: Session, currencies: Iterable[str]):
        self._series = _load_fx_to_chf(db, {c for c in currencies if c and c != CHF})
        # AUD-BT-07: widerspruechliche Quellen an tatsaechlich verwendeten Stichtagen.
        self._conflicts = getattr(self._series, "conflicts", {})
        self.used_conflicts: dict[tuple[str, str], dict] = {}

    def _year_end_to_chf(self, ccy: str, year: int) -> float | None:
        if ccy == CHF:
            return 1.0
        series = self._series.get(ccy)
        if series is None:
            return None
        dates, rate_by_date = series
        idx = bisect_right(dates, f"{int(year):04d}-12-31") - 1
        if idx < 0 or dates[idx] < f"{int(year):04d}-12-{31 - FX_YEAR_END_WINDOW_DAYS + 1:02d}":
            return None
        if (ccy, dates[idx]) in self._conflicts:
            self.used_conflicts[(ccy, dates[idx])] = self._conflicts[(ccy, dates[idx])]
        return _precise_rate(ccy, rate_by_date[dates[idx]], dates[idx])

    def year_end(self, ccy: str, ref: str, year: int) -> float | None:
        native, base = self._year_end_to_chf(ccy, year), self._year_end_to_chf(ref, year)
        return native / base if native and base else None


def _precise_rate(ccy: str, rate: float, when: str) -> float:
    """AUD-BT-06: Kurs nur, wenn der 4-Dezimalen-Speicher ihn auf 1e-4 genau
    traegt; sonst typisierte Ablehnung (nie eine grob gerundete Umrechnung)."""
    if rate < FX_MIN_PRECISE_RATE_TO_CHF:
        raise BacktestBlocked(
            ReasonCode.BACKTEST_FX_PRECISION_INSUFFICIENT,
            f"Der gespeicherte Wechselkurs {ccy}/CHF ({when}: {rate:.4f}) hat nur vier "
            "Dezimalen; für diese Währung ist er damit auf mehr als 0.01 % ungenau. Der Backtest "
            "wird mit so groben Kursen nicht gerechnet.",
            extra={"currency": ccy, "date": when, "rate_to_chf": rate,
                   "min_rate_to_chf": FX_MIN_PRECISE_RATE_TO_CHF},
        )
    return rate


def _fx_missing(ccy: str, ref: str, when: str) -> BacktestBlocked:
    return BacktestBlocked(
        ReasonCode.BACKTEST_FX_RATE_MISSING,
        f"Für die Umrechnung von {ccy} in {ref} fehlt der Wechselkurs ({when}). Der Backtest "
        "wird ohne vollständige Wechselkurse nicht gerechnet; bitte die Wechselkurse ergänzen.",
        extra={"currency": ccy, "reference_currency": ref, "missing": when},
    )


def _series_provenance(currencies: Iterable[str], proxies: Iterable[str | None],
                       kinds: Iterable[str | None] = ()) -> dict:
    """H-306: ``{"currencies": [...], "proxy_name": str | None, "proxy_kind":
    str | None}``; ein Name nur, wenn alle Jahre aus demselben Standard-Proxy
    stammen. H-318a F-2: ``proxy_kind`` (Indexfonds/Marktreihe) nur mit Namen
    und wenn alle Zeilen dieselbe Art haben."""
    names = set(proxies)
    name = next(iter(names)) if len(names) == 1 else None
    kind_set = set(kinds)
    kind = next(iter(kind_set)) if name is not None and len(kind_set) == 1 else None
    return {"currencies": sorted({str(c) for c in currencies if c}),
            "proxy_name": name, "proxy_kind": kind}


def convert_annual_returns(
    db: Session,
    rows_by_year: Mapping[int, Mapping[str, Mapping[str, Any]]],
    years: Iterable[int],
    keys: Iterable[str],
    reference_currency: str,
) -> tuple[list[tuple[int, dict[str, float]]], dict]:
    """BT-01: Jahresrenditen der ``keys`` in die Referenzwaehrung umrechnen.

    r_ref = (1 + r_native) * fx_ref(Jahresende t) / fx_ref(Jahresende t-1) - 1.
    Fehlende Waehrung -> BACKTEST_RETURN_CURRENCY_UNKNOWN, fehlender Kurs ->
    BACKTEST_FX_RATE_MISSING (beide als ``BacktestBlocked``). H-306 AUD-BT-01:
    umgerechnete Renditen bleiben Gleitkomma-bps (``exact_bps``), keine
    Rundung auf ganze bps pro Jahr."""
    ref = str(reference_currency).upper()
    years, keys = list(years), list(keys)
    currencies: set[str] = set()
    bases: set[str | None] = set()
    bases_by_key: dict[str, set[str | None]] = {k: set() for k in keys}
    # H-306 (Darstellung): Waehrung und neutrale Proxy-Bezeichnung je Reihe.
    ccys_by_key: dict[str, set[str]] = {k: set() for k in keys}
    proxies_by_key: dict[str, set[str | None]] = {k: set() for k in keys}
    kinds_by_key: dict[str, set[str | None]] = {k: set() for k in keys}
    for y in years:
        for k in keys:
            cell = rows_by_year[y][k]
            bases_by_key[k].add(cell["basis"])
            proxies_by_key[k].add(proxy_neutral_name(cell.get("source"), series_key=k))
            kinds_by_key[k].add(proxy_series_kind(cell.get("source"), series_key=k))
            if cell["currency"]:
                ccys_by_key[k].add(cell["currency"])
            if not cell["currency"]:
                raise BacktestBlocked(
                    ReasonCode.BACKTEST_RETURN_CURRENCY_UNKNOWN,
                    f"Für die Renditezeile {BUCKET_LABELS_DE.get(k, k)} {y} ist keine Währung hinterlegt. Ohne Währung "
                    "kann sie nicht in die Referenzwährung umgerechnet werden; der Backtest wird "
                    "nicht gerechnet.",
                    extra={"year": y, "series": k},
                )
            currencies.add(cell["currency"])
            bases.add(cell["basis"])
    unproven = [(y, k) for y in years for k in keys if rows_by_year[y][k].get("year_end_unproven")]
    if unproven:
        raise BacktestBlocked(
            ReasonCode.BACKTEST_YEAR_END_UNPROVEN,
            year_end_unproven_text([(y, series_label(k)) for y, k in unproven]),
            extra={"unproven": [{"year": y, "series": k} for y, k in unproven]},
        )
    fx = _FxTable(db, currencies | {ref})
    out: list[tuple[int, dict[str, float]]] = []
    for y in years:
        ret_map: dict[str, float] = {}
        for k in keys:
            cell = rows_by_year[y][k]
            ccy = cell["currency"]
            if ccy == ref:
                ret_map[k] = int(cell["bps"])
                continue
            fx_prev, fx_cur = fx.year_end(ccy, ref, y - 1), fx.year_end(ccy, ref, y)
            if fx_prev is None:
                raise _fx_missing(ccy, ref, f"Jahresende {y - 1}")
            if fx_cur is None:
                raise _fx_missing(ccy, ref, f"Jahresende {y}")
            growth = (1.0 + int(cell["bps"]) / 10000.0) * (fx_cur / fx_prev)
            ret_map[k] = exact_bps(growth - 1.0)
        out.append((y, ret_map))
    meta = {
        "return_currency": ref,
        "source_currencies": sorted(currencies),
        "converted_currencies": sorted(currencies - {ref}),
        "fx_method": "year_end",
        "return_basis": _aggregate_basis(bases),
        # Codex H-297 / C297-05: Basis je Reihe; MODEL_ACCRUAL (modellierter
        # Zinsertrag einer Zinssatzreihe) ist keine belegte Gesamtrendite und
        # wird ausgewiesen, nie als «TR» zusammengefasst.
        "return_basis_by_series": {k: _aggregate_basis(b) for k, b in bases_by_key.items()},
        "series_provenance": {k: _series_provenance(ccys_by_key[k], proxies_by_key[k], kinds_by_key[k])
                              for k in keys},
        "model_accrual_series": sorted(
            k for k, b in bases_by_key.items() if RETURN_BASIS_MODEL_ACCRUAL in b
        ),
        # AUD-BT-07: gewaehlte Quelle je widerspruechlichem Stichtag (leer = keiner).
        "fx_source_conflicts": _conflict_list(fx.used_conflicts),
    }
    return out, meta


def model_accrual_note(
    meta: Mapping[str, Any], weights: Mapping[str, Any] | None = None,
) -> str | None:
    """C297-05: Hinweis, welche gewichteten Reihen modellierten Zinsertrag
    statt einer beobachteten Gesamtrendite enthalten (``None`` = keine).
    ``weights``: nur Reihen mit Gewicht > 0 zaehlen (ohne Angabe alle)."""
    keys = [
        k for k in (meta.get("model_accrual_series") or ())
        if weights is None or int(weights.get(k) or 0) > 0
    ]
    if not keys:
        return None
    labels = ", ".join(
        BUCKET_LABELS_DE.get(k) or k.replace("Liquiditaet", "Liquidität").replace("_", " ")
        for k in keys
    )
    return (
        f"{labels}: modellierter Zinsertrag aus einer Zinssatzreihe (Wiederanlage zum "
        "beobachteten Satz), keine beobachtete Gesamtrendite eines Instruments."
    )


def _aggregate_basis(bases: set[str | None]) -> str | None:
    """TR/PR/TR_EST/MODEL_ACCRUAL, wenn alle Zeilen dieselbe bekannte Basis
    haben; sonst ``gemischt`` bzw. None (Basis nicht hinterlegt). «TR» nur,
    wenn wirklich jede Zeile eine belegte Gesamtrendite ist."""
    if not bases or None in bases:
        return None
    return next(iter(bases)) if len(bases) == 1 else "gemischt"


def currency_note(meta: Mapping[str, Any]) -> str:
    ref = meta.get("return_currency") or CHF
    if meta.get("converted_currencies"):
        return f"Renditen in {ref} umgerechnet, Währungsrisiko ungesichert."
    return f"Renditen in {ref}, keine Umrechnung erforderlich."


def load_annual_returns_matrix(
    db: Session, *, production_mode: bool | None = None,
) -> dict[int, dict[str, int]]:
    """Lädt die annual_returns-Tabelle und liefert {year: {bucket_en: bps}}.

    Nur Jahre, in denen ALLE 5 Asset-Klassen gepflegt sind, werden
    zurückgegeben. Unvollständige Jahre würden Phantom-Returns auf 0
    bedeuten und das Bild verzerren.

    Phase 3 Sub-Asset (2026-06-09): Filter sub_asset_class IS NULL, damit
    Top-Level-Aggregate getrennt von Sub-Asset-Returns bleiben.

    N-935R-03 (ROL-b): in Produktion/EXE zaehlen Zeilen mit ``source='seed'``
    (Start-Seeding des Quellbetriebs, keine freigegebenen Daten) nie -- auch
    nicht aus einer uebernommenen Bestands-DB.
    """
    rows = load_annual_return_rows(db, production_mode=production_mode)
    return {y: {k: int(cell["bps"]) for k, cell in m.items()} for y, m in rows.items()}


# ---------------------------------------------------------------------------
# Phase 3 Sub-Asset-Sprint (2026-06-09)
# ---------------------------------------------------------------------------


SEED_ANNUAL_RETURN_SOURCE = "seed"


def _released_annual_return_source():
    """N-935R-03: Filter "nicht aus dem Start-Seeding" (NULL-Quelle zaehlt
    als nicht geseedet, wie bisher manuell erfasste Zeilen)."""
    return (AssetClassAnnualReturn.source.is_(None)) | (AssetClassAnnualReturn.source != SEED_ANNUAL_RETURN_SOURCE)


def load_sub_asset_annual_returns_matrix(
    db: Session, *, production_mode: bool | None = None,
) -> dict[int, dict[str, int]]:
    """Laedt Sub-Asset-Annual-Returns -> {year: {sub_asset_key: bps}}
    (alle Jahre, kein Vollstaendigkeitsfilter; in Produktion ohne Seed-Zeilen)."""
    rows = load_annual_return_rows(db, production_mode=production_mode, sub_assets=True)
    return {y: {k: int(cell["bps"]) for k, cell in m.items()} for y, m in rows.items()}

# H-306 AUD-BT-07: Mehrere Quellen koennen denselben Tag liefern (Unique-Key
# currency+price_date+source; z. B. «backfill:SYM» und «daily:SYM»). Frueher
# gewann die zuletzt gelesene Zeile (ohne ORDER BY nach Quelle) -- das Ergebnis
# hing von der Einfuegereihenfolge ab. Feste, dokumentierte Prioritaet:
#   1. «backfill:*» (historische Anbieterreihe, revidierter Schlusskurs),
#   2. «daily:*»    (Tagesabruf),
#   3. alle uebrigen Quellen;
# innerhalb einer Stufe die alphabetisch erste Quelle. Weichen die Kurse eines
# Tages voneinander ab, wird das ausgewiesen (Warnung, fx_source_conflicts).
# H-317b: vierte Stufe «reference:*» = amtliche Monatsendkurse (SNB-Wuerfel
# devkum, core.snb_fx_reference). Sie gehoert NICHT in diese
# Tagesreihe (der Backtest -- Tages- und Jahresmodus -- verwendet sie nie) und
# wird nur fuer Stress-Szenarien als eigene Reihe geliefert (``.reference``),
# beschraenkt auf Stichtage VOR dem ersten Kurs der Tagesreihe derselben Waehrung.
# Entscheid Backtest: Tagesmodus nie (Monatswerte sind keine Tagesschlusskurse).
# Jahresmodus ebenfalls nicht: ein Backtest-Zeitraum ueber 2003 hinweg wuerde
# sonst innerhalb EINES Fensters SNB-Monatsende und Tagesreihe mischen (dieselbe
# Regel wie im Stress); die Jahresreihen vor 2003 bleiben damit ausgewiesen gesperrt.
FX_SOURCE_PRIORITY_VERSION = (
    "fx-source-priority.v2:backfill>daily>other,alpha;"
    "reference-monthly(snb-devkum-m1):stress only, before first daily rate"
)
_FX_SOURCE_RANKS = (("backfill:", 0), ("daily:", 1))
FX_MONTHLY_REFERENCE_PREFIX = "reference:"


def is_monthly_reference_fx_source(source: Any) -> bool:
    """H-317b: amtliche Monatsendreihe (nie Teil der Tagesreihe des Backtests)."""
    return str(source or "").startswith(FX_MONTHLY_REFERENCE_PREFIX)


def _fx_source_rank(source: Any) -> tuple[int, str]:
    text = str(source or "")
    for prefix, rank in _FX_SOURCE_RANKS:
        if text.startswith(prefix):
            return rank, text
    return len(_FX_SOURCE_RANKS), text


class _FxSeriesMap(dict):
    """{ccy: (dates, {date: rate})} plus ``conflicts`` {(ccy, date): Detail},
    ``sources`` {ccy: {date: Quelle}} und -- nur mit ``monthly_reference`` --
    ``reference`` {ccy: (dates, {date: rate})} (H-317b, Monatsendreihe vor
    dem ersten Tageskurs) samt ``reference_sources``."""

    conflicts: dict[tuple[str, str], dict]
    sources: dict[str, dict[str, str]]
    reference: dict[str, tuple[list[str], dict[str, float]]]
    reference_sources: dict[str, dict[str, str]]


def _conflict_list(conflicts: Mapping[tuple[str, str], dict]) -> list[dict]:
    return [conflicts[k] for k in sorted(conflicts)]


def fx_conflict_note(conflicts: Iterable[Mapping[str, Any]]) -> str | None:
    """AUD-BT-07: Hinweis auf widerspruechliche Kurse an verwendeten Stichtagen."""
    items = list(conflicts)
    if not items:
        return None
    first = items[0]
    alts = " / ".join(f"{a['rate_to_chf']:.4f} ({a['source']})" for a in first["alternatives"])
    return (
        f"Widersprüchliche Wechselkurse am selben Tag: {len(items)} verwendete Stichtag(e), z. B. "
        f"{first['currency']}/CHF {first['date']}: {first['chosen_rate_to_chf']:.4f} "
        f"({first['chosen_source']}, verwendet) gegenüber {alts}. Verwendet wird die Quelle nach "
        "fester Priorität (historische Reihe vor Tagesabruf vor übrigen Quellen, sonst alphabetisch)."
    )


def _load_fx_to_chf(
    db: Session, currencies: set[str], *, monthly_reference: bool = False,
) -> dict[str, tuple[list[str], dict[str, float]]]:
    """Lädt pro Währung die tägliche FX→CHF-Reihe. Returns
    {ccy: (sorted_iso_dates, {iso_date: rate_to_chf})}. ISO-Datumsstrings
    sortieren lexikografisch korrekt → bisect-tauglich für Forward-Fill.
    AUD-BT-07: je Tag die Quelle nach ``FX_SOURCE_PRIORITY_VERSION``;
    abweichende Kurse anderer Quellen stehen in ``.conflicts``.
    H-317b: Zeilen der amtlichen Monatsendreihe («reference:*») gehoeren nie
    zur Tagesreihe. Mit ``monthly_reference`` (nur Stress) kommen sie als
    eigene Reihe ``.reference``, beschraenkt auf Stichtage vor dem ersten Kurs
    der Tagesreihe derselben Waehrung (ohne Tagesreihe: alle)."""
    out = _FxSeriesMap()
    out.conflicts = {}
    out.sources = {}
    out.reference = {}
    out.reference_sources = {}
    for ccy in sorted(currencies):
        rows = (
            db.query(AssetClassFxHistory)
            .filter(AssetClassFxHistory.currency == ccy)
            .order_by(AssetClassFxHistory.price_date, AssetClassFxHistory.source)
            .all()
        )
        candidates: dict[str, list[tuple[tuple[int, str], float]]] = {}
        reference: dict[str, list[tuple[str, float]]] = {}
        for row in rows:
            try:
                rate = int(row.rate_to_chf_x10000) / 10000.0
            except (TypeError, ValueError):
                continue
            if rate <= 0:
                continue
            if is_monthly_reference_fx_source(row.source):
                reference.setdefault(str(row.price_date), []).append((str(row.source), rate))
                continue
            candidates.setdefault(str(row.price_date), []).append((_fx_source_rank(row.source), rate))
        rate_by_date: dict[str, float] = {}
        source_by_date: dict[str, str] = {}
        for d, cands in candidates.items():
            cands.sort(key=lambda c: c[0])
            rate_by_date[d] = cands[0][1]
            source_by_date[d] = cands[0][0][1]
            if len({r for _rank, r in cands}) > 1:
                out.conflicts[(ccy, d)] = {
                    "currency": ccy,
                    "date": d,
                    "chosen_source": cands[0][0][1],
                    "chosen_rate_to_chf": cands[0][1],
                    "alternatives": [{"source": rk[1], "rate_to_chf": r} for rk, r in cands[1:]],
                }
        if rate_by_date:
            out[ccy] = (sorted(rate_by_date.keys()), rate_by_date)
            out.sources[ccy] = source_by_date
        if monthly_reference and reference:
            first_daily = min(rate_by_date) if rate_by_date else None
            ref_rates: dict[str, float] = {}
            ref_sources: dict[str, str] = {}
            for d, cands in reference.items():
                if first_daily is not None and d >= first_daily:
                    continue
                # neueste Ausgabe («reference:<reihe>@<as_of>») je Stichtag
                ref_sources[d], ref_rates[d] = max(cands)
            if ref_rates:
                out.reference[ccy] = (sorted(ref_rates), ref_rates)
                out.reference_sources[ccy] = ref_sources
    return out


# H-310a (c): Tageskurse einer Klasse aus mehreren Quellen (Unique-Key
# ``(asset_class, price_date, source)``, z. B. Proxy-Wechsel
# ``backfill:<altes Symbol>`` -> ``backfill:<neues Symbol>``). Frueher gewann je
# Tag die zuletzt gelesene Zeile -- das Ergebnis hing von der
# Einfuegereihenfolge ab und konnte tageweise zwischen Kursniveaus springen.
# Feste, dokumentierte Prioritaet (gleiche Stufen wie bei den Wechselkursen):
#   1. «backfill:*» vor «daily:*» vor allen uebrigen Quellen,
#   2. innerhalb einer Stufe die Quelle mit den meisten Kursen (laengste Reihe),
#   3. sonst die alphabetisch erste Quelle.
# Die gewaehlte Quelle gilt fuer die GANZE Reihe; die uebrigen werden typisiert
# ausgewiesen (``price_source_conflicts``, Warnung).
PRICE_SOURCE_PRIORITY_VERSION = "price-source-priority.v1:backfill>daily>other,most-observations,alpha"


def _choose_price_sources(
    by_source: Mapping[str, Mapping[str, list]],
) -> tuple[dict[str, str], list[dict]]:
    chosen: dict[str, str] = {}
    conflicts: list[dict] = []
    for bucket in sorted(by_source):
        ranked = sorted(
            by_source[bucket].items(),
            key=lambda item: (_fx_source_rank(item[0])[0], -len(item[1]), item[0]),
        )
        chosen[bucket] = ranked[0][0]
        if len(ranked) > 1:
            def _info(source: str, obs: list) -> dict:
                dates = [o[0] for o in obs]
                return {"source": source, "observations": len(obs), "first": min(dates), "last": max(dates)}

            conflicts.append({
                "series": bucket,
                "chosen": _info(*ranked[0]),
                "ignored": [_info(src, obs) for src, obs in ranked[1:]],
            })
    return chosen, conflicts


def price_source_conflict_note(conflicts: Iterable[Mapping[str, Any]]) -> str | None:
    """H-310a (c): Hinweis auf Tageskurse einer Klasse aus mehreren Quellen."""
    items = list(conflicts)
    if not items:
        return None
    parts = []
    for item in items:
        chosen = item["chosen"]
        ignored = ", ".join(
            f"{i['source']} ({i['observations']} Kurse, {i['first']} bis {i['last']})" for i in item["ignored"]
        )
        parts.append(
            f"{BUCKET_LABELS_DE.get(item['series'], item['series'])}: verwendet {chosen['source']} "
            f"({chosen['observations']} Kurse, {chosen['first']} bis {chosen['last']}), nicht verwendet {ignored}"
        )
    return (
        "Tageskurse aus mehreren Quellen für dieselbe Anlageklasse: " + "; ".join(parts) + ". Je Reihe "
        "gilt eine Quelle nach fester Priorität (historische Reihe vor Tagesabruf vor übrigen Quellen, "
        "dann die längste Reihe, sonst alphabetisch); zwischen Quellen wird nie tageweise gewechselt."
    )


def _value_at_own_year_end(
    days: list[Date],
    by_class: dict[str, dict[str, int]],
    venues: Mapping[str, str],
    valid_from: Mapping[str, Date],
) -> tuple[list[Date], dict[str, dict[str, str]], dict[int, list[str]]]:
    """H-345 N6: jede Reihe an ihrem EIGENEN letzten Handelstag L_i(Y) bewerten
    (letzter Bewertungskurs je Instrument am Periodenende), statt fuer alle
    Reihen einen gemeinsamen Tag zu verlangen.

    Schliessen die Kalender das Jahr an verschiedenen Tagen (z. B. SIX am
    30.12., NYSE oder ein Fonds mit Bewertung per 31.12. am 31.12.), ist der
    Jahresschluss der Achse E(Y) = spaetester L_i(Y). Eine Reihe mit frueherem
    L_i(Y) traegt an E(Y) ihren Kurs vom L_i(Y) -- nur wenn sie an L_i(Y)
    selbst einen Kurs hat und zwischen L_i(Y) und E(Y) keinen abweichenden
    (sonst Widerspruch, das Jahr wird Teiljahr). Nichts wird geraten: fehlt
    ein eigener Jahresendkurs, bleibt die Achse unveraendert und die
    Jahresentscheidung macht das Jahr zum Teiljahr.

    Returns (Tagesachse, {Jahr: {Reihe: Bewertungstag}}, {Jahr: [Reihen mit
    Widerspruch]})."""
    present = set(days)
    valuation: dict[str, dict[str, str]] = {}
    conflicts: dict[int, list[str]] = {}
    for year in sorted({d.year for d in days}):
        own, _why = series_year_ends(venues, year, valid_from)
        if not own:
            continue
        end = max(own.values())
        if all(d == end for d in own.values()):
            continue
        if any(own[b].isoformat() not in by_class[b] for b in own):
            continue
        clash = sorted(
            b for b, last in own.items() if last < end
            and any(by_class[b].get(iso) not in (None, by_class[b][last.isoformat()])
                    for iso in (Date.fromordinal(n).isoformat()
                                for n in range(last.toordinal() + 1, end.toordinal() + 1)))
        )
        if clash:
            conflicts[year] = clash
            continue
        end_iso = end.isoformat()
        for b, last in own.items():
            by_class[b].setdefault(end_iso, by_class[b][last.isoformat()])
        present.add(end)
        valuation[str(year)] = {b: own[b].isoformat() for b in sorted(own)}
    return sorted(present), valuation, conflicts


def load_daily_returns_series(
    db: Session,
    start_year: int | None = None,
    end_year: int | None = None,
    *,
    reference_currency: str = CHF,
) -> tuple[Date | None, list[tuple[Date, dict[str, float]]], dict]:
    """Lädt die tägliche EOD-Serie je Asset-Klasse, rechnet die Tagesrenditen
    WÄHRUNGSKORREKT in die Referenzwährung (Mandatswährung) um und liefert sie
    als Gleitkomma-bps (H-306 AUD-BT-01: keine Rundung auf ganze bps).

    Nur Handelstage, an denen ALLE 5 Asset-Klassen einen Kurs haben
    (Kalender-Schnittmenge), gehen in den Pfad. Tagesrendite je Asset:
        r_ref = (p_t/p_{t-1}) · (fx_t/fx_{t-1}) − 1
    wobei fx der native→Referenz-Kurs der Asset-Währung ist (über die
    CHF-Kreuzkurse aus asset_class_fx_history, Forward-Fill bei FX-Lücken).
    H-292 BT-01: fehlt der Kurs der Referenzwährung, ``BacktestBlocked``.

    Returns:
        (anchor_date, series, fx_meta). fx_meta = {"converted": {bucket: ccy},
        "unconverted": [] (BT-14: fehlende Kurse lehnen ab), "return_currency": ref}.
        Leer (None, [], {})
        wenn Daten unvollständig oder < 2 Tage.
    """
    rows = (
        db.query(AssetClassPriceHistory)
        .order_by(AssetClassPriceHistory.price_date, AssetClassPriceHistory.source)
        .all()
    )
    # H-310a (c): je Klasse EINE Quelle fuer die ganze Reihe, nach
    # ``PRICE_SOURCE_PRIORITY_VERSION``; nie tageweise zwischen Quellen mischen.
    by_source: dict[str, dict[str, list[tuple[str, int, str]]]] = {}
    for row in rows:
        bucket_en = ASSET_CLASS_DE_TO_EN.get(str(row.asset_class or "").strip())
        if not bucket_en:
            continue
        try:
            close = int(row.close_rappen)
        except (TypeError, ValueError):
            continue
        if close <= 0:
            continue
        row_ccy = str(getattr(row, "currency", "") or "").upper()
        by_source.setdefault(bucket_en, {}).setdefault(str(row.source or ""), []).append(
            (str(row.price_date), close, row_ccy)
        )
    chosen_source, price_conflicts = _choose_price_sources(by_source)

    by_class: dict[str, dict[str, int]] = {}
    bucket_currencies: dict[str, set[str]] = {}
    first_seen: dict[str, dict[str, str]] = {}  # H-294 C294-05: Waehrung je Beobachtung
    bucket_proxies: dict[str, set] = {}  # H-306: neutrale Proxy-Bezeichnung je Reihe
    bucket_kinds: dict[str, set] = {}  # H-318a F-2: Art der Ersatzreihe
    for bucket_en, source in chosen_source.items():
        for price_date, close, row_ccy in sorted(by_source[bucket_en][source]):
            by_class.setdefault(bucket_en, {})[price_date] = close
            bucket_currencies.setdefault(bucket_en, set()).add(row_ccy)
            first_seen.setdefault(bucket_en, {}).setdefault(row_ccy, price_date)
        bucket_proxies[bucket_en] = {proxy_neutral_name(source)}
        bucket_kinds[bucket_en] = {proxy_series_kind(source)}

    if not all(b in by_class and by_class[b] for b in BUCKETS):
        return (None, [], {})
    # H-294 C294-05: Wechselt die Notierungswaehrung innerhalb einer Reihe, darf
    # die letzte Waehrung nicht die ganze Reihe umetikettieren. Ohne
    # ausdruecklichen Uebergang (Instrument-/Serienwechsel) wird gesperrt.
    for b in BUCKETS:
        known = sorted((c for c in bucket_currencies.get(b, set()) if c), key=lambda c: first_seen[b][c])
        if len(known) > 1:
            switches = ", ".join(f"{c} ab {first_seen[b][c]}" for c in known)
            raise BacktestBlocked(
                ReasonCode.BACKTEST_RETURN_CURRENCY_SWITCH,
                f"Die Tageskurse {BUCKET_LABELS_DE[b]} wechseln die Notierungswährung ({switches}). "
                "Ohne ausdrücklichen Übergang zwischen den Reihen ist keine Rendite über den "
                "Wechsel berechenbar; der Backtest wird nicht gerechnet.",
                extra={"series": b, "currencies": known},
            )
    # Eine Reihe je Klasse hat genau eine bekannte Waehrung (sonst Ablehnung unten).
    bucket_currency = {
        b: (next(iter(c)) if len(c) == 1 else "") for b, c in bucket_currencies.items()
    }

    common = set(by_class[BUCKETS[0]].keys())
    for b in BUCKETS[1:]:
        common &= set(by_class[b].keys())

    all_common: list[Date] = []
    for ds in sorted(common):
        try:
            all_common.append(Date.fromisoformat(ds))
        except ValueError:
            continue
    # H-341 P1-1 (Tagesmodus): Ein Kurs an einem Tag, an dem die Plaetze ALLER
    # Reihen laut Kalender geschlossen sind, ist kein Handelstag, wenn keine
    # Reihe sich gegenueber dem Vortag bewegt (Anbieter fuehren z. B. den SMI
    # am geschlossenen 24. und 31.12. mit dem Vortageskurs). Er wird entfernt
    # und vermerkt. Bewegt sich eine Reihe, bleibt der Tag: die
    # Jahresentscheidung macht das Jahr dann zum Teiljahr (nie still verworfen).
    calendars = {b: series_calendar(chosen_source[b]) for b in BUCKETS}
    venues = {b: (c.calendar if c else None) for b, c in calendars.items()}
    valid_from = {b: c.valid_from for b, c in calendars.items() if c and c.valid_from}
    non_session_ignored: list[str] = []
    if all(venues.values()):
        kept: list[Date] = []
        for d in all_common:
            closed = all(is_trading_day(v, d) is False for v in venues.values())
            if closed and kept and all(by_class[b][d.isoformat()] == by_class[b][kept[-1].isoformat()]
                                       for b in BUCKETS):
                non_session_ignored.append(d.isoformat())
                continue
            kept.append(d)
        all_common = kept
        all_common, year_end_valuation, year_end_conflicts = _value_at_own_year_end(
            all_common, by_class, venues, valid_from)
    else:
        year_end_valuation, year_end_conflicts = {}, {}
    dated = [
        d for d in all_common
        if (start_year is None or d.year >= int(start_year))
        and (end_year is None or d.year <= int(end_year))
    ]
    # H-310a (a): bei gewaehltem Beginn ist der letzte gemeinsame Handelstag
    # VOR dem 1.1. des Beginnjahres der Anker (Basis, kein Renditejahr), sofern
    # er ein regulaerer Tagesschritt vor dem ersten Handelstag des Jahres ist
    # (hoechstens DAILY_MAX_GAP_DAYS). So zaehlt die erste Tagesrendite des
    # Beginnjahres (31.12. -> 2.1.) wie bei «alle Daten»; 2015–2024 explizit
    # und «alle Daten» ab dem Anker 31.12.2014 sind dieselbe Rechnung.
    if start_year is not None and dated:
        before = [d for d in all_common if d.year < int(start_year)]
        if before and (dated[0] - before[-1]).days <= DAILY_MAX_GAP_DAYS:
            dated.insert(0, before[-1])

    if len(dated) < 2:
        return (None, [], {})

    # FX-Reihen für alle benötigten Nicht-CHF-Währungen laden
    ref = str(reference_currency or CHF).upper()
    needed_ccys = {c for c in bucket_currency.values() if c and c != CHF}
    fx_series = _load_fx_to_chf(db, needed_ccys | ({ref} - {CHF}))
    fx_conflicts = getattr(fx_series, "conflicts", {})
    used_conflicts: dict[tuple[str, str], dict] = {}
    if ref != CHF and ref not in fx_series:
        raise _fx_missing(CHF, ref, f"keine Tageskursreihe {ref}/CHF")
    converted: dict[str, str] = {}
    for b in BUCKETS:
        ccy = bucket_currency.get(b)
        if not ccy:
            raise BacktestBlocked(
                ReasonCode.BACKTEST_RETURN_CURRENCY_UNKNOWN,
                f"Für die Tageskurse {BUCKET_LABELS_DE[b]} ist keine Währung hinterlegt. Ohne "
                "Währung können sie nicht in die Referenzwährung umgerechnet werden; der "
                "Backtest wird nicht gerechnet.",
                extra={"series": b},
            )
        if ccy == ref:
            continue
        if ccy != CHF and ccy not in fx_series:
            # BT-14: keine Kursreihe -> Ablehnung statt «näherungsweise als CHF».
            raise _fx_missing(ccy, ref, f"keine Tageskursreihe {ccy}/CHF")
        converted[b] = ccy

    def _to_chf(ccy: str, d_iso: str) -> float | None:
        if ccy == CHF:
            return 1.0
        dates, rate_by_date = fx_series[ccy]
        idx = bisect_right(dates, d_iso) - 1  # letzter FX-Tag <= d_iso (Forward-Fill)
        if idx < 0:
            return None  # BT-14: vor Beginn der Kursreihe
        stale_days = (Date.fromisoformat(d_iso) - Date.fromisoformat(dates[idx])).days
        if stale_days > FX_DAILY_MAX_STALENESS_DAYS:
            return None  # BT-14: Kurs zu alt, keine stille Fortschreibung
        if (ccy, dates[idx]) in fx_conflicts:
            used_conflicts[(ccy, dates[idx])] = fx_conflicts[(ccy, dates[idx])]
        return _precise_rate(ccy, rate_by_date[dates[idx]], dates[idx])

    def _fx_at(ccy: str, d_iso: str) -> float | None:
        native, base = _to_chf(ccy, d_iso), _to_chf(ref, d_iso)
        return native / base if native and base else None

    anchor = dated[0]
    series: list[tuple[Date, dict[str, float]]] = []
    for i in range(1, len(dated)):
        d_prev = dated[i - 1].isoformat()
        d_cur = dated[i].isoformat()
        ret_map: dict[str, float] = {}
        for b in BUCKETS:
            p_prev = by_class[b][d_prev]
            p_cur = by_class[b][d_cur]
            if p_prev <= 0:
                ret_map[b] = 0.0
                continue
            fx_ratio = 1.0
            ccy = converted.get(b)
            if ccy:
                # BT-14: ohne Kurs fuer einen benoetigten Stichtag Ablehnung,
                # nie Verhaeltnis 1.
                fx_prev = _fx_at(ccy, d_prev)
                if fx_prev is None:
                    raise _fx_missing(ccy, ref, f"Tageskurs {d_prev}")
                fx_cur = _fx_at(ccy, d_cur)
                if fx_cur is None:
                    raise _fx_missing(ccy, ref, f"Tageskurs {d_cur}")
                fx_ratio = fx_cur / fx_prev
            ret_map[b] = exact_bps((p_cur / p_prev) * fx_ratio - 1.0)
        series.append((dated[i], ret_map))

    fx_meta = {"converted": converted, "unconverted": [], "return_currency": ref,
               "fx_source_conflicts": _conflict_list(used_conflicts),
               "price_source_conflicts": price_conflicts,
               "series_provenance": {b: _series_provenance([bucket_currency[b]], bucket_proxies.get(b, ()),
                                                     bucket_kinds.get(b, ()))
                                     for b in BUCKETS},
               # Codex H-333 C-H333-02: Eingaben der Jahresentscheidung
               # (services.backtest_year_coverage) -- Handelsplatz je Reihe und
               # die Tage mit erfasstem Devisenkurs je benoetigter Waehrung.
               "trading_venues": venues,
               "valuation_calendar_valid_from": valid_from,
               "non_session_dates_ignored": non_session_ignored,
               # H-345 N6: Bewertungstag je Reihe an Jahresenden mit
               # verschiedenen letzten Handelstagen, und Widersprueche.
               "year_end_valuation": year_end_valuation,
               "year_end_conflicts": year_end_conflicts,
               # H-334 P2-2: nur Waehrungen, die in die Umrechnung eingehen
               # (``_fx_at``: Notierungswaehrung und, falls umgerechnet wird,
               # die Referenzwaehrung gegen CHF).
               "fx_observed_dates": {c: frozenset(fx_series[c][0])
                                     for c in sorted(set(converted.values())
                                                     | (({ref} - {CHF}) if converted else set()))
                                     if c != CHF}}
    return (anchor, series, fx_meta)


RESOLUTIONS = ("annual", "daily")


def validate_backtest_inputs(
    resolution: Any,
    benchmark_weights_bps: Mapping[str, Any] | None,
    benchmark_sub_weights_bps: Mapping[str, Any] | None,
) -> str:
    """H-292 BT-20: geschlossene Eingabedomaene statt stiller Umdeutung.

    Aufloesung nur ``annual``/``daily``; Benchmark-Gewichte ganze Zahlen
    0..10'000 bps je bekannter Klasse bzw. Sub-Anlageklasse, Summe exakt
    10'000. Sonst ``DomainError`` mit HTTP 422. Liefert die Aufloesung."""
    res = str(resolution or "").strip().lower()
    if res not in RESOLUTIONS:
        raise DomainError(
            ReasonCode.BACKTEST_RESOLUTION_INVALID,
            f"Unbekannte Auflösung «{resolution}». Zulässig sind «annual» (Jahresrenditen) "
            "und «daily» (Tageskurse).",
            http_status=422,
            extra={"resolution": str(resolution), "allowed": list(RESOLUTIONS)},
        )
    for label, weights, known in (
        ("Benchmark", benchmark_weights_bps, set(BUCKETS)),
        ("Sub-Asset-Benchmark", benchmark_sub_weights_bps, set(SUB_ASSET_CATALOG)),
    ):
        if weights is None:
            continue
        problems = sorted(str(k) for k in weights if k not in known)
        problems += sorted(
            f"{k}={v}" for k, v in weights.items()
            if k in known and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 10000)
        )
        total = sum(v for v in weights.values() if isinstance(v, int) and not isinstance(v, bool))
        if problems or total != 10000:
            raise DomainError(
                ReasonCode.BACKTEST_BENCHMARK_WEIGHTS_INVALID,
                f"{label}: Gewichte müssen ganze Zahlen zwischen 0 und 10'000 bps je bekannter "
                f"Anlageklasse sein und zusammen genau 10'000 bps (100 %) ergeben "
                f"(erhalten: Summe {total} bps"
                + (f", ungültig: {', '.join(problems)}" if problems else "") + ").",
                http_status=422,
                extra={"benchmark": label, "sum_bps": total, "invalid": problems},
            )
    return res


# H-292 BT-02 (D2): Kostenbasis des Backtests.
FEE_BASIS_AGREEMENT = "fee_agreement"
FEE_BASIS_USER_INPUT = "user_input"
FEE_BASIS_GROSS = "gross"


# H-306 Rest 6: Herkunft der Gebuehrenannahme. Massgeblich ist die
# Vereinbarung des Mandats: die im aktuellen Empfehlungslauf (der aktuellen
# Soll-Allokation) eingefrorene Fassung -- dieselbe Quelle wie der
# Ex-ante-Kostenausweis (services/cost_disclosure.py). Nur ohne einen solchen
# Lauf gilt die aktuelle Vereinbarung der Firma, ausdruecklich als «nicht
# mandatsspezifisch» gekennzeichnet.
FEE_SOURCE_MANDATE_RUN = "mandate_recommendation_run"
FEE_SOURCE_FIRM_POLICY = "firm_current_policy"
# H-318a F-1: ohne Lauf die bei der Strategie gespeicherte Kostenbasis (wie die
# Prognose, nie die heutige Policy); fehlt sie, bleibt der Backtest brutto.
FEE_SOURCE_STRATEGY_BASIS = "strategy_cost_basis"
FEE_SOURCE_STRATEGY_BASIS_MISSING = "strategy_cost_basis_not_recorded"
BACKTEST_COST_BASIS_NOT_RECORDED_TEXT = (
    "Kostenbasis der Strategie nicht gespeichert (Strategie vor der Kostenbindung berechnet): "
    "Backtest vor Gebühren; nie die heutige Gebührenvereinbarung der Firma. Strategie neu berechnen."
)


def mandate_vat_setting(db: Session, mandate: Any) -> dict[str, Any]:
    """C305-01 (Koordinator 24.12.): MWST-Status der Firma fuer den Backtest-
    Abzug -- dieselbe Abfrage und Auslegung wie Kostenausweis und Prognose
    (core.fee_agreement: TENANT_VAT_SQL, tenant_vat_from_row).
    ``{"liable": False}`` = nicht steuerpflichtig."""
    row = db.execute(text(TENANT_VAT_SQL), {"t": tenant_vat_id(getattr(mandate, "tenant_id", None))}).first()
    return tenant_vat_from_row(row) or {"liable": False}


def mandate_fee_vat(db: Session, mandate: Any) -> tuple[str, int | None]:
    """(MWST-Status, Satz | None) wie die Prognose (``vat_status_and_rate``):
    ``included`` mit Satz, sonst ``not_liable`` / ``rate_missing``."""
    return vat_status_and_rate(mandate_vat_setting(db, mandate))


def fee_agreement_annual_bps(db: Session, mandate: Any = None, target_allocation_id: Any = None) -> int | None:
    """Jährliche Dienstleistungskosten (Summe der jährlichen Sätze) aus der
    Gebührenvereinbarung (``resolve_fee_agreement``). ``None`` ohne gültige und
    vollständige Vereinbarung: dann gibt es kein «nach Gebühren gemäss
    Vereinbarung», der Backtest bleibt brutto."""
    components = fee_agreement_annual_components(db, mandate, target_allocation_id)
    if components is None:
        return None
    return min(sum(c["bps"] for c in components), 10_000)


def fee_agreement_annual_components(
    db: Session, mandate: Any = None, target_allocation_id: Any = None,
) -> list[dict[str, Any]] | None:
    """H-306 AUD-BT-10: die abgezogenen jährlichen Sätze einzeln
    (``key``, ``label``, ``bps``), damit Kundentexte genau diese Komponenten
    nennen. Produktkosten (TER) sind nicht Teil der Vereinbarung."""
    return resolve_fee_agreement(db, mandate, target_allocation_id)[0]


def resolve_fee_agreement(
    db: Session, mandate: Any = None, target_allocation_id: Any = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """(Komponenten, Herkunft). Herkunft ``FEE_SOURCE_MANDATE_RUN`` (Lauf der
    aktuellen Soll-Allokation des Mandats; dessen eingefrorene Vereinbarung,
    sonst die Fassung seiner Policy), ``FEE_SOURCE_STRATEGY_BASIS`` (Soll-Allokation
    ohne Lauf: ihre gespeicherte Kostenbasis, H-318a F-1; fehlt sie:
    ``(None, FEE_SOURCE_STRATEGY_BASIS_MISSING)``) oder ``FEE_SOURCE_FIRM_POLICY``
    (ohne Mandat/Soll-Allokation). Unvollständige Vereinbarung -> (None, None)."""
    raw, source = None, None
    if mandate is not None and target_allocation_id:
        run = resolve_current_recommendation_run(db, getattr(mandate, "id", None), target_allocation_id)
        if run is not None:
            source = FEE_SOURCE_MANDATE_RUN
            raw = getattr(run, "fee_assumptions_json", None)
            if not raw:
                policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == run.policy_id).first()
                raw = getattr(policy, "fee_model_json", None)
        if source is None:
            return _strategy_basis_components(db, target_allocation_id)
    if source is None:
        policy = (
            db.query(OptimizerPolicy)
            .filter(OptimizerPolicy.is_current == 1)
            .order_by(OptimizerPolicy.valid_from.desc(), OptimizerPolicy.version.desc())
            .first()
        )
        raw, source = getattr(policy, "fee_model_json", None), FEE_SOURCE_FIRM_POLICY
    components = _annual_components(raw)
    return (components, source) if components is not None else (None, None)



def _strategy_basis_components(db: Session, target_allocation_id: Any) -> tuple[list | None, str | None]:
    """H-318a F-1: Kostenbasis der Strategie -- ``mandate_cost_basis`` der
    Soll-Allokation (H-310c, dieselbe Quelle wie die Prognose), bei Altbestand
    ohne Basis die Policy-Version der Soll-Allokation; nie die heutige Policy.
    Gespeichert brutto -> brutto; gar keine Basis -> brutto mit Grund."""
    import json as _json

    ta = db.query(TargetAllocation).filter(TargetAllocation.id == str(target_allocation_id)).first()
    try:
        stored = _json.loads(getattr(ta, "effective_constraints_json", None) or "{}")
    except (TypeError, ValueError):
        stored = {}
    basis = stored.get("mandate_cost_basis") if isinstance(stored, Mapping) else None
    if not isinstance(basis, Mapping):
        # Altbestand ohne gespeicherte Basis: die Policy-Version, an der die
        # Strategie haengt (nicht die heutige); ohne sie brutto mit Grund.
        policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == getattr(ta, "policy_id", None)).first()
        components = _annual_components(getattr(policy, "fee_model_json", None)) if policy is not None else None
        if components is not None:
            return components, FEE_SOURCE_STRATEGY_BASIS
        return None, FEE_SOURCE_STRATEGY_BASIS_MISSING
    if basis.get("status") != "net_of_mandate_fees":
        return None, None  # gespeichert brutto (keine/ungueltige Vereinbarung): wie die Prognose
    components = [
        {"key": str(c["key"]), "label": str(c["label"]), "bps": int(c["rate_bps"])}
        for c in basis.get("components") or [] if isinstance(c, Mapping) and int(c.get("rate_bps") or 0) > 0
    ]
    return components, FEE_SOURCE_STRATEGY_BASIS


def _annual_components(raw: Any) -> list[dict[str, Any]] | None:
    try:
        agreement = parse_fee_model_json(raw, allow_legacy=True)
    except FeeAgreementInvalid:
        return None
    if not agreement or fee_agreement_gaps(agreement):
        return None
    rates = agreement.get("rates") or {}
    labels = {key: label for key, _kind, label in FEE_FIELDS}
    return [
        {"key": k, "label": labels[k], "bps": int(rates[k])}
        for k in ANNUAL_FEE_KEYS if k in rates and int(rates[k]) > 0
    ]
