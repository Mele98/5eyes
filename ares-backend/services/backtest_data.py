"""H-292 BT-01: Datenquelle des Strategie-Backtests (aus backtest_strategy).

Jahres- und Tagesrenditen je Anlageklasse bzw. Sub-Anlageklasse, mit Waehrung
und Basis je Renditezeile (``services.market_data.return_provenance``), und die
Umrechnung in die Referenzwaehrung des Mandats ueber die CHF-Kreuzkurse aus
``asset_class_fx_history``. Fehlende Waehrung oder fehlender Wechselkurs ->
``BacktestBlocked`` mit Reason-Code (fail-closed, nie Verhaeltnis 1, nie
«als CHF»). ``services.backtest_strategy`` exportiert die Namen weiter.
"""
from __future__ import annotations

import hashlib
import re
import sys
from bisect import bisect_right
from datetime import date as Date
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, text
from sqlalchemy.orm import Session

from core.fee_agreement import (
    ANNUAL_FEE_KEYS,
    FEE_FIELDS,
    TENANT_VAT_SQL,
    FeeAgreementInvalid,
    fee_agreement_gaps,
    fee_model_json_from_agreement,
    parse_fee_model_json,
    tenant_vat_from_row,
    tenant_vat_id,
    vat_status_and_rate,
)
from core.customer_terms import (
    ADVISOR_ACTION_LOAD_TOTAL_RETURN,
    ADVISOR_ACTION_RELOAD_SERIES,
    ADVISOR_ACTION_REVIEW_SERIES,
    DAILY_JUMP_FX_TEXT,
    DAILY_JUMP_SPLIT_SUSPECT_TEXT,
    DAILY_SERIES_SPLICE_SYMBOL_TEXT,
    FUND_SERIES_ADVISOR_ACTION,
    FUND_SERIES_BLOCK_TEXTS,
    FUND_SERIES_DAY_UNPROVEN_TEXT,
    FUND_SERIES_MIN_FULL_YEARS,
    FUND_SERIES_RESAVE_ACTION,
    FUND_SERIES_SEAL_KEY_ADVISOR_TEXT,
    ch_date,
    fx_source_conflict_notice,
    price_source_conflict_notice,
    total_return_gap_text,
    year_end_unproven_text,
)
from core.fee_schedule import WealthFee, effective_fee_bps
from core.customer_terms import year_end_unproven_text
from core.evidence import SCHEME_V1, canonical_json  # A1201c-01 (Record-Pruefwert)
from core.install_seal import FUND_SERIES_RECORD_DOMAIN, SealInvalid, SealKeyUnavailable  # H-389
from core.install_seal import seal as install_seal
from core.install_seal import verify as install_seal_verify
from core.reason_codes import DomainError, ReasonCode
from core.risk_parameter_set import ReferenceDataPackageMissing
from models.allocation import OptimizerPolicy, TargetAllocation
from models.review import Product, RecommendationPosition
from models.tenant import DEFAULT_TENANT_ID
from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory, AssetClassPriceHistory
from services.fund_nav_series import FundSeriesUnavailable, read_fund_series
from services.fund_nav_series import instant as fund_instant  # noqa: F401 - A1201 P2-4 (Backtest)
from services.market_data.return_provenance import (
    RETURN_BASIS_MODEL_ACCRUAL,
    RETURN_BASIS_PR,
    RETURN_BASIS_TR,
    proxy_neutral_name,
    proxy_series_kind,
    is_trading_day,
    resolve_row_provenance,
    source_symbol_conflict,
    series_calendar,
    series_label,
    series_source_symbol,
    total_return_gap,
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
from services.install_seal_keys import install_keyring  # H-389: Siegel des NAV-Records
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
# D1-6/PK-36: Anlageklasse eines Produkts (Stammdaten deutsch, auch «Liquidität»)
# -> Bucket. Eine Zuordnung fuer NAV-Import und Backtest.
NAV_PRODUCT_BUCKETS: dict[str, str] = {**ASSET_CLASS_DE_TO_EN, "Liquidität": "liquidity"}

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
    # H-328: Jahre ohne belegte Gesamtrendite je Reihe und Ursache.
    tr_gaps: dict[str, dict[str, list[int]]] = {}
    pr_equals_tr: set[str] = set()
    for y in years:
        for k in keys:
            cell = rows_by_year[y][k]
            bases_by_key[k].add(cell["basis"])
            gap = total_return_gap(cell["basis"], k, source=str(cell.get("source") or ""))
            if gap is not None:
                tr_gaps.setdefault(k, {}).setdefault(gap, []).append(int(y))
            elif cell["basis"] == RETURN_BASIS_PR:
                pr_equals_tr.add(k)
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
        # H-328: Reihen ohne belegte Gesamtrendite ({Reihe: {Ursache: [Jahre]}})
        # und Kursrenditen von Instrumenten ohne Ausschuettung (= Gesamtrendite).
        "total_return_gaps": {k: {c: sorted(v) for c, v in g.items()} for k, g in tr_gaps.items()},
        "price_equals_total_return_series": sorted(pr_equals_tr),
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


def daily_return_basis_fields(meta: Mapping[str, Any]) -> dict:
    """H-328: ``return_basis``/``return_basis_by_series`` des Tagesmodus. Ohne
    jede belegte Herkunft (Altbestand) keine Basis je Reihe -- der Hinweis
    lautet dann «Renditebasis nicht hinterlegt» (nichts geraten)."""
    by_series = dict(meta.get("return_basis_by_series") or {})
    if not any(v is not None for v in by_series.values()):
        return {"return_basis": None}
    return {"return_basis": _aggregate_basis(set(by_series.values())), "return_basis_by_series": by_series}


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
    """AUD-BT-07 / H-328 A1: Kundenhinweis auf widerspruechliche Kurse an
    verwendeten Stichtagen -- ohne Quellcodes (Text: core/customer_terms.py);
    Einzelheiten: ``fx_conflict_detail`` (Beratung) und ``fx_source_conflicts`` (API)."""
    items = list(conflicts)
    return fx_source_conflict_notice(len(items)) if items else None


def fx_conflict_detail(conflicts: Iterable[Mapping[str, Any]]) -> str | None:
    """Technische Angaben fuer die Beratung (nie im Kunden-PDF)."""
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


def price_source_key(source: str, observations: int) -> tuple:
    """Rangschluessel nach ``PRICE_SOURCE_PRIORITY_VERSION`` (kleiner = besser)."""
    return (_fx_source_rank(source)[0], -int(observations), str(source))


def _choose_price_sources(
    by_source: Mapping[str, Mapping[str, list]],
) -> tuple[dict[str, str], list[dict]]:
    chosen: dict[str, str] = {}
    conflicts: list[dict] = []
    for bucket in sorted(by_source):
        ranked = sorted(by_source[bucket].items(), key=lambda item: price_source_key(item[0], len(item[1])))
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


def _expected_price_conflict(item: Mapping[str, Any]) -> bool:
    """Normalbetrieb: historische Reihe (``backfill:``) gewaehlt, daneben nur
    Zeilen des Tagesabrufs (``daily:``) -- erwartet, kein Kundenhinweis."""
    return (_fx_source_rank(item["chosen"]["source"])[0] == 0
            and all(_fx_source_rank(i["source"])[0] == 1 for i in item["ignored"]))


def price_source_conflict_note(conflicts: Iterable[Mapping[str, Any]]) -> str | None:
    """H-310a (c) / H-328 A1: Kundenhinweis auf Tageskurse einer Klasse aus
    mehreren Abrufen -- ohne Quellcodes und Ticker (Text:
    core/customer_terms.py). Der erwartete Fall «historische Reihe vor
    Tagesabruf» ergibt keinen Hinweis; Einzelheiten stehen in
    ``price_source_conflict_detail`` (Beratung) und ``price_source_conflicts`` (API)."""
    items = [i for i in conflicts if not _expected_price_conflict(i)]
    if not items:
        return None
    labels = [BUCKET_LABELS_DE.get(i["series"], i["series"]) for i in items]
    # Gleiche Stufe -> die Reihe mit den meisten Kursen gewinnt («vollstaendiger»).
    same_rank = all(
        _fx_source_rank(i["chosen"]["source"])[0] == _fx_source_rank(x["source"])[0]
        for i in items for x in i["ignored"]
    )
    return price_source_conflict_notice(labels, most_complete=same_rank)


def price_source_conflict_detail(conflicts: Iterable[Mapping[str, Any]]) -> str | None:
    """Technische Angaben fuer die Beratung (nie im Kunden-PDF)."""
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
# ---------------------------------------------------------------------------
# H-328 P0-1a/b: Herkunft, Nahtstellen und Spruenge der Tagesreihe
# ---------------------------------------------------------------------------
class DailySegment(tuple):
    """(provider, return_basis, adjustment_as_of, symbol, raw_close_rappen)."""

    __slots__ = ()


def _row_segment(row: Any) -> DailySegment:
    raw = getattr(row, "raw_close_rappen", None)
    return DailySegment((
        getattr(row, "provider", None), getattr(row, "return_basis", None),
        getattr(row, "adjustment_as_of", None), getattr(row, "symbol", None),
        int(raw) if raw is not None else None,
    ))


_SPLICE_TEXTS = {
    "legacy_mixed": "Kurse ohne Herkunftsangabe (Altbestand) und Kurse mit Herkunft",
    "provider": "Kurse verschiedener Anbieter",
    "basis": "Kurse mit und ohne Ausschüttungen",
    "adjustment": "bereinigte Kurse aus verschiedenen Abrufständen",
    "symbol": DAILY_SERIES_SPLICE_SYMBOL_TEXT,
}


def daily_series_provenance(series: str, segments: Mapping[str, DailySegment], *,
                            source: str | None = None) -> dict:
    """Herkunft einer Tagesreihe im Fenster: ``{"return_basis", "provider",
    "symbol", "adjustment_as_of", "first_date", "last_date"}``; Altbestand
    ohne Herkunft: alle Angaben None («Basis unbekannt», nichts geraten).
    Segmente, die nicht zusammenpassen, sperren (BACKTEST_DAILY_SERIES_SPLICED):
    verschiedene Anbieter oder Basen, Altbestand neben belegten Zeilen, bei
    TR verschiedene Bereinigungsstaende (die Skala einer bereinigten Reihe
    gilt nur innerhalb eines Abrufstands). Ein solcher Befund steht als
    ``BacktestBlocked`` unter ``"finding"`` (Herkunft dann unbekannt).

    H-343 (C-H343-04): das Symbol wird JE ZEILE geprueft, nie aus der ersten
    Zeile uebernommen. Befund ``symbol``, wenn eine belegte Zeile kein Symbol
    traegt, ein anderes als die Quelle ``source`` vorgibt oder -- ohne Vorgabe
    der Quelle -- die Zeilen verschiedene Symbole tragen; an jeder Stelle der
    Reihe, auch in der Mitte."""
    dates = sorted(segments)
    out = {"return_basis": None, "provider": None, "symbol": None, "adjustment_as_of": None,
           "first_date": dates[0] if dates else None, "last_date": dates[-1] if dates else None}
    if not dates:
        return out
    kinds = {(seg[0], seg[1]) for seg in segments.values()}
    legacy = any(p is None or b is None for p, b in kinds)
    cause = None
    if legacy and len(kinds) > 1:
        cause = "legacy_mixed"
    elif not legacy and len({p for p, _b in kinds}) > 1:
        cause = "provider"
    elif not legacy and len({b for _p, b in kinds}) > 1:
        cause = "basis"
    elif not legacy and next(iter(kinds))[1] == RETURN_BASIS_TR and len({seg[2] for seg in segments.values()}) > 1:
        cause = "adjustment"
    elif not legacy and _symbol_mismatch(segments, series_source_symbol(source)):
        cause = "symbol"
    if cause is not None:
        # H-328 P2-1: Befund statt sofortiger Sperre -- sperren nur Reihen mit
        # Gewicht (``daily_series_blocked``); Herkunft dann «unbekannt».
        out["finding"] = _splice_blocked(series, segments, cause)
        return out
    if legacy:
        return out
    first = segments[dates[0]]
    out.update(provider=first[0], return_basis=first[1], symbol=first[3],
               adjustment_as_of=first[2] if first[1] == RETURN_BASIS_TR else None)
    return out


def _symbol_mismatch(segments: Mapping[str, DailySegment], expected: str | None) -> bool:
    """H-343 (C-H343-04): je Zeile -- fehlendes Symbol, Abweichung von der
    Vorgabe der Quelle oder (ohne Vorgabe) mehr als ein Symbol."""
    symbols = [seg[3] for seg in segments.values()]
    if any(sym is None for sym in symbols):
        return True
    if expected is not None:
        return any(sym != expected for sym in symbols)
    return len(set(symbols)) > 1


def _splice_blocked(series: str, segments: Mapping[str, DailySegment], cause: str) -> BacktestBlocked:
    key = {"legacy_mixed": lambda g: (g[0] is None or g[1] is None), "provider": lambda g: g[0],
           "basis": lambda g: g[1], "adjustment": lambda g: g[2], "symbol": lambda g: g[3]}[cause]
    parts: list[dict] = []
    for d in sorted(segments):
        k = key(segments[d])
        if not parts or parts[-1]["key"] != k:
            parts.append({"key": k, "from": d, "to": d})
        else:
            parts[-1]["to"] = d
    shown = " / ".join(f"{ch_date(p['from'])}–{ch_date(p['to'])}" for p in parts[:4])
    return BacktestBlocked(
        ReasonCode.BACKTEST_DAILY_SERIES_SPLICED,
        f"Die Tageskurse {BUCKET_LABELS_DE.get(series, series)} bestehen aus Abschnitten, die nicht "
        f"zusammenpassen ({_SPLICE_TEXTS[cause]}; Abschnitte {shown}). Solche Abschnitte werden nicht "
        "verkettet, weil an der Nahtstelle ein Kurssprung ohne Marktbewegung entstehen kann; der "
        "Backtest wird nicht gerechnet.",
        extra={"series": series, "cause": cause, "advisor_action": ADVISOR_ACTION_RELOAD_SERIES,
               "segments": [{"from": p["from"], "to": p["to"], "key": str(p["key"])} for p in parts]},
    )


# Plausibilitaetsschranke je Anlageklasse fuer die Tagesbewegung des
# bereinigten Kurses in Notierungswaehrung. Begruendung: rund das 1.3- bis
# 1.5-fache der groessten Tagesbewegung der Standard-Ersatzreihen im Datenabzug
# des Pruefers H-328 (12/2018-12/2026): Aktien Welt 16.3.2020 −11.4 %,
# Immobilienaktien USA 16.3.2020 −17.7 %, Gold 30.1.2026 −10.3 %, Anleihen USA
# 12.3.2020 −4.0 %, Geldmarkt USA unter 0.1 %. Eine Bewegung darueber wird
# geprueft, nicht verworfen: bestaetigt der Rohkurs sie (bis auf eine
# Ausschuettung am Ex-Tag, DAILY_JUMP_DISTRIBUTION_TOLERANCE), ist sie eine
# Marktbewegung und wird nur markiert (``price_jump_checks``). Sonst
# (Bereinigungssprung ohne Rohkursbewegung, Split-Verhaeltnis, kein Rohkurs
# belegt) wird das Fenster gesperrt.
DAILY_JUMP_THRESHOLDS: dict[str, float] = {
    "equities": 0.15,
    "bonds": 0.06,
    "real_estate": 0.25,
    "alternatives": 0.15,
    "liquidity": 0.02,
}
# Groesste Ausschuettung am Ex-Tag der Standard-Ersatzreihen 2019-2026: 2.2 %
# des Vortageskurses (Aktien Schweiz, USD-Indexfonds); 3 % laesst Spielraum fuer
# Jahresausschuettungen, ohne einen Bereinigungssprung zu verdecken.
DAILY_JUMP_DISTRIBUTION_TOLERANCE = 0.03
# Wechselkurse: geprueft JE BEIN (Kurs der Waehrung gegen CHF), nie auf dem
# Kreuzkurs, symmetrisch als Faktor 1.3 in beide Richtungen: Sperre, wenn
# max(a, b) / min(a, b) > 13/10, d. h. Anstieg ueber +30 % oder Rueckgang ueber
# 1 - 10/13 = 23.0769... % (Kehrwert, nicht 23 %). H-343 (C-H343-02): exakt
# als Ganzzahlvergleich auf den Festkommakursen (x10000), ``fx_leg_jump``;
# frueher Gleitkomma-Logarithmus, der 13'000 -> 10'000 am Rand sperrte.
# Die groesste Tagesbewegung einer Hauptwaehrung gegen CHF seit 1971 ist die
# Aufhebung des Mindestkurses am 15.1.2015 (Schlusskurse 15./16.1.2015:
# EURCHF 1.2008 -> 0.9942 = ln −0.189, USDCHF 1.01893 -> 0.8544 = ln −0.176;
# im Datenabzug H-328 ab 2018 hoechstens −4.1 %). Der Kreuzkurs eines
# EUR-Mandats mit CHF-Reihen bewegte sich +20.8 % -- ein echter Markttag,
# kein Datenfehler (Pruefer A1177 A2). Ein groesserer Schritt eines Beins ist
# ein Datenfehler (z. B. vertauschte Quotierung) -> Sperre.
DAILY_FX_LEG_JUMP_FACTOR = (13, 10)  # Faktor 1.3 als Bruch (Zaehler, Nenner)


def fx_leg_jump(prev_x10000: int, cur_x10000: int) -> bool:
    """H-343 (C-H343-02): ``True``, wenn sich ein positiver Festkommakurs
    (x10000) an einem Tag um mehr als den Faktor 13/10 aendert -- exakt
    ``10 * max(a, b) > 13 * min(a, b)``, in beide Richtungen gleich."""
    num, den = DAILY_FX_LEG_JUMP_FACTOR
    a, b = int(prev_x10000), int(cur_x10000)
    return den * max(a, b) > num * min(a, b)


# Uebliche Split- und Zusammenlegungsverhaeltnisse (Rohkursverhaeltnis
# nach/vor) als Bruch p/q.
_SPLIT_RATIOS: tuple[tuple[int, int], ...] = (
    (1, 10), (1, 5), (1, 4), (1, 3), (1, 2), (2, 3), (3, 2), (2, 1), (3, 1), (4, 1), (5, 1), (10, 1))
# H-343 (C-H343-03): Splitverdacht nur, wenn die Rundungsintervalle beider
# Rohkurse (je +-0.5 der kleinsten Kurseinheit, Rappen) ein Paar im exakten
# Verhaeltnis p/q enthalten: es gibt alt' in [alt-1/2, alt+1/2] und neu' in
# [neu-1/2, neu+1/2] mit q*neu' = p*alt' genau dann, wenn
# 2*|q*neu - p*alt| <= p + q (Ganzzahlvergleich, keine Mindesttoleranz).
# Ohne Beleg eines Split-Ereignisses heisst das Ergebnis Splitverdacht.
DAILY_JUMP_POLICY_VERSION = (
    "daily-jump-check.v3:eq15,bd6,re25,alt15,liq2;fx-leg-vs-chf-factor13/10-int;dist3;"
    "split-suspect-rounding-interval-int;raw-close-confirmation;weighted-series-only;symbol-per-row"
)


def _split_like(raw_prev: int, raw_cur: int) -> bool:
    """Splitverdacht (H-343 C-H343-03): die Rundungsintervalle beider
    Rohkurse schneiden ein Split-Verhaeltnis p/q, exakt in Ganzzahlen."""
    alt, neu = int(raw_prev), int(raw_cur)
    return any(2 * abs(q * neu - p * alt) <= p + q for p, q in _SPLIT_RATIOS)


def _check_jump(series: str, d_prev: str, d_cur: str, ratio: float,
                segments: Mapping[str, DailySegment]) -> dict:
    """Bewegung ueber der Schranke: Marktbewegung (markiert) oder Befund
    (``"finding"``: ``BacktestBlocked``; sperrt nur Reihen mit Gewicht)."""
    raw_prev = segments.get(d_prev, DailySegment((None,) * 5))[4]
    raw_cur = segments.get(d_cur, DailySegment((None,) * 5))[4]
    raw_ratio = raw_cur / raw_prev if raw_prev and raw_cur else None
    if raw_ratio is None:
        cause = "raw_close_missing"
    elif _split_like(raw_prev, raw_cur):
        cause = "split_suspect"
    elif abs(ratio / raw_ratio - 1.0) > DAILY_JUMP_DISTRIBUTION_TOLERANCE:
        cause = "adjustment_jump"
    else:
        return {"series": series, "date": d_cur, "previous_date": d_prev,
                "move_bps": exact_bps(ratio - 1.0), "raw_move_bps": exact_bps(raw_ratio - 1.0),
                "verdict": "market_move"}
    return {"series": series, "date": d_cur, "previous_date": d_prev,
            "move_bps": exact_bps(ratio - 1.0),
            "raw_move_bps": exact_bps(raw_ratio - 1.0) if raw_ratio is not None else None,
            "verdict": cause, "finding": _jump_blocked(series, d_prev, d_cur, ratio, cause, raw_ratio)}


_JUMP_TEXTS = {
    "raw_close_missing": "ohne belegten Rohkurs (Altbestand), daher nicht als Marktbewegung prüfbar",
    "split_suspect": DAILY_JUMP_SPLIT_SUSPECT_TEXT,
    "adjustment_jump": "ohne entsprechende Bewegung des Rohkurses (Bereinigungssprung, keine Marktbewegung)",
    "fx_jump": DAILY_JUMP_FX_TEXT,
}


def _jump_blocked(series: str, d_prev: str, d_cur: str, ratio: float, cause: str,
                  raw_ratio: float | None = None) -> BacktestBlocked:
    if series.startswith("fx:"):
        label = f"Wechselkurs {series[3:]}"
    else:
        label = f"Tageskurs {BUCKET_LABELS_DE.get(series, series)}"
    move = (ratio - 1.0) * 100.0
    return BacktestBlocked(
        ReasonCode.BACKTEST_DAILY_PRICE_JUMP_UNEXPLAINED,
        f"{label}: Bewegung von {move:+.2f} % vom {ch_date(d_prev)} auf den {ch_date(d_cur)}, "
        f"{_JUMP_TEXTS[cause]}. Ein Zeitraum mit einer unerklärten Kursbewegung wird nicht gerechnet.",
        extra={"series": series, "date": d_cur, "previous_date": d_prev, "cause": cause,
               "advisor_action": ADVISOR_ACTION_REVIEW_SERIES,
               "move_bps": exact_bps(ratio - 1.0),
               "raw_move_bps": exact_bps(raw_ratio - 1.0) if raw_ratio is not None else None},
    )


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
    provenance_by_source: dict[tuple[str, str], dict[str, DailySegment]] = {}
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
        # H-328 P0-1a: Herkunft je Zeile (Altbestand: alles None).
        provenance_by_source.setdefault((bucket_en, str(row.source or "")), {})[str(row.price_date)] = (
            _row_segment(row)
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

    # H-328 P0-1a: Herkunft je Reihe im verwendeten Fenster; Segmente
    # verschiedener Basis, Anbieter oder Bereinigungsstaende -> Ablehnung.
    window_lo, window_hi = dated[0].isoformat(), dated[-1].isoformat()
    # int4c I-5 (H-349 P2-INT-1): am fortgeschriebenen Jahresschluss E(Y)
    # (H-345 N6) hat eine Reihe mit frueherem L_i(Y) keinen eigenen Kurs; Rohkurs
    # und Datum fuer die Sprungpruefung sind die ihres letzten Handelstags.
    own_day = {b: {} for b in BUCKETS}
    for per_series in year_end_valuation.values():
        end_iso = max(per_series.values())
        for b, own_iso in per_series.items():
            if own_iso != end_iso:
                own_day[b][end_iso] = own_iso
    segments = {
        b: {d: seg for d, seg in provenance_by_source[(b, chosen_source[b])].items()
            if own_day[b].get(window_lo, window_lo) <= d <= window_hi}
        for b in BUCKETS
    }
    daily_provenance = {b: daily_series_provenance(b, segments[b], source=chosen_source[b]) for b in BUCKETS}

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

    def _to_chf_x10000(ccy: str, d_iso: str) -> int | None:
        """Festkommakurs (x10000) des Speichers; ``rate_by_date`` traegt ihn
        als ganzzahligen Speicherwert / 10000, die Rundung stellt ihn exakt her."""
        rate = _to_chf(ccy, d_iso)
        return int(round(rate * 10000)) if rate else None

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

    # H-328 A2: Sprungpruefung je Bein (Waehrung gegen CHF), einmal je Tag.
    leg_findings: dict[tuple[str, str], BacktestBlocked | None] = {}

    def _leg_finding(leg: str, d_prev: str, d_cur: str) -> BacktestBlocked | None:
        key = (leg, d_cur)
        if key not in leg_findings:
            prev, cur = _to_chf_x10000(leg, d_prev), _to_chf_x10000(leg, d_cur)
            jump = bool(prev and cur) and fx_leg_jump(prev, cur)
            leg_findings[key] = (_jump_blocked(f"fx:{leg}/CHF", d_prev, d_cur, cur / prev, "fx_jump")
                                 if jump else None)
        return leg_findings[key]

    anchor = dated[0]
    series: list[tuple[Date, dict[str, float]]] = []
    jump_checks: list[dict] = []
    # H-328 P2-1: Befunde je Reihe; sperren nur Reihen mit Gewicht.
    findings: dict[str, list[BacktestBlocked]] = {
        b: [daily_provenance[b].pop("finding")] for b in BUCKETS if "finding" in daily_provenance[b]
    }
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
                for leg in sorted({ccy, ref} - {CHF}):
                    leg_finding = _leg_finding(leg, d_prev, d_cur)
                    if leg_finding is not None:
                        findings.setdefault(b, []).append(leg_finding)
            native_ratio = p_cur / p_prev
            if abs(native_ratio - 1.0) > DAILY_JUMP_THRESHOLDS[b]:
                check = _check_jump(b, own_day[b].get(d_prev, d_prev), own_day[b].get(d_cur, d_cur),
                                    native_ratio, segments[b])
                if "finding" in check:
                    findings.setdefault(b, []).append(check.pop("finding"))
                jump_checks.append(check)
            ret_map[b] = exact_bps(native_ratio * fx_ratio - 1.0)
        series.append((dated[i], ret_map))

    fx_meta = {"converted": converted, "unconverted": [], "return_currency": ref,
               "fx_source_conflicts": _conflict_list(used_conflicts),
               "price_source_conflicts": price_conflicts,
               "series_provenance": {b: {**_series_provenance([bucket_currency[b]], bucket_proxies.get(b, ()),
                                                        bucket_kinds.get(b, ())),
                                         **daily_provenance[b]}
                                     for b in BUCKETS},
               # H-328: Basis je Reihe (None = Altbestand ohne Herkunft).
               "return_basis_by_series": {b: daily_provenance[b]["return_basis"] for b in BUCKETS},
               "price_sources_used": dict(chosen_source),
               "price_jump_checks": jump_checks,
               "price_jump_policy": DAILY_JUMP_POLICY_VERSION,
               # H-328 P2-1: Befunde (Naht, Sprung) je Reihe; ``daily_series_blocked``.
               "series_findings": {b: [f.as_detail() for f in fs] for b, fs in findings.items()},
               # dieselben Befunde als Ausnahme (nur intern, nicht im Ergebnis).
               "series_blockers": {b: list(fs) for b, fs in findings.items()},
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
                                     if c != CHF},
               # H-328: wie im Jahresmodus, Zeitraum = erster/letzter Kurstag.
               **_daily_total_return_fields(daily_provenance, segments)}
    return (anchor, series, fx_meta)


#: w41b (Codex C-H351-04): nur beobachtete Ereigniskurse. Gespeichert im
#: Ereignisergebnis (``observation_rule``); gebundene Altstaende tragen keinen
#: oder einen frueheren Wert und werden unveraendert gelesen.
EVENT_OBSERVATION_RULE_VERSION = (
    # w41b3 (A1190-02): v2 -- ein Wechselkurs ohne Status (beliebige Quelle),
    # der am Stichtag um mehr als 1 % vom gewaehlten abweicht, sperrt ebenfalls.
    "event-observation.v2:observed-only,carried-excluded,unknown-blocked(prices),"
    "fx-unknown-excluded-unless-conflict-over-100bp-then-blocked,"
    "tr-and-provenance-per-row,fx-conflict-over-100bp-blocked"
)
EVENT_OBSERVED = "observed"
EVENT_CARRIED = "carried"
#: w41b2: Ursache je nicht ausgewiesenem Ereignis (Schluessel der Kundentexte
#: ``CHF_EVENT_CAUSE_TEXTS``; PK «spezifischer Stressgrund»).
EVENT_CAUSE_MISSING = "kurs_fehlt"
EVENT_CAUSE_CARRIED = "fortgeschrieben"
EVENT_CAUSE_UNKNOWN = "herkunft_unbekannt"
EVENT_CAUSE_PRICE_RETURN = "ohne_gesamtrendite"
EVENT_CAUSE_CONFLICT = "quellen_widersprechen"
EVENT_CAUSE_NO_SINGLE_SOURCE = "keine_einzelne_quelle"
EVENT_CAUSE_CONSTANT = "konstant"
EVENT_CARRIED_TEXT = "fortgeschrieben/gefuellt"
EVENT_UNKNOWN_TEXT = "Herkunft unbekannt (kein Beobachtungsstatus)"


def event_row_check(bucket: str, source: str, row: Mapping[str, Any]) -> tuple[str, str] | None:
    """w41b2: ``(Ursache, Grund)`` wie ``event_row_problem``, sonst ``None``."""
    status = row.get("observation")
    if status == EVENT_CARRIED:
        return EVENT_CAUSE_CARRIED, EVENT_CARRIED_TEXT
    if status != EVENT_OBSERVED:
        return EVENT_CAUSE_UNKNOWN, EVENT_UNKNOWN_TEXT
    provider, basis, symbol = row.get("provider"), row.get("return_basis"), row.get("symbol")
    if provider is None or basis is None:
        return EVENT_CAUSE_UNKNOWN, "Herkunft unbekannt (Anbieter oder Basis fehlt)"
    if source_symbol_conflict(source, symbol):
        return EVENT_CAUSE_UNKNOWN, f"Symbol {symbol!r} widerspricht der Quelle {source}"
    gap = total_return_gap(basis, bucket, provider=provider, symbol=symbol)
    if gap is not None:
        return EVENT_CAUSE_PRICE_RETURN, f"keine Gesamtrendite ({gap})"
    return None


def event_row_problem(bucket: str, source: str, row: Mapping[str, Any]) -> str | None:
    """w41b: Grund, warum ein Stichtagskurs fuer E1/E2 nicht zaehlt, sonst ``None``.

    Je Zeile (H-343: nie die erste Zeile fuer alle): Beobachtungsstatus
    ``observed`` (``carried`` = fortgeschrieben, ``None`` = Herkunft
    unbekannt), Herkunft (Anbieter, Basis, Symbol passend zur Quelle) und
    Gesamtrendite (``total_return_gap``, #1177 v3)."""
    check = event_row_check(bucket, source, row)
    return None if check is None else check[1]


_EVENT_ROW_FIELDS = ("close_rappen", "observation", "provider", "symbol", "return_basis")


def load_event_closes(db: Session, dates: Iterable[str]) -> dict[str, dict]:
    """H-314 W4-1 (E1/E2): Schlusskurse je Anlageklasse an genau ``dates``.

    Je Klasse EINE Quelle nach ``PRICE_SOURCE_PRIORITY_VERSION`` -- dieselbe
    Wahl wie ``load_daily_returns_series`` ueber die ganze Reihe (H-310a c).
    w41b (C-H351-04): ``closes`` traegt nur Kurse, die ``event_row_problem``
    besteht; die uebrigen Stichtage stehen mit Grund in ``excluded`` (der
    Rechner sperrt dann das Ereignis, nie ein Ersatzwert, nie eine zweite
    Quelle). Returns ``{bucket: {"source", "proxy_name", "currency",
    "closes": {iso: close}, "excluded": {iso: grund}}}``; ``currency`` leer,
    wenn die Reihe keine oder mehrere Waehrungen traegt."""
    # Eine Abfrage, aggregiert: je (Klasse, Quelle, Waehrung) die Zahl der
    # Kurse (Quellenwahl ueber die ganze Reihe) und je Stichtag Kurs, Status
    # und Herkunft -- die Reihe selbst wird nicht geladen.
    wanted = sorted({str(d) for d in dates})
    h = AssetClassPriceHistory
    rows = db.query(
        h.asset_class, h.source, h.currency, func.count(h.id),
        *[func.max(case((h.price_date == d, getattr(h, f)), else_=None))
          for d in wanted for f in _EVENT_ROW_FIELDS],
    ).filter(h.close_rappen > 0).group_by(h.asset_class, h.source, h.currency).all()
    groups: dict[str, dict[str, dict]] = {}
    width = len(_EVENT_ROW_FIELDS)
    for asset_class, source, currency, count, *cells in rows:
        bucket = ASSET_CLASS_DE_TO_EN.get(str(asset_class or "").strip())
        if not bucket:
            continue
        entry = groups.setdefault(bucket, {}).setdefault(
            str(source or ""), {"count": 0, "currencies": set(), "rows": {}})
        entry["count"] += int(count or 0)
        entry["currencies"].add(str(currency or "").upper())
        for i, d in enumerate(wanted):
            row = dict(zip(_EVENT_ROW_FIELDS, cells[i * width:(i + 1) * width]))
            if row["close_rappen"] is not None:
                entry["rows"][d] = row
    out: dict[str, dict] = {}
    for bucket in sorted(groups):
        source = min(groups[bucket], key=lambda src: price_source_key(src, groups[bucket][src]["count"]))
        entry = groups[bucket][source]
        closes, excluded, causes = {}, {}, {}
        for d, row in sorted(entry["rows"].items()):
            problem = event_row_check(bucket, source, row)
            if problem is None:
                closes[d] = int(row["close_rappen"])
            else:
                causes[d], excluded[d] = problem
        out[bucket] = {
            "source": source, "proxy_name": proxy_neutral_name(source),
            "currency": next(iter(entry["currencies"])) if len(entry["currencies"]) == 1 else "",
            "closes": closes, "excluded": excluded, "excluded_cause": causes,
        }
    return out


def load_event_fx(db: Session, currencies: Iterable[str], dates: Iterable[str]) -> dict[str, dict[str, dict[str, float]]]:
    """H-314 W4-1 (E1/E2): Tageswechselkurse ``<ccy> -> CHF`` genau an
    ``dates``, je Quelle getrennt (die Wahl EINER Quelle je Ereignis trifft der
    Aufrufer). Ohne amtliche Monatsendreihe. Eine Abfrage.
    w41b (C-H351-04): nur beobachtete Kurse (``observation = observed``);
    fortgeschriebene und solche ohne Status liefert ``load_event_fx_detail``.
    Returns ``{ccy: {source: {iso: rate_to_chf}}}``."""
    return load_event_fx_detail(db, currencies, dates)[0]


def load_event_fx_detail(db: Session, currencies: Iterable[str], dates: Iterable[str]) -> tuple[dict, dict]:
    """w41b: ``(Kurse wie load_event_fx, {ccy: {source: {iso: grund}}})`` --
    die zweite Abbildung nennt die nicht verwendeten Stichtagskurse."""
    return load_event_fx_full(db, currencies, dates)[:2]


def load_event_fx_full(db: Session, currencies: Iterable[str], dates: Iterable[str]) -> tuple[dict, dict, dict]:
    """w41b3 (A1190-02): wie ``load_event_fx_detail`` plus die Kurse ohne
    Beobachtungsstatus ``{ccy: {source: {iso: rate}}}`` -- sie zaehlen nie,
    widersprechen sie dem gewaehlten Kurs um mehr als 1 %, sperren sie."""
    ccys = sorted({str(c).upper() for c in currencies if c and str(c).upper() != "CHF"})
    if not ccys:
        return {}, {}, {}
    h = AssetClassFxHistory
    rows = db.query(h.currency, h.source, h.price_date, h.rate_to_chf_x10000, h.observation).filter(
        h.currency.in_(ccys), h.price_date.in_(sorted({str(d) for d in dates}))).all()
    out: dict[str, dict[str, dict[str, float]]] = {}
    excluded: dict[str, dict[str, dict[str, str]]] = {}
    unknown: dict[str, dict[str, dict[str, float]]] = {}
    for currency, source, price_date, rate_x10000, observation in rows:
        if is_monthly_reference_fx_source(source):
            continue
        try:
            rate = int(rate_x10000) / 10000.0
        except (TypeError, ValueError):
            continue
        if rate <= 0:
            continue
        if observation != EVENT_OBSERVED:
            reason = EVENT_CARRIED_TEXT if observation == EVENT_CARRIED else EVENT_UNKNOWN_TEXT
            excluded.setdefault(str(currency), {}).setdefault(str(source or ""), {})[str(price_date)] = reason
            if observation != EVENT_CARRIED:
                unknown.setdefault(str(currency), {}).setdefault(str(source or ""), {})[str(price_date)] = rate
            continue
        out.setdefault(str(currency), {}).setdefault(str(source or ""), {})[str(price_date)] = rate
    return out, excluded, unknown


def _daily_total_return_fields(daily_provenance: Mapping[str, Mapping[str, Any]],
                               segments: Mapping[str, Mapping[str, DailySegment]] | None = None) -> dict:
    """H-343 (C-H343-04): die Positivliste «Kursrendite = Gesamtrendite» gilt
    JE ZEILE (Anbieter, Symbol, Basis der Zeile), nie nach der ersten Zeile;
    die schwerste Ursache einer Zeile gilt fuer die Reihe."""
    gaps: dict[str, dict[str, list[str]]] = {}
    pr_equals_tr: list[str] = []
    for b in BUCKETS:
        prov = daily_provenance[b]
        gap = total_return_gap(prov.get("return_basis"), b, provider=prov.get("provider"),
                               symbol=prov.get("symbol"))
        if prov.get("return_basis") is not None and segments is not None:
            row_gaps = {total_return_gap(seg[1], b, provider=seg[0], symbol=seg[3])
                        for seg in segments.get(b, {}).values()}
            gap = next((g for g in _GAP_ORDER if g in row_gaps), None)
        if gap is not None:
            gaps[b] = {gap: [str(prov.get("first_date") or ""), str(prov.get("last_date") or "")]}
        elif prov.get("return_basis") == RETURN_BASIS_PR:
            pr_equals_tr.append(b)
    return {"total_return_gaps": gaps, "price_equals_total_return_series": pr_equals_tr}


_GAP_ORDER = ("price_return", "estimated", "unknown")


def daily_series_blocked(
    meta: Mapping[str, Any],
    weights: Iterable[Mapping[str, Any] | None],
) -> BacktestBlocked | None:
    """H-328 P2-1 (Pruefer A1177): Naht- und Sprungbefunde der Tagesreihe
    sperren nur Reihen mit Gewicht > 0 in SOLL oder Benchmark -- dieselbe
    Regel wie ``total_return_blocked``. Der erste Befund (Reihenfolge der
    Anlageklassen, dann Datum) wird zur Sperre; Befunde ungewichteter Reihen
    bleiben in ``series_findings`` sichtbar (API), sperren aber nicht."""
    found = meta.get("series_blockers") or {}
    weighted = {k for w in weights if w for k, v in w.items() if int(v or 0) > 0}
    for b in BUCKETS:
        if b in weighted and found.get(b):
            return found[b][0]
    return None


def total_return_blocked(
    meta: Mapping[str, Any],
    weights: Iterable[Mapping[str, Any] | None],
    *,
    labels: Mapping[str, str] | None = None,
    scope: str = "backtest",
) -> BacktestBlocked | None:
    """H-328 (Koordinator-Entscheid 27.12.2026): Backtest, Benchmark und
    Sub-Asset-Benchmark rechnen nur mit Gesamtrenditen. Jede Reihe mit
    Gewicht > 0 in einer der ``weights`` und einer Luecke aus
    ``meta["total_return_gaps"]`` sperrt (``BACKTEST_SERIES_PRICE_RETURN_ONLY``);
    Reihen ohne Gewicht zaehlen nicht."""
    gaps = meta.get("total_return_gaps") or {}
    weighted = {k for w in weights if w for k, v in w.items() if int(v or 0) > 0}
    hit = [k for k in gaps if k in weighted]
    if not hit:
        return None
    names = dict(BUCKET_LABELS_DE)
    names.update(labels or {})
    items: list[tuple[str, str, str | None]] = []
    detail: list[dict] = []
    for k in hit:
        for cause in sorted(gaps[k], key=_GAP_ORDER.index):
            span = gaps[k][cause]
            if span and isinstance(span[0], int):
                period = f"{min(span)}–{max(span)}" if min(span) != max(span) else str(span[0])
            else:
                period = f"{ch_date(span[0])}–{ch_date(span[-1])}" if span and span[0] else None
            items.append((names.get(k) or k.replace("_", " "), cause, period))
            detail.append({"series": k, "cause": cause, "period": list(span)})
    return BacktestBlocked(
        ReasonCode.BACKTEST_SERIES_PRICE_RETURN_ONLY,
        total_return_gap_text(items, scope=scope),
        extra={"series": detail, "advisor_action": ADVISOR_ACTION_LOAD_TOTAL_RETURN},
    )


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
# H-314 W4-3 / H-324 P1-1 (b): die Staffel wirkt im Backtest pfadabhaengig
# (``resolve_fee_terms``). Dieser Grund bleibt nur fuer eine Strategie, deren
# gespeicherte Kostenbasis die Staffel noch nicht abbildete (vor H-324
# berechnet) bzw. deren Vereinbarung seither geaendert wurde: brutto, mit Grund.
FEE_SOURCE_SCHEDULE_NOT_MODELLED = "fee_schedule_not_modelled"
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
    """(Komponenten, Herkunft) wie ``resolve_fee_terms`` (eine Staffel hat
    keine festen Komponenten: ``None`` mit der Herkunft der Vereinbarung)."""
    components, source, _schedule = resolve_fee_terms(db, mandate, target_allocation_id)
    return components, source


def resolve_fee_terms(
    db: Session, mandate: Any = None, target_allocation_id: Any = None,
) -> tuple[list[dict[str, Any]] | None, str | None, dict[str, Any] | None]:
    """(Komponenten, Herkunft). Herkunft ``FEE_SOURCE_MANDATE_RUN`` (Lauf der
    aktuellen Soll-Allokation des Mandats; dessen eingefrorene Vereinbarung,
    sonst die Fassung seiner Policy), ``FEE_SOURCE_STRATEGY_BASIS`` (Soll-Allokation
    ohne Lauf: ihre gespeicherte Kostenbasis, H-318a F-1; fehlt sie:
    ``(None, FEE_SOURCE_STRATEGY_BASIS_MISSING)``) oder ``FEE_SOURCE_FIRM_POLICY``
    (ohne Mandat/Soll-Allokation). Unvollständige Vereinbarung -> (None, None).

    Dritter Wert (H-324 P1-1 b): die kanonische Vereinbarung mit Staffel
    (``core.fee_schedule.WealthFee``), sonst ``None``; die Komponenten sind
    dann ``None`` (die Staffel wirkt auf das Pfadvermoegen jedes Jahres)."""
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
            return _strategy_basis_terms(db, target_allocation_id)
    if source is None:
        policy = (
            db.query(OptimizerPolicy)
            .filter(OptimizerPolicy.is_current == 1)
            .order_by(OptimizerPolicy.valid_from.desc(), OptimizerPolicy.version.desc())
            .first()
        )
        raw, source = getattr(policy, "fee_model_json", None), FEE_SOURCE_FIRM_POLICY
    schedule = _schedule_agreement(raw)
    if schedule is not None:
        return None, source, schedule
    components = _annual_components(raw)
    return (components, source, None) if components is not None else (None, None, None)


def schedule_fee_terms(agreement: Mapping[str, Any], start_rappen: int,
                       vat_rate_bps: int | None) -> tuple[list[dict[str, Any]], Any]:
    """H-324 P1-1 (b): (Komponenten auf dem Startvermoegen, Gebuehrenfunktion).

    Die Gebuehrenfunktion (``WealthFee``) wirkt jedes Jahr auf das Vermoegen
    des Pfads am Jahresende vor Gebuehr (Konvention wie der lineare Satz);
    die Komponenten nennen die linearen Saetze und die Staffelzeile mit dem
    effektiven Rest auf ``start_rappen`` (Summe = c_eff(V0), exkl. MWST),
    nur fuer Audit und Texte."""
    rates = agreement.get("rates") or {}
    labels = {key: label for key, _kind, label in FEE_FIELDS}
    components = [{"key": k, "label": labels[k], "bps": int(rates[k])}
                  for k in ANNUAL_FEE_KEYS if k in rates and int(rates[k]) > 0]
    effective = int(effective_fee_bps(agreement, int(start_rappen)) or 0)
    applies_to = str(agreement["schedule"]["applies_to"])
    components.append({"key": applies_to, "label": f"{labels[applies_to]} (Staffel, effektiv)",
                       "bps": max(0, effective - sum(c["bps"] for c in components))})
    # Audit-Satz in ganzen bp inkl. MWST (eine Rundung, H-324 P2-1).
    audit = int(effective_fee_bps(agreement, int(start_rappen), vat_rate_bps) or 0)
    return components, WealthFee(agreement, vat_rate_bps, audit_bps=audit)


def _schedule_agreement(raw: Any) -> dict[str, Any] | None:
    """Vollstaendige Vereinbarung mit Staffel (kanonisch), sonst ``None``."""
    try:
        agreement = parse_fee_model_json(raw, allow_legacy=True)
    except FeeAgreementInvalid:
        return None
    if not agreement or not agreement.get("schedule") or fee_agreement_gaps(agreement):
        return None
    return agreement



def _strategy_basis_terms(db: Session, target_allocation_id: Any) -> tuple[list | None, str | None, dict | None]:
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
        schedule = _schedule_agreement(getattr(policy, "fee_model_json", None)) if policy is not None else None
        if schedule is not None:  # H-324 P1-1 (b): Staffel der Policy-Version der Strategie
            return None, FEE_SOURCE_STRATEGY_BASIS, schedule
        components = _annual_components(getattr(policy, "fee_model_json", None)) if policy is not None else None
        if components is not None:
            return components, FEE_SOURCE_STRATEGY_BASIS, None
        return None, FEE_SOURCE_STRATEGY_BASIS_MISSING, None
    if basis.get("status") != "net_of_mandate_fees":
        if basis.get("reason_code") == "FORECAST_FEE_SCHEDULE_NOT_MODELLED":
            # H-324 P2-3: Staffel vor ihrer Abbildung gespeichert -> eigener Grund.
            return None, FEE_SOURCE_SCHEDULE_NOT_MODELLED, None
        if basis.get("reason_code") != "FEE_SCHEDULE_CURRENCY_MISMATCH":
            return None, None, None  # gespeichert brutto (keine/ungueltige Vereinbarung): wie die Prognose
        # H-329 N1: Staffel in anderer Waehrung -- die Staffel weiterreichen, der
        # Backtest weist sie mit Grund ab (brutto), wie die Prognose.
    if isinstance(basis.get("fee_schedule"), Mapping) or basis.get("reason_code") == "FEE_SCHEDULE_CURRENCY_MISMATCH":
        # H-324 P1-1 (b): gespeichert ist der Ersatzsatz der Prognose; der
        # Backtest rechnet die Staffel selbst -- aus der Policy-Fassung der
        # Strategie, nur wenn sie die gespeicherte Vereinbarung ist (Pruefwert).
        policy = db.query(OptimizerPolicy).filter(OptimizerPolicy.id == getattr(ta, "policy_id", None)).first()
        raw = getattr(policy, "fee_model_json", None)
        schedule = _schedule_agreement(raw)
        canonical = fee_model_json_from_agreement(schedule) if schedule is not None else None
        if canonical is None or _sha256(canonical) != basis.get("fee_agreement_sha256"):
            return None, FEE_SOURCE_SCHEDULE_NOT_MODELLED, None
        return None, FEE_SOURCE_STRATEGY_BASIS, schedule
    components = [
        {"key": str(c["key"]), "label": str(c["label"]), "bps": int(c["rate_bps"])}
        for c in basis.get("components") or [] if isinstance(c, Mapping) and int(c.get("rate_bps") or 0) > 0
    ]
    return components, FEE_SOURCE_STRATEGY_BASIS, None


def _sha256(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


def _annual_components(raw: Any) -> list[dict[str, Any]] | None:
    try:
        agreement = parse_fee_model_json(raw, allow_legacy=True)
    except FeeAgreementInvalid:
        return None
    if not agreement or fee_agreement_gaps(agreement):
        return None
    if agreement.get("schedule"):
        # H-314 W4-3: eine Staffel ist kein linearer Satz -- hier nie still
        # ohne sie (der Backtest liest sie ueber ``resolve_fee_terms``).
        return None
    rates = agreement.get("rates") or {}
    labels = {key: label for key, _kind, label in FEE_FIELDS}
    return [
        {"key": k, "label": labels[k], "bps": int(rates[k])}
        for k in ANNUAL_FEE_KEYS if k in rates and int(rates[k]) > 0
    ]


# ---------------------------------------------------------------------------
# PK-36 (H-361 Paket 7, H-328 P0-2b): eigene Fonds im Jahres-Backtest
# ---------------------------------------------------------------------------
# Eine Position der Soll-Strategie, deren Produkt im Mandanten eine
# freigegebene NAV-Reihe hat, rechnet mit der Gesamtrendite dieser Reihe statt
# mit der Ersatzreihe ihrer Anlageklasse («Sleeve» im Bucket, Gewicht =
# Bucketgewicht x Anteil der Position im Bucket, exakt als Bruch).
#
# Entscheide (H-361 PK-36, Codex H-356 «Paket 7»):
# * Jahresrendite der Fondsreihe = TR(L_Y) / TR(L_Y-1) - 1 mit L_Y = letzter
#   Bewertungstag des Jahres laut dem Bewertungskalender der Reihe; beide
#   Werte muessen genau an diesem Tag vorliegen (nie ein Nachbarwert).
# * Fremdwaehrung: beobachteter Wechselkurs (``observation = observed``,
#   #1190) am letzten Tag <= L_Y im selben Fenster wie die Klassenreihen
#   (``FX_YEAR_END_WINDOW_DAYS``); fortgeschriebene Kurse und solche ohne
#   Status zaehlen nicht.
# * Mischung (Variante b, ausdruecklich deklariert): Jahre VOR dem ersten Wert
#   der Reihe rechnen mit der Ersatzreihe der Anlageklasse, je Jahr gespeichert
#   und im PDF ausgewiesen («Fondsdaten ab JJJJ, davor Ersatzreihe»,
#   Methodenwechsel). Fehlt danach ein Jahr (Luecke am Jahresende, Reihe nicht
#   bis zum Ende des Zeitraums nachgefuehrt, Kurs fehlt) wird gesperrt -- nie
#   still die Ersatzreihe.
# * Mindestabdeckung: FUND_SERIES_MIN_FULL_YEARS volle Kalenderjahre. Mit
#   weniger Fondsjahren traegt die Reihe zu Volatilitaet und Verlust kaum bei;
#   die Position rechnet dann ganz mit der Ersatzreihe, ebenfalls deklariert.
# * PR ohne bestaetigt vollstaendige Ausschuettungen: Sperre (TR-Regel #1177).
FUND_SLEEVE_PREFIX = "fund:"
FUND_SERIES_TENANT_MISSING = "tenant_missing"
# A1201b P2-2: gespeicherter Depot-Check ohne gespeicherte Fondsrenditen (Altbestand).
FUND_SERIES_NOT_REPRODUCIBLE = "not_reproducible"
FUND_SERIES_METHOD_VERSION = "fund-series.v1:tr-at-calendar-year-end,observed-fx,proxy-before-inception,min-3y"


def _natural_key(text: str) -> tuple:
    """Natuerliche Sortierung («Tranche 2» vor «Tranche 11»), ohne Gross/klein."""
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part)
                 for part in re.split(r"(\d+)", str(text or "").casefold()) if part)


def fund_position_order(bucket: str, label: str, product_id: str) -> tuple:
    """A1201b P3-3: eine Reihenfolge der Positionen mit eigenem Fonds fuer App,
    Backtest- und Depot-Check-PDF: Anlageklasse (Reihenfolge der Buckets),
    Bezeichnung natuerlich sortiert, dann Produkt-ID (eindeutig)."""
    rank = BUCKETS.index(bucket) if bucket in BUCKETS else len(BUCKETS)
    return (rank, _natural_key(label), str(product_id))


def soll_fund_positions(db: Session, mandate: Any, target_allocation: Any, *,
                        known_at: str | None = None, strict_tenant: bool = False,
                        replay: list | None = None) -> list[dict[str, Any]]:
    """Positionen des Laufs der aktuellen Soll-Allokation, deren Produkt im
    Mandanten des Mandats eine NAV-Reihe hat: ``[{product_id, label, bucket,
    share (Anteil im Bucket, Bruch), snapshot | unavailable}]``. Leer ohne
    Lauf oder ohne Reihe (dann rechnet der Backtest wie bisher).

    A1201 P3-6: ``strict_tenant`` (Mehrfirmenbetrieb, strikte Trennung): ein
    Mandat ohne Firma wird nicht still der Standardfirma zugeordnet -- unter
    PG-RLS laese eine Sitzung einer anderen Firma dort nichts, und der
    Backtest rechnete still ohne Fondsreihe. Hat der Lauf Positionen, wird
    gesperrt (``tenant_missing``).

    A1201b P2-2: ``replay`` = gespeicherte Bindung eines Depot-Checks
    (``fund_series_binding``): die Positionen rechnen mit den damals
    gespeicherten Renditen und Kursen, nie mit den heutigen Daten. Eine
    Position ohne gespeicherte Reihe hatte damals keine (Ersatzreihe)."""
    # Mandant wie der Produktpool des Empfehlungslaufs (mandate.tenant_id,
    # sonst die Standardfirma; services.product_eligibility.mandate_tenant_id).
    tenant_id = getattr(mandate, "tenant_id", None) or DEFAULT_TENANT_ID
    run = resolve_current_recommendation_run(db, getattr(mandate, "id", None), getattr(target_allocation, "id", None))
    if run is None:
        return []
    rows = (db.query(RecommendationPosition.product_id, RecommendationPosition.target_weight_bps, Product.asset_class,
                     Product.product_name)
            .join(Product, Product.id == RecommendationPosition.product_id)
            .filter(RecommendationPosition.run_id == run.id).all())
    weight: dict[str, int] = {}
    meta: dict[str, tuple[str, str]] = {}
    bucket_total: dict[str, int] = {}
    for product_id, w, asset_class, name in rows:
        bucket = NAV_PRODUCT_BUCKETS.get(str(asset_class or "").strip())
        if bucket is None or int(w or 0) <= 0:
            continue
        pid = str(product_id)
        weight[pid] = weight.get(pid, 0) + int(w)
        meta[pid] = (bucket, str(name or ""))
        bucket_total[bucket] = bucket_total.get(bucket, 0) + int(w)
    if weight and strict_tenant and not getattr(mandate, "tenant_id", None):
        return [{"product_id": None, "label": "", "bucket": None, "share": Fraction(0),
                 "series": FundSeriesUnavailable(FUND_SERIES_TENANT_MISSING, "")}]
    if replay is None:
        series: Mapping[str, Any] = read_fund_series(db, str(tenant_id), sorted(weight), known_at=known_at)
    else:
        series = _replayed_series(replay, sorted(weight))
    order = sorted(series, key=lambda pid: fund_position_order(meta[pid][0], meta[pid][1], pid))
    return [{"product_id": pid, "label": meta[pid][1], "bucket": meta[pid][0],
             "share": Fraction(weight[pid], bucket_total[meta[pid][0]]), "series": series[pid]}
            for pid in order]


def _replayed_series(rows: Iterable, product_ids: Iterable[str]) -> dict[str, Any]:
    """Gespeicherte Bindung -> je Produkt die gespeicherte Rechengrundlage
    (``fund_series_record``) bzw. die damalige Sperre. Eine Zeile ohne
    gespeicherte Renditen (Altbestand) ist nicht reproduzierbar (Sperre mit
    eigenem Grund, nie still mit heutigen Daten gerechnet)."""
    stored = {str(row[0]): row for row in rows or () if isinstance(row, (list, tuple)) and len(row) >= 4}
    out: dict[str, Any] = {}
    for pid in product_ids:
        row = stored.get(pid)
        if row is None:
            continue  # damals ohne Reihe: Ersatzreihe wie damals
        if row[2] == "unavailable":
            out[pid] = FundSeriesUnavailable(str(row[3]), str(row[1]))
        else:
            problem = _record_problem(row) if len(row) >= 6 else FUND_SERIES_RETURNS_MISSING
            out[pid] = (dict(row[5]) if problem is None
                        else FundSeriesUnavailable(FUND_SERIES_NOT_REPRODUCIBLE, str(row[1]), problem))
    return out


# H-396 (A1210c-12): Grund einer Sperre «nicht reproduzierbar» -- Kundentext
# und Beraterhinweis je Grund (die Ursache ``not_reproducible`` bleibt).
FUND_SERIES_RETURNS_MISSING = "returns_missing"
FUND_SERIES_SEAL_INVALID = "seal_invalid"
FUND_SERIES_SEAL_KEY_UNAVAILABLE = "seal_key_unavailable"


def _record_bound_to_row(row: Sequence[Any]) -> bool:
    return _record_problem(row) is None


def _record_problem(row: Sequence[Any]) -> Optional[str]:
    """A1201c-01 / H-389: ein gespeicherter Record gilt nur mit gueltigem
    Siegel der Installation (``core.install_seal``, Schluessel-ID im Ring;
    typisiert kanonisch) UND passend zu seiner Bindungszeile (Reihe, Version,
    Zustands- und Punkte-Pruefwert). Sonst ist er nicht reproduzierbar (Sperre
    mit Grund), nie still gerechnet.

    Das Siegel ist geschluesselt (HMAC mit dem Installationsschluessel): wer
    nur Schreibrecht auf die Datenbank hat, kann einen geaenderten Record nicht
    neu versiegeln. Nach einer KEK-Rotation bleibt ein alter Record pruefbar,
    solange seine Schluessel-ID im Ring steht (TENANT_MASTER_KEK_RETIRED)."""
    record = row[5]
    if not isinstance(record, Mapping):
        return FUND_SERIES_RETURNS_MISSING  # Altbestand ohne gespeicherte Rechengrundlage
    series = record.get("series")
    if not isinstance(series, Mapping):
        return FUND_SERIES_SEAL_INVALID
    bound = (series.get("series_id"), series.get("version"), series.get("state_sha256"), series.get("points_sha256"))
    if (record.get("record") != FUND_SERIES_RECORD_VERSION or tuple(row[1:5]) != bound
            or isinstance(row[2], bool) or isinstance(series.get("version"), bool)):
        return FUND_SERIES_SEAL_INVALID  # andere Fassung bzw. nicht an die Zeile gebunden: nicht pruefbar
    if not record.get("seal_key_id") or not record.get("seal"):
        return FUND_SERIES_SEAL_INVALID
    try:
        install_seal_verify(install_keyring(), FUND_SERIES_RECORD_DOMAIN, _record_seal_text(record),
                            str(record.get("seal_key_id") or ""), str(record.get("seal") or ""))
    except SealKeyUnavailable:
        return FUND_SERIES_SEAL_KEY_UNAVAILABLE
    except SealInvalid:
        return FUND_SERIES_SEAL_INVALID
    return None


def _reference_currency_of(mandate: Any) -> str:
    return str(getattr(mandate, "base_currency", None) or CHF).strip().upper() or CHF


def fund_series_binding(db: Session, mandate: Any, *, known_at: str | None = None,
                        strict_tenant: bool = False) -> list[list] | None:
    """A1201 P2-4: Fassungen der NAV-Reihen eigener Fonds der aktuellen
    Soll-Strategie zum Wissensstand ``known_at`` -- ``[[Produkt, Reihe,
    Version, state_sha256, points_sha256, Rechengrundlage]]`` bzw. ``[Produkt,
    Reihe, "unavailable", Ursache]``; ``None`` ohne eigene Fonds.

    A1201b P2-1/P2-2: die Rechengrundlage (``fund_series_record``) traegt je
    Fonds die verwendeten Kurse (``fx_used``: Datum, Kurs, Quelle) und die
    exakten Jahresrenditen (``returns_exact``). Ein gespeicherter Depot-Check
    bindet sie, der Nachdruck rechnet damit (auch nach einer Korrektur von
    NAV oder Kurs), und eine Aenderung von NAV oder Kurs ergibt eine andere
    Bindung (Hinweis bzw. neuer Depot-Check). ``strict_tenant`` wie der
    Backtest (A1201b P3-6)."""
    ta = (db.query(TargetAllocation)
          .filter(TargetAllocation.mandate_id == getattr(mandate, "id", None), TargetAllocation.is_current == 1,
                  TargetAllocation.deleted_at.is_(None)).first())
    if ta is None:
        return None
    ref = _reference_currency_of(mandate)
    out = []
    for pos in soll_fund_positions(db, mandate, ta, known_at=known_at, strict_tenant=strict_tenant):
        snap = pos["series"]
        if isinstance(snap, FundSeriesUnavailable):
            out.append([str(pos["product_id"]), str(snap.series_id), "unavailable", snap.cause])
        else:
            record, _stamp = fund_series_record(db, snap, ref, known_at=known_at)
            out.append([str(pos["product_id"]), snap.series_id, snap.version, snap.state_sha256,
                        snap.points_sha256(), record])
    return out or None


def _fund_blocked(cause: str, position: Mapping[str, Any], *, detail: Optional[str] = None,
                  **fields: Any) -> BacktestBlocked:
    # H-396 (A1210c-12): Kundentext nach dem tatsaechlichen Grund (Renditen
    # fehlen vs. Siegel nicht pruefbar); Schluessel ausserhalb des Rings nur
    # als Beraterhinweis.
    seal = cause == FUND_SERIES_NOT_REPRODUCIBLE and detail in (FUND_SERIES_SEAL_INVALID,
                                                                FUND_SERIES_SEAL_KEY_UNAVAILABLE)
    text = FUND_SERIES_BLOCK_TEXTS["not_reproducible_seal" if seal else cause]
    extra = {"cause": cause, "product_id": position.get("product_id"),
             "advisor_action": (FUND_SERIES_RESAVE_ACTION if cause == FUND_SERIES_NOT_REPRODUCIBLE
                                else FUND_SERIES_ADVISOR_ACTION),
             **{k: v for k, v in fields.items() if k not in ("fund",)}}
    if detail:
        extra["detail"] = detail
    if detail == FUND_SERIES_SEAL_KEY_UNAVAILABLE:
        extra["advisor_detail"] = FUND_SERIES_SEAL_KEY_ADVISOR_TEXT
    return BacktestBlocked(ReasonCode.BACKTEST_FUND_SERIES_UNUSABLE,
                           text.format(fund=position.get("label") or "Eigener Fonds", **fields), extra=extra)


def _utc_stamp(text: Any) -> datetime | None:
    """Erfassungs-/Aenderungszeitpunkt einer Kurszeile als UTC-Zeitpunkt; ein
    Wert ohne Zone gilt als UTC (Ares speichert UTC), unlesbar -> ``None``."""
    try:
        value = datetime.fromisoformat(str(text or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _observed_fx_to_chf(db: Session, ccy: str, days: Iterable[Date], *, known_at: str | None = None
                        ) -> tuple[dict[Date, tuple[str, int, str]], datetime | None]:
    """Je Stichtag der letzte beobachtete Kurs ``<ccy> -> CHF`` am oder vor dem
    Tag (hoechstens ``FX_YEAR_END_WINDOW_DAYS`` Kalendertage zurueck, im selben
    Jahr): ``{Tag: (Kursdatum, Kurs x 10000, Quelle)}``; je Kursdatum die
    Quelle nach ``FX_SOURCE_PRIORITY_VERSION``. CHF hat implizit 1.

    A1201b P2-1: mit ``known_at`` zaehlen nur Kurse, die bis dahin erfasst
    waren (``created_at <= known_at``); wurde eine damals erfasste Zeile
    seither geaendert (``updated_at > known_at``), ist der damalige Kurs
    dieses Datums unbekannt -> kein Kurs (Sperre, nie ein Nachbartag).
    Zweiter Wert: juengster Erfassungs-/Aenderungszeitpunkt der gelesenen
    Zeilen (wirksamer Wissensstand)."""
    days = sorted(set(days))
    if not days:
        return {}, None
    if ccy == CHF:
        return {d: (d.isoformat(), FX_RATE_SCALE, "") for d in days}, None
    limit = fund_instant(known_at) if known_at is not None else None
    lo = Date.fromordinal(days[0].toordinal() - FX_YEAR_END_WINDOW_DAYS).isoformat()
    h = AssetClassFxHistory
    rows = (db.query(h.price_date, h.rate_to_chf_x10000, h.source, h.created_at, h.updated_at)
            .filter(h.currency == ccy, h.observation == EVENT_OBSERVED, h.price_date >= lo,
                    h.price_date <= days[-1].isoformat(), h.rate_to_chf_x10000 > 0).all())
    best: dict[str, tuple[tuple[int, str], int]] = {}
    unknown: set[str] = set()
    stamp: datetime | None = None
    for price_date, rate, source, created_at, updated_at in rows:
        if is_monthly_reference_fx_source(source):
            continue
        created, updated = _utc_stamp(created_at), _utc_stamp(updated_at)
        if limit is not None:
            if created is None:
                unknown.add(str(price_date))  # Erfassung nicht datierbar: nie raten
                continue
            if created > limit:
                continue  # damals noch nicht erfasst
            if updated is not None and updated > limit:
                unknown.add(str(price_date))  # seither geaendert: damaliger Wert unbekannt
                continue
        for moment in (created, updated):
            if moment is not None and (limit is None or moment <= limit) and (stamp is None or moment > stamp):
                stamp = moment
        rank = _fx_source_rank(source)
        if str(price_date) not in best or rank < best[str(price_date)][0]:
            best[str(price_date)] = (rank, int(rate))
    dates = sorted(set(best) | unknown)
    out: dict[Date, tuple[str, int, str]] = {}
    for d in days:
        idx = bisect_right(dates, d.isoformat()) - 1
        if idx < 0:
            continue
        found = dates[idx]
        if found[:4] != f"{d.year:04d}" or Date.fromisoformat(found).toordinal() <= d.toordinal() - FX_YEAR_END_WINDOW_DAYS:
            continue
        if found in unknown:
            continue
        rank, rate = best[found]
        out[d] = (found, rate, rank[1])
    return out, stamp


# A1201c-01 / H-389: mit dem Siegel der Installation (``seal_key_id``,
# ``seal``; core/install_seal.py, Domaene ares/fund-series-record/2).
# H-396 (A1210c-13): neue Bedeutung = neue Kennung -- «v2» hiess frueher «mit
# record_sha256»; die gesiegelte Fassung heisst v3. Aeltere Fassungen (v1, v2)
# sind nicht pruefbar (Sperre mit Grund «Siegel»). Die Fassung steht im
# gesiegelten Text; die Siegeldomaene bleibt (ein Blatt, in #1201 und #1210
# bytegleich).
FUND_SERIES_RECORD_VERSION = "fund-series-record.v3"
FUND_SERIES_RECORD_SEAL_FIELDS = ("seal_key_id", "seal")


def _record_seal_text(record: Mapping[str, Any]) -> str:
    """Versiegelter Text: kanonisches JSON (``core.evidence`` v1, Schluessel
    sortiert) des ganzen Records ohne die Siegelfelder. JSON unterscheidet 0,
    None, "" und false; der Record traegt nur JSON-Typen und ist nach dem
    Speichern bitgleich lesbar."""
    body = {k: v for k, v in record.items() if k not in FUND_SERIES_RECORD_SEAL_FIELDS}
    return canonical_json(body, scheme=SCHEME_V1)


def _sealed(record: dict[str, Any]) -> dict[str, Any]:
    """Siegel setzen. Ohne Installationsschluessel bleibt der Record ohne
    Siegel: die Live-Rechnung laeuft, ein Nachdruck daraus ist gesperrt."""
    try:
        key_id, mac = install_seal(install_keyring(), FUND_SERIES_RECORD_DOMAIN, _record_seal_text(record))
    except SealKeyUnavailable:
        key_id, mac = None, None
    record["seal_key_id"], record["seal"] = key_id, mac
    return record


def fund_series_binding_content(rows: Any) -> Any:
    """Bindung ohne Siegelfelder (H-389): «haben sich NAV oder Kurs
    geaendert?» vergleicht den Inhalt -- eine KEK-Rotation ist keine
    Aenderung der Fondsdaten."""
    out = []
    for row in rows or ():
        row = list(row)
        if len(row) >= 6 and isinstance(row[5], Mapping):
            row[5] = {k: v for k, v in row[5].items() if k not in FUND_SERIES_RECORD_SEAL_FIELDS}
        out.append(row)
    return out


def fund_series_record(db: Session, snap: Any, reference_currency: str, *, known_at: str | None = None
                       ) -> tuple[dict[str, Any], str | None]:
    """A1201b P2-1/P2-2: Rechengrundlage einer Fondsreihe in der
    Referenzwaehrung -- Fassung, erster/letzter Wert, letzter Bewertungstag je
    Jahr, Tage mit Wert, verwendete Kurse (``fx_used``) und die exakten
    Jahresrenditen (``returns_exact``, Bruch als Text). Der Backtest rechnet
    nur hieraus (live wie im Nachdruck: dieselbe Rechnung). Zweiter Wert:
    juengster Zeitpunkt der gelesenen Kurse (ISO, UTC) oder ``None``."""
    ref = str(reference_currency).upper()
    series = {k: v for k, v in snap.binding().items() if k != "known_at"}
    record: dict[str, Any] = {"record": FUND_SERIES_RECORD_VERSION, "reference_currency": ref, "series": series,
                              "total_return": bool(snap.total_return), "first": None, "last": None,
                              "year_end_days": {}, "level_days": [], "fx_used": {}, "returns_exact": {}}
    if not snap.points or not snap.total_return:
        return _sealed(record), None
    first, last = snap.points[0].date, snap.points[-1].date
    levels = snap.levels()
    year_end = {y: snap.year_end_day(y) for y in range(first.year - 1, last.year + 2)}
    level_days = sorted({d for d in year_end.values() if d is not None and d in levels})
    record.update(first=first.isoformat(), last=last.isoformat(),
                  year_end_days={str(y): (d.isoformat() if d else None) for y, d in year_end.items()},
                  level_days=[d.isoformat() for d in level_days])
    stamp = None
    factor: dict[Date, Fraction] = {d: Fraction(1) for d in level_days}
    if snap.currency != ref:
        (native, s1), (base, s2) = (_observed_fx_to_chf(db, snap.currency, level_days, known_at=known_at),
                                    _observed_fx_to_chf(db, ref, level_days, known_at=known_at))
        stamp = max((s for s in (s1, s2) if s is not None), default=None)
        factor = {}
        for d in level_days:
            if d in native and d in base:
                record["fx_used"][d.isoformat()] = {"native": list(native[d]), "reference": list(base[d])}
                factor[d] = Fraction(native[d][1], base[d][1])
    for y in range(first.year, last.year + 1):
        d0, d1 = year_end.get(y - 1), year_end.get(y)
        if d0 in factor and d1 in factor and d0 in levels and d1 in levels:
            growth = levels[d1] / levels[d0] * factor[d1] / factor[d0] - 1
            record["returns_exact"][str(y)] = f"{growth.numerator}/{growth.denominator}"
    return _sealed(record), (stamp.isoformat() if stamp is not None else None)


def fund_sleeve_annual(db: Session, positions: Iterable[Mapping[str, Any]], years: Iterable[int],
                       bucket_weights: Mapping[str, int], reference_currency: str,
                       year_returns: Mapping[int, Mapping[str, Any]], *,
                       known_at: str | None = None) -> tuple[dict, dict, list]:
    """PK-36: ``(Sleeves {Schluessel: (Bucket, Gewicht in bp als Bruch)},
    Renditen {Jahr: {Schluessel: bps}}, Herkunft [je Position])``.

    ``year_returns`` sind die umgerechneten Klassenrenditen (Ersatzreihe der
    Jahre vor dem ersten Fondswert). Sperre als ``BacktestBlocked``.
    A1201b: eine Position rechnet aus ihrer Rechengrundlage
    (``fund_series_record``) -- live aus der gelesenen Fassung (Kurse zum
    Wissensstand ``known_at``), im Nachdruck aus der gespeicherten. Jede
    Herkunft traegt ``_data_stamp`` (juengster gelesener Kurs, intern)."""
    years = sorted(int(y) for y in years)
    ref = str(reference_currency).upper()
    sleeves: dict[str, tuple[str, Fraction]] = {}
    returns: dict[int, dict[str, float]] = {y: {} for y in years}
    provenance: list[dict[str, Any]] = []
    for pos in positions:
        if isinstance(pos["series"], FundSeriesUnavailable) and pos["series"].cause == FUND_SERIES_TENANT_MISSING:
            raise _fund_blocked(FUND_SERIES_TENANT_MISSING, pos)
        bucket = str(pos["bucket"])
        weight = Fraction(int(bucket_weights.get(bucket, 0) or 0)) * pos["share"]
        if weight <= 0:
            continue
        snap = pos["series"]
        if isinstance(snap, FundSeriesUnavailable):
            raise _fund_blocked(snap.cause, pos, detail=getattr(snap, "detail", None))
        if isinstance(snap, Mapping):
            record, stamp = dict(snap), None
            if record.get("reference_currency") != ref:
                raise _fund_blocked(FUND_SERIES_NOT_REPRODUCIBLE, pos)
        else:
            record, stamp = fund_series_record(db, snap, ref, known_at=known_at)
        series = record["series"]
        if not int(series.get("point_count") or 0):
            raise _fund_blocked("state_inconsistent", pos)
        if not record["total_return"]:
            raise _fund_blocked("price_return", pos)
        first, last = Date.fromisoformat(record["first"]), Date.fromisoformat(record["last"])
        level_days = set(record["level_days"])
        stored_ends = record["year_end_days"]

        def year_end_day(year: int) -> Date | None:
            if str(year) in stored_ends:
                text = stored_ends[str(year)]
                return Date.fromisoformat(text) if text else None
            # Ausserhalb der Reihe: davor gilt «vor dem ersten Wert», danach fehlt der Wert.
            return None if year < first.year else Date(year, 12, 31)

        data_years: list[int] = []
        valuation: dict[str, str] = {}
        for y in years:
            start, end = year_end_day(y - 1), year_end_day(y)
            if (start is not None and first > start) or (start is None and first > Date(y - 1, 12, 31)):
                continue  # vor dem ersten Wert der Reihe: Ersatzreihe (deklariert)
            if start is None or start.isoformat() not in level_days:
                raise _fund_blocked("year_end", pos, year=y - 1,
                                    day=ch_date(start.isoformat()) if start else FUND_SERIES_DAY_UNPROVEN_TEXT)
            if end is None:
                raise _fund_blocked("year_end", pos, year=y, day=FUND_SERIES_DAY_UNPROVEN_TEXT)
            if end.isoformat() not in level_days:
                if last < end:
                    raise _fund_blocked("stale", pos, last=ch_date(last.isoformat()), year=y)
                raise _fund_blocked("year_end", pos, year=y, day=ch_date(end.isoformat()))
            data_years.append(y)
            valuation[str(y - 1)], valuation[str(y)] = start.isoformat(), end.isoformat()
        short = len(data_years) < FUND_SERIES_MIN_FULL_YEARS
        used = [] if short else data_years
        key = f"{FUND_SLEEVE_PREFIX}{pos['product_id']}"
        sleeves[key] = (bucket, weight)
        fx_used: dict[str, dict[str, Any]] = {}
        exact: dict[str, str] = {}
        if used and str(series.get("currency")) != ref:
            for day in sorted({valuation[str(y)] for y in [used[0] - 1, *used]}):
                observed = record["fx_used"].get(day)
                if observed is None:
                    raise _fund_blocked("fx", pos, ccy=str(series.get("currency")), ref=ref, day=ch_date(day))
                for c, (when, rate, _src) in ((str(series.get("currency")), observed["native"]),
                                              (ref, observed["reference"])):
                    if c != CHF:
                        _precise_rate(c, rate / FX_RATE_SCALE, when)
                fx_used[day] = {"native": list(observed["native"]), "reference": list(observed["reference"])}
        for y in years:
            if y in used:
                # A1201c-02: fehlt das Jahr im Record (oder ist es kein Bruch),
                # ist die Position nicht reproduzierbar -- Sperre mit Grund, nie 500.
                stored = (record.get("returns_exact") or {}).get(str(y))
                try:
                    value = Fraction(str(stored)) if isinstance(stored, str) else None
                except (ValueError, ZeroDivisionError):
                    value = None
                if value is None:
                    raise _fund_blocked(FUND_SERIES_NOT_REPRODUCIBLE, pos)
                exact[str(y)] = str(stored)
                returns[y][key] = exact_bps(float(value))
            else:
                returns[y][key] = year_returns[y][bucket]
        provenance.append({
            "key": key, "product_id": pos["product_id"], "label": pos["label"], "bucket": bucket,
            "weight_bps": float(weight), "weight_bps_exact": f"{weight.numerator}/{weight.denominator}",
            "share_of_bucket": f"{pos['share'].numerator}/{pos['share'].denominator}",
            "status": "proxy_short" if short else ("mixed" if len(used) < len(years) else "fund"),
            "years": {str(y): ("fund" if y in used else "proxy") for y in years},
            "fund_years": used, "proxy_years": [y for y in years if y not in used], "data_years": data_years,
            "method_change_year": used[0] if used and used[0] != years[0] else None,
            "approved_on": _zurich_date(series.get("approved_at")),
            "valuation_days": {k: v for k, v in valuation.items() if int(k) >= (used[0] - 1 if used else 10**6)},
            "returns_exact": exact, "fx_used": fx_used,
            "min_full_years": FUND_SERIES_MIN_FULL_YEARS, "method_version": FUND_SERIES_METHOD_VERSION,
            **series, "known_at": None, "_data_stamp": stamp,
        })
    return sleeves, returns, provenance


def _zurich_date(iso_utc: str) -> str:
    """Freigabezeitpunkt (UTC, ``...Z``) -> Kalenderdatum in Zuerich (ISO)."""
    text = str(iso_utc or "").replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).astimezone(ZoneInfo("Europe/Zurich")).date().isoformat()
    except ValueError:
        return text[:10]
