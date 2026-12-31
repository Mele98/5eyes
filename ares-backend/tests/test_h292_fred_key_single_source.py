"""H-292: FRED-Schluessel aus EINER Quelle.

Befund: Die US-Pipeline (services/jurisdiction/data_pipeline.py) las
``FRED_API_KEY`` nur aus der Prozessumgebung, die Admin-Uebersicht
(services/market_data_stack.py) prueft ``settings.fred_api_key`` (inkl.
``.env``). Ein in der ``.env`` gesetzter Schluessel erschien deshalb als
«konfiguriert», die Berechnung meldete «kein API-Key».

Jetzt reicht der Router ``settings.fred_api_key`` in die Pipeline; die Pipeline
liest die Umgebung nicht mehr selbst. Der Test laeuft ueber den echten
Router-Handler bis zum Bau des FRED-Providers.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import routers.jurisdiction as jurisdiction_router
import services.jurisdiction.data_pipeline as dp
from core.reason_codes import DomainError
from config import settings
from services.market_data_stack import _provider_meta

KEY = "h292-key-aus-env-datei"


class _RecordingFred:
    seen: list = []

    def __init__(self, api_key=None, **_kw):
        _RecordingFred.seen.append(api_key)

    def get_series(self, *_a, **_kw):
        return []  # keine Punkte -> InsufficientYieldCurveDataError (400), kein Kandidat


@pytest.fixture
def env_file_key_only(monkeypatch):
    """Schluessel nur in den Settings (.env), nicht in der Prozessumgebung."""
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.setattr(settings, "fred_api_key", KEY)
    monkeypatch.setattr(dp, "FREDMacroProvider", _RecordingFred)
    _RecordingFred.seen = []


def test_admin_overview_and_us_pipeline_use_the_same_key(env_file_key_only):
    meta = _provider_meta("fred")
    assert meta["api_key_present"] is True and meta["configured"] is True  # Admin: «konfiguriert»

    with pytest.raises(HTTPException) as exc:
        jurisdiction_router.compute_cma_candidate(
            "US", request=SimpleNamespace(), db=None, current_user=SimpleNamespace(id="u-1"))
    assert exc.value.status_code == 400  # zu wenige Punkte, nie ein erfundener Wert
    assert _RecordingFred.seen == [KEY], "Berechnung muss denselben Schluessel wie die Admin-Sicht nutzen"


def test_pipeline_does_not_read_the_process_environment(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "nur-in-der-umgebung")
    monkeypatch.setattr(dp, "FREDMacroProvider", _RecordingFred)
    _RecordingFred.seen = []
    # Integration #1120 x #1094: ohne Schluessel vom Aufrufer greift die Pipeline
    # nicht auf die Umgebung zurueck, sondern bricht typisiert ab (kein Provider).
    with pytest.raises(DomainError) as info:
        dp._build_fred_provider()
    assert info.value.reason_code == "MARKET_DATA_SOURCE_NOT_CONFIGURED"
    dp._build_fred_provider(api_key=KEY)
    assert _RecordingFred.seen == [KEY]
