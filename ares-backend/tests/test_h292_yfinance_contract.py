"""H-292 (Testumgebung 20.12.2026): Kursquelle yfinance/Stooq.

Befund: requirements.txt pinnte yfinance 0.2.54. Yahoo weist diese Version
(plain requests, kein Browser-TLS-Fingerabdruck) mit "Too Many Requests" ab;
Produkt- und Anlageklassenkurse blieben leer ("kein gesunder Provider
verfuegbar"). yfinance 1.9.0 + curl_cffi 0.17.1 liefert wieder.

Diese Tests belegen ohne Netz:
- Pin + Lockdateien (Release/Server) tragen yfinance >= 1 UND curl_cffi;
- der Provider-Adapter versteht das Rueckgabeformat von yfinance 1.x: echte,
  am 20.12.2026 aufgezeichnete Yahoo-Chart-Antworten laufen durch die echte
  yfinance-Bibliothek (nur der HTTP-Transport ist ersetzt);
- der Batch-Pfad des Preis-Updaters (yf.download, MultiIndex-Spalten);
- 429 wird als RateLimitError klassifiziert;
- ohne curl_cffi-Backend (yfinance faellt still auf plain requests zurueck)
  und bei einem toten Stooq (Netzfehler/HTML-JavaScript-Seite) meldet der
  jeweilige Provider "nicht gesund" statt still leere Daten zu liefern;
- die EXE packt curl_cffi samt nativer DLL und prueft den Import im Artefakt.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.filterwarnings("error:.*fast_info.*:DeprecationWarning")

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FIXTURE = BACKEND / "tests" / "fixtures" / "market_data" / "yahoo_chart_2026-12-20.json"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", re.M)


def _pins(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    return {re.sub(r"[-_.]+", "-", m.group(1)).lower(): m.group(2) for m in PIN.finditer(text)}


def _major(version: str) -> int:
    return int(version.split(".", 1)[0])


# ============================================================================
# Pins / Lockdateien / Packaging (statisch)
# ============================================================================


def test_yfinance_pin_is_1x_and_curl_cffi_is_locked_everywhere():
    req = _pins(BACKEND / "requirements.txt")
    assert _major(req["yfinance"]) >= 1, (
        f"yfinance {req['yfinance']}: Yahoo weist 0.2.x ab (Too Many Requests)"
    )
    for lock_name in ("requirements-release.lock", "requirements-server.lock"):
        lock = _pins(BACKEND / lock_name)
        assert lock.get("yfinance") == req["yfinance"], lock_name
        assert "curl-cffi" in lock, f"curl_cffi fehlt in {lock_name} (Browser-TLS fuer Yahoo)"


def test_installed_yfinance_uses_curl_cffi_backend():
    import yfinance

    assert _major(yfinance.__version__) >= 1, yfinance.__version__
    from yfinance import _http

    assert _http.HAS_CURL_CFFI is True


def test_exe_bundles_curl_cffi_with_native_dll_and_self_tests_the_import():
    build = (ROOT / "ares-desktop" / "scripts" / "build-backend.js").read_text(encoding="utf-8")
    assert "'curl_cffi'" in build
    assert "'--additional-hooks-dir'" in build and "'scripts/pyinstaller_hooks'" in build
    # lxml (Pflicht-Abhaengigkeit von yfinance 1.x, statisch gebundenes LGPL-iconv)
    # wird nie importiert und darf nicht in die EXE.
    assert "'--exclude-module',\n  'lxml'," in build
    hook = (BACKEND / "scripts" / "pyinstaller_hooks" / "hook-curl_cffi.py").read_text(encoding="utf-8")
    assert 'collect_delvewheel_libs_directory("curl_cffi")' in hook
    import packaging_selftest

    assert "curl_cffi.requests" in packaging_selftest.RUNTIME_MODULES
    assert "yfinance" in packaging_selftest.RUNTIME_MODULES


# ============================================================================
# Contract: aufgezeichnete Yahoo-Antworten durch die echte yfinance-Bibliothek
# ============================================================================


@pytest.fixture()
def yahoo_replay(monkeypatch, tmp_path):
    """Ersetzt NUR den HTTP-Transport von yfinance; jeder andere Host -> Fehler."""
    import yfinance as yf
    from curl_cffi.requests import Session as CurlSession
    from yfinance.data import YfData

    charts = json.loads(FIXTURE.read_text(encoding="utf-8"))["charts"]
    yf.set_tz_cache_location(str(tmp_path / "yf-cache"))
    calls: list[str] = []
    overrides: dict[str, tuple[int, str]] = {}

    def fake_request(self, method, url, *args, **kwargs):
        calls.append(url)
        match = re.match(r"https://query[12]\.finance\.yahoo\.com/v8/finance/chart/([^/?]+)$", url)
        if not match:
            if re.match(r"https://query[12]\.finance\.yahoo\.com/", url):
                # z.B. /v7/finance/quote (Zeitzone/Info): im Test bewusst leer
                return SimpleNamespace(status_code=404, text="{}", url=url, headers={},
                                       json=lambda: {})
            raise AssertionError(f"unerwarteter Netzzugriff im Test: {method} {url}")
        symbol = match.group(1)
        if symbol in overrides:
            status, body = overrides[symbol]
        elif symbol in charts:
            status, body = 200, json.dumps(charts[symbol])
        else:
            status, body = 404, json.dumps({"chart": {"result": None, "error": {
                "code": "Not Found", "description": "No data found, symbol may be delisted"}}})
        return SimpleNamespace(status_code=status, text=body, url=url, headers={},
                               json=lambda body=body: json.loads(body))

    def no_requests(*_a, **_k):
        raise AssertionError("yfinance nutzt plain requests statt curl_cffi")

    monkeypatch.setattr(CurlSession, "request", fake_request)
    monkeypatch.setattr("requests.sessions.Session.request", no_requests)
    # Cookie/Crumb ist fuer die Chart-API nicht noetig; kein Zugriff auf fc.yahoo.com.
    monkeypatch.setattr(YfData, "_get_cookie_and_crumb", lambda self, timeout: (None, "basic"))
    return SimpleNamespace(calls=calls, overrides=overrides)


def test_provider_get_history_parses_recorded_yfinance_1x_response(yahoo_replay):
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


def test_yfinance_without_curl_cffi_backend_is_unhealthy(monkeypatch):
    from services.market_data import YFinanceProvider
    from yfinance import _http

    assert YFinanceProvider().is_healthy() is True
    monkeypatch.setattr(_http, "HAS_CURL_CFFI", False)
    assert YFinanceProvider().is_healthy() is False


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
