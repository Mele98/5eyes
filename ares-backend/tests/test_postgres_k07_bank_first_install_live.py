"""K-07 live auf PostgreSQL: Erstinstallation «leere Datenbank -> HSM -> Web bereit».

Schema wie beim Institut: der Migrator legt es als Schema-Owner an, Web und
Worker arbeiten mit der App-Rolle unter Row-Level-Security. Es gibt kein
einziges Konto und keine Unternehmensidentitaet; das HSM ist mit dem
Software-Schluesselbund nachgestellt (registrierungspflichtig). Belegt:

* ohne registrierte Schluesselversion startet Web nicht -- und niemand koennte
  den Vier-Augen-Antrag stellen (kein Konto);
* die Erstregistrierung zweier Betriebspersonen ueber die Migrator-Verbindung
  registriert die Version; danach startet Web mit der App-Rolle;
* die App-Rolle (Web/Worker) kann die Erstregistrierung nicht vollziehen;
* eine zweite Erstregistrierung sperrt.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import json
import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from config import settings  # noqa: E402
from core import kek_provider  # noqa: E402
from core.kek_provider import KekProviderError  # noqa: E402
from core.reason_codes import DomainError  # noqa: E402
from scripts import kek_versions  # noqa: E402
from tests.test_h226_b2c_kek_identity import _Hsm  # noqa: E402
from tests.test_k07_bank_key_bootstrap import BOOTSTRAP_POLICY, CODE_A, CODE_B  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401


@pytest.fixture()
def empty_install(server_db, monkeypatch):  # noqa: F811
    """Nur der Migrator ist gelaufen; nichts wurde von Hand angelegt."""
    monkeypatch.setattr(kek_provider, "LocalKeyringProvider", _Hsm)
    monkeypatch.setattr(kek_provider, "_CACHE", {})
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    monkeypatch.setenv(kek_versions.BOOTSTRAP_POLICY_ENV, BOOTSTRAP_POLICY)
    monkeypatch.delenv(kek_versions.BOOTSTRAP_CODE_ENV, raising=False)
    return server_db


def _owner_session(info) -> Session:
    db = Session(bind=info["owner"])
    db.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))  # wie kek_versions._session
    return db


def _count(info, table: str) -> int:
    with _owner_session(info) as db:
        return int(db.execute(text(f"SELECT count(*) FROM {table}")).scalar())


def test_empty_database_to_hsm_to_web_ready(empty_install, monkeypatch):
    from services.server_profile import verify_server_schema

    info = empty_install
    app = info["app_engine"]()
    with pytest.raises(KekProviderError) as exc:
        verify_server_schema(app)
    assert str(exc.value.reason_code) == "KEK_VERSION_UNREGISTERED"
    assert _count(info, "users") == 0 and _count(info, "kek_key_versions") == 0

    # Die App-Rolle (Web/Worker) kann die Erstregistrierung nicht vollziehen.
    monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, CODE_A)
    with Session(bind=app) as db, pytest.raises((DBAPIError, DomainError)):
        request = kek_versions.bootstrap_request(db, "betrieb-a")
        monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, CODE_B)
        kek_versions.bootstrap_approve(db, request.id, "betrieb-b")
        db.commit()
    assert _count(info, "kek_key_versions") == 0

    # Zwei Betriebspersonen, zwei getrennte Aufrufe, Migrator-Verbindung.
    monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, CODE_A)
    with _owner_session(info) as db:
        request_id = kek_versions.bootstrap_request(db, "betrieb-a").id
        db.commit()
    with _owner_session(info) as db, pytest.raises(DomainError) as same:
        kek_versions.bootstrap_approve(db, request_id, "betrieb-a")
    assert str(same.value.reason_code) == "DUAL_CONTROL_SAME_PERSON"
    monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, CODE_B)
    with _owner_session(info) as db:
        row = kek_versions.bootstrap_approve(db, request_id, "betrieb-b")
        db.commit()
        assert (row.version, row.requested_by, row.approved_by) == (
            settings.kek_current_version, "bootstrap:betrieb-a", "bootstrap:betrieb-b")
        payload = db.execute(text("SELECT payload, status, action FROM dual_control_requests WHERE id = :i"),
                             {"i": request_id}).one()
        assert json.loads(payload[0])["version"] == settings.kek_current_version
        assert tuple(payload[1:]) == ("approved", "kek_version_bootstrap")
        assert db.execute(text("SELECT count(*) FROM audit_log WHERE record_id = :i"),
                          {"i": request_id}).scalar() == 2

    kek_provider._CACHE.clear()  # frischer Prozess: nichts vorab geprueft
    verify_server_schema(app)    # Web bereit -- ohne ein einziges Konto angelegt zu haben
    assert settings.kek_current_version in kek_provider.current_provider().verified_versions

    # Einmalig: eine zweite Erstregistrierung sperrt.
    monkeypatch.setenv(kek_versions.BOOTSTRAP_CODE_ENV, CODE_A)
    with _owner_session(info) as db, pytest.raises(KekProviderError) as again:
        kek_versions.bootstrap_request(db, "betrieb-a")
    assert str(again.value.reason_code) == "KEK_VERSION_ALREADY_REGISTERED"
    assert _count(info, "kek_key_versions") == 1
