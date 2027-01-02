"""StooqProvider — End-of-Day Daten via stooq.com CSV.

Backup #1 fuer Tier 1 (gratis, robust, kein Auth, kein Rate-Limit). Stooq
liefert CSV via einfacher HTTP-URL — sehr stabil, da kein API-Versioning.

URL-Pattern:
- Tagesdaten: https://stooq.com/q/d/l/?s={symbol}&i=d
- Bereich:    https://stooq.com/q/d/l/?s={symbol}&i=d&d1=YYYYMMDD&d2=YYYYMMDD

CSV-Format: Date,Open,High,Low,Close,Volume

Risiken:
- HTML-404 statt CSV bei unbekanntem Symbol -> wir detektieren via Header
- Stooq liefert keine ISIN/Master-Daten -> lookup_isin: SymbolNotFound
"""
from __future__ import annotations

import logging
from datetime import date as Date
from datetime import datetime
from decimal import Decimal
from io import StringIO
from typing import Any
import csv

import requests

from ..base import Bar, MarketDataProvider, ProductInfo
from ..exceptions import ProviderError, SymbolNotFound, egress_refusal
from ._stooq_symbols import stooq_currency, stooq_symbol

logger = logging.getLogger(__name__)

_STOOQ_BASE_URL = "https://stooq.com/q/d/l/"
_DEFAULT_TIMEOUT = 10  # Sekunden
_EXPECTED_HEADER = "Date,Open,High,Low,Close,Volume"


# H-317b: Wechselkurse liefert dieser Adapter nicht. Der Kursabgleich fragt
# Yahoo-Symbole («CHF=X» = USD/CHF, «EURCHF=X»); ``stooq_symbol`` machte daraus
# «chf=x» -- kein Stooq-Paar (das waere «usdchf»). Ein Paar-Mapping ist nicht
# belegt (Fixing, Richtung, Historie) und wuerde unter der Quelle
# «backfill:CHF=X» gespeichert, also nicht als Stooq erkennbar. Darum ehrlich
# abgeschaltet: FX-Symbole ergeben keine Kurse (History leer, EOD SymbolNotFound),
# ohne Netzabruf.
STOOQ_FX_UNSUPPORTED_MESSAGE = (
    "stooq: Wechselkurse ({symbol}) liefert dieser Adapter nicht (kein belegtes Paar-Mapping)"
)


def is_fx_symbol(symbol: str) -> bool:
    """Yahoo-Konvention fuer Wechselkurse: «CHF=X», «EURCHF=X»."""
    return str(symbol or "").strip().upper().endswith("=X")


class StooqProvider(MarketDataProvider):
    """Provider auf Basis von stooq.com CSV-Downloads."""

    name = "stooq"

    def __init__(self, timeout: int = _DEFAULT_TIMEOUT, session: Any | None = None) -> None:
        self._timeout = timeout
        self._session = session  # erlaubt Tests mit Mock-Session

    # ------------------------------------------------------------------ #
    def _http_get(self, url: str, params: dict[str, str]) -> str:
        try:
            if self._session is not None:
                resp = self._session.get(url, params=params, timeout=self._timeout)
            else:
                resp = requests.get(url, params=params, timeout=self._timeout)
        except requests.RequestException as exc:
            raise ProviderError(f"stooq network error: {exc}") from exc
        if resp.status_code != 200:
            raise ProviderError(f"stooq HTTP {resp.status_code}")
        text = resp.text or ""
        # Stooq liefert bei Symbol-Not-Found oft HTML-Response statt CSV.
        # Detektieren via Content-Header oder erste Zeile.
        ct = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ct:
            raise SymbolNotFound("stooq lieferte HTML statt CSV (Symbol unbekannt)")
        return text

    @staticmethod
    def _parse_csv(text: str, symbol: str) -> list[tuple[Date, Decimal, Decimal, Decimal, Decimal, int | None]]:
        """Parst Stooq-CSV in Liste von (date, O, H, L, C, V).

        SymbolNotFound wenn Header fehlt oder CSV leer (ohne Daten).
        """
        if not text or not text.strip():
            raise SymbolNotFound(f"stooq: leere Response fuer {symbol}")
        first_line = text.split("\n", 1)[0].strip()
        if not first_line.startswith("Date,"):
            raise SymbolNotFound(f"stooq: ungueltige CSV fuer {symbol}: {first_line[:80]!r}")
        rows: list[tuple[Date, Decimal, Decimal, Decimal, Decimal, int | None]] = []
        reader = csv.DictReader(StringIO(text))
        for row in reader:
            try:
                d = datetime.strptime(row["Date"], "%Y-%m-%d").date()
                o = Decimal(row["Open"])
                h = Decimal(row["High"])
                lo = Decimal(row["Low"])
                c = Decimal(row["Close"])
            except (KeyError, ValueError) as exc:
                # einzelne kaputte Zeile uebespringen, nicht ganzes Result killen
                logger.warning("stooq: malformed row skipped (%s): %s", symbol, exc)
                continue
            v: int | None = None
            try:
                if row.get("Volume") and row["Volume"].strip():
                    v = int(row["Volume"])
            except ValueError:
                v = None
            rows.append((d, o, h, lo, c, v))
        if not rows:
            raise SymbolNotFound(f"stooq: keine Datenzeilen fuer {symbol}")
        return rows

    @staticmethod
    def _to_bar(symbol: str, row: tuple, currency: str) -> Bar:
        # A1209-02: die Stooq-CSV (Date,Open,High,Low,Close,Volume) traegt kein
        # Symbol -> ``symbol`` ist das Echo der Anfrage (Standard request_echo).
        d, o, h, lo, c, v = row
        return Bar(
            symbol=symbol, date=d,
            open=o, high=h, low=lo, close=c,
            currency=currency, volume=v,
            adjusted_close=None,  # Stooq liefert keinen Adj-Close direkt
            source="stooq",
        )

    # ------------------------------------------------------------------ #
    def get_eod(self, symbol: str, on_date: Date) -> Bar:
        """Letzter Handelstag <= on_date (Stooq liefert Range-CSV).

        Wir fragen [on_date-7d, on_date] und nehmen die letzte Zeile.
        """
        if is_fx_symbol(symbol):
            raise SymbolNotFound(STOOQ_FX_UNSUPPORTED_MESSAGE.format(symbol=symbol))
        sym = stooq_symbol(symbol)
        params = {
            "s": sym,
            "i": "d",
            "d1": (on_date.replace(day=max(1, on_date.day))).strftime("%Y%m%d"),
            "d2": on_date.strftime("%Y%m%d"),
        }
        # 7 Tage Backoff fuer Wochenende/Feiertage:
        from datetime import timedelta
        params["d1"] = (on_date - timedelta(days=10)).strftime("%Y%m%d")
        text = self._http_get(_STOOQ_BASE_URL, params)
        rows = self._parse_csv(text, symbol)
        # MD-04: Vertrag (base.get_eod) erzwingen — nur Handelstage <= on_date und
        # das Maximum nehmen. Stooq kann (je nach Zeitzone/Range-Handling) eine
        # Zeile > on_date liefern; rows[-1] wäre dann vertragswidrig.
        eligible = [r for r in rows if r[0] <= on_date]
        if not eligible:
            raise SymbolNotFound(f"stooq: kein Handelstag <= {on_date} fuer {symbol}")
        latest = max(eligible, key=lambda r: r[0])
        return self._to_bar(symbol, latest, stooq_currency(sym))

    def get_history(self, symbol: str, start: Date, end: Date) -> list[Bar]:
        if end < start or is_fx_symbol(symbol):
            return []
        sym = stooq_symbol(symbol)
        params = {
            "s": sym, "i": "d",
            "d1": start.strftime("%Y%m%d"),
            "d2": end.strftime("%Y%m%d"),
        }
        try:
            text = self._http_get(_STOOQ_BASE_URL, params)
        except SymbolNotFound:
            return []
        try:
            rows = self._parse_csv(text, symbol)
        except SymbolNotFound:
            return []
        currency = stooq_currency(sym)
        return [self._to_bar(symbol, r, currency) for r in rows]

    def lookup_isin(self, isin: str) -> ProductInfo:
        """Stooq liefert keine ISIN-Suche."""
        raise SymbolNotFound(
            f"stooq unterstuetzt keine ISIN-Suche; nutze OpenFIGIProvider fuer '{isin}'"
        )

    def is_healthy(self) -> bool:
        """Ping mit einem bekannten Index (S&P 500).

        H-292: gesund nur, wenn Stooq tatsaechlich CSV liefert. Frueher galt
        jede HTTP-200-Antwort -- auch eine HTML-/JavaScript-Seite -- und sogar
        ein Netzwerkfehler als gesund; der Aggregator rief Stooq dann auf und
        get_history() lieferte still eine leere Liste. Jetzt fail-closed:
        Netzwerkfehler, HTTP != 200 oder kein CSV-Kopf = nicht gesund.
        """
        try:
            params = {"s": "spx", "i": "d"}
            session = self._session if self._session is not None else requests
            resp = session.get(_STOOQ_BASE_URL, params=params, timeout=3)
        except Exception as exc:  # noqa: BLE001
            blocked = egress_refusal(exc)
            if blocked is not None:
                raise blocked from exc
            logger.warning("stooq health check: nicht erreichbar (%s)", exc)
            return False
        if resp.status_code != 200:
            logger.warning("stooq health check: HTTP %s", resp.status_code)
            return False
        ct = (resp.headers.get("Content-Type") or "").lower()
        first_line = (resp.text or "").lstrip().split("\n", 1)[0].strip()
        if "text/html" in ct or not first_line.startswith("Date,"):
            logger.warning(
                "stooq health check: keine CSV-Antwort (Content-Type %r, Beginn %r)",
                ct, first_line[:80],
            )
            return False
        return True
