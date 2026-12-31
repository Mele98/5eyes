"""K-05 (Kaeuferpruefung H-282): Wiederherstellungsschluessel der Desktop-Installation.

Befund: Datenbankschluessel und Master-KEK liegen nur DPAPI-geschuetzt im
Benutzer-Scope; ohne Export sind nach Verlust von PC oder Windows-Konto auch
alle Sicherungen unlesbar, und das Produkt warnte nicht.

Belegt wird:
- die Wiederherstellungsdatei enthaelt genau das Material, das eine Sicherung
  auf einem neuen Rechner braucht, und nur verschluesselt (scrypt + AES-GCM);
- falsche Passphrase und jede Veraenderung (Kopf oder Geheimtext) werden abgelehnt;
- solange kein (passender) Export vorliegt, warnt die Administration;
- Export nur Admin + aktuelles Passwort + Desktop-Installation, protokolliert,
  ohne Schluessel in Antwort-Klartext, Audit oder Log.

Ohne den Fix gibt es weder ``services.recovery`` noch die Endpunkte: alle
Tests dieser Datei sind dann rot (ImportError bzw. 404).
"""
from __future__ import annotations

import base64
import copy
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from config import settings  # noqa: E402
from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.review import AuditLog  # noqa: E402
from services import maintenance, recovery  # noqa: E402
from services.auth import get_current_user, hash_password, require_admin, require_advisor  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401

PASSPHRASE = "Sieben gelbe Kraniche fliegen 1987"
DB_KEY = "a1" * 32
HMAC_KEY = "backup-signatur-schluessel-0001"


def _cfg(tmp_path: Path, **overrides):
    values = dict(
        server_profile=False,
        deployment_mode="single_company",
        database_url=None,
        tenant_master_kek_file=str(tmp_path / "userData" / "tenant-master-kek.dpapi"),
        db_key_file=str(tmp_path / "userData" / "db-key.dpapi"),
        tenant_master_kek=Fernet.generate_key().decode("ascii"),
        db_use_sqlcipher=True,
        db_key=DB_KEY,
        backup_hmac_key="",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


# ---------------------------------------------------------------------------
# Dateiformat
# ---------------------------------------------------------------------------

def test_recovery_file_contains_exactly_the_keys_a_new_machine_needs(tmp_path):
    cfg = _cfg(tmp_path, backup_hmac_key=HMAC_KEY)
    result = recovery.export_recovery_key(PASSPHRASE, cfg=cfg)

    text = result["content"]
    document = json.loads(text)
    assert document["format"] == "ares-recovery-key/1"
    assert document["contents"] == ["db_key", "tenant_master_kek", "backup_hmac_key"]
    assert document["kdf"] == {"name": "scrypt", "n": 2 ** 17, "r": 8, "p": 1, "salt": document["kdf"]["salt"]}
    assert document["cipher"]["name"] == "AES-256-GCM"
    # Nie Klartext: weder die Schluessel noch die Passphrase stehen in der Datei.
    for secret in (cfg.tenant_master_kek, DB_KEY, HMAC_KEY, PASSPHRASE):
        assert secret not in text
        assert base64.b64encode(secret.encode()).decode() not in text

    material = recovery.open_recovery_document(text, PASSPHRASE)
    assert material["tenant_master_kek"] == cfg.tenant_master_kek
    assert material["db_key"] == DB_KEY
    assert material["db_use_sqlcipher"] is True
    assert material["backup_hmac_key"] == HMAC_KEY
    assert result["filename"].startswith("ares-wiederherstellung-")
    assert result["filename"].endswith(".ares-recovery.json")


def test_plain_sqlite_installation_exports_only_the_kek(tmp_path):
    cfg = _cfg(tmp_path, db_use_sqlcipher=False, db_key=None)
    result = recovery.export_recovery_key(PASSPHRASE, cfg=cfg)
    assert result["contents"] == ["tenant_master_kek"]
    material = recovery.open_recovery_document(result["content"], PASSPHRASE)
    assert material["db_key"] == "" and material["db_use_sqlcipher"] is False
    assert material["tenant_master_kek"] == cfg.tenant_master_kek


def test_wrong_passphrase_is_refused(tmp_path):
    content = recovery.export_recovery_key(PASSPHRASE, cfg=_cfg(tmp_path))["content"]
    for wrong in (PASSPHRASE + " ", PASSPHRASE.lower(), "eine ganz andere Passphrase", ""):
        with pytest.raises(recovery.RecoveryError) as exc:
            recovery.open_recovery_document(content, wrong)
        assert exc.value.code == "RECOVERY_FILE_UNDECRYPTABLE"
        assert "Passphrase ist falsch oder die Wiederherstellungsdatei wurde verändert" in exc.value.message


def _flip(value: str) -> str:
    raw = bytearray(base64.b64decode(value))
    raw[len(raw) // 2] ^= 0x01
    return base64.b64encode(bytes(raw)).decode("ascii")


@pytest.mark.parametrize("mutation", [
    "ciphertext", "nonce", "salt", "created_at", "contents", "extra_header_field",
])
def test_tampered_recovery_file_is_refused(tmp_path, mutation):
    document = json.loads(recovery.export_recovery_key(PASSPHRASE, cfg=_cfg(tmp_path))["content"])
    tampered = copy.deepcopy(document)
    if mutation == "ciphertext":
        tampered["ciphertext"] = _flip(document["ciphertext"])
    elif mutation == "nonce":
        tampered["cipher"]["nonce"] = _flip(document["cipher"]["nonce"])
    elif mutation == "salt":
        tampered["kdf"]["salt"] = _flip(document["kdf"]["salt"])
    elif mutation == "created_at":
        tampered["created_at"] = "2001-01-01T00:00:00.000Z"
    elif mutation == "contents":
        tampered["contents"] = ["tenant_master_kek"]
    else:
        tampered["hinweis"] = "nachtraeglich eingefuegt"
    # Gegenprobe: das unveraenderte Original geht auf.
    assert recovery.open_recovery_document(document, PASSPHRASE)["db_key"] == DB_KEY
    with pytest.raises(recovery.RecoveryError) as exc:
        recovery.open_recovery_document(tampered, PASSPHRASE)
    assert exc.value.code == "RECOVERY_FILE_UNDECRYPTABLE"


@pytest.mark.parametrize("kdf_change", [
    {"n": 2 ** 10}, {"n": 2 ** 24}, {"n": 100_000}, {"r": 1}, {"p": 64}, {"name": "pbkdf2"}, {"n": True},
])
def test_manipulated_kdf_parameters_are_refused_before_any_derivation(tmp_path, kdf_change, monkeypatch):
    document = json.loads(recovery.export_recovery_key(PASSPHRASE, cfg=_cfg(tmp_path))["content"])
    document["kdf"].update(kdf_change)
    monkeypatch.setattr(recovery, "_scrypt", lambda *a, **k: pytest.fail("KDF darf nicht laufen"))
    with pytest.raises(recovery.RecoveryError) as exc:
        recovery.open_recovery_document(document, PASSPHRASE)
    assert exc.value.code == "RECOVERY_FILE_INVALID"


@pytest.mark.parametrize("garbage", [
    "", "kein json", "[]", "{}", '{"format": "etwas-anderes/1"}', b"\xff\xfe\x00", "x" * (70 * 1024),
    '{"format": "ares-recovery-key/1"}',
])
def test_garbage_is_not_a_recovery_file(garbage):
    with pytest.raises(recovery.RecoveryError) as exc:
        recovery.open_recovery_document(garbage, PASSPHRASE)
    assert exc.value.code == "RECOVERY_FILE_INVALID"


@pytest.mark.parametrize("weak,code", [
    ("kurz", "RECOVERY_PASSPHRASE_TOO_SHORT"),
    ("elf zeichen", "RECOVERY_PASSPHRASE_TOO_SHORT"),
    ("            ", "RECOVERY_PASSPHRASE_TOO_SHORT"),
    ("aaaaaaaaaaaaaaaa", "RECOVERY_PASSPHRASE_TRIVIAL"),
    (None, "RECOVERY_PASSPHRASE_TOO_SHORT"),
])
def test_weak_passphrase_is_refused_and_nothing_is_recorded(tmp_path, weak, code):
    cfg = _cfg(tmp_path)
    with pytest.raises(recovery.RecoveryError) as exc:
        recovery.export_recovery_key(weak, cfg=cfg)
    assert exc.value.code == code
    assert recovery.recovery_key_status(cfg)["exported"] is False


# ---------------------------------------------------------------------------
# Warnung, solange kein passender Export vorliegt
# ---------------------------------------------------------------------------

def test_status_warns_until_exported_and_again_after_key_change(tmp_path):
    cfg = _cfg(tmp_path)
    before = recovery.recovery_key_status(cfg)
    assert before["applicable"] is True and before["exported"] is False
    assert before["warning"] == recovery.WARNING_NOT_EXPORTED
    assert "alle Daten wären verloren" in before["warning"]

    recovery.export_recovery_key(PASSPHRASE, cfg=cfg)
    after = recovery.recovery_key_status(cfg)
    assert after["exported"] is True and after["current"] is True and after["warning"] is None
    assert after["exported_at"]

    cfg.tenant_master_kek = Fernet.generate_key().decode("ascii")
    stale = recovery.recovery_key_status(cfg)
    assert stale["exported"] is True and stale["current"] is False
    assert stale["warning"] == recovery.WARNING_STALE


def test_unreadable_export_state_is_a_warning_not_a_proof(tmp_path):
    cfg = _cfg(tmp_path)
    recovery.export_recovery_key(PASSPHRASE, cfg=cfg)
    state_file = tmp_path / "userData" / recovery.RECOVERY_STATUS_FILE
    state_file.write_text("{kaputt", encoding="utf-8")
    status = recovery.recovery_key_status(cfg)
    assert status["exported"] is False and status["warning"] == recovery.WARNING_STATUS_UNREADABLE


def test_export_leaves_no_key_material_on_disk(tmp_path):
    cfg = _cfg(tmp_path, backup_hmac_key=HMAC_KEY)
    recovery.export_recovery_key(PASSPHRASE, cfg=cfg)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert [p.name for p in files] == [recovery.RECOVERY_STATUS_FILE]
    blob = files[0].read_text(encoding="utf-8")
    for secret in (cfg.tenant_master_kek, DB_KEY, HMAC_KEY, PASSPHRASE):
        assert secret not in blob
    state = json.loads(blob)
    assert set(state) == {"scheme", "exported_at", "source", "contents", "fingerprint_salt", "fingerprint"}


@pytest.mark.parametrize("overrides", [
    {"tenant_master_kek_file": "", "db_key_file": ""},
    {"server_profile": True},
    {"deployment_mode": "multi_tenant"},
    {"database_url": "postgresql+psycopg://u:p@h/db"},
])
def test_not_applicable_outside_the_desktop_installation(tmp_path, overrides):
    cfg = _cfg(tmp_path, **overrides)
    status = recovery.recovery_key_status(cfg)
    assert status == {"applicable": False, "exported": False, "current": False, "exported_at": None,
                      "contents": [], "warning": None}
    with pytest.raises(recovery.RecoveryError) as exc:
        recovery.export_recovery_key(PASSPHRASE, cfg=cfg)
    assert exc.value.code == "RECOVERY_NOT_DESKTOP" and exc.value.http_status == 409
    assert not list(tmp_path.rglob("*.json"))


def test_compliance_status_shows_the_warning_first_on_the_desktop(tmp_path, monkeypatch):
    assert recovery.WARNING_NOT_EXPORTED not in maintenance.build_compliance_status()["warnings"]
    monkeypatch.setattr(settings, "tenant_master_kek_file", str(tmp_path / "ud" / "tenant-master-kek.dpapi"))
    status = maintenance.build_compliance_status({"state": "ok", "integrity_confirmed": True})
    assert status["status"] == "warning"
    assert status["warnings"][0] == recovery.WARNING_NOT_EXPORTED

    recovery.export_recovery_key(PASSPHRASE)
    assert recovery.WARNING_NOT_EXPORTED not in maintenance.build_compliance_status()["warnings"]


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------

ADMIN_PASSWORD = "Admin-Passwort-K05!"


@pytest.fixture()
def client(session_factory, tmp_path, monkeypatch):  # noqa: F811
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    admin = SimpleNamespace(id="admin-k05", full_name="Admin K05", email="admin@example.test", role="admin",
                            password_hash=hash_password(ADMIN_PASSWORD))
    monkeypatch.setattr(settings, "tenant_master_kek_file", str(tmp_path / "ud" / "tenant-master-kek.dpapi"))
    # Der Fehlversuchs-Zaehler ist nicht Gegenstand dieser Tests (eigene Tests in
    # test_login_guard*): hier nur die Passwortpruefung selbst.
    from routers import auth as auth_router
    monkeypatch.setattr(auth_router.login_attempt_guard, "check",
                        lambda key: SimpleNamespace(allowed=True, reason=None, retry_after_seconds=0))
    monkeypatch.setattr(auth_router.login_attempt_guard, "register_failure",
                        lambda key: SimpleNamespace(allowed=True, reason=None, retry_after_seconds=0))
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[require_advisor] = lambda: admin
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _audit_rows(session_factory):  # noqa: F811
    with session_factory() as s:
        return s.query(AuditLog).filter(AuditLog.table_name == "recovery_key").all()


def test_export_endpoint_returns_file_logs_audit_and_clears_warning(client, session_factory, caplog):  # noqa: F811
    status = client.get("/admin/system/recovery-key/status").json()
    assert status["applicable"] is True and status["warning"] == recovery.WARNING_NOT_EXPORTED
    assert client.get("/admin/system/compliance").json()["warnings"][0] == recovery.WARNING_NOT_EXPORTED

    with caplog.at_level(logging.DEBUG):
        response = client.post("/admin/system/recovery-key/export",
                               json={"passphrase": PASSPHRASE, "current_password": ADMIN_PASSWORD})
    assert response.status_code == 200, response.text
    body = response.json()
    material = recovery.open_recovery_document(body["content"], PASSPHRASE)
    assert material["tenant_master_kek"] == settings.tenant_master_kek

    rows = _audit_rows(session_factory)
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "EXPORT" and row.user_id == "admin-k05" and row.record_id == body["filename"]
    assert row.new_value.startswith("contents=tenant_master_kek")
    # Kein Schluessel, keine Passphrase in Antwort-Klartext, Audit oder Log.
    haystack = response.text + repr([(r.new_value, r.old_value, r.record_id) for r in rows]) + caplog.text
    for secret in (settings.tenant_master_kek, PASSPHRASE, ADMIN_PASSWORD):
        assert secret not in haystack

    after = client.get("/admin/system/recovery-key/status").json()
    assert after["exported"] is True and after["warning"] is None
    assert recovery.WARNING_NOT_EXPORTED not in client.get("/admin/system/compliance").json()["warnings"]


def test_export_endpoint_requires_the_current_password(client, session_factory):  # noqa: F811
    response = client.post("/admin/system/recovery-key/export",
                           json={"passphrase": PASSPHRASE, "current_password": "falsch"})
    # Integration K-P2 (#1037): falsches aktuelles Passwort einer gueltigen Sitzung ist 400
    # (abgelehnte Eingabe), nicht 401 -- sonst meldet die Oberflaeche den Admin ab.
    assert response.status_code == 400
    assert "content" not in response.text
    assert _audit_rows(session_factory) == []
    assert client.get("/admin/system/recovery-key/status").json()["exported"] is False


def test_export_endpoint_refuses_weak_passphrase_with_german_message(client, session_factory):  # noqa: F811
    response = client.post("/admin/system/recovery-key/export",
                           json={"passphrase": "zu kurz", "current_password": ADMIN_PASSWORD})
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "RECOVERY_PASSPHRASE_TOO_SHORT",
        "message": "Die Passphrase muss mindestens 12 Zeichen lang sein.",
    }
    assert _audit_rows(session_factory) == []


def test_export_endpoint_is_desktop_only(client, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "tenant_master_kek_file", "")
    response = client.post("/admin/system/recovery-key/export",
                           json={"passphrase": PASSPHRASE, "current_password": ADMIN_PASSWORD})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "RECOVERY_NOT_DESKTOP"
    assert _audit_rows(session_factory) == []


def test_endpoints_are_admin_only(session_factory):  # noqa: F811
    advisor = SimpleNamespace(id="adv-k05", full_name="Beraterin", email="b@example.test", role="advisor",
                              password_hash=hash_password(ADMIN_PASSWORD))
    app.dependency_overrides[get_current_user] = lambda: advisor
    try:
        http = TestClient(app)
        assert http.get("/admin/system/recovery-key/status").status_code == 403
        assert http.post("/admin/system/recovery-key/export",
                         json={"passphrase": PASSPHRASE, "current_password": ADMIN_PASSWORD}).status_code == 403
    finally:
        app.dependency_overrides.clear()
