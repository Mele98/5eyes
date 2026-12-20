"""E-1, Nachtrag zur unabhaengigen Abnahme vom 15.12.2026 (#1060 REJECTED).

Befund: ``PROCESS_STARTED_TS`` entstand beim ERSTEN Import von
``services.session_revocation``. Im Produkt lud nichts das Modul beim Start --
nur Lazy-Importe im ersten authentifizierten Request (``services/auth.py``) und
in der ersten Token-Erneuerung (``services/refresh_tokens.py``). Die Grenze lag
damit NACH der ersten Anmeldung eines App-Starts; kreuzte die Spanne zwischen
Token-Ausstellung und erstem Folgeaufruf eine Sekundengrenze, waren Access- und
Refresh-Token der eben erfolgten Anmeldung widerrufen (401, 401).

Diese Datei faehrt den Produkt-Importweg ohne Vorab-Import (eigener
Python-Prozess, wie die Desktop-App ihr Backend startet) und zusaetzlich
denselben Ablauf im Testprozess mit entladenem Modul.
"""
from __future__ import annotations

import datetime
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import jwt

import config
from config import settings
from tests.test_jwt_claims_and_mass_revoke import _login, _me, _refresh, _seed_user, client, session_factory  # noqa: F401

BACKEND_ROOT = Path(__file__).resolve().parents[1]
LAUNCH = "e1-floor-launch-secret"


def _desktop(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "desktop_launch_token", LAUNCH, raising=False)
    client.headers.update({"X-Ares-Launch": LAUNCH, "Host": "127.0.0.1"})


def test_first_login_survives_second_boundary_when_module_was_not_loaded(client, session_factory, monkeypatch):  # noqa: F811
    """Reviewer-Reproducer: Anmeldung, 1,2 s warten, /auth/me und /auth/refresh.

    Das Modul wird vor der Anmeldung aus ``sys.modules`` genommen -- so sah der
    Prozess im Produkt aus (noch nie geladen). Ohne Fix laedt der erste
    authentifizierte Request es neu und setzt die Grenze auf "jetzt": (401, 401).
    """
    monkeypatch.delitem(sys.modules, "services.session_revocation", raising=False)
    _desktop(client, monkeypatch)
    _seed_user(session_factory, "e1-floor-user")
    access, refresh = _login(client, "e1-floor-user")
    time.sleep(1.2)  # Sekundengrenze zwischen Anmeldung und erstem Folgeaufruf
    me = _me(client, access)
    renewed = _refresh(client, refresh)
    assert (me.status_code, renewed.status_code) == (200, 200), (me.text, renewed.text)


_PRODUCT_START_SCRIPT = textwrap.dedent(
    """
    import sys, time
    started = time.time()
    import main  # Produktweg: nichts vorher importiert
    import config
    assert "services.session_revocation" in sys.modules, "Prozessgrenze wird beim Start nicht geladen"
    from services import session_revocation
    assert session_revocation.PROCESS_STARTED_TS == config.PROCESS_STARTED_AT_TS
    assert config.PROCESS_STARTED_AT_TS == float(int(config.PROCESS_STARTED_AT_TS))
    assert config.PROCESS_STARTED_AT_TS <= started + 1.0, (config.PROCESS_STARTED_AT_TS, started)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from fastapi.testclient import TestClient
    from config import settings
    from database import Base, get_db
    from tests.test_jwt_claims_and_mass_revoke import _login, _me, _refresh, _seed_user

    engine = create_engine("sqlite:///" + sys.argv[1], connect_args={"check_same_thread": False})
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_db():
        with SF() as s:
            yield s

    main.app.dependency_overrides[get_db] = override_db
    settings.desktop_launch_token = "e1-subprocess-launch"
    try:
        with TestClient(main.app) as c:
            c.headers.update({"X-Ares-Launch": "e1-subprocess-launch", "Host": "127.0.0.1"})
            _seed_user(SF, "e1-sub-user")
            access, refresh = _login(c, "e1-sub-user")
            time.sleep(1.2)
            me = _me(c, access)
            renewed = _refresh(c, refresh)
            print("E1RESULT", me.status_code, renewed.status_code)
    finally:
        engine.dispose()
    """
)


def test_product_start_without_prior_import_keeps_first_login(tmp_path):
    """Eigener Prozess: ``import main`` wie beim Start der Desktop-App, kein
    Test importiert ``services.session_revocation`` vorab."""
    script = tmp_path / "e1_product_start.py"
    script.write_text(_PRODUCT_START_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["DB_PATH"] = str(tmp_path / "e1_lifespan.db")
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path / "e1_requests.db")],
        cwd=str(BACKEND_ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    assert result.returncode == 0, result.stdout[-2000:] + "\n" + result.stderr[-4000:]
    assert "E1RESULT 200 200" in result.stdout, result.stdout[-2000:] + "\n" + result.stderr[-2000:]


def test_process_start_is_recorded_when_config_loads_and_rounded_down():
    from services import session_revocation

    assert config.PROCESS_STARTED_AT_TS == float(int(config.PROCESS_STARTED_AT_TS))
    assert config.PROCESS_STARTED_AT_TS <= time.time()
    assert float(int(session_revocation.PROCESS_STARTED_TS)) == session_revocation.PROCESS_STARTED_TS


def test_token_issued_in_the_start_second_is_not_revoked(client, session_factory, monkeypatch):  # noqa: F811
    """Gleiche Sekunde und Rundung: ``iat`` ist ganzzahlig (abgerundet). Auch
    wenn die Grenze mit Nachkommastellen gesetzt waere, gilt das eigene Token."""
    from services import session_revocation

    _desktop(client, monkeypatch)
    _seed_user(session_factory, "e1-same-second")
    now = time.time()
    # Prozess "eben erst" gestartet, mit Nachkommastellen (z. B. 12:00:00.900).
    monkeypatch.setattr(session_revocation, "PROCESS_STARTED_TS", int(now) + 0.9, raising=False)
    access, refresh = _login(client, "e1-same-second")
    assert _me(client, access).status_code == 200
    assert _refresh(client, refresh).status_code == 200


def test_clock_set_back_after_start_does_not_lock_out_own_tokens(client, session_factory, monkeypatch):  # noqa: F811
    """Systemuhr nach dem Start zurueckgestellt: die Grenze liegt in der
    "Zukunft". Ein in diesem Prozess ausgestelltes Token bleibt gueltig; die
    Grenze sinkt hoechstens auf dessen Ausstellzeitpunkt und steigt nie."""
    from services import session_revocation

    _desktop(client, monkeypatch)
    _seed_user(session_factory, "e1-clock")
    monkeypatch.setattr(session_revocation, "PROCESS_STARTED_TS", float(int(time.time())) + 3600, raising=False)
    access, refresh = _login(client, "e1-clock")
    iat = jwt.decode(access, options={"verify_signature": False})["iat"]
    assert session_revocation.PROCESS_STARTED_TS <= float(iat)
    assert _me(client, access).status_code == 200
    assert _refresh(client, refresh).status_code == 200
    lowered = session_revocation.PROCESS_STARTED_TS
    session_revocation.note_token_issued(datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=2))
    assert session_revocation.PROCESS_STARTED_TS == lowered  # nie angehoben


def test_previous_run_token_stays_rejected(client, session_factory, monkeypatch):  # noqa: F811
    """Gegenprobe: die Grenze schuetzt weiter -- ein Token mit ``iat`` vor dem
    Prozessstart (frueherer App-Lauf) ist widerrufen, auch nachdem in diesem
    Lauf neue Token ausgestellt wurden."""
    from services import session_revocation
    from services.auth import create_access_token

    _desktop(client, monkeypatch)
    _seed_user(session_factory, "e1-old")
    floor = session_revocation.desktop_launch_floor_ts()
    assert floor is not None
    earlier = datetime.datetime.fromtimestamp(floor - 30, tz=datetime.UTC)
    payload = jwt.decode(create_access_token({"sub": "e1-old", "tid": "main"}), settings.secret_key,
                         algorithms=[settings.algorithm], audience=settings.jwt_audience, issuer=settings.jwt_issuer)
    payload["iat"] = earlier
    old = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm, headers={"kid": settings.jwt_key_id})
    _login(client, "e1-old")
    assert session_revocation.desktop_launch_floor_ts() == floor
    assert _me(client, old).status_code == 401
