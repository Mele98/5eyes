"""D1-6 (H-328 P0-2a): NAV- und Kurshistorie eigener Fonds importieren.

Ablauf (docs/api/nav-import.md):

1. **Probelauf** (``plan_import`` ohne Schreiben): jede Zeile wird geprueft,
   der Bericht nennt je Zeile den Grund im Klartext (``core.customer_terms.
   NAV_IMPORT_MESSAGES``) und den stabilen Code fuer Schnittstellen.
2. **Staging** (``stage_import``): nur ein fehlerfreier Auftrag wird
   gespeichert (``fund_nav_import_batches``), mit Idempotenz-Schluessel und
   dem Stand der Reihe beim Einreichen. Zugleich entsteht der Vier-Augen-Antrag
   ``nav_history_import`` (services.dual_control).
3. **Freigabe** durch eine zweite Person (``/admin/dual-control/requests/{id}/
   approve``): der Auftrag wird gegen den aktuellen Stand neu geprueft und
   nur geschrieben, wenn die Reihe noch genau den eingereichten Stand hat --
   alles oder nichts in einer Transaktion. Audit-Eintrag mit altem und neuem
   Pruefwert und beiden Personen.

Regeln (fail-closed, nichts wird geraten):

* Datum JJJJ-MM-TT, aufsteigend, ohne Duplikate, nicht in der Zukunft, ein
  Bewertungstag laut Bewertungskalender (Handelsplatz oder NAV-CAL, mit
  Fundstelle und Gueltig-ab, H-345 N6). Ein Jahr ohne belegten Kalender ist
  nicht pruefbar und wird abgelehnt.
* NAV und Ausschuettung exakt als Dezimaltext mit Punkt (hoechstens sechs
  Nachkommastellen, kein Tausendertrennzeichen, kein Exponent), > 0. Gerechnet
  wird mit ganzen Millionstel bzw. ``Fraction`` -- nie ``float``.
* Luecke gemessen am NAV-Rhythmus und am Kalender: taeglich = kein
  Bewertungstag ohne NAV, woechentlich/monatlich/quartalsweise = keine Woche,
  kein Monat, kein Quartal mit Bewertungstagen ohne NAV.
* Sprungschranke je Anlageklasse wie im Tagesmodus des Backtests
  (``services.backtest_data.DAILY_JUMP_THRESHOLDS``), symmetrisch in
  Log-Rendite und skaliert mit der Wurzel der Bewertungstage zwischen zwei
  Werten: |ln((NAV_t + D_t) / NAV_t-1)| <= ln(1 + s) * sqrt(n). Eine
  Ausschuettung erklaert ihren Abschlag; eine groessere Bewegung braucht eine
  Begruendung (sie steht im Vier-Augen-Entscheid).
* Waehrung = Waehrung der Anteilsklasse; NAV-Rhythmus = Rhythmus der
  Anteilsklasse, wenn dort erfasst.
* Basis Pflicht: ``TR`` (thesaurierend/reinvestiert, keine getrennten
  Ausschuettungen) oder ``PR`` (Anteilswert, Ausschuettungen getrennt). Eine
  PR-Reihe ohne Ausschuettung ist keine Gesamtrendite (TR-Regel #1177).
* Ueberschneidung mit der gespeicherten Reihe: Verlaengern nur bei gleicher
  Herkunft und Angaben und hoechstens 1 bp Abweichung; sonst Modus
  ``replace`` (Ersetzen im Zeitraum des Auftrags, bei geaenderten Angaben die
  ganze Reihe) -- immer mit Vier-Augen-Freigabe und Pruefspur, wie
  ``daily_price_series_discard`` (#1177).
* Mandantentrennung: Mandant aus der Anmeldung, nie aus dem Auftrag; die
  Anteilsklasse wird nur unter den fuer den Mandanten sichtbaren Produkten
  gesucht, die Meldung nennt nie einen anderen Mandanten.

Verwendung in Bewertung und Backtest ist Paket 7 (P0-2b); die Lese-Funktion
``read_nav_series`` mit Herkunft je Zahl ist die Schnittstelle dafuer.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.customer_terms import (
    NAV_BASIS_LABELS,
    NAV_CALENDAR_DAYS_LABEL,
    NAV_CALENDAR_VENUE_LABEL,
    NAV_FREQUENCY_LABELS,
    NAV_GAP_UNITS,
    NAV_IMPORT_MESSAGES,
    NAV_MODE_LABELS,
    NAV_TOTAL_RETURN_ADMISSIBLE,
)
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, evidence_hash
from core.reason_codes import DomainError, ReasonCode
from models.nav_history import (
    NAV_FREQUENCIES,
    NAV_RETURN_BASES,
    FundNavCalendarPeriod,
    FundNavImportBatch,
    FundNavPoint,
    FundNavSeries,
)
from models.integration import DualControlRequest
from models.review import Product
from models.users import User
from schemas.review import isin_is_valid
from services import dual_control
from services.audit import log as audit_log
from services.backtest_data import ASSET_CLASS_DE_TO_EN, BUCKET_LABELS_DE, DAILY_JUMP_THRESHOLDS
from services.machine_auth import count_window_hit
from services.market_data.return_provenance import NON_TR_PRICE_RETURN, source_with_trading_venue
from services.trading_calendar import (
    VALUATION_CALENDAR_DAYS, VENUE_LSE, VENUE_NYSE, VENUE_SIX, VENUE_XETRA, is_known_calendar, is_trading_day,
    undetermined_day, venue_label,
)

NAV_IMPORT_ACTION = "nav_history_import"
FORMAT_VERSION = "ares-nav-import/1"
# Grenzen je Auftrag (H-328: Groessengrenzen). 20 000 Werte = ueber 75 Jahre
# taeglicher NAV; 5 MB reichen dafuer als JSON mit Begruendungen.
MAX_ROWS = 20_000
MAX_PAYLOAD_BYTES = 5_000_000
# Anfragen je Person und Minute (Probelauf, Einreichen, Export zusammen).
RATE_LIMIT_PER_MINUTE = 30
RATE_WINDOW_SECONDS = 60
MAX_SOURCE_LENGTH = 200
MAX_REFERENCE_LENGTH = 300
MAX_REASON_LENGTH = 300
# Verlaengern: hoechstens 1 bp Abweichung an gemeinsamen Tagen (H-328 P2-2).
OVERLAP_TOLERANCE = Fraction(1, 10_000)
CSV_COLUMNS = ("date", "nav", "distribution", "ex_date", "jump_reason")
_MICROS = 1_000_000
_AMOUNT = re.compile(r"(0|[1-9][0-9]{0,11})(?:\.([0-9]{1,6}))?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{8,128}")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_ZURICH = ZoneInfo("Europe/Zurich")
# Anlageklasse der Anteilsklasse (Produktdaten, auch mit Umlaut) -> Reihe der Schranke.
_ASSET_BUCKETS = {**ASSET_CLASS_DE_TO_EN, "Liquidität": "liquidity"}
_BATCH_KEYS = {"share_class", "currency", "nav_frequency", "return_basis", "source", "valuation_calendars",
               "mode", "rows", "distributions_complete"}
# H-352 P2-1: Steuer-, Format-, Ersatz- und Zeilentrennzeichen in Freitexten
# (NUL, ESC, Zeilenumbruch, Bidi-Overrides, Nullbreite); PostgreSQL lehnt NUL in
# Text ab, Bidi/ESC verfaelschen Anzeige, Pruefspur und Export.
_REJECTED_TEXT_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})
# C-H356-01: Platzhalter fuer ein einzelnes CR innerhalb einer CSV-Zeile (kein
# Zeilentrenner, sondern Feldinhalt); nur zwischen Einlesen und Zellen-Rueckgabe.
# Ein einsames Surrogat kann aus UTF-8 nie entstehen, kollidiert also mit keinem Inhalt.
_CSV_LONE_CR = "\udfff"


def _raw_control(value: Any) -> Optional[str]:
    """C-H356-01: erstes abgelehntes Zeichen im ROHfeld, vor jeder Normalisierung
    (``strip``, ``upper``, Zahl- oder Datumsparser). Gilt fuer jedes Textfeld des
    Auftrags: Freitext, Betrag, Datum, Kennung, Code."""
    if not isinstance(value, str):
        return None
    return next((ch for ch in value if unicodedata.category(ch) in _REJECTED_TEXT_CATEGORIES), None)


def _edge_space(value: Any) -> Optional[str]:
    """A1184c-02: erstes besonderes Leerzeichen (Kategorie Zs ausser U+0020, z. B.
    geschuetztes, Geviert- oder ideografisches Leerzeichen) im Leerraum am Rand.
    Am Rand wird in JEDEM Feld nur das normale Leerzeichen entfernt (``_trim``);
    ein besonderes Leerzeichen dort wird abgelehnt, nie still entfernt."""
    if not isinstance(value, str):
        return None
    for run in (value, reversed(value)):
        for ch in run:
            if unicodedata.category(ch) != "Zs":
                break
            if ch != " ":
                return ch
    return None


def _trim(value: str) -> str:
    """Rand: nur normale Leerzeichen (U+0020) entfernen -- erst nach
    ``_raw_control``/``_edge_space`` auf dem Rohwert."""
    return value.strip(" ")


def _code(value: Any) -> Any:
    """Codefeld (``mode``, ``nav_frequency``, ``return_basis``): wie jedes Feld
    am Rand nur normale Leerzeichen entfernt (A1184c-02, einheitlich)."""
    return _trim(value) if isinstance(value, str) else value


def _blank(value: Any) -> bool:
    """Leer = fehlt oder nur normale Leerzeichen. Ein Feld aus Tab, NEL,
    Zeilentrenner oder besonderem Leerzeichen ist nicht leer, sondern abgelehnt."""
    return value is None or (isinstance(value, str) and not _trim(value))

_ROW_KEYS = set(CSV_COLUMNS)
_CALENDAR_KEYS = {"calendar", "reference", "valid_from"}

ERROR = "error"
NOTE = "note"


def message(code: str, **params: Any) -> str:
    """Klartext eines Befunds (core.customer_terms), Platzhalter gefuellt."""
    return NAV_IMPORT_MESSAGES[code].format(**params)


def zurich_today() -> Date:
    return datetime.now(_ZURICH).date()


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def ch_date(value: Date) -> str:
    return f"{value.day:02d}.{value.month:02d}.{value.year}"


def _fail(reason_code: ReasonCode, status: int, text: str, **extra: Any) -> DomainError:
    return DomainError(reason_code, text, http_status=status, extra=extra or None)


# ---------------------------------------------------------------------------
# Zahlen und Texte
# ---------------------------------------------------------------------------
class JsonNumber:
    """Zahl aus dem JSON-Auftrag, genau wie geschrieben (``parse_float`` /
    ``parse_int`` liefern den Originaltext): so wird ``1E2`` als Exponent
    erkannt und abgelehnt statt still umgerechnet."""

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text

    def __repr__(self) -> str:  # pragma: no cover - Diagnose
        return f"JsonNumber({self.text!r})"


class AmountError(ValueError):
    """``kind``: ``format`` (kein Dezimaltext) oder ``not_positive``."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def parse_amount(value: Any) -> tuple[str, int]:
    """Betrag als Dezimaltext mit Punkt -> (kanonischer Text, Millionstel).

    Zulaessig: ``104``, ``104.25``, ``0.000001``; Text oder JSON-Zahl (als
    Originaltext gelesen, ``JsonNumber``). Abgelehnt: Komma, ``'``, Leerraum im Wert,
    Exponent, Vorzeichen, mehr als sechs Nachkommastellen, NaN/Unendlich;
    0 und negative Werte als ``not_positive``. Normale Leerzeichen am Rand werden
    entfernt; Steuer- und Formatzeichen (auch Tab am Rand) sind ``control``
    (C-H356-01: Rohfeld vor jeder Normalisierung)."""
    if isinstance(value, JsonNumber):
        text = value.text
    elif isinstance(value, str):
        text = value
    else:
        raise AmountError("format")
    if _raw_control(text) is not None or _edge_space(text) is not None:
        raise AmountError("control")
    text = _trim(text)
    match = _AMOUNT.fullmatch(text)
    if match is None:
        if text.startswith("-") and _AMOUNT.fullmatch(text[1:]):
            raise AmountError("not_positive")
        raise AmountError("format")
    whole, frac = match.group(1), match.group(2) or ""
    micros = int(whole) * _MICROS + int(frac.ljust(6, "0") or "0")
    if micros <= 0:
        raise AmountError("not_positive")
    return text, micros


def format_micros(micros: int) -> str:
    """Millionstel -> Dezimaltext ohne ueberfluessige Nullen (Bericht)."""
    whole, frac = divmod(int(micros), _MICROS)
    return f"{whole}.{frac:06d}".rstrip("0").rstrip(".")


def _parse_date(value: Any) -> Optional[Date]:
    if (not isinstance(value, str) or _raw_control(value) is not None or _edge_space(value) is not None
            or not _DATE.fullmatch(_trim(value))):
        return None
    try:
        return Date.fromisoformat(_trim(value))
    except ValueError:
        return None


def _formula(text: str) -> bool:
    """Beginnt der Text (auch nach Leerraum) wie eine Formel oder mit einem
    Steuerzeichen, das Tabellenkalkulationen als Formelbeginn werten?"""
    return text.startswith(_FORMULA_PREFIXES) or text.lstrip(" \t\r\n").startswith(_FORMULA_PREFIXES)


def csv_cell(value: Optional[str]) -> str:
    """Export: Zelle, die eine Tabellenkalkulation als Formel lesen koennte,
    mit ``'`` entschaerfen (CSV-Injection). Validierte Werte beginnen nie so."""
    text = "" if value is None else str(value)
    return "'" + text if text and _formula(text) else text


# ---------------------------------------------------------------------------
# Auftrag lesen
# ---------------------------------------------------------------------------
@dataclass
class Issue:
    code: str
    severity: str
    text: str
    row: Optional[int] = None
    date: Optional[str] = None
    field: Optional[str] = None

    def out(self) -> dict:
        return {"row": self.row, "date": self.date, "field": self.field, "code": self.code,
                "severity": self.severity, "message": self.text}


@dataclass
class CalendarSpec:
    calendar: str
    reference: str
    valid_from: Date

    def key(self) -> tuple[str, str, str]:
        return (self.calendar, self.reference, self.valid_from.isoformat())


@dataclass
class ParsedRow:
    index: int
    date: Optional[Date] = None
    nav_text: Optional[str] = None
    nav_micros: Optional[int] = None
    distribution_text: Optional[str] = None
    distribution_micros: Optional[int] = None
    ex_date: Optional[Date] = None
    jump_reason: Optional[str] = None
    errors: int = 0


@dataclass
class ParsedBatch:
    isin: Optional[str] = None
    internal_id: Optional[str] = None
    currency: Optional[str] = None
    nav_frequency: Optional[str] = None
    return_basis: Optional[str] = None
    source: Optional[str] = None
    calendars: list[CalendarSpec] = field(default_factory=list)
    mode: str = "auto"
    # H-352 P2-3: bei Basis PR mit Ausschuettungen Pflicht (True/False).
    distributions_complete: Optional[bool] = None
    rows: list[ParsedRow] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    def flag_error(self, reason_code: ReasonCode, text: str, *, row: Optional[ParsedRow] = None,
              date: Optional[Date] = None, field_name: Optional[str] = None) -> None:
        if row is not None:
            row.errors += 1
        self.issues.append(Issue(reason_code.value, ERROR, text, row.index if row else None,
                                 date.isoformat() if date else None, field_name))

    def flag_note(self, reason_code: ReasonCode, text: str, *, row: Optional[ParsedRow] = None,
             date: Optional[Date] = None) -> None:
        self.issues.append(Issue(reason_code.value, NOTE, text, row.index if row else None,
                                 date.isoformat() if date else None))

    def canonical(self) -> dict:
        """Kanonischer Inhalt (Staging, Pruefwert): nur gelesene Werte."""
        return {
            "format": FORMAT_VERSION,
            "share_class": {"isin": self.isin, "internal_id": self.internal_id},
            "currency": self.currency, "nav_frequency": self.nav_frequency, "return_basis": self.return_basis,
            "source": self.source, "mode": self.mode,
            **({"distributions_complete": self.distributions_complete}
               if self.distributions_complete is not None else {}),
            "valuation_calendars": [{"calendar": c.calendar, "reference": c.reference,
                                     "valid_from": c.valid_from.isoformat()} for c in self.calendars],
            "rows": [{"date": r.date.isoformat() if r.date else None, "nav": r.nav_text,
                      "distribution": r.distribution_text,
                      "ex_date": r.ex_date.isoformat() if r.ex_date else None,
                      "jump_reason": r.jump_reason} for r in self.rows],
        }


def _text_field(batch: ParsedBatch, value: Any, name: str, max_length: int, *, required: bool,
                row: Optional[ParsedRow] = None) -> Optional[str]:
    if _blank(value):
        if required:
            batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail=f"{name} fehlt."),
                        row=row, field_name=name)
        return None
    if not isinstance(value, str):
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail=f"{name} muss Text sein."),
                    row=row, field_name=name)
        return None
    # A1184b P3-b: zuerst auf dem Rohwert pruefen, dann trimmen (str.strip()
    # entfernt sonst Steuerzeichen am Rand still, bevor die Pruefung greift).
    # A1184c-03: ein Steuerzeichen (auch Tab/CR am Anfang) ist NAV_TEXT_CONTROL;
    # die Formelpruefung gilt dem sauberen Text (=, +, -, @, auch nach Leerzeichen).
    if _control_error(batch, value, name, row=row):
        return None
    text = _trim(value)
    if _formula(value):
        batch.flag_error(ReasonCode.NAV_TEXT_FORMULA, message("NAV_TEXT_FORMULA"), row=row, field_name=name)
        return None
    if len(text) > max_length:
        batch.flag_error(ReasonCode.NAV_TEXT_TOO_LONG, message("NAV_TEXT_TOO_LONG", max_length=max_length),
                    row=row, field_name=name)
        return None
    return text


def _control_error(batch: ParsedBatch, value: Any, name: str, *, row: Optional[ParsedRow] = None,
                   date: Optional[Date] = None) -> bool:
    """C-H356-01: Steuer-/Formatzeichen im Rohfeld (Freitext, Betrag, Datum,
    Kennung, Code) -> ``NAV_TEXT_CONTROL`` mit Feld und Zeichen; A1184c-02: ebenso
    ein besonderes Leerzeichen am Rand (eigener Klartext, gleicher Code)."""
    bad = _raw_control(value)
    key = "NAV_TEXT_CONTROL"
    if bad is None:
        bad, key = _edge_space(value), "NAV_TEXT_EDGE_SPACE"
    if bad is None:
        return False
    batch.flag_error(ReasonCode.NAV_TEXT_CONTROL, message(key, field=name, character=f"U+{ord(bad):04X}"),
                     row=row, date=date, field_name=name)
    return True


def _read_row(batch: ParsedBatch, index: int, raw: Any) -> ParsedRow:
    row = ParsedRow(index=index)
    if not isinstance(raw, Mapping):
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail="Zeile ist kein Objekt."),
                    row=row)
        return row
    unknown = sorted(set(raw) - _ROW_KEYS)
    if unknown:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail=f"unbekannte Felder {', '.join(unknown)}."), row=row)
    if not _control_error(batch, raw.get("date"), "date", row=row):
        row.date = _parse_date(raw.get("date"))
        if row.date is None:
            batch.flag_error(ReasonCode.NAV_DATE_INVALID, message("NAV_DATE_INVALID"), row=row, field_name="date")
    nav = raw.get("nav")
    if _blank(nav):
        batch.flag_error(ReasonCode.NAV_VALUE_MISSING, message("NAV_VALUE_MISSING"), row=row, date=row.date,
                    field_name="nav")
    elif not _control_error(batch, nav, "nav", row=row, date=row.date):
        try:
            row.nav_text, row.nav_micros = parse_amount(nav)
        except AmountError as exc:
            code = ReasonCode.NAV_VALUE_NOT_POSITIVE if exc.kind == "not_positive" else ReasonCode.NAV_VALUE_FORMAT
            batch.flag_error(code, message(code.value), row=row, date=row.date, field_name="nav")
    dist = raw.get("distribution")
    if not _blank(dist) and not _control_error(batch, dist, "distribution", row=row, date=row.date):
        try:
            row.distribution_text, row.distribution_micros = parse_amount(dist)
        except AmountError as exc:
            code = (ReasonCode.NAV_DISTRIBUTION_NOT_POSITIVE if exc.kind == "not_positive"
                    else ReasonCode.NAV_DISTRIBUTION_FORMAT)
            batch.flag_error(code, message(code.value), row=row, date=row.date, field_name="distribution")
    ex_raw = raw.get("ex_date")
    if not _blank(ex_raw) and not _control_error(batch, ex_raw, "ex_date", row=row, date=row.date):
        row.ex_date = _parse_date(ex_raw)
        if row.ex_date is None:
            batch.flag_error(ReasonCode.NAV_DATE_INVALID, message("NAV_DATE_INVALID"), row=row, date=row.date,
                        field_name="ex_date")
        elif row.distribution_micros is None and row.distribution_text is None:
            batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                        message("NAV_BODY_INVALID", detail="Ex-Tag ohne Ausschüttung."), row=row, date=row.date,
                        field_name="ex_date")
    if row.distribution_micros is not None and row.ex_date is None:
        row.ex_date = row.date
    row.jump_reason = _text_field(batch, raw.get("jump_reason"), "jump_reason", MAX_REASON_LENGTH,
                                  required=False, row=row)
    return row


def _read_header(batch: ParsedBatch, body: Mapping[str, Any]) -> None:
    unknown = sorted(set(body) - _BATCH_KEYS)
    if unknown:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail=f"unbekannte Felder {', '.join(unknown)}."))
    share = body.get("share_class")
    if not isinstance(share, Mapping) or set(share) - {"isin", "internal_id"}:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="share_class mit isin oder internal_id angeben."),
                    field_name="share_class")
    else:
        isin = share.get("isin")
        given = False
        if not _blank(isin):
            given = True
            normalized = _trim(isin).upper() if isinstance(isin, str) else ""
            if _control_error(batch, isin, "share_class.isin"):
                pass
            elif not isin_is_valid(normalized):
                batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                            message("NAV_BODY_INVALID", detail="ISIN ungültig (Format oder Prüfziffer)."),
                            field_name="share_class.isin")
            else:
                batch.isin = normalized
        internal = share.get("internal_id")
        given = given or not _blank(internal)
        batch.internal_id = _text_field(batch, internal, "share_class.internal_id", 100, required=False)
        if not given:
            batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                        message("NAV_BODY_INVALID", detail="share_class mit isin oder internal_id angeben."),
                        field_name="share_class")
    currency = body.get("currency")
    if _control_error(batch, currency, "currency"):
        pass
    elif isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", _trim(currency)):
        batch.currency = _trim(currency)
    else:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="currency als ISO-Code, z. B. CHF."), field_name="currency")
    frequency = body.get("nav_frequency")
    if _control_error(batch, frequency, "nav_frequency"):
        pass
    elif _code(frequency) in NAV_FREQUENCIES:
        batch.nav_frequency = _code(frequency)
    else:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="nav_frequency: daily, weekly, monthly oder quarterly."),
                    field_name="nav_frequency")
    basis = body.get("return_basis")
    if _control_error(batch, basis, "return_basis"):
        pass
    elif _code(basis) in NAV_RETURN_BASES:
        batch.return_basis = _code(basis)
    else:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="return_basis: TR oder PR (Pflicht)."),
                    field_name="return_basis")
    batch.source = _text_field(batch, body.get("source"), "source", MAX_SOURCE_LENGTH, required=True)
    complete = body.get("distributions_complete")
    if complete is None or isinstance(complete, bool):
        batch.distributions_complete = complete
    else:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="distributions_complete: true oder false."),
                    field_name="distributions_complete")
    mode = body.get("mode", "auto")
    if _control_error(batch, mode, "mode"):
        pass
    elif _code(mode) in ("auto", "replace"):
        batch.mode = _code(mode)
    else:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail="mode: auto oder replace."),
                    field_name="mode")
    _read_calendars(batch, body.get("valuation_calendars"))


def _read_calendars(batch: ParsedBatch, raw: Any) -> None:
    def bad(detail: str) -> None:
        batch.flag_error(ReasonCode.NAV_CALENDAR_INVALID, message("NAV_CALENDAR_INVALID", detail=detail),
                    field_name="valuation_calendars")

    if not isinstance(raw, list) or not raw:
        bad("mindestens ein Kalender mit calendar, reference und valid_from.")
        return
    for item in raw:
        if not isinstance(item, Mapping) or set(item) != _CALENDAR_KEYS:
            bad("je Kalender genau calendar, reference und valid_from.")
            return
        calendar = item.get("calendar")
        if _control_error(batch, calendar, "valuation_calendars.calendar") or _control_error(
                batch, item.get("valid_from"), "valuation_calendars.valid_from"):
            return
        if not isinstance(calendar, str) or not is_known_calendar(_trim(calendar)):
            bad(f"Kalender {calendar!r} ist nicht hinterlegt (Handelsplatz wie XSWX oder NAV-CAL-Code).")
            return
        valid_from = _parse_date(item.get("valid_from"))
        if valid_from is None:
            bad("valid_from als JJJJ-MM-TT.")
            return
        reference = _text_field(batch, item.get("reference"), "valuation_calendars.reference",
                                MAX_REFERENCE_LENGTH, required=True)
        if reference is None:
            return
        spec = CalendarSpec(_trim(calendar), reference, valid_from)
        try:
            # Schreiber = Leser (H-345 N4): dieselbe Angabe muss der Aufloeser
            # der Tagesreihe genau so belegen.
            # Handelsplaetze tragen Fundstelle/Gueltig-ab nur in dieser Reihe,
            # NAV-CAL-Codes auch in der Quellenangabe.
            if spec.calendar.startswith("NAV-CAL:"):
                source_with_trading_venue("nav:probe", spec.calendar, reference=spec.reference,
                                          valid_from=spec.valid_from)
            else:
                source_with_trading_venue("nav:probe", spec.calendar)
        except ValueError:
            bad(f"Kalender {spec.calendar!r} mit Fundstelle und Gültig-ab nicht belegbar.")
            return
        if batch.calendars and spec.valid_from <= batch.calendars[-1].valid_from:
            bad("Gültig-ab-Daten aufsteigend und ohne Wiederholung angeben.")
            return
        batch.calendars.append(spec)


def parse_batch(body: Any) -> ParsedBatch:
    """JSON-Auftrag (gelesen mit ``loads_json``) -> Auftrag."""
    batch = ParsedBatch()
    if not isinstance(body, Mapping):
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail="Objekt erwartet."))
        return batch
    _read_header(batch, body)
    rows = body.get("rows")
    if not isinstance(rows, list):
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_BODY_INVALID", detail="rows als Liste."),
                    field_name="rows")
        return batch
    if not rows:
        batch.flag_error(ReasonCode.NAV_ROWS_EMPTY, message("NAV_ROWS_EMPTY"), field_name="rows")
    if len(rows) > MAX_ROWS:
        raise _fail(ReasonCode.NAV_TOO_MANY_ROWS, 413, message("NAV_TOO_MANY_ROWS", max_rows=MAX_ROWS))
    batch.rows = [_read_row(batch, i, raw) for i, raw in enumerate(rows, start=1)]
    return batch


def loads_json(raw: bytes) -> Any:
    """JSON exakt lesen: Zahlen als Originaltext (``JsonNumber``), nie ``float``;
    NaN/Infinity werden abgelehnt."""
    def no_constant(name: str) -> Any:
        raise ValueError(name)

    try:
        return json.loads(raw.decode("utf-8"), parse_float=JsonNumber, parse_int=JsonNumber,
                          parse_constant=no_constant)
    except (UnicodeDecodeError, ValueError):
        raise _fail(ReasonCode.NAV_BODY_INVALID, 422,
                    message("NAV_BODY_INVALID", detail="kein gültiges JSON (UTF-8).")) from None


def csv_rows(data: bytes) -> list[dict]:
    """CSV der Vorlage -> Zeilen-Objekte (Kopf ``date;nav;distribution;ex_date;
    jump_reason``, Trennzeichen ``;`` oder ``,``, UTF-8 mit oder ohne BOM).

    Dezimalpunkt ist Pflicht; weil das Komma nie Dezimalzeichen ist, ist es als
    Trennzeichen eindeutig. Leere Zeilen werden uebersprungen. Ein Kopf, der
    nicht der Vorlage entspricht, wird abgelehnt (nie Spalten raten)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _fail(ReasonCode.NAV_CSV_ENCODING, 422, message("NAV_CSV_ENCODING")) from None
    # H-352 P3-6: genaue Meldung statt «Kopfzeile» (UTF-16 ohne BOM ist gueltiges
    # UTF-8 mit Nullbytes; reine CR-Zeilenenden ergeben eine einzige Zeile).
    # C-H356-01: Zeilentrenner (LF, CR+LF) von Feldinhalt unterscheiden. Nullbytes
    # in der Kopfzeile = UTF-16 ohne BOM (Datei); ein NUL in einer Zelle ist
    # Feldinhalt und wird je Zeile/Feld abgelehnt.
    first = text.split("\n", 1)[0]
    first = first[:-1] if first.endswith("\r") else first  # A1184c-03: nur das CR des CR+LF
    if "\x00" in first:
        raise _fail(ReasonCode.NAV_CSV_ENCODING, 422, message("NAV_CSV_NUL"))
    if "\r" in text and "\n" not in text:
        raise _fail(ReasonCode.NAV_CSV_LINE_ENDING, 422, message("NAV_CSV_LINE_ENDING"))
    # CR+LF ist Zeilentrenner; ein einzelnes CR in einer Zeile ist Feldinhalt (das
    # csv-Modul behandelte es sonst still als Zeilenende). Es wird bis zur
    # Zellen-Rueckgabe durch einen Platzhalter vertreten und dort zurueckgesetzt.
    text = re.sub(r"\r(?!\n)", _CSV_LONE_CR, text)
    delimiter = next((d for d in (";", ",") if first == d.join(CSV_COLUMNS)), None)
    if delimiter is None:
        raise _fail(ReasonCode.NAV_CSV_HEADER, 422, message("NAV_CSV_HEADER", expected=";".join(CSV_COLUMNS)))
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, quotechar='"', strict=True)

    def cell(value: str) -> Optional[str]:
        value = value.replace(_CSV_LONE_CR, "\r")
        return None if _blank(value) else value

    next(reader)
    out: list[dict] = []
    try:
        for cells in reader:
            if all(_blank(c.replace(_CSV_LONE_CR, "\r")) for c in cells):
                continue
            if len(cells) != len(CSV_COLUMNS):
                out.append({"__columns__": len(cells)})
                continue
            out.append({k: cell(v) for k, v in zip(CSV_COLUMNS, cells)})
            if len(out) > MAX_ROWS:
                raise _fail(ReasonCode.NAV_TOO_MANY_ROWS, 413, message("NAV_TOO_MANY_ROWS", max_rows=MAX_ROWS))
    except csv.Error as exc:
        line = reader.line_num
        if "field larger than field limit" in str(exc):
            raise _fail(ReasonCode.NAV_CSV_CELL_TOO_LONG, 422,
                        message("NAV_CSV_CELL_TOO_LONG", line=line, max_length=f"{csv.field_size_limit():,}".replace(",", "'"))
                        ) from None
        raise _fail(ReasonCode.NAV_CSV_QUOTING, 422, message("NAV_CSV_QUOTING", line=line)) from None
    return out


def parse_csv_batch(metadata: Any, data: bytes) -> ParsedBatch:
    """Angaben (JSON-Objekt ohne ``rows``) und CSV-Werte -> Auftrag."""
    rows = csv_rows(data)
    if not isinstance(metadata, Mapping) or "rows" in metadata:
        batch = ParsedBatch()
        batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                    message("NAV_BODY_INVALID", detail="metadata als Objekt ohne rows."), field_name="metadata")
        return batch
    columns = {i: r.pop("__columns__") for i, r in enumerate(rows, start=1) if "__columns__" in r}
    batch = parse_batch({**metadata, "rows": rows})
    for index, found in columns.items():
        row = batch.rows[index - 1]
        batch.issues = [i for i in batch.issues if i.row != index]
        row.errors = 0
        batch.flag_error(ReasonCode.NAV_CSV_COLUMNS, message("NAV_CSV_COLUMNS", found=found, expected=len(CSV_COLUMNS)),
                    row=row)
    return batch


# ---------------------------------------------------------------------------
# Kalender, Luecken, Spruenge
# ---------------------------------------------------------------------------
def _active_calendar(calendars: list[CalendarSpec], day: Date) -> Optional[CalendarSpec]:
    active = None
    for spec in calendars:
        if spec.valid_from <= day:
            active = spec
    return active


def _valuation_day(calendars: list[CalendarSpec], day: Date) -> Optional[bool]:
    spec = _active_calendar(calendars, day)
    return None if spec is None else is_trading_day(spec.calendar, day)


def _undetermined(calendars: list[CalendarSpec], day: Date) -> Optional[CalendarSpec]:
    """H-352: Kalender, in dem ``day`` ein Schliesstag mit «Beleg offen» ist
    (``trading_calendar.undetermined_day``), sonst ``None``."""
    spec = _active_calendar(calendars, day)
    return spec if spec is not None and undetermined_day(spec.calendar, day) else None


def _period_label(frequency: str, day: Date) -> str:
    if frequency == "weekly":
        iso = day.isocalendar()
        return f"derselben Kalenderwoche ({iso[1]}/{iso[0]})"
    if frequency == "monthly":
        return f"demselben Monat ({day.month:02d}.{day.year})"
    return f"demselben Quartal (Q{(day.month - 1) // 3 + 1} {day.year})"


def _period_key(frequency: str, day: Date) -> tuple[int, int]:
    if frequency == "weekly":
        iso = day.isocalendar()
        return (iso[0], iso[1])
    if frequency == "monthly":
        return (day.year, day.month)
    return (day.year, (day.month - 1) // 3 + 1)


def _gap(calendars: list[CalendarSpec], frequency: str, prev: Date, cur: Date
         ) -> tuple[int, Optional[Date], Optional[Date], list[Date]]:
    """(fehlende Termine, erster fehlender Bewertungstag, erster Tag ohne
    belegten Kalender, unbestimmte Tage) zwischen zwei Werten, gemessen am
    Rhythmus und am Kalender. H-352: ein Schliesstag mit «Beleg offen» ohne
    NAV ist weder Luecke noch bestaetigter Schliesstag («unbestimmt», je Tag
    gemeldet); ein Jahr ohne belegten Kalender bleibt fail-closed."""
    missing_days: list[Date] = []
    unproven: Optional[Date] = None
    undetermined: list[Date] = []
    day = prev + timedelta(days=1)
    while day < cur:
        valuation = _valuation_day(calendars, day)
        if valuation is None:
            if _undetermined(calendars, day) is not None:
                undetermined.append(day)
            elif unproven is None:
                unproven = day
        if valuation:
            missing_days.append(day)
        day += timedelta(days=1)
    if frequency == "daily":
        return len(missing_days), (missing_days[0] if missing_days else None), unproven, undetermined
    own = {_period_key(frequency, prev), _period_key(frequency, cur)}
    periods: dict[tuple[int, int], Date] = {}
    for d in missing_days:
        key = _period_key(frequency, d)
        if key not in own:
            periods.setdefault(key, d)
    first = min(periods.values()) if periods else None
    return len(periods), first, unproven, undetermined


def _steps(calendars: list[CalendarSpec], prev: Date, cur: Date) -> int:
    """Bewertungstage in (prev, cur] -- Mass der Zeit zwischen zwei Werten.
    ``cur`` traegt einen Wert und zaehlt immer (H-352: auch ein unbestimmter
    Tag, den der eigene NAV belegt)."""
    count, day = 0, prev + timedelta(days=1)
    while day <= cur:
        if day == cur or _valuation_day(calendars, day):
            count += 1
        day += timedelta(days=1)
    return max(count, 1)


def jump_log_limit(bucket: str, steps: int) -> float:
    """Nur fuer den Anzeigetext der Schranke; entschieden wird exakt (jump_exceeds)."""
    return math.log1p(DAILY_JUMP_THRESHOLDS[bucket]) * math.sqrt(steps)


JUMP_DECIMAL_PRECISIONS = (60, 120, 240, 480, 960)


def jump_exceeds(ratio: Fraction, bucket: str, steps: int) -> bool:
    """Wahr genau dann, wenn |ln ratio| > sqrt(steps) * ln(1 + Schranke); kein
    binaeres Gleitkomma an der Schwelle (Muster C-H343-02).

    x = max(r, 1/r) >= 1, q = 1 + Schranke als exakter Dezimalbruch (0.06 ->
    53/50). Ist steps ein Quadrat k*k (taeglich: 1), entscheidet der
    Ganzzahlvergleich x > q**k; genau auf der Schranke ist zulaessig. Sonst ist
    q**sqrt(steps) transzendent (Gelfond-Schneider), Gleichheit also
    ausgeschlossen: ln x und sqrt(steps)*ln q werden dezimal mit korrekt
    gerundetem ln/sqrt verglichen, die Genauigkeit verdoppelt sich, bis der
    Abstand die Fehlerschranke uebersteigt. Unentschieden nach 960 Stellen ->
    als Sprung gewertet (fail-closed)."""
    if ratio <= 0 or steps < 1:
        return True
    x = ratio if ratio >= 1 else 1 / ratio
    q = 1 + Fraction(str(DAILY_JUMP_THRESHOLDS[bucket]))
    k = math.isqrt(steps)
    if k * k == steps:
        return x > q ** k
    for digits in JUMP_DECIMAL_PRECISIONS:
        with localcontext() as ctx:
            ctx.prec = digits + 10
            ln_x = Decimal(x.numerator).ln() - Decimal(x.denominator).ln()
            bound = (Decimal(q.numerator).ln() - Decimal(q.denominator).ln()) * Decimal(steps).sqrt()
            gap = ln_x - bound
            tolerance = Decimal(10) ** -digits * (abs(ln_x) + abs(bound) + 1)
            if gap > tolerance:
                return True
            if gap < -tolerance:
                return False
    return True


def _pct(value: float) -> str:
    return f"{value * 100:+.2f} %"


def _limit_text(limit: float) -> str:
    return f"{math.expm1(-limit) * 100:.1f} % bis +{math.expm1(limit) * 100:.1f} %"


# ---------------------------------------------------------------------------
# Plan (Probelauf und Freigabe rechnen dasselbe)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PointState:
    date: Date
    nav_text: str
    nav_micros: int
    distribution_text: Optional[str]
    distribution_micros: Optional[int]
    ex_date: Optional[Date]
    jump_reason: Optional[str]
    source: str
    origin: str  # "batch" oder "stored"
    row: Optional[int] = None

    def canonical(self) -> list:
        return [self.date.isoformat(), self.nav_text, self.distribution_text,
                self.ex_date.isoformat() if self.ex_date else None, self.jump_reason, self.source]


@dataclass
class Plan:
    batch: ParsedBatch
    product: Optional[Product] = None
    series: Optional[FundNavSeries] = None
    mode: Optional[str] = None
    points: list[PointState] = field(default_factory=list)
    calendars: list[CalendarSpec] = field(default_factory=list)
    added: int = 0
    changed: int = 0
    removed: int = 0
    unchanged: int = 0
    state_before: Optional[str] = None
    state_after: Optional[str] = None
    total_return_admissible: Optional[bool] = None

    @property
    def errors(self) -> int:
        return sum(1 for i in self.batch.issues if i.severity == ERROR)

    def report(self) -> dict:
        issues = sorted(self.batch.issues, key=lambda i: (i.row is not None, i.row or 0))
        product = self.product
        tr_note = None
        no_rows = any(i.code == ReasonCode.NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS.value for i in self.batch.issues)
        if self.total_return_admissible is False and not no_rows:  # NO_ROWS nennt den Grund selbst
            tr_note = message(TOTAL_RETURN_REASON_MESSAGES[
                TR_INCOMPLETE if any(p.distribution_micros is not None for p in self.points)
                else TR_NO_DISTRIBUTIONS])
        return {
            "ok": self.errors == 0,
            "mode": self.mode, "mode_label": NAV_MODE_LABELS.get(self.mode or ""),
            "summary": {"rows": len(self.batch.rows), "errors": self.errors,
                        "notes": sum(1 for i in issues if i.severity == NOTE),
                        "added": self.added, "changed": self.changed, "removed": self.removed,
                        "unchanged": self.unchanged},
            "message": (message("NAV_IMPORT_INVALID", errors=self.errors) if self.errors
                        else (message("NAV_UNCHANGED") if self.mode == "unchanged" else None)),
            "share_class": None if product is None else {
                "product_id": product.id, "product_name": product.product_name, "isin": product.isin,
                "internal_id": product.internal_product_id, "currency": product.currency},
            "return_basis": self.batch.return_basis,
            "return_basis_label": NAV_BASIS_LABELS.get(self.batch.return_basis or ""),
            "distributions_complete": self.batch.distributions_complete,
            "total_return": {"admissible": self.total_return_admissible, "message": tr_note},
            "series_state_before": self.state_before, "series_state_after": self.state_after,
            "issues": [i.out() for i in issues],
        }


def total_return_admissible(return_basis: Optional[str], distribution_count: int,
                            distributions_complete: Optional[bool] = None) -> bool:
    """TR-Regel (#1177, H-352 P2-3): Gesamtrendite nur mit Basis TR oder mit
    erfassten Ausschuettungen UND der Angabe «Ausschuettungen vollstaendig:
    ja». Eine PR-Reihe ohne diese Angabe ist Kursrendite (eine fehlende von
    mehreren Ausschuettungen faellt sonst durch keine Sprungschranke auf)."""
    return return_basis == "TR" or (distribution_count > 0 and distributions_complete is True)


#: A1184c-04: Grund des TR-Status -- EINE Unterscheidung fuer Pruefbericht,
#: Hinweis und Reihenliste (Klartext: ``TOTAL_RETURN_REASON_MESSAGES``).
TR_ADMISSIBLE = "admissible"
TR_NO_DISTRIBUTIONS = "no_distributions"
TR_INCOMPLETE = "incomplete"
TOTAL_RETURN_REASON_MESSAGES = {TR_NO_DISTRIBUTIONS: "NAV_NO_TOTAL_RETURN",
                                TR_INCOMPLETE: "NAV_NO_TOTAL_RETURN_INCOMPLETE"}


def total_return_reason(return_basis: Optional[str], distribution_count: int,
                        distributions_complete: Optional[bool] = None) -> str:
    """``admissible`` | ``no_distributions`` (PR ohne jede Ausschuettung) |
    ``incomplete`` (PR mit Ausschuettung, Vollstaendigkeit nicht bestaetigt)."""
    if total_return_admissible(return_basis, distribution_count, distributions_complete):
        return TR_ADMISSIBLE
    return TR_INCOMPLETE if distribution_count > 0 else TR_NO_DISTRIBUTIONS


def calendar_choices() -> list[list[str]]:
    """Auswahl «Bewertungskalender» (``/terms``): Plaetze mit Klartext aus
    ``VENUE_LABELS`` (A1210b-07: keine Marke, keine eigene Liste der Maske)."""
    venues = (VENUE_SIX, VENUE_XETRA, VENUE_LSE, VENUE_NYSE)
    return ([[v, NAV_CALENDAR_VENUE_LABEL.format(venue=venue_label(v))] for v in venues]
            + [[VALUATION_CALENDAR_DAYS, NAV_CALENDAR_DAYS_LABEL]])


def total_return_texts() -> dict[str, str]:
    """Klartext je Grund (``/terms``, Reihenliste der Maske)."""
    return {TR_ADMISSIBLE: NAV_TOTAL_RETURN_ADMISSIBLE,
            **{k: message(v) for k, v in TOTAL_RETURN_REASON_MESSAGES.items()}}


def series_state_sha256(currency: str, frequency: str, basis: str, source: str,
                        calendars: Iterable[CalendarSpec], points: Iterable[PointState],
                        distributions_complete: Optional[bool] = None) -> str:
    """Pruefwert des ganzen Inhalts einer Reihe (Angaben, Kalender, Werte).
    ``distributions_complete`` nur, wenn angegeben (Pruefwerte ohne Angabe
    bleiben gleich)."""
    canonical = {"format": FORMAT_VERSION, "currency": currency, "nav_frequency": frequency,
                 "return_basis": basis, "source": source,
                 **({"distributions_complete": distributions_complete}
                    if distributions_complete is not None else {}),
                 "calendars": [list(c.key()) for c in calendars],
                 "points": [p.canonical() for p in sorted(points, key=lambda p: p.date)]}
    return evidence_hash(canonical, scheme=SCHEME_V1)


def _stored_points(db: Session, series: FundNavSeries) -> list[PointState]:
    rows = (db.query(FundNavPoint).filter(FundNavPoint.series_id == series.id,
                                          FundNavPoint.tenant_id == series.tenant_id)
            .order_by(FundNavPoint.nav_date).all())
    return [PointState(Date.fromisoformat(r.nav_date), r.nav_text, int(r.nav_micros), r.distribution_text,
                       int(r.distribution_micros) if r.distribution_micros is not None else None,
                       Date.fromisoformat(r.distribution_ex_date) if r.distribution_ex_date else None,
                       r.jump_reason, r.source, "stored") for r in rows]


def _stored_calendars(db: Session, series: FundNavSeries) -> list[CalendarSpec]:
    rows = (db.query(FundNavCalendarPeriod).filter(FundNavCalendarPeriod.series_id == series.id,
                                                   FundNavCalendarPeriod.tenant_id == series.tenant_id)
            .order_by(FundNavCalendarPeriod.valid_from).all())
    return [CalendarSpec(r.calendar, r.reference, Date.fromisoformat(r.valid_from)) for r in rows]


def stored_state_sha256(db: Session, series: FundNavSeries) -> str:
    return series_state_sha256(series.currency, series.nav_frequency, series.return_basis, series.source,
                               _stored_calendars(db, series), _stored_points(db, series),
                               series.distributions_complete)


def _resolve_product(db: Session, tenant_id: str, batch: ParsedBatch) -> Optional[Product]:
    """Anteilsklasse nur unter den fuer den Mandanten sichtbaren Produkten
    (eigene und gemeinsamer Katalog); die Meldung nennt keinen anderen Mandanten."""
    query = db.query(Product).filter(Product.deleted_at.is_(None))
    if batch.internal_id:
        matches = query.filter(Product.tenant_id == tenant_id,
                               Product.internal_product_id == batch.internal_id).all()
        if batch.isin:
            matches = [p for p in matches if (p.isin or "").upper() == batch.isin]
    else:
        matches = query.filter(or_(Product.tenant_id == tenant_id, Product.tenant_id.is_(None)),
                               Product.isin == batch.isin).all()
    if not matches:
        batch.flag_error(ReasonCode.NAV_SHARE_CLASS_UNKNOWN, message("NAV_SHARE_CLASS_UNKNOWN"),
                    field_name="share_class")
        return None
    if len(matches) > 1:
        # H-352 P3-9: eine spaeter im gemeinsamen Katalog angelegte ISIN, die die
        # Firma schon fuehrt -- als solche erkennen (fail-closed, eigener Hinweis).
        own = [p for p in matches if p.tenant_id == tenant_id]
        if own and len(own) < len(matches):
            batch.flag_error(ReasonCode.NAV_SHARE_CLASS_CATALOG_DUPLICATE,
                             message("NAV_SHARE_CLASS_CATALOG_DUPLICATE"), field_name="share_class")
            return None
        batch.flag_error(ReasonCode.NAV_SHARE_CLASS_AMBIGUOUS, message("NAV_SHARE_CLASS_AMBIGUOUS"),
                    field_name="share_class")
        return None
    return matches[0]


def _metadata_differences(series: FundNavSeries, stored_calendars: list[CalendarSpec], batch: ParsedBatch,
                          last_stored: Optional[Date]) -> list[str]:
    fields = []
    if series.currency != batch.currency:
        fields.append("Währung")
    if series.nav_frequency != batch.nav_frequency:
        fields.append("NAV-Rhythmus")
    if series.return_basis != batch.return_basis:
        fields.append("Basis")
    if series.source != batch.source:
        fields.append("Herkunft")
    if series.distributions_complete is not None and series.distributions_complete != batch.distributions_complete:
        fields.append("Ausschüttungen vollständig")
    old = [c.key() for c in stored_calendars]
    new = [c.key() for c in batch.calendars]
    extended = (new[:len(old)] == old and last_stored is not None
                and all(c.valid_from > last_stored for c in batch.calendars[len(old):]))
    if new != old and not extended:
        fields.append("Bewertungskalender")
    return fields


def _same_value(a: PointState, b: PointState) -> bool:
    """Gleicher Wert im Sinn des Verlaengerns: NAV hoechstens 1 bp verschieden,
    Ausschuettung und Ex-Tag genau gleich."""
    return (abs(Fraction(a.nav_micros, b.nav_micros) - 1) <= OVERLAP_TOLERANCE
            and a.distribution_micros == b.distribution_micros and a.ex_date == b.ex_date)


def plan_import(db: Session, tenant_id: str, batch: ParsedBatch, *, today: Optional[Date] = None) -> Plan:
    """Probelauf: prueft den Auftrag gegen die gespeicherte Reihe; schreibt nie."""
    today = today or zurich_today()
    plan = Plan(batch=batch)
    header_ok = not any(i.severity == ERROR and i.row is None for i in batch.issues)
    if batch.isin or batch.internal_id:
        plan.product = _resolve_product(db, tenant_id, batch)
    product = plan.product
    bucket = None
    if product is not None:
        if batch.currency and batch.currency != (product.currency or "").upper():
            batch.flag_error(ReasonCode.NAV_CURRENCY_MISMATCH, message("NAV_CURRENCY_MISMATCH", currency=batch.currency,
                                                                  expected=product.currency), field_name="currency")
        expected = getattr(product, "nav_frequency", None)
        if batch.nav_frequency and expected and expected != batch.nav_frequency:
            batch.flag_error(ReasonCode.NAV_FREQUENCY_MISMATCH,
                        message("NAV_FREQUENCY_MISMATCH", frequency=NAV_FREQUENCY_LABELS[batch.nav_frequency],
                                expected=NAV_FREQUENCY_LABELS.get(expected, expected)), field_name="nav_frequency")
        bucket = _ASSET_BUCKETS.get(str(product.asset_class or "").strip())
        if bucket is None:
            batch.flag_error(ReasonCode.NAV_ASSET_CLASS_UNSUPPORTED,
                        message("NAV_ASSET_CLASS_UNSUPPORTED", asset_class=product.asset_class))
        plan.series = (db.query(FundNavSeries)
                       .filter(FundNavSeries.tenant_id == tenant_id, FundNavSeries.product_id == product.id)
                       .one_or_none())
    header_ok = header_ok and not any(i.severity == ERROR and i.row is None for i in batch.issues)
    if not header_ok:
        return plan

    stored: list[PointState] = []
    stored_calendars: list[CalendarSpec] = []
    full_replace = False
    if plan.series is not None:
        stored = _stored_points(db, plan.series)
        stored_calendars = _stored_calendars(db, plan.series)
        plan.state_before = series_state_sha256(plan.series.currency, plan.series.nav_frequency,
                                                plan.series.return_basis, plan.series.source,
                                                stored_calendars, stored, plan.series.distributions_complete)
        differences = _metadata_differences(plan.series, stored_calendars, batch,
                                            stored[-1].date if stored else None)
        if differences and batch.mode != "replace":
            batch.flag_error(ReasonCode.NAV_SERIES_METADATA_DIFFERS,
                        message("NAV_SERIES_METADATA_DIFFERS", fields=", ".join(differences)))
            return plan
        full_replace = bool(differences)
    plan.calendars = list(batch.calendars)

    # 1. Zeilen in sich: Reihenfolge, Duplikate, Zukunft, Basis.
    accepted: list[ParsedRow] = []
    last: Optional[Date] = None
    for row in batch.rows:
        if row.date is None:
            continue
        if row.date > today:
            batch.flag_error(ReasonCode.NAV_DATE_FUTURE, message("NAV_DATE_FUTURE", date=ch_date(row.date)), row=row,
                        date=row.date, field_name="date")
        if last is not None and row.date == last:
            batch.flag_error(ReasonCode.NAV_DATE_DUPLICATE, message("NAV_DATE_DUPLICATE", date=ch_date(row.date)),
                        row=row, date=row.date, field_name="date")
            continue
        if last is not None and row.date < last:
            batch.flag_error(ReasonCode.NAV_DATE_NOT_ASCENDING,
                        message("NAV_DATE_NOT_ASCENDING", date=ch_date(row.date), previous=ch_date(last)),
                        row=row, date=row.date, field_name="date")
            continue
        last = row.date
        if row.distribution_micros is not None and batch.return_basis == "TR":
            batch.flag_error(ReasonCode.NAV_DISTRIBUTION_ON_TR, message("NAV_DISTRIBUTION_ON_TR"), row=row,
                        date=row.date, field_name="distribution")
        accepted.append(row)
    batch_points = {r.date: PointState(r.date, r.nav_text or "", r.nav_micros or 0, r.distribution_text,
                                       r.distribution_micros, r.ex_date, r.jump_reason, batch.source or "",
                                       "batch", r.index)
                    for r in accepted}
    rows_by_date = {r.date: r for r in accepted}

    # 2. Ueberschneidung und Modus.
    stored_by_date = {p.date: p for p in stored}
    if plan.series is None:
        plan.mode = "create"
        merged = dict(batch_points)
        plan.added = len(merged)
    elif full_replace or (batch.mode == "replace" and batch_points):
        plan.mode = "replace"
        lo, hi = (min(batch_points), max(batch_points)) if batch_points else (None, None)
        keep = {} if full_replace else {d: p for d, p in stored_by_date.items() if not (lo <= d <= hi)}
        merged = {**keep, **batch_points}
        for d, p in batch_points.items():
            old = stored_by_date.get(d)
            if old is None:
                plan.added += 1
            elif old.canonical() == p.canonical():
                plan.unchanged += 1
            else:
                plan.changed += 1
        plan.removed = sum(1 for d in stored_by_date if d not in merged)
    else:
        merged = dict(stored_by_date)
        for d, p in batch_points.items():
            old = stored_by_date.get(d)
            if old is None:
                merged[d] = p
                plan.added += 1
            elif not p.nav_micros:
                merged[d] = p  # Wert der Zeile ungueltig (dort gemeldet), kein Vergleich
            elif old.source != p.source:
                # Herkunft je Zeile: ein gespeicherter Wert anderer Herkunft
                # (z. B. Rest eines Teil-Ersatzes) wird nie still bestaetigt.
                batch.flag_error(ReasonCode.NAV_OVERLAP_OTHER_SOURCE,
                            message("NAV_OVERLAP_OTHER_SOURCE", date=ch_date(d), stored_source=old.source),
                            row=rows_by_date[d], date=d, field_name="source")
            elif _same_value(p, old):
                plan.unchanged += 1
                batch.flag_note(ReasonCode.NAV_OVERLAP_SAME, message("NAV_OVERLAP_SAME", date=ch_date(d)),
                           row=rows_by_date[d], date=d)
            else:
                deviation = Fraction(p.nav_micros, old.nav_micros) - 1
                batch.flag_error(ReasonCode.NAV_OVERLAP_DIFFERS,
                            message("NAV_OVERLAP_DIFFERS", date=ch_date(d), stored=old.nav_text,
                                    deviation=f"{float(deviation) * 10_000:+.2f} bp"),
                            row=rows_by_date[d], date=d, field_name="nav")
        plan.mode = "extend" if plan.added else "unchanged"

    # 3. Reihe als Ganzes: Kalender, Luecken, Ausschuettungen, Spruenge.
    ordered = [merged[d] for d in sorted(merged)]
    for i, point in enumerate(ordered):
        prev = ordered[i - 1] if i else None
        target = point if point.origin == "batch" else (prev if prev is not None and prev.origin == "batch" else None)
        if target is None:
            continue
        row = rows_by_date[target.date]
        if point.origin == "batch":
            _check_calendar(batch, plan.calendars, row, point.date)
        if prev is None:
            if point.distribution_micros is not None:
                batch.flag_error(ReasonCode.NAV_DISTRIBUTION_WITHOUT_PREVIOUS, message("NAV_DISTRIBUTION_WITHOUT_PREVIOUS"),
                            row=row, date=point.date, field_name="distribution")
            continue
        _check_step(batch, plan.calendars, batch.nav_frequency or "daily", bucket, prev, point, row)

    plan.points = ordered
    distributions = sum(1 for p in ordered if p.distribution_micros is not None)
    if batch.return_basis == "TR" and batch.distributions_complete is not None:
        batch.flag_error(ReasonCode.NAV_BODY_INVALID, message("NAV_DISTRIBUTIONS_COMPLETE_ON_TR"),
                         field_name="distributions_complete")
    elif batch.return_basis == "PR" and distributions and batch.distributions_complete is None:
        batch.flag_error(ReasonCode.NAV_DISTRIBUTIONS_COMPLETE_MISSING, message("NAV_DISTRIBUTIONS_COMPLETE_MISSING"),
                         field_name="distributions_complete")
    elif (batch.return_basis == "PR" and batch.distributions_complete is True and not distributions
          and not plan.errors):  # sonst waere eine fehlerhafte Zeile die Ursache
        # A1184b P2-A: «ja» ohne jede Ausschuettung waere ein gespeicherter
        # Widerspruch (vollstaendig=ja, aber nie als Gesamtrendite verwendbar).
        batch.flag_error(ReasonCode.NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS, message("NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS"),
                         field_name="distributions_complete")
    plan.total_return_admissible = total_return_admissible(batch.return_basis, distributions,
                                                           batch.distributions_complete)
    if plan.total_return_admissible is False and not any(
            i.code == ReasonCode.NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS.value for i in batch.issues):
        key = TOTAL_RETURN_REASON_MESSAGES[TR_INCOMPLETE if distributions else TR_NO_DISTRIBUTIONS]
        batch.flag_note(ReasonCode.NAV_NO_TOTAL_RETURN, message(key))
    if plan.errors == 0:
        plan.state_after = series_state_sha256(batch.currency, batch.nav_frequency, batch.return_basis,
                                               batch.source, plan.calendars, ordered, batch.distributions_complete)
        if plan.series is not None and plan.state_after == plan.state_before:
            plan.mode = "unchanged"
    return plan


def _check_calendar(batch: ParsedBatch, calendars: list[CalendarSpec], row: ParsedRow, day: Date) -> None:
    spec = _active_calendar(calendars, day)
    if spec is None:
        batch.flag_error(ReasonCode.NAV_DATE_BEFORE_CALENDAR,
                    message("NAV_DATE_BEFORE_CALENDAR", date=ch_date(day), valid_from=ch_date(calendars[0].valid_from)),
                    row=row, date=day, field_name="date")
        return
    valuation = is_trading_day(spec.calendar, day)
    if valuation is None and undetermined_day(spec.calendar, day):
        # H-352: «Beleg offen» -- der eigene NAV belegt den Tag fuer diese Reihe.
        batch.flag_note(ReasonCode.NAV_DAY_SELF_EVIDENCED,
                        message("NAV_DAY_SELF_EVIDENCED", date=ch_date(day), calendar=venue_label(spec.calendar)),
                        row=row, date=day)
    elif valuation is None:
        batch.flag_error(ReasonCode.NAV_CALENDAR_UNPROVEN,
                    message("NAV_CALENDAR_UNPROVEN", date=ch_date(day), year=day.year,
                            calendar=venue_label(spec.calendar)),
                    row=row, date=day, field_name="date")
    elif not valuation:
        batch.flag_error(ReasonCode.NAV_DATE_NOT_VALUATION_DAY,
                    message("NAV_DATE_NOT_VALUATION_DAY", date=ch_date(day), calendar=venue_label(spec.calendar)),
                    row=row, date=day, field_name="date")


def _check_step(batch: ParsedBatch, calendars: list[CalendarSpec], frequency: str, bucket: Optional[str],
                prev: PointState, point: PointState, row: ParsedRow) -> None:
    missing, first_missing, unproven, undetermined = _gap(calendars, frequency, prev.date, point.date)
    if unproven is not None:
        spec = _active_calendar(calendars, unproven) or calendars[0]
        batch.flag_error(ReasonCode.NAV_CALENDAR_UNPROVEN,
                    message("NAV_CALENDAR_UNPROVEN", date=ch_date(unproven), year=unproven.year,
                            calendar=venue_label(spec.calendar)),
                    row=row, date=point.date)
    for day in undetermined:
        spec = _undetermined(calendars, day)
        batch.flag_note(ReasonCode.NAV_DAY_UNDETERMINED,
                        message("NAV_DAY_UNDETERMINED", date=ch_date(day), calendar=venue_label(spec.calendar)),
                        row=row, date=day)
    if frequency != "daily" and _period_key(frequency, prev.date) == _period_key(frequency, point.date):
        # H-352 P3-2: ein Wert je Woche, Monat bzw. Quartal.
        batch.flag_error(ReasonCode.NAV_PERIOD_DUPLICATE,
                    message("NAV_PERIOD_DUPLICATE", period=_period_label(frequency, point.date),
                            previous=ch_date(prev.date), date=ch_date(point.date),
                            frequency=NAV_FREQUENCY_LABELS[frequency]),
                    row=row, date=point.date, field_name="date")
    if missing:
        singular, plural = NAV_GAP_UNITS[frequency]
        batch.flag_error(ReasonCode.NAV_GAP,
                    message("NAV_GAP", date=ch_date(point.date), missing=f"{missing} {singular if missing == 1 else plural}",
                            frequency=NAV_FREQUENCY_LABELS[frequency], first_missing=ch_date(first_missing)),
                    row=row, date=point.date, field_name="date")
    if not prev.nav_micros or not point.nav_micros:
        return  # Wert der Zeile selbst ungueltig (dort gemeldet)
    if point.distribution_micros is not None:
        if point.ex_date is None or not (prev.date < point.ex_date <= point.date):
            batch.flag_error(ReasonCode.NAV_BODY_INVALID,
                        message("NAV_BODY_INVALID", detail=f"Ex-Tag muss nach dem {ch_date(prev.date)} und "
                                f"spätestens am {ch_date(point.date)} liegen."),
                        row=row, date=point.date, field_name="ex_date")
        if point.distribution_micros >= prev.nav_micros:
            batch.flag_error(ReasonCode.NAV_DISTRIBUTION_NOT_BELOW_NAV,
                        message("NAV_DISTRIBUTION_NOT_BELOW_NAV", distribution=point.distribution_text,
                                previous_nav=prev.nav_text), row=row, date=point.date, field_name="distribution")
            return
    if bucket is None:
        return
    steps = _steps(calendars, prev.date, point.date)
    limit = jump_log_limit(bucket, steps)
    raw = Fraction(point.nav_micros, prev.nav_micros)
    adjusted = Fraction(point.nav_micros + (point.distribution_micros or 0), prev.nav_micros)
    move = float(adjusted) - 1.0
    reason_on_batch = point.origin == "batch" and point.jump_reason
    params = dict(move=_pct(move), previous=ch_date(prev.date), limit=_limit_text(limit))
    if jump_exceeds(adjusted, bucket, steps):
        if reason_on_batch:
            batch.flag_note(ReasonCode.NAV_JUMP_CONFIRMED,
                       message("NAV_JUMP_CONFIRMED", move=params["move"], previous=params["previous"],
                               reason=point.jump_reason), row=row, date=point.date)
        else:
            batch.flag_error(ReasonCode.NAV_JUMP_UNEXPLAINED,
                        message("NAV_JUMP_UNEXPLAINED", asset_class=BUCKET_LABELS_DE[bucket], **params),
                        row=row, date=point.date, field_name="nav")
        return
    if reason_on_batch:
        batch.flag_error(ReasonCode.NAV_JUMP_REASON_UNUSED,
                    message("NAV_JUMP_REASON_UNUSED", move=params["move"], limit=params["limit"]),
                    row=row, date=point.date, field_name="jump_reason")
    elif jump_exceeds(raw, bucket, steps):
        batch.flag_note(ReasonCode.NAV_JUMP_EXPLAINED,
                   message("NAV_JUMP_EXPLAINED", move=_pct(float(raw) - 1.0), previous=params["previous"]),
                   row=row, date=point.date)


# ---------------------------------------------------------------------------
# Staging, Freigabe, Schreiben
# ---------------------------------------------------------------------------
def check_rate_limit(db: Session, user: User) -> None:
    """Hoechstens ``RATE_LIMIT_PER_MINUTE`` Anfragen je Person und Minute
    (Zaehler wie bei Machine Principals, ueber alle Replikate)."""
    now = int(time.time())
    window = now - now % RATE_WINDOW_SECONDS
    hits = count_window_hit(db, f"nav-import:{user.tenant_id}:{user.id}", window)
    db.commit()
    if hits > RATE_LIMIT_PER_MINUTE:
        raise DomainError(ReasonCode.NAV_RATE_LIMITED, message("NAV_RATE_LIMITED"), http_status=429,
                          headers={"Retry-After": str(window + RATE_WINDOW_SECONDS - now)})


def request_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _content_sha256(batch: ParsedBatch) -> str:
    return evidence_hash(batch.canonical(), scheme=SCHEME_V1)


def batch_out(db: Session, batch: FundNavImportBatch) -> dict:
    request = None
    if batch.dual_control_request_id:
        request = db.query(DualControlRequest).filter(DualControlRequest.id == batch.dual_control_request_id,
                                                      DualControlRequest.tenant_id == batch.tenant_id).one_or_none()
    status = batch.status
    if status == "staged" and request is not None and request.status == "rejected":
        status = "rejected"
    elif status == "staged" and request is not None and request.expires_at < int(time.time()):
        status = "expired"
    names = dict(db.query(User.id, User.full_name).filter(
        User.tenant_id == batch.tenant_id, User.id.in_([u for u in (batch.submitted_by, batch.decided_by) if u])).all())
    return {
        "id": batch.id, "status": status, "mode": batch.mode, "mode_label": NAV_MODE_LABELS.get(batch.mode),
        "product_id": batch.product_id, "series_id": batch.series_id,
        "rows": batch.row_count, "added": batch.added_count, "changed": batch.changed_count,
        "removed": batch.removed_count, "content_sha256": batch.content_sha256,
        "series_state_before": batch.series_state_before, "series_state_after": batch.series_state_after,
        "dual_control_request_id": batch.dual_control_request_id,
        "submitted_by": batch.submitted_by, "submitted_at": batch.submitted_at,
        "decided_by": batch.decided_by, "decided_at": batch.decided_at,
        # Anzeigenamen nur aus dem eigenen Mandanten (IDs bleiben massgeblich)
        "submitted_by_name": names.get(batch.submitted_by), "decided_by_name": names.get(batch.decided_by),
        "report": json.loads(batch.report),
    }


def _complete_text(value: Optional[bool]) -> str:
    """Pruefspur: Angabe «Ausschuettungen vollstaendig» (H-352 P2-3)."""
    return "-" if value is None else ("ja" if value else "nein")


def _check_idempotency_key(key: Optional[str]) -> str:
    # A1184c-01: Rohwert pruefen, nie vorher trimmen (sonst fielen
    # «abcdefgh\x85» und «abcdefgh» auf denselben Schluessel).
    text = key if isinstance(key, str) else ""
    if not _IDEMPOTENCY_KEY.fullmatch(text):
        raise _fail(ReasonCode.NAV_IDEMPOTENCY_KEY_MISSING, 400, message("NAV_IDEMPOTENCY_KEY_MISSING"))
    return text


def stage_import(db: Session, user: User, tenant_id: str, batch: ParsedBatch, *, idempotency_key: Optional[str],
                 raw_request: bytes) -> tuple[int, dict, bool]:
    """Einreichen: fehlerfreier Auftrag -> Staging + Vier-Augen-Antrag.

    Returns (HTTP-Status, Antwort, wiederholt?). Gleicher Schluessel mit
    gleichem Inhalt liefert den ersten Auftrag (nichts doppelt), mit anderem
    Inhalt ``409``. Ein fehlerhafter Auftrag wird nicht gespeichert (``422``
    mit Bericht). Committet nicht."""
    key = _check_idempotency_key(idempotency_key)
    digest = request_sha256(raw_request)
    previous = (db.query(FundNavImportBatch)
                .filter(FundNavImportBatch.tenant_id == tenant_id, FundNavImportBatch.idempotency_key == key)
                .one_or_none())
    if previous is not None:
        if previous.request_sha256 != digest:
            raise _fail(ReasonCode.NAV_IDEMPOTENCY_CONFLICT, 409, message("NAV_IDEMPOTENCY_CONFLICT"))
        return 200, batch_out(db, previous), True
    plan = plan_import(db, tenant_id, batch)
    report = plan.report()
    if plan.errors:
        raise _fail(ReasonCode.NAV_IMPORT_INVALID, 422, report["message"], report=report)
    record = FundNavImportBatch(
        id=str(uuid.uuid4()), tenant_id=tenant_id, idempotency_key=key, request_sha256=digest,
        content_sha256=_content_sha256(batch), series_id=plan.series.id if plan.series else None,
        product_id=plan.product.id, mode=plan.mode,
        status="unchanged" if plan.mode == "unchanged" else "staged",
        series_state_before=plan.state_before, series_state_after=plan.state_after,
        row_count=len(batch.rows), added_count=plan.added, changed_count=plan.changed, removed_count=plan.removed,
        payload=json.dumps(batch.canonical(), ensure_ascii=False, sort_keys=True),
        report=json.dumps(report, ensure_ascii=False, sort_keys=True),
        submitted_by=user.id, submitted_at=_iso_now())
    db.add(record)
    db.flush()
    audit_log(db, user_id=user.id, user_name=user.username, table_name="fund_nav_import_batches",
              record_id=record.id, action="CREATE", field_name=f"nav_import:{plan.mode}",
              old_value=f"state={plan.state_before or '-'}",
              new_value=(f"state={plan.state_after}; content={record.content_sha256}; product={record.product_id}; "
                         f"neu={plan.added} geändert={plan.changed} entfernt={plan.removed}; "
                         f"Ausschüttungen vollständig={_complete_text(batch.distributions_complete)}"),
              tenant_id=tenant_id)
    if record.status == "staged":
        request = dual_control.create_request(db, user, NAV_IMPORT_ACTION, {"batch_id": record.id})
        record.dual_control_request_id = request.id
        db.flush()
    return 201, batch_out(db, record), False


def _batch_for(db: Session, tenant_id: str, batch_id: str) -> FundNavImportBatch:
    record = (db.query(FundNavImportBatch)
              .filter(FundNavImportBatch.id == batch_id, FundNavImportBatch.tenant_id == tenant_id)
              .one_or_none())
    if record is None:
        raise _fail(ReasonCode.NAV_BATCH_UNKNOWN, 404, message("NAV_BATCH_UNKNOWN"))
    return record


def _replan(db: Session, record: FundNavImportBatch) -> Plan:
    """Gespeicherten Auftrag gegen den aktuellen Stand neu pruefen; nur wenn
    Stand vorher und nachher genau den eingereichten entsprechen."""
    if record.status != "staged":
        raise _fail(ReasonCode.NAV_BATCH_NOT_STAGED, 409, message("NAV_BATCH_NOT_STAGED"))
    stored = loads_json(record.payload.encode("utf-8"))
    if not isinstance(stored, dict) or stored.pop("format", None) != FORMAT_VERSION:
        raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED"))
    batch = parse_batch(stored)
    plan = plan_import(db, record.tenant_id, batch)
    if (plan.errors or plan.state_before != record.series_state_before
            or plan.state_after != record.series_state_after or plan.mode != record.mode):
        raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED"))
    return plan


def _prepare(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    if set(params) - {"batch_id", "content_sha256", "series_state_before", "series_state_after", "mode"}:
        raise _fail(ReasonCode.NAV_BODY_INVALID, 422, message("NAV_BODY_INVALID", detail="Erwartet: batch_id."))
    record = _batch_for(db, tenant_id, str(params.get("batch_id") or ""))
    plan = _replan(db, record)
    canonical = {"batch_id": record.id, "content_sha256": record.content_sha256,
                 "series_state_before": plan.state_before, "series_state_after": plan.state_after,
                 "mode": plan.mode}
    if any(k in params and params[k] != canonical[k] for k in canonical):
        raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED"))
    return f"nav-import:{record.id}", canonical


def _lock_for_write(db: Session, record: FundNavImportBatch) -> None:
    """H-352 P3-5: Auftrag und Reihe der Anteilsklasse vor dem Neuplanen
    sperren (PostgreSQL ``SELECT ... FOR UPDATE``; SQLite serialisiert
    Schreiber ohnehin). Zwei Freigaben verschiedener Auftraege derselben
    Reihe laufen so nacheinander; die zweite sieht den neuen Stand (409)."""
    (db.query(FundNavImportBatch)
     .filter(FundNavImportBatch.id == record.id, FundNavImportBatch.tenant_id == record.tenant_id)
     .with_for_update().one())
    (db.query(FundNavSeries)
     .filter(FundNavSeries.tenant_id == record.tenant_id, FundNavSeries.product_id == record.product_id)
     .with_for_update().one_or_none())


def _execute(db: Session, request: Any, payload: dict) -> dict:
    record = _batch_for(db, request.tenant_id, payload["batch_id"])
    approver = str(request.decided_by_user_id)
    # Nur der beim Einreichen erzeugte Antrag schreibt, und nie die Person, die
    # die Werte eingereicht hat (auch nicht ueber einen zweiten Antrag).
    if request.id != record.dual_control_request_id:
        raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED"))
    if approver == str(record.submitted_by):
        raise DomainError(ReasonCode.DUAL_CONTROL_SAME_PERSON,
                          "Antrag und Freigabe müssen von zwei verschiedenen Personen stammen.", http_status=403)
    _lock_for_write(db, record)
    plan = _replan(db, record)
    approver_user = db.query(User).filter(User.id == approver).one_or_none()
    now = _iso_now()
    batch = plan.batch
    series = plan.series
    if series is None:
        series = FundNavSeries(id=str(uuid.uuid4()), tenant_id=record.tenant_id, product_id=plan.product.id,
                               isin=plan.product.isin, internal_id=plan.product.internal_product_id,
                               currency=batch.currency, nav_frequency=batch.nav_frequency,
                               return_basis=batch.return_basis, source=batch.source,
                               distributions_complete=batch.distributions_complete,
                               state_sha256=plan.state_after, version=1, created_at=now, created_by=approver,
                               updated_at=now)
        try:
            with db.begin_nested():  # H-352 P3-5: gleichzeitige Neuanlage -> 409 statt 500
                db.add(series)
                db.flush()
        except IntegrityError as exc:
            raise_if_check_violation(exc)  # CHECK-Verstoss bleibt 422, kein Konflikt
            raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED")) from None
    else:
        series.currency, series.nav_frequency = batch.currency, batch.nav_frequency
        series.return_basis, series.source = batch.return_basis, batch.source
        series.distributions_complete = batch.distributions_complete
        series.state_sha256, series.version, series.updated_at = plan.state_after, int(series.version) + 1, now
    stored_rows = {r.nav_date: r for r in db.query(FundNavPoint).filter(FundNavPoint.series_id == series.id,
                                                                        FundNavPoint.tenant_id == series.tenant_id)}
    target = {p.date.isoformat(): p for p in plan.points}
    for iso, row in stored_rows.items():
        point = target.get(iso)
        if point is None or point.origin == "batch":
            db.delete(row)
    db.flush()
    for iso, point in target.items():
        if point.origin != "batch":
            continue
        db.add(FundNavPoint(
            id=str(uuid.uuid4()), tenant_id=series.tenant_id, series_id=series.id, nav_date=iso,
            nav_text=point.nav_text, nav_micros=point.nav_micros, distribution_text=point.distribution_text,
            distribution_micros=point.distribution_micros,
            distribution_ex_date=point.ex_date.isoformat() if point.ex_date else None,
            jump_reason=point.jump_reason, source=point.source, batch_id=record.id,
            submitted_by=record.submitted_by, approved_by=approver, created_at=now))
    old_periods = {(r.calendar, r.reference, r.valid_from): r for r in db.query(FundNavCalendarPeriod).filter(
        FundNavCalendarPeriod.series_id == series.id, FundNavCalendarPeriod.tenant_id == series.tenant_id)}
    wanted = {c.key() for c in plan.calendars}
    for key, row in old_periods.items():
        if key not in wanted:
            db.delete(row)
    db.flush()
    for spec in plan.calendars:
        if spec.key() not in old_periods:
            db.add(FundNavCalendarPeriod(id=str(uuid.uuid4()), tenant_id=series.tenant_id, series_id=series.id,
                                         calendar=spec.calendar, reference=spec.reference,
                                         valid_from=spec.valid_from.isoformat(), batch_id=record.id))
    db.flush()
    written = stored_state_sha256(db, series)
    if written != plan.state_after:
        raise _fail(ReasonCode.NAV_BATCH_STATE_CHANGED, 409, message("NAV_BATCH_STATE_CHANGED"))
    record.status, record.series_id = "applied", series.id
    record.decided_by, record.decided_at = approver, now
    audit_log(db, user_id=approver, user_name=approver_user.username if approver_user else approver,
              table_name="fund_nav_series", record_id=series.id,
              action="REPLACE" if plan.mode == "replace" else "APPROVE", field_name=f"nav_import:{plan.mode}",
              old_value=f"state={plan.state_before or '-'}",
              new_value=(f"state={plan.state_after}; Auftrag {record.id}; eingereicht von {record.submitted_by}; "
                         f"freigegeben von {approver} (Antrag {request.id}); neu={plan.added} "
                         f"geändert={plan.changed} entfernt={plan.removed}; "
                         f"Ausschüttungen vollständig={_complete_text(batch.distributions_complete)}"),
              tenant_id=series.tenant_id)
    db.flush()
    return {"batch_id": record.id, "series_id": series.id, "mode": plan.mode, "added": plan.added,
            "changed": plan.changed, "removed": plan.removed, "series_state": plan.state_after}


dual_control.register_action(dual_control.ActionSpec(
    name=NAV_IMPORT_ACTION, prepare=_prepare, execute=_execute,
    default_roles=frozenset({"admin"}), default_ttl_seconds=7 * 24 * 3600,
    same_person_hint="Die Freigabe braucht ein zweites Admin-Konto einer zweiten Person."))


# ---------------------------------------------------------------------------
# Lesen und Export
# ---------------------------------------------------------------------------
def series_for(db: Session, tenant_id: str, series_id: str) -> FundNavSeries:
    series = (db.query(FundNavSeries)
              .filter(FundNavSeries.id == series_id, FundNavSeries.tenant_id == tenant_id).one_or_none())
    if series is None:
        raise _fail(ReasonCode.NAV_SERIES_UNKNOWN, 404, message("NAV_SERIES_UNKNOWN"))
    return series


def export_csv(db: Session, series: FundNavSeries) -> bytes:
    """Export der Werte im Format der Vorlage (``;``, LF, UTF-8 ohne BOM).
    Reimport mit denselben Angaben ergibt denselben Stand (bitgleich)."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", quotechar='"', lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for p in _stored_points(db, series):
        # Ex-Tag nur, wenn er vom Bewertungstag abweicht (leer = Bewertungstag,
        # wie beim Import): so ist Export -> Reimport -> Export bitgleich.
        ex_date = p.ex_date.isoformat() if p.ex_date and p.distribution_text and p.ex_date != p.date else ""
        writer.writerow([p.date.isoformat(), csv_cell(p.nav_text), csv_cell(p.distribution_text), ex_date,
                         csv_cell(p.jump_reason)])
    return buffer.getvalue().encode("utf-8")


def series_metadata(db: Session, series: FundNavSeries) -> dict:
    """Angaben einer Reihe im Format des Auftrags (fuer Reimport/Verlaengern)."""
    return {"share_class": {"isin": series.isin, "internal_id": series.internal_id},
            "currency": series.currency, "nav_frequency": series.nav_frequency,
            "return_basis": series.return_basis, "source": series.source,
            **({"distributions_complete": series.distributions_complete}
               if series.distributions_complete is not None else {}),
            "valuation_calendars": [{"calendar": c.calendar, "reference": c.reference,
                                     "valid_from": c.valid_from.isoformat()} for c in _stored_calendars(db, series)]}


def template_csv() -> bytes:
    return (";".join(CSV_COLUMNS) + "\n").encode("utf-8")


@dataclass(frozen=True)
class NavPointView:
    """Ein Wert mit Herkunft: Quelle, Auftrag, einreichende und freigebende Person."""
    date: Date
    nav: Fraction
    distribution: Optional[Fraction]
    ex_date: Optional[Date]
    jump_reason: Optional[str]
    source: str
    batch_id: str
    submitted_by: str
    approved_by: str
    created_at: str


@dataclass(frozen=True)
class NavSeriesView:
    """Schnittstelle fuer Paket 7 (Bewertung, Backtest-Baustein «Produktreihe»)."""
    series_id: str
    tenant_id: str
    product_id: str
    isin: Optional[str]
    internal_id: Optional[str]
    currency: str
    nav_frequency: str
    return_basis: str
    source: str
    state_sha256: str
    version: int
    calendars: tuple[tuple[str, str, Date], ...]
    points: tuple[NavPointView, ...]
    # H-352 P2-3: Angabe «Ausschuettungen vollstaendig» (Herkunft).
    distributions_complete: Optional[bool] = None

    @property
    def total_return_gap(self) -> Optional[str]:
        """``None`` = Gesamtrendite zulaessig; sonst ``price_return`` (TR-Regel
        #1177: PR ohne Ausschuettungsdaten ist keine Gesamtrendite)."""
        if total_return_admissible(self.return_basis, sum(1 for p in self.points if p.distribution is not None),
                                   self.distributions_complete):
            return None
        return NON_TR_PRICE_RETURN

    def calendar_source(self, on: Date) -> Optional[str]:
        """Quellenangabe mit erklaertem Kalender fuer ``series_calendar``
        (``nav:<Kennung>@<Kalender>[;fundstelle=…;ab=…]``) am Datum ``on``."""
        active = None
        for calendar, reference, valid_from in self.calendars:
            if valid_from <= on:
                active = (calendar, reference, valid_from)
        if active is None:
            return None
        calendar, reference, valid_from = active
        ident = self.isin or self.internal_id or self.series_id
        if calendar.startswith("NAV-CAL:"):
            return source_with_trading_venue(f"nav:{ident}", calendar, reference=reference, valid_from=valid_from)
        return source_with_trading_venue(f"nav:{ident}", calendar)

    def total_return_index(self) -> list[tuple[Date, Fraction]]:
        """Gesamtrendite-Index (Start 1) exakt: TR_t = TR_t-1 * (NAV_t + D_t) /
        NAV_t-1, Ausschuettung zum NAV des Bewertungstags wiederangelegt.
        Ohne Zulassung (``total_return_gap``) ``ValueError``."""
        if self.total_return_gap is not None:
            raise ValueError("Reihe ist keine Gesamtrendite (Basis PR ohne vollständig erfasste Ausschüttungen).")
        out: list[tuple[Date, Fraction]] = []
        level = Fraction(1)
        for i, point in enumerate(self.points):
            if i:
                prev = self.points[i - 1]
                level *= (point.nav + (point.distribution or 0)) / prev.nav
            out.append((point.date, level))
        return out


def read_nav_series(db: Session, tenant_id: str, *, product_id: Optional[str] = None,
                    series_id: Optional[str] = None) -> Optional[NavSeriesView]:
    """Gespeicherte Reihe eines Mandanten mit Herkunft je Zahl; ``None`` wenn
    keine. Nie mandantenuebergreifend (``tenant_id`` ist Pflicht)."""
    if not tenant_id or (product_id is None) == (series_id is None):
        raise ValueError("tenant_id und genau eines von product_id/series_id angeben.")
    query = db.query(FundNavSeries).filter(FundNavSeries.tenant_id == tenant_id)
    query = query.filter(FundNavSeries.product_id == product_id) if product_id else query.filter(
        FundNavSeries.id == series_id)
    series = query.one_or_none()
    if series is None:
        return None
    rows = (db.query(FundNavPoint).filter(FundNavPoint.series_id == series.id, FundNavPoint.tenant_id == tenant_id)
            .order_by(FundNavPoint.nav_date).all())
    points = tuple(NavPointView(
        Date.fromisoformat(r.nav_date), Fraction(int(r.nav_micros), _MICROS),
        Fraction(int(r.distribution_micros), _MICROS) if r.distribution_micros is not None else None,
        Date.fromisoformat(r.distribution_ex_date) if r.distribution_ex_date else None,
        r.jump_reason, r.source, r.batch_id, r.submitted_by, r.approved_by, r.created_at) for r in rows)
    calendars = tuple((c.calendar, c.reference, c.valid_from) for c in _stored_calendars(db, series))
    return NavSeriesView(series.id, series.tenant_id, series.product_id, series.isin, series.internal_id,
                         series.currency, series.nav_frequency, series.return_basis, series.source,
                         series.state_sha256, int(series.version), calendars, points,
                         series.distributions_complete)
