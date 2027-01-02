"""PK-36 (H-361 Paket 7, H-328 P0-2b): NAV-Reihen eigener Fonds fuer Backtest
und Bewertung lesen -- gebunden an Fassung und Wissensstand.

Die Reihe kommt aus dem NAV-Import (D1-6, ``services.nav_history_import``):
Vier-Augen-Freigabe, Herkunft je Zahl, Bewertungskalender mit Fundstelle.
Dieses Modul liest sie fuer Rechnungen und haelt drei Regeln (Codex H-356,
Abschnitt «Paket 7»):

* **Fassung binden.** Jede Rechnung nennt die gelesene Fassung: Reihe,
  Version, Pruefwert des Inhalts (``state_sha256``) und Zeitpunkt der
  Freigabe. Eine spaeter ersetzte Reihe aendert ein gespeichertes Ergebnis
  nicht (das Ergebnis traegt die Fassung, der Archiv-Hash bindet sie).
* **Stichtag und Wissensstand trennen.** ``known_at`` ist der Wissensstand:
  gelesen werden nur Werte und Kalender, die bis dahin freigegeben waren.
  Wurde die Reihe nach ``known_at`` ersetzt (Modus ``replace``), ist die
  damalige Fassung nicht mehr gespeichert -- dann wird gesperrt statt mit der
  heutigen Fassung gerechnet.
* **Angaben der Fassung.** Waehrung, Rhythmus, Basis und «Ausschuettungen
  vollstaendig» stammen aus dem letzten bis ``known_at`` freigegebenen
  Auftrag (ein spaeteres Verlaengern darf die Angabe von «keine Angabe» auf
  «ja» setzen; ein alter Wissensstand bleibt dann Kursrendite).
* **Basis.** Gesamtrendite nur mit Basis TR oder mit erfassten Ausschuettungen
  und der Angabe «Ausschuettungen vollstaendig: ja» (TR-Regel #1177, H-352
  P2-3). Eine TR-Reihe ist bereits bereinigt und wird nie nochmals verzinst.

Die TR-Regel und die Formel des Gesamtrendite-Index stehen nur hier; der
Import (``nav_history_import``) verwendet dieselben Funktionen.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, timezone
from fractions import Fraction
from typing import Iterable, Optional, Sequence

from sqlalchemy.orm import Session

from core.evidence import SCHEME_V1, evidence_hash
from models.nav_history import FundNavCalendarPeriod, FundNavImportBatch, FundNavPoint, FundNavSeries
from services.trading_calendar import last_trading_day

_MICROS = 1_000_000

#: Ursachen, warum eine Fassung zum Wissensstand nicht lesbar ist.
FUND_SERIES_VERSION_UNAVAILABLE = "version_unavailable"
FUND_SERIES_STATE_INCONSISTENT = "state_inconsistent"


def instant(text) -> datetime:
    """PK-36 (A1201 P3-1): ISO-Zeitstempel als Zeitpunkt in UTC. Freigaben und
    Wissensstand werden als Zeitpunkte verglichen, nie als Text («+01:00»
    gegen «Z»). Ohne Zeitzone ``ValueError`` (nie still als Ortszeit)."""
    value = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"Zeitstempel ohne Zeitzone: {text!r}")
    return value.astimezone(timezone.utc)


def total_return_admissible(return_basis: Optional[str], distribution_count: int,
                            distributions_complete: Optional[bool] = None) -> bool:
    """TR-Regel (#1177, H-352 P2-3): Gesamtrendite nur mit Basis TR oder mit
    erfassten Ausschuettungen UND der Angabe «Ausschuettungen vollstaendig:
    ja». Eine PR-Reihe ohne diese Angabe ist Kursrendite (eine fehlende von
    mehreren Ausschuettungen faellt sonst durch keine Sprungschranke auf)."""
    return return_basis == "TR" or (distribution_count > 0 and distributions_complete is True)


def total_return_levels(points: Iterable[tuple[Date, Fraction, Optional[Fraction]]]) -> list[tuple[Date, Fraction]]:
    """Gesamtrendite-Index (Start 1) exakt: TR_t = TR_t-1 * (NAV_t + D_t) / NAV_t-1.

    Die Ausschuettung D_t wird zum NAV des Bewertungstags wiederangelegt
    (bei taeglichem NAV ist das der Ex-Tag). Bei Basis TR gibt es keine
    getrennten Ausschuettungen (der Import lehnt sie ab): der Index ist dann
    genau der NAV-Quotient, nichts wird nochmals verzinst."""
    out: list[tuple[Date, Fraction]] = []
    level = Fraction(1)
    prev: Optional[Fraction] = None
    for day, nav, distribution in points:
        if prev is not None:
            level *= (nav + (distribution or 0)) / prev
        out.append((day, level))
        prev = nav
    return out


@dataclass(frozen=True)
class FundSeriesPoint:
    date: Date
    nav: Fraction
    distribution: Optional[Fraction]
    approved_at: str


@dataclass(frozen=True)
class FundSeriesSnapshot:
    """Eine Fassung der Reihe zum Wissensstand ``known_at``."""
    series_id: str
    tenant_id: str
    product_id: str
    currency: str
    nav_frequency: str
    return_basis: str
    distributions_complete: Optional[bool]
    version: int
    state_sha256: str
    approved_at: str
    known_at: Optional[str]
    calendars: tuple[tuple[str, Date], ...]
    points: tuple[FundSeriesPoint, ...]

    @property
    def total_return(self) -> bool:
        return total_return_admissible(self.return_basis, sum(1 for p in self.points if p.distribution is not None),
                                       self.distributions_complete)

    def levels(self) -> dict[Date, Fraction]:
        """Gesamtrendite-Index je Bewertungstag; ``ValueError`` ohne Gesamtrendite."""
        if not self.total_return:
            raise ValueError("Reihe ist keine Gesamtrendite (Basis PR ohne vollständig erfasste Ausschüttungen).")
        return dict(total_return_levels((p.date, p.nav, p.distribution) for p in self.points))

    def calendar_on(self, day: Date) -> Optional[tuple[str, Date]]:
        active = None
        for calendar, valid_from in self.calendars:
            if valid_from <= day:
                active = (calendar, valid_from)
        return active

    def year_end_day(self, year: int) -> Optional[Date]:
        """Letzter Bewertungstag des Jahres laut dem am 31.12. gueltigen
        Bewertungskalender der Reihe; ``None`` = nicht belegt (unbekannter oder
        nicht bestaetigter Kalender, Schliesstag mit «Beleg offen», oder der
        Kalender gilt am letzten Bewertungstag noch nicht)."""
        active = self.calendar_on(Date(year, 12, 31))
        if active is None:
            return None
        day = last_trading_day(active[0], year)
        if day is None or day < active[1]:
            return None
        return day

    def points_sha256(self) -> str:
        """Pruefwert der gelesenen Werte (Datum, NAV, Ausschuettung exakt)."""
        canonical = [[p.date.isoformat(), f"{p.nav.numerator}/{p.nav.denominator}",
                      None if p.distribution is None else f"{p.distribution.numerator}/{p.distribution.denominator}"]
                     for p in self.points]
        return evidence_hash({"kind": "ares.fund_nav.points.v1", "points": canonical}, scheme=SCHEME_V1)

    def binding(self) -> dict:
        """Gebundene Fassung (Ergebnis, Archiv-Hash)."""
        return {"series_id": self.series_id, "version": self.version, "state_sha256": self.state_sha256,
                "points_sha256": self.points_sha256(), "point_count": len(self.points),
                "approved_at": self.approved_at, "known_at": self.known_at, "currency": self.currency,
                "return_basis": self.return_basis, "distributions_complete": self.distributions_complete,
                "nav_frequency": self.nav_frequency}


class FundSeriesUnavailable(ValueError):
    """Fassung zum Wissensstand nicht lesbar (``cause``)."""

    def __init__(self, cause: str, series_id: str, detail: Optional[str] = None):
        super().__init__(cause)
        # H-396 (A1210c-12): ``detail`` praezisiert die Ursache (z. B. Siegel).
        self.cause, self.series_id, self.detail = cause, series_id, detail


def read_fund_series(db: Session, tenant_id: str, product_ids: Sequence[str], *,
                     known_at: Optional[str] = None) -> dict[str, FundSeriesSnapshot | FundSeriesUnavailable]:
    """Fassungen der Reihen der Produkte ``product_ids`` im Mandanten
    ``tenant_id`` (nie mandantenuebergreifend), je Produkt eine; Produkte
    ohne Reihe fehlen im Ergebnis. ``known_at`` (ISO-Zeitstempel wie die
    Freigaben, ``None`` = heutiger Stand): nur bis dahin freigegebene Werte.

    Drei Abfragen fuer alle Produkte (Reihen, Auftraege, Werte und Kalender)."""
    if not tenant_id:
        raise ValueError("tenant_id ist Pflicht.")
    wanted = sorted({str(p) for p in product_ids if p})
    if not wanted:
        return {}
    series_rows = (db.query(FundNavSeries)
                   .filter(FundNavSeries.tenant_id == tenant_id, FundNavSeries.product_id.in_(wanted)).all())
    if not series_rows:
        return {}
    ids = [s.id for s in series_rows]
    batches: dict[str, list] = {}
    for b in (db.query(FundNavImportBatch)
              .filter(FundNavImportBatch.tenant_id == tenant_id, FundNavImportBatch.series_id.in_(ids),
                      FundNavImportBatch.status == "applied")
              .order_by(FundNavImportBatch.decided_at, FundNavImportBatch.id).all()):
        batches.setdefault(b.series_id, []).append(b)
    points: dict[str, list] = {}
    for p in (db.query(FundNavPoint)
              .filter(FundNavPoint.tenant_id == tenant_id, FundNavPoint.series_id.in_(ids))
              .order_by(FundNavPoint.nav_date).all()):
        points.setdefault(p.series_id, []).append(p)
    calendars: dict[str, list] = {}
    for c in (db.query(FundNavCalendarPeriod)
              .filter(FundNavCalendarPeriod.tenant_id == tenant_id, FundNavCalendarPeriod.series_id.in_(ids))
              .order_by(FundNavCalendarPeriod.valid_from).all()):
        calendars.setdefault(c.series_id, []).append(c)
    out: dict[str, FundSeriesSnapshot | FundSeriesUnavailable] = {}
    for series in series_rows:
        out[str(series.product_id)] = _snapshot(series, batches.get(series.id, []), points.get(series.id, []),
                                                calendars.get(series.id, []), known_at)
    return out


def _snapshot(series, batches: list, point_rows: list, calendar_rows: list,
              known_at: Optional[str]) -> FundSeriesSnapshot | FundSeriesUnavailable:
    applied = [b for b in batches if b.decided_at]
    try:
        decided = {b.id: instant(b.decided_at) for b in applied}
    except ValueError:  # unlesbarer Freigabezeitpunkt: nie raten
        return FundSeriesUnavailable(FUND_SERIES_STATE_INCONSISTENT, series.id)
    applied.sort(key=lambda b: (decided[b.id], str(b.id)))
    if known_at is not None:
        limit = instant(known_at)
        later = [b for b in applied if decided[b.id] > limit]
        applied = [b for b in applied if decided[b.id] <= limit]
        # Ersetzen oder geaenderte Angaben nach dem Wissensstand: die damalige
        # Fassung ist nicht mehr gespeichert -> sperren, nie die heutige nehmen.
        if any(b.mode != "extend" for b in later) or not applied:
            return FundSeriesUnavailable(FUND_SERIES_VERSION_UNAVAILABLE, series.id)
    if not applied:
        return FundSeriesUnavailable(FUND_SERIES_STATE_INCONSISTENT, series.id)
    last = applied[-1]
    try:
        meta = json.loads(last.payload or "{}")
    except ValueError:
        return FundSeriesUnavailable(FUND_SERIES_STATE_INCONSISTENT, series.id)
    meta_view = (meta.get("currency"), meta.get("nav_frequency"), meta.get("return_basis"),
                 meta.get("distributions_complete"))
    if known_at is None and (str(last.series_state_after) != str(series.state_sha256)
                             or len(applied) != int(series.version or 0)
                             or meta_view != (series.currency, series.nav_frequency, series.return_basis,
                                              series.distributions_complete)):
        # Gespeicherter Stand passt nicht zum letzten freigegebenen Auftrag.
        return FundSeriesUnavailable(FUND_SERIES_STATE_INCONSISTENT, series.id)
    known_batches = {b.id for b in applied}
    pts = tuple(FundSeriesPoint(Date.fromisoformat(r.nav_date), Fraction(int(r.nav_micros), _MICROS),
                                Fraction(int(r.distribution_micros), _MICROS) if r.distribution_micros is not None
                                else None, str(r.created_at))
                for r in point_rows if r.batch_id in known_batches)
    cals = tuple((str(c.calendar), Date.fromisoformat(c.valid_from)) for c in calendar_rows
                 if c.batch_id in known_batches)
    if str(meta_view[2]) == "TR" and any(p.distribution is not None for p in pts):
        # A1201 P3-2: eine TR-Reihe ist bereits bereinigt; eine Ausschuettung
        # darin wuerde doppelt verzinst. Der Import verbietet sie, der Leser
        # sperrt zusaetzlich selbst (fail-closed, nie still verzinst).
        return FundSeriesUnavailable(FUND_SERIES_STATE_INCONSISTENT, series.id)
    return FundSeriesSnapshot(
        series_id=str(series.id), tenant_id=str(series.tenant_id), product_id=str(series.product_id),
        currency=str(meta_view[0]), nav_frequency=str(meta_view[1]),
        return_basis=str(meta_view[2]), distributions_complete=meta_view[3],
        version=len(applied), state_sha256=str(last.series_state_after), approved_at=str(last.decided_at),
        known_at=known_at, calendars=cals, points=pts)
