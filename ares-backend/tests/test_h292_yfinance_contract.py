"""H-292 (Testumgebung 20.12.2026): Kursquellen yfinance/Stooq fail-closed.

Befund: Produkt- und Anlageklassenkurse blieben leer ("kein gesunder
Provider verfuegbar"). Gegenprobe 21.12.: yfinance 0.2.54 liefert (Yahoo
drosselte Lastspitzen, kein Dauerblock); Stooq war nicht erreichbar.
Entscheid: yfinance bleibt auf 0.2.54 -- ein Upgrade auf 1.x zoege curl_cffi
nach, das am Egress-Schutz vorbei verbindet (N-899-08,
test_h10_nachtrag3_review.py). Upgrade erst mit Egress-Shim.

Diese Tests belegen ohne Netz:
- der Provider-Adapter versteht das Rueckgabeformat der gepinnten
  yfinance-Version: echte, am 20.12.2026 aufgezeichnete Yahoo-Chart-Antworten
  laufen durch die echte Bibliothek (nur der HTTP-Transport ist ersetzt);
- der Batch-Pfad des Preis-Updaters (yf.download, MultiIndex-Spalten);
- 429 wird als RateLimitError klassifiziert;
- yfinance mit aktivem curl_cffi-Backend (Egress-Umgehung) und ein toter
  Stooq (Netzfehler/HTML-JavaScript-Seite) melden "nicht gesund" statt still
  leere Daten zu liefern.
"""
from __future__ import annotations

import json
import re
import sys
import types
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FIXTURE = BACKEND / "tests" / "fixtures" / "market_data" / "yahoo_chart_2026-12-20.json"


# ============================================================================
# Contract: aufgezeichnete Yahoo-Antworten durch die echte yfinance-Bibliothek
# ============================================================================


@pytest.fixture()
def yahoo_replay(monkeypatch, tmp_path):
    """Ersetzt NUR den HTTP-Transport (requests.Session); jeder andere Host -> Fehler."""
    import yfinance as yf
    from yfinance.data import YfData

    charts = json.loads(FIXTURE.read_text(encoding="utf-8"))["charts"]
    yf.set_tz_cache_location(str(tmp_path / "yf-cache"))
    calls: list[str] = []
    overrides: dict[str, tuple[int, str]] = {}

    def response(status, body, url):
        return SimpleNamespace(status_code=status, text=body, url=url, headers={},
                               json=lambda: json.loads(body))

    def fake_request(self, method, url, *args, **kwargs):
        calls.append(url)
        match = re.match(r"https://query[12]\.finance\.yahoo\.com/v8/finance/chart/([^/?]+)$", url)
        if not match:
            if re.match(r"https://query[12]\.finance\.yahoo\.com/", url):
                return response(404, "{}", url)  # z.B. Zeitzone/Info: im Test leer
            raise AssertionError(f"unerwarteter Netzzugriff im Test: {method} {url}")
        symbol = match.group(1)
        if symbol in overrides:
            return response(*overrides[symbol], url)
        if symbol in charts:
            return response(200, json.dumps(charts[symbol]), url)
        return response(404, json.dumps({"chart": {"result": None, "error": {
            "code": "Not Found", "description": "No data found, symbol may be delisted"}}}), url)

    monkeypatch.setattr("requests.sessions.Session.request", fake_request)
    # Cookie/Crumb ist fuer die Chart-API nicht noetig; kein Zugriff auf fc.yahoo.com.
    monkeypatch.setattr(YfData, "_get_cookie_and_crumb",
                        lambda self, proxy=None, timeout=30: (None, None, "csrf"))
    return SimpleNamespace(calls=calls, overrides=overrides)


def test_provider_get_history_parses_recorded_yahoo_response(yahoo_replay):
    from services.market_data import YFinanceProvider

    bars = YFinanceProvider().get_history("UBSG.SW", date(2026, 12, 1), date(2026, 12, 18))
    assert len(bars) == 14
    assert [b.date for b in bars[:2]] == [date(2026, 12, 1), date(2026, 12, 2)]
    last = bars[-1]
    assert last.date == date(2026, 12, 18)
    assert last.currency == "CHF"  # aus den Kursmetadaten, nicht der USD-Default
    assert last.source == "yfinance"
    assert abs(last.close - Decimal("37.23")) < Decimal("0.01")
    assert last.adjusted_close is not None and last.volume and last.volume > 0
    assert all(b.low <= b.close <= b.high for b in bars)
    assert any("/v8/finance/chart/UBSG.SW" in u for u in yahoo_replay.calls)


def test_provider_get_eod_takes_last_trading_day_on_weekend(yahoo_replay):
    from services.market_data import YFinanceProvider

    bar = YFinanceProvider().get_eod("UBSG.SW", date(2026, 12, 13))  # Sonntag
    assert bar.date == date(2026, 12, 11)
    assert bar.currency == "CHF"


def test_rate_limited_yahoo_is_classified_as_rate_limit(yahoo_replay):
    from services.market_data import RateLimitError, YFinanceProvider

    yahoo_replay.overrides["RATE.SW"] = (429, "Too Many Requests")
    with pytest.raises(RateLimitError):
        YFinanceProvider().get_history("RATE.SW", date(2026, 12, 1), date(2026, 12, 18))


def test_price_updater_batch_download_reads_multiindex_columns(yahoo_replay, monkeypatch):
    import price_updater

    monkeypatch.setattr(price_updater, "yf", __import__("yfinance"))
    real_download = price_updater.yf.download

    def fixed_range_download(**kwargs):
        kwargs.pop("period", None)  # aufgezeichneter Zeitraum statt "5d" ab heute
        return real_download(start="2026-12-14", end="2026-12-19", **kwargs)

    monkeypatch.setattr(price_updater.yf, "download", fixed_range_download)
    points, errors = price_updater._fetch_yfinance_symbol_points(["UBSG.SW", "NESN.SW"])
    assert errors == {}
    assert points["UBSG.SW"][0] == "2026-12-18"
    assert points["UBSG.SW"][1] == 3723
    assert points["NESN.SW"][2] == "yfinance"
    assert points["NESN.SW"][1] > 0


# ============================================================================
# Health: fail-closed statt still leer
# ============================================================================


def test_yfinance_is_healthy_on_pinned_version():
    from services.market_data import YFinanceProvider

    assert YFinanceProvider().is_healthy() is True


def test_yfinance_with_curl_cffi_backend_is_unhealthy(monkeypatch):
    """N-899-08: ein yfinance mit aktivem curl_cffi-Backend verbindet am
    Egress-Schutz vorbei -> nie gesund (Schutz gegen ein ungeprueftes Upgrade)."""
    import yfinance

    from services.market_data import YFinanceProvider

    fake_http = types.ModuleType("yfinance._http")
    fake_http.HAS_CURL_CFFI = True
    monkeypatch.setitem(sys.modules, "yfinance._http", fake_http)
    monkeypatch.setattr(yfinance, "_http", fake_http, raising=False)
    assert YFinanceProvider().is_healthy() is False
    fake_http.HAS_CURL_CFFI = False
    assert YFinanceProvider().is_healthy() is True


def test_yfinance_missing_library_is_unhealthy(monkeypatch):
    from services.market_data import ProviderError, YFinanceProvider

    provider = YFinanceProvider()

    def _missing():
        raise ProviderError("yfinance nicht installiert")

    monkeypatch.setattr(provider, "_yfinance", _missing)
    assert provider.is_healthy() is False


def _stooq_response(text: str, content_type: str, status: int = 200):
    return SimpleNamespace(text=text, status_code=status, headers={"Content-Type": content_type})


def _stooq_with(response=None, exc=None):
    from services.market_data.providers.stooq_provider import StooqProvider

    session = MagicMock()
    if exc is not None:
        session.get.side_effect = exc
    else:
        session.get.return_value = response
    return StooqProvider(session=session)


def test_stooq_javascript_page_is_unhealthy():
    page = "<!DOCTYPE html><html><body><noscript>Please enable JavaScript</noscript></body></html>"
    assert _stooq_with(_stooq_response(page, "text/html; charset=utf-8")).is_healthy() is False
    # auch ohne HTML-Content-Type: kein CSV-Kopf = nicht gesund
    assert _stooq_with(_stooq_response(page, "application/octet-stream")).is_healthy() is False


def test_stooq_unreachable_is_unhealthy():
    import requests

    assert _stooq_with(exc=requests.ConnectTimeout("timeout")).is_healthy() is False


def test_stooq_csv_is_healthy():
    csv = "Date,Open,High,Low,Close,Volume\n2026-12-18,1,2,0.5,1.5,100\n"
    assert _stooq_with(_stooq_response(csv, "text/csv")).is_healthy() is True
