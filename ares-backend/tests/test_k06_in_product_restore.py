"""K-06 (Kaeuferpruefung H-282): Wiederherstellung im Produkt, auch auf einem neuen Rechner.

Rundlauf (Nachweis zu K-05 und K-06):
    Rechner A: Daten anlegen -> Sicherung -> Wiederherstellungsschluessel exportieren
    Rechner B: anderer DPAPI-Speicher, eigene Schluessel, eigene (leere) Datenbank;
               die Schluessel von A gibt es dort NICHT
    B: Sicherung + Wiederherstellungsdatei + Passphrase -> pruefen, vorbereiten
    B: Neustart (``config.apply_pending_restore``) -> Datenbank und Schluesselablage getauscht
    B: Daten identisch (logischer Dump byteweise gleich), geschuetzte Felder lesbar

Negativfaelle: falsche Passphrase, veraenderte Wiederherstellungsdatei, veraenderte
Sicherung, fehlende Pruefsumme, Sicherung ohne passenden Schluessel -> abgelehnt,
laufende Datenbank und Schluesselablage byteweise unveraendert, nichts vorbereitet.

Ohne den Fix existieren ``maintenance.stage_restore`` und
``config.apply_pending_restore`` nicht: alle Tests dieser Datei sind dann rot.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import config  # noqa: E402
from config import KekStoreError, apply_pending_restore, ensure_tenant_master_kek, settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.review import AuditLog  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from services import maintenance, recovery, tenant_crypto  # noqa: E402
from services.auth import get_current_user, hash_password, require_admin, require_advisor  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401

PASSPHRASE = "Sieben gelbe Kraniche fliegen 1987"
NOW = "2026-12-12T08:00:00.000Z"
TENANT_ID = "main"
SECRET_TEXT = "Kundin Muster, IBAN CH93 0076 2011 6238 5295 7"
NOT_EXPLICIT = {"tenant_master_kek": False, "db_key": False}


class FakeDpapi:
    """DPAPI-Ersatz je Rechner/Windows-Konto: ein Blob laesst sich nur mit
    demselben ``account`` wieder oeffnen (wie CryptUnprotectData im Benutzer-Scope)."""

    def __init__(self, account: int) -> None:
        self.account = account

    @staticmethod
    def available() -> bool:
        return True

    def protect(self, data: bytes, entropy: bytes) -> bytes:
        return bytes([self.account]) + bytes(b ^ self.account for b in data) + entropy

    def unprotect(self, blob: bytes, entropy: bytes) -> bytes:
        if blob[:1] != bytes([self.account]) or not blob.endswith(entropy):
            raise OSError("CryptUnprotectData: anderes Windows-Konto")
        return bytes(b ^ self.account for b in blob[1: -len(entropy)])


class Machine:
    def __init__(self, root: Path, account: int) -> None:
        self.root = root
        self.protector = FakeDpapi(account)
        self.db = root / "data" / "ares.db"
        self.backups = root / "backups"
        self.kek_store = root / "userData" / "tenant-master-kek.dpapi"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.kek = ""
        self.restore_result = None

    def boot(self, monkeypatch) -> str:
        """Wie ein Prozessstart: Einstellungen dieses Rechners, vorbereitete
        Wiederherstellung einspielen, dann Master-KEK aus der Ablage laden."""
        monkeypatch.setattr(settings, "database_url", None, raising=False)
        monkeypatch.setattr(settings, "db_path", str(self.db))
        monkeypatch.setattr(settings, "backup_dir", str(self.backups))
        monkeypatch.setattr(settings, "backup_hmac_key", "")
        monkeypatch.setattr(settings, "db_key_file", "")
        monkeypatch.setattr(settings, "tenant_master_kek_file", str(self.kek_store))
        monkeypatch.setattr(settings, "tenant_master_kek", "")
        monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
        self.restore_result = apply_pending_restore(settings, explicit=NOT_EXPLICIT)
        outcome = ensure_tenant_master_kek(settings, protector=self.protector)
        self.kek = settings.tenant_master_kek
        return outcome

    def engine(self):
        eng = create_engine(f"sqlite:///{self.db}", connect_args={"check_same_thread": False})
        return eng

    def create_data(self, rows: int, label: str) -> None:
        eng = self.engine()
        Base.metadata.create_all(bind=eng)
        with sessionmaker(bind=eng)() as db:
            db.add(Tenant(id=TENANT_ID, display_name=f"Firma {label}", slug="main", hosting_tier="tier1",
                          license_status="active", max_users=1, is_active=1, created_at=NOW, updated_at=NOW))
            db.commit()
            cipher = tenant_crypto.encrypt_for_tenant(db, TENANT_ID, SECRET_TEXT.encode("utf-8"), master_kek=self.kek)
            db.execute(text("CREATE TABLE k06_notes (id INTEGER PRIMARY KEY, label TEXT NOT NULL, cipher TEXT)"))
            for i in range(rows):
                db.execute(text("INSERT INTO k06_notes (label, cipher) VALUES (:l, :c)"),
                           {"l": f"{label}-{i:04d}", "c": cipher if i == 0 else None})
            db.commit()
        eng.dispose()

    def read_secret(self, kek: str | None = None) -> str:
        eng = self.engine()
        try:
            with sessionmaker(bind=eng)() as db:
                cipher = db.execute(text("SELECT cipher FROM k06_notes WHERE id = 1")).scalar()
                return tenant_crypto.decrypt_for_tenant(
                    db, TENANT_ID, cipher, master_kek=kek or self.kek).decode("utf-8")
        finally:
            eng.dispose()

    def dump(self) -> tuple[str, int]:
        conn = sqlite3.connect(f"file:{self.db.as_posix()}?mode=ro", uri=True)
        try:
            text_dump = "\n".join(conn.iterdump())
            rows = conn.execute("SELECT count(*) FROM k06_notes").fetchone()[0]
        finally:
            conn.close()
        return hashlib.sha256(text_dump.encode("utf-8")).hexdigest(), rows

    def fingerprint(self) -> dict[str, str]:
        """Byte-Stand von Datenbank und Schluesselablage (fuer 'unveraendert')."""
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.db, self.kek_store)}

    @property
    def pending(self) -> Path:
        return self.db.parent / config.RESTORE_PENDING_DIR


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """Einmal je Modul gebaut (das volle Schema anzulegen kostet Sekunden), je
    Test kopiert: A mit Daten, Sicherung und Wiederherstellungsdatei; B frisch,
    mit eigenen Schluesseln und eigener Datenbank; dazu der "USB-Stick"."""
    root = tmp_path_factory.mktemp("k06-vorlage")
    patch = pytest.MonkeyPatch()
    try:
        a = Machine(root / "pc-a", account=0x5A)
        assert a.boot(patch) == "generated"
        a.create_data(rows=250, label="alt")
        backup = Path(maintenance.create_backup()["backup_file"])
        recovery_file = recovery.export_recovery_key(PASSPHRASE)["content"]
        a_dump = a.dump()
        # "USB-Stick": nur die Sicherung mit Begleitdateien (und die Wiederherstellungsdatei).
        usb = root / "usb"
        usb.mkdir()
        for part in backup.parent.glob(backup.name + "*"):
            (usb / part.name).write_bytes(part.read_bytes())
        b = Machine(root / "pc-b", account=0x33)
        assert b.boot(patch) == "generated"
        b.create_data(rows=3, label="neu")
        assert b.kek != a.kek
        return SimpleNamespace(root=root, backup_name=backup.name, recovery_file=recovery_file, a_dump=a_dump,
                               a_kek=a.kek)
    finally:
        patch.undo()


@pytest.fixture()
def machines(template, tmp_path, monkeypatch):
    work = tmp_path / "w"
    shutil.copytree(template.root, work)
    a = Machine(work / "pc-a", account=0x5A)
    b = Machine(work / "pc-b", account=0x33)
    assert b.boot(monkeypatch) == "loaded"        # der laufende Rechner ist B
    assert b.kek != template.a_kek
    return SimpleNamespace(a=a, b=b, a_dump=template.a_dump, backup=work / "usb" / template.backup_name,
                           recovery_file=template.recovery_file, a_kek=template.a_kek, monkeypatch=monkeypatch)


def _stage(m, backup_file=None, **overrides):
    kwargs = dict(recovery_document=m.recovery_file, passphrase=PASSPHRASE, requested_by="admin-b",
                  requested_by_name="Admin B", protector=m.b.protector, packaged=False, explicit=NOT_EXPLICIT)
    kwargs.update(overrides)
    return maintenance.stage_restore(str(backup_file or m.backup), **kwargs)


# ---------------------------------------------------------------------------
# Rundlauf
# ---------------------------------------------------------------------------

def test_new_machine_cannot_use_the_backup_without_the_recovery_file(machines):
    """Der Befund K-05 im Kleinen: die Schluessel von A gibt es auf B nicht."""
    m = machines
    with pytest.raises(KekStoreError):
        # Ablage von A auf B kopiert: DPAPI eines anderen Kontos oeffnet sie nicht.
        config._read_kek_store(m.a.kek_store, m.b.protector)
    before = m.b.fingerprint()
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m, recovery_document=None, passphrase=None)
    assert exc.value.code == "RESTORE_KEK_MISMATCH"
    assert "Wiederherstellungsdatei mit Passphrase" in exc.value.message
    assert m.b.fingerprint() == before and not m.b.pending.exists()


def test_round_trip_backup_recovery_key_new_machine_restore(machines):
    m = machines
    b_before = m.b.fingerprint()
    old_b_kek = m.b.kek

    staged = _stage(m)
    assert staged["status"] == "staged" and staged["restart_required"] is True
    assert staged["keys_replaced"] == ["tenant_master_kek"]
    # Vorbereiten aendert den laufenden Stand nicht.
    assert m.b.fingerprint() == b_before
    assert m.b.dump()[1] == 3
    # Im Vorbereitungsordner steht kein Schluessel im Klartext.
    for part in m.b.pending.iterdir():
        blob = part.read_bytes()
        assert m.a_kek.encode() not in blob and PASSPHRASE.encode() not in blob

    # Neustart von B: einspielen, dann Schluessel wie bei jedem Start laden.
    assert m.b.boot(m.monkeypatch) == "loaded"
    result = m.b.restore_result
    assert result["status"] == "applied" and result["backup_file_name"] == m.backup.name
    assert m.b.kek == m.a_kek                      # Schluessel von A, jetzt mit DPAPI von B geschuetzt
    assert m.b.dump() == m.a_dump                  # Daten identisch: gleicher Dump, 250 Zeilen
    assert m.b.dump()[1] == 250
    assert m.b.read_secret() == SECRET_TEXT        # geschuetztes Feld lesbar
    with pytest.raises(Exception):
        m.b.read_secret(kek=old_b_kek)             # Gegenprobe: mit dem alten B-Schluessel nicht
    assert not m.b.pending.exists()

    # Sicherheitskopie: bisherige Datenbank und bisherige Ablage, byteweise.
    safety = m.b.db.parent / result["safety_copy"]
    assert hashlib.sha256((safety / m.b.db.name).read_bytes()).hexdigest() == b_before[m.b.db.name]
    assert hashlib.sha256((safety / m.b.kek_store.name).read_bytes()).hexdigest() == b_before[m.b.kek_store.name]

    # Der Exportstand gilt fuer die uebernommenen Schluessel: keine Warnung mehr.
    status = recovery.recovery_key_status()
    assert status["exported"] is True and status["current"] is True and status["warning"] is None
    # Ein zweiter Start spielt nichts erneut ein.
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.restore_result is None
    assert recovery.restore_status()["last"]["status"] == "applied"


def test_same_machine_restore_needs_no_recovery_file(machines):
    m = machines
    m.a.boot(m.monkeypatch)
    backup = Path(maintenance.create_backup()["backup_file"])
    kek_before = m.a.fingerprint()[m.a.kek_store.name]
    conn = sqlite3.connect(m.a.db)
    try:
        conn.execute("DELETE FROM k06_notes WHERE id > 10")
        conn.commit()
    finally:
        conn.close()
    assert m.a.dump()[1] == 10
    staged = maintenance.stage_restore(str(backup), requested_by="admin-a", requested_by_name="Admin A",
                                       protector=m.a.protector, packaged=False, explicit=NOT_EXPLICIT)
    assert staged["keys_replaced"] == [] and staged["used_recovery_file"] is False
    assert m.a.boot(m.monkeypatch) == "loaded"
    assert m.a.restore_result["status"] == "applied"
    assert m.a.dump() == m.a_dump
    assert m.a.fingerprint()[m.a.kek_store.name] == kek_before  # Ablage nicht angefasst
    assert m.a.read_secret() == SECRET_TEXT


# ---------------------------------------------------------------------------
# Negativfaelle: abgelehnt, nichts veraendert, nichts vorbereitet
# ---------------------------------------------------------------------------

def _tamper_recovery(content: str) -> str:
    doc = json.loads(content)
    raw = bytearray(base64.b64decode(doc["ciphertext"]))
    raw[10] ^= 0x01
    doc["ciphertext"] = base64.b64encode(bytes(raw)).decode("ascii")
    return json.dumps(doc)


def _flip_byte(path: Path, offset: int) -> None:
    raw = bytearray(path.read_bytes())
    raw[offset] ^= 0xFF
    path.write_bytes(bytes(raw))


@pytest.mark.parametrize("case,code", [
    ("wrong_passphrase", "RECOVERY_FILE_UNDECRYPTABLE"),
    ("tampered_recovery_file", "RECOVERY_FILE_UNDECRYPTABLE"),
    ("garbage_recovery_file", "RECOVERY_FILE_INVALID"),
    ("tampered_backup", "RESTORE_CHECKSUM_MISMATCH"),
    # h357a: gekipptes Byte im Schemabereich (Seite 1, sqlite_master) -- die
    # Pruefsumme entscheidet vor jeder Leseprobe, nie «nicht lesbar».
    ("tampered_backup_schema_page", "RESTORE_CHECKSUM_MISMATCH"),
    ("tampered_backup_and_checksum", "RESTORE_BACKUP_UNREADABLE"),
    ("missing_checksum", "RESTORE_CHECKSUM_MISSING"),
    ("missing_backup", "RESTORE_BACKUP_NOT_FOUND"),
    ("live_database_as_backup", "RESTORE_BACKUP_IS_LIVE_DB"),
    ("foreign_recovery_file", "RESTORE_KEK_MISMATCH"),
])
def test_refused_restore_leaves_everything_untouched(machines, case, code):
    m = machines
    before = m.b.fingerprint()
    kwargs: dict = {}
    sidecar = m.backup.with_name(m.backup.name + ".sha256")
    if case == "wrong_passphrase":
        kwargs["passphrase"] = PASSPHRASE + "!"
    elif case == "tampered_recovery_file":
        kwargs["recovery_document"] = _tamper_recovery(m.recovery_file)
    elif case == "garbage_recovery_file":
        kwargs["recovery_document"] = "das ist keine Wiederherstellungsdatei"
    elif case == "tampered_backup":
        _flip_byte(m.backup, m.backup.stat().st_size // 2)
    elif case == "tampered_backup_schema_page":
        _flip_byte(m.backup, 200)
    elif case == "tampered_backup_and_checksum":
        # Angreifer passt auch die (ungeschuetzte) Pruefsumme an: die Datei selbst
        # muss dann an der Integritaetspruefung scheitern (Kopf zerstoert).
        raw = bytearray(m.backup.read_bytes())
        raw[0:16] = b"\x00" * 16
        m.backup.write_bytes(bytes(raw))
        sidecar.write_text(f"{hashlib.sha256(m.backup.read_bytes()).hexdigest()}  {m.backup.name}\n", "utf-8")
    elif case == "missing_checksum":
        sidecar.unlink()
    elif case == "missing_backup":
        kwargs["backup_file"] = m.backup.with_name("gibt-es-nicht.db")
    elif case == "live_database_as_backup":
        kwargs["backup_file"] = m.b.db
    elif case == "foreign_recovery_file":
        # Gueltige Datei mit richtiger Passphrase, aber von einer dritten Installation.
        other = {"db_use_sqlcipher": False, "db_key": "", "backup_hmac_key": "",
                 "tenant_master_kek": Fernet.generate_key().decode("ascii")}
        kwargs["recovery_document"] = recovery.build_recovery_document(PASSPHRASE, other)

    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m, **kwargs)
    assert exc.value.code == code
    assert "nichts verändert" in exc.value.message
    assert m.b.fingerprint() == before
    assert not m.b.pending.exists()
    # Auch ein Neustart danach aendert nichts.
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.restore_result is None
    assert m.b.fingerprint() == before and m.b.dump()[1] == 3


def test_keys_from_configuration_cannot_be_replaced(machines):
    """Kommt die Master-KEK aus der Konfiguration (Umgebung), wuerde eine neue
    Ablage ihr widersprechen und der Start abbrechen -> gar nicht erst vorbereiten."""
    m = machines
    before = m.b.fingerprint()
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m, explicit={"tenant_master_kek": True, "db_key": False})
    assert exc.value.code == "RESTORE_KEYS_NOT_INSTALLABLE"
    assert m.b.fingerprint() == before and not m.b.pending.exists()


def test_multi_company_or_server_profile_is_not_supported(machines):
    m = machines
    m.monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m)
    assert exc.value.code == "RESTORE_NOT_SUPPORTED" and exc.value.http_status == 409
    assert recovery.restore_status() == {"supported": False, "pending": None, "last": None}


# ---------------------------------------------------------------------------
# Einspielen beim Start: fail-closed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("damage", ["staged_db_changed", "staged_store_changed", "marker_garbage",
                                    "marker_unknown_target", "explicit_kek_configured"])
def test_damaged_or_unsafe_staging_is_never_applied(machines, damage):
    m = machines
    before = m.b.fingerprint()
    _stage(m)
    marker = m.b.pending / config.RESTORE_MARKER_FILE
    explicit = NOT_EXPLICIT
    if damage == "staged_db_changed":
        _flip_byte(m.b.pending / config.RESTORE_STAGED_DB, 200)
    elif damage == "staged_store_changed":
        _flip_byte(m.b.pending / m.b.kek_store.name, 30)
    elif damage == "marker_garbage":
        marker.write_text("{kaputt", "utf-8")
    elif damage == "marker_unknown_target":
        doc = json.loads(marker.read_text("utf-8"))
        doc["files"]["evil.exe"] = {"target": "autostart", "sha256": "0" * 64}
        marker.write_text(json.dumps(doc), "utf-8")
    else:
        explicit = {"tenant_master_kek": True, "db_key": False}

    result = apply_pending_restore(settings, explicit=explicit)
    assert result["status"] == "failed"
    assert result["reason"] in {"RESTORE_STAGED_FILE_MISMATCH", "RESTORE_MARKER_INVALID",
                                "RESTORE_KEY_FROM_CONFIGURATION"}
    assert m.b.fingerprint() == before
    assert not m.b.pending.exists()                       # beiseite gelegt, kein zweiter Versuch
    assert list(m.b.db.parent.glob("restore-rejected-*"))
    assert not list(m.b.db.parent.glob(config.RESTORE_SAFETY_PREFIX + "*"))
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.kek != m.a_kek
    assert m.b.dump()[1] == 3
    assert recovery.restore_status()["last"]["status"] == "failed"


def test_failure_while_swapping_rolls_back_database_and_key_store(machines, monkeypatch):
    m = machines
    before = m.b.fingerprint()
    _stage(m)
    real_replace = config.os.replace

    def failing_replace(src, dst):
        if Path(src).name == config.RESTORE_STAGED_DB:
            raise PermissionError("Datei ist gesperrt")
        return real_replace(src, dst)

    monkeypatch.setattr(config.os, "replace", failing_replace)
    result = apply_pending_restore(settings, explicit=NOT_EXPLICIT)
    monkeypatch.setattr(config.os, "replace", real_replace)
    assert result["status"] == "failed" and result["reason"] == "RESTORE_APPLY_FAILED"
    assert m.b.fingerprint() == before
    # Kein stiller zweiter Versuch: der naechste Start laesst den alten Stand.
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.restore_result is None
    assert m.b.fingerprint() == before
    assert m.b.dump()[1] == 3 and m.b.read_secret() == SECRET_TEXT


def test_nothing_staged_means_nothing_happens(tmp_path, monkeypatch):
    lone = Machine(tmp_path / "pc", account=0x11)
    assert lone.boot(monkeypatch) == "generated"
    assert lone.restore_result is None
    assert not (lone.db.parent / config.RESTORE_RESULT_FILE).exists()
    # Ein Ordner ohne Marke (abgebrochene Vorbereitung) wird nie eingespielt.
    lone.pending.mkdir()
    (lone.pending / config.RESTORE_STAGED_DB).write_bytes(b"halb kopiert")
    assert apply_pending_restore(settings, explicit=NOT_EXPLICIT) is None
    assert not lone.db.exists()


def test_cancel_discards_the_staged_restore(machines):
    m = machines
    before = m.b.fingerprint()
    _stage(m)
    assert recovery.restore_status()["pending"]["backup_file_name"] == m.backup.name
    assert recovery.cancel_pending_restore() is True
    assert recovery.restore_status()["pending"] is None and not m.b.pending.exists()
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.restore_result is None
    assert m.b.fingerprint() == before


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------

ADMIN_PASSWORD = "Admin-Passwort-K06!"


@pytest.fixture()
def client(machines, session_factory, monkeypatch):  # noqa: F811
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    admin = SimpleNamespace(id="admin-k06", full_name="Admin K06", email="admin@example.test", role="admin",
                            password_hash=hash_password(ADMIN_PASSWORD))
    from routers import auth as auth_router
    ok = SimpleNamespace(allowed=True, reason=None, retry_after_seconds=0)
    monkeypatch.setattr(auth_router.login_attempt_guard, "check", lambda key: ok)
    monkeypatch.setattr(auth_router.login_attempt_guard, "register_failure", lambda key: ok)
    # Der Endpunkt nutzt die echte DPAPI und die Importzeit-Fakten; hier: Rechner B.
    monkeypatch.setattr(recovery, "WindowsDpapi", lambda: machines.b.protector)
    monkeypatch.setattr(recovery, "EXPLICIT_KEYS_AT_IMPORT", NOT_EXPLICIT)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[require_advisor] = lambda: admin
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _restore_audits(session_factory):  # noqa: F811
    with session_factory() as s:
        return s.query(AuditLog).filter(AuditLog.table_name == "system_restore").all()


def test_restore_endpoint_stages_audits_and_reports_status(machines, client, session_factory, caplog):  # noqa: F811
    m = machines
    body = {"backup_file": str(m.backup), "recovery_file": m.recovery_file, "passphrase": PASSPHRASE,
            "current_password": ADMIN_PASSWORD}
    with caplog.at_level("DEBUG"):
        response = client.post("/admin/system/db/restore", json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "staged" and payload["restart_required"] is True
    assert "beim nächsten Start" in payload["message"]
    rows = _restore_audits(session_factory)
    assert [(r.action, r.field_name, r.record_id, r.user_id) for r in rows] == [
        ("REPLACE", "restore_staged", m.backup.name, "admin-k06")]
    haystack = response.text + repr([(r.new_value, r.old_value) for r in rows]) + caplog.text
    for secret in (m.a_kek, PASSPHRASE, ADMIN_PASSWORD):
        assert secret not in haystack

    status = client.get("/admin/system/db/restore/status").json()
    assert status["supported"] is True and status["pending"]["backup_file_name"] == m.backup.name
    assert status["pending"]["requested_by_name"] == "Admin K06"

    # Vorbereitet -> jede andere Aenderung wird abgelehnt (sie laege nach dem
    # Neustart nur noch in der Sicherheitskopie); Details: test_k06_staged_restore_write_gate.py.
    blocked = client.post("/clients", json={})
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "RESTORE_STAGED_WRITES_BLOCKED"
    assert "neu starten oder die Wiederherstellung abbrechen" in blocked.json()["detail"]["message"]

    cancelled = client.post("/admin/system/db/restore/cancel", json={})
    assert cancelled.status_code == 200 and cancelled.json() == {"status": "ok", "cancelled": True}
    assert client.post("/clients", json={}).status_code == 422      # Sperre aufgehoben: wieder die normale Eingabepruefung
    assert client.get("/admin/system/db/restore/status").json()["pending"] is None
    assert sorted(r.field_name for r in _restore_audits(session_factory)) == ["restore_cancelled", "restore_staged"]


@pytest.mark.parametrize("change,status_code,code", [
    ({"current_password": "falsch"}, 400, None),  # Integration K-P2 (#1037): 400 statt 401, keine Abmeldung
    ({"passphrase": "falsche Passphrase 123"}, 422, "RECOVERY_FILE_UNDECRYPTABLE"),
    ({"backup_file": "gibt-es-nicht.db"}, 404, "RESTORE_BACKUP_NOT_FOUND"),
])
def test_restore_endpoint_refuses_and_writes_no_audit(machines, client, session_factory, change, status_code, code):  # noqa: F811
    m = machines
    before = m.b.fingerprint()
    body = {"backup_file": str(m.backup), "recovery_file": m.recovery_file, "passphrase": PASSPHRASE,
            "current_password": ADMIN_PASSWORD, **change}
    response = client.post("/admin/system/db/restore", json=body)
    assert response.status_code == status_code
    if code:
        assert response.json()["detail"]["code"] == code
    assert _restore_audits(session_factory) == []
    assert m.b.fingerprint() == before and not m.b.pending.exists()


def test_restore_endpoints_are_admin_only(machines):
    advisor = SimpleNamespace(id="adv-k06", full_name="Beraterin", email="b@example.test", role="advisor",
                              password_hash=hash_password(ADMIN_PASSWORD))
    app.dependency_overrides[get_current_user] = lambda: advisor
    try:
        http = TestClient(app)
        assert http.get("/admin/system/db/restore/status").status_code == 403
        assert http.post("/admin/system/db/restore", json={
            "backup_file": "x", "current_password": ADMIN_PASSWORD}).status_code == 403
        assert http.post("/admin/system/db/restore/cancel", json={}).status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_applied_restore_is_written_to_the_audit_log_once(machines, session_factory, monkeypatch):  # noqa: F811
    """Nach dem Einspielen protokolliert der Start den Vorgang in der
    wiederhergestellten Datenbank (hier: Test-Session), genau einmal."""
    from routers import system as system_router

    m = machines
    _stage(m)
    assert m.b.boot(m.monkeypatch) == "loaded" and m.b.restore_result["status"] == "applied"
    monkeypatch.setattr(system_router, "SessionLocal", session_factory)
    system_router.record_applied_restore()
    system_router.record_applied_restore()
    rows = _restore_audits(session_factory)
    assert [(r.action, r.field_name, r.record_id) for r in rows] == [("REPLACE", "restore_applied", m.backup.name)]
    assert "status=applied" in rows[0].new_value and "requested_by=admin-b" in rows[0].new_value
