"""K-05/K-06 mit echter Verschluesselung (SQLCipher): der Produktionsweg der EXE.

Die gepackte Desktop-Version oeffnet nur SQLCipher-Datenbanken; Sicherungen
sind mit demselben Datenbankschluessel verschluesselt. Rundlauf:

    Rechner A (Schluessel K_A, KEK_A) -> Sicherung -> Wiederherstellungsdatei
    Rechner B (eigene Schluessel K_B, KEK_B, eigene DPAPI): die Sicherung laesst
    sich dort nicht oeffnen -- erst mit Wiederherstellungsdatei + Passphrase.
    Nach dem Einspielen liest B beide Ablagen (db-key.dpapi, tenant-master-kek.dpapi)
    mit seiner eigenen DPAPI und bekommt K_A/KEK_A; Daten identisch.

Dazu: eine veraenderte verschluesselte Sicherung faellt auch dann auf, wenn der
Angreifer die (ungeschuetzte) Pruefsumme mit anpasst -- SQLCipher authentifiziert
jede Seite mit dem Datenbankschluessel.

Ohne ``sqlcipher3`` uebersprungen -- ausser ``ARES_REQUIRE_SQLCIPHER=1`` (CI-Job
"SQLCipher (echte Verschluesselung)"): dann ist ein fehlender Treiber ein Fehler.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

try:
    import sqlcipher3  # type: ignore  # noqa: F401
except ImportError:  # pragma: no cover - Umgebung ohne Treiber
    sqlcipher3 = None

if sqlcipher3 is None:
    if os.environ.get("ARES_REQUIRE_SQLCIPHER") == "1":
        raise RuntimeError("ARES_REQUIRE_SQLCIPHER=1, aber sqlcipher3 ist nicht installiert")
    pytest.skip("sqlcipher3 nicht installiert (CI-Job 'SQLCipher' fuehrt diese Tests aus)", allow_module_level=True)

import config  # noqa: E402
import database  # noqa: E402
from config import apply_pending_restore, ensure_packaged_db_key, ensure_tenant_master_kek, settings  # noqa: E402
from database import Base  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from services import maintenance, recovery, tenant_crypto  # noqa: E402
from test_k06_in_product_restore import NOT_EXPLICIT, NOW, PASSPHRASE, SECRET_TEXT, TENANT_ID, FakeDpapi  # noqa: E402


class CipherMachine:
    """Wie die gepackte EXE: SQLCipher-Pflicht, beide Schluessel nur in DPAPI-Ablagen."""

    def __init__(self, root: Path, account: int) -> None:
        self.protector = FakeDpapi(account)
        self.db = root / "data" / "ares.db"
        self.backups = root / "backups"
        self.kek_store = root / "userData" / "tenant-master-kek.dpapi"
        self.key_store = root / "userData" / "db-key.dpapi"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.kek = self.db_key = ""
        self.restore_result = None

    def boot(self, monkeypatch) -> tuple[str, str]:
        monkeypatch.setattr(settings, "database_url", None, raising=False)
        monkeypatch.setattr(settings, "db_path", str(self.db))
        monkeypatch.setattr(settings, "backup_dir", str(self.backups))
        monkeypatch.setattr(settings, "backup_hmac_key", "")
        monkeypatch.setattr(settings, "db_key_file", str(self.key_store))
        monkeypatch.setattr(settings, "tenant_master_kek_file", str(self.kek_store))
        monkeypatch.setattr(settings, "tenant_master_kek", "")
        monkeypatch.setattr(settings, "db_key", None)
        monkeypatch.setattr(settings, "db_use_sqlcipher", False)
        monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
        # Reihenfolge wie beim Import von config: erst einspielen, dann Ablagen laden.
        self.restore_result = apply_pending_restore(settings, explicit=NOT_EXPLICIT)
        key_outcome = ensure_packaged_db_key(settings, packaged=True, protector=self.protector,
                                             sqlcipher_available=True)
        kek_outcome = ensure_tenant_master_kek(settings, protector=self.protector)
        self.db_key, self.kek = settings.db_key, settings.tenant_master_kek
        assert settings.db_use_sqlcipher is True
        return key_outcome, kek_outcome

    def engine(self, db_key: str | None = None):
        return database.create_app_engine(db_path=self.db, db_key=db_key or self.db_key)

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

    def content(self) -> tuple[str, int, str]:
        """(Hash aller Zeilen, Zeilenzahl, entschluesseltes geschuetztes Feld)."""
        eng = self.engine()
        try:
            with sessionmaker(bind=eng)() as db:
                rows = db.execute(text("SELECT id, label, cipher FROM k06_notes ORDER BY id")).fetchall()
                tenants = db.execute(text("SELECT id, encrypted_dek, kek_version FROM tenants ORDER BY id")).fetchall()
                secret = tenant_crypto.decrypt_for_tenant(db, TENANT_ID, rows[0][2], master_kek=self.kek)
        finally:
            eng.dispose()
        digest = hashlib.sha256(repr((rows, tenants)).encode("utf-8")).hexdigest()
        return digest, len(rows), secret.decode("utf-8")

    def fingerprint(self) -> dict[str, str]:
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.db, self.kek_store, self.key_store)}

    @property
    def pending(self) -> Path:
        return self.db.parent / config.RESTORE_PENDING_DIR


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("k06-sqlcipher-vorlage")
    patch = pytest.MonkeyPatch()
    try:
        a = CipherMachine(root / "pc-a", account=0x5A)
        assert a.boot(patch) == ("generated", "generated")
        a.create_data(rows=120, label="alt")
        assert b"SQLite format 3" not in a.db.read_bytes()[:16]      # wirklich verschluesselt
        backup = Path(maintenance.create_backup()["backup_file"])
        exported = recovery.export_recovery_key(PASSPHRASE)
        assert exported["contents"] == ["db_key", "tenant_master_kek"]
        a_content = a.content()
        usb = root / "usb"
        usb.mkdir()
        for part in backup.parent.glob(backup.name + "*"):
            (usb / part.name).write_bytes(part.read_bytes())
        b = CipherMachine(root / "pc-b", account=0x33)
        assert b.boot(patch) == ("generated", "generated")
        b.create_data(rows=2, label="neu")
        assert b.db_key != a.db_key and b.kek != a.kek
        return SimpleNamespace(root=root, backup_name=backup.name, recovery_file=exported["content"],
                               a_content=a_content, a_db_key=a.db_key, a_kek=a.kek)
    finally:
        patch.undo()


@pytest.fixture()
def machines(template, tmp_path, monkeypatch):
    work = tmp_path / "w"
    shutil.copytree(template.root, work)
    b = CipherMachine(work / "pc-b", account=0x33)
    assert b.boot(monkeypatch) == ("loaded", "loaded")
    return SimpleNamespace(b=b, backup=work / "usb" / template.backup_name, recovery_file=template.recovery_file,
                           a_content=template.a_content, a_db_key=template.a_db_key, a_kek=template.a_kek,
                           monkeypatch=monkeypatch)


def _stage(m, **overrides):
    kwargs = dict(recovery_document=m.recovery_file, passphrase=PASSPHRASE, requested_by="admin-b",
                  requested_by_name="Admin B", protector=m.b.protector, packaged=True, explicit=NOT_EXPLICIT)
    kwargs.update(overrides)
    return maintenance.stage_restore(str(m.backup), **kwargs)


def test_encrypted_backup_is_useless_on_a_new_machine_without_the_recovery_file(machines):
    m = machines
    before = m.b.fingerprint()
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m, recovery_document=None, passphrase=None)
    assert exc.value.code == "RESTORE_BACKUP_UNREADABLE"
    assert "Wiederherstellungsdatei mit Passphrase" in exc.value.message
    assert m.b.fingerprint() == before and not m.b.pending.exists()


def test_round_trip_with_real_encryption(machines):
    m = machines
    before = m.b.fingerprint()
    staged = _stage(m)
    assert staged["keys_replaced"] == ["tenant_master_kek", "db_key"]
    assert m.b.fingerprint() == before
    for part in m.b.pending.iterdir():
        blob = part.read_bytes()
        for secret in (m.a_db_key, m.a_kek, PASSPHRASE):
            assert secret.encode() not in blob

    assert m.b.boot(m.monkeypatch) == ("loaded", "loaded")
    assert m.b.restore_result["status"] == "applied"
    assert (m.b.db_key, m.b.kek) == (m.a_db_key, m.a_kek)
    assert m.b.content() == m.a_content
    assert m.b.content()[1:] == (120, SECRET_TEXT)
    # Sicherheitskopie des vorherigen Stands inkl. beider Ablagen.
    safety = m.b.db.parent / m.b.restore_result["safety_copy"]
    for name, digest in before.items():
        assert hashlib.sha256((safety / name).read_bytes()).hexdigest() == digest
    assert recovery.recovery_key_status()["warning"] is None


def test_tampered_encrypted_backup_is_refused_even_with_matching_checksum(machines):
    m = machines
    before = m.b.fingerprint()
    raw = bytearray(m.backup.read_bytes())
    raw[4096 + 200] ^= 0x01                       # ein Bit in der zweiten Seite
    m.backup.write_bytes(bytes(raw))
    sidecar = m.backup.with_name(m.backup.name + ".sha256")
    sidecar.write_text(f"{hashlib.sha256(bytes(raw)).hexdigest()}  {m.backup.name}\n", "utf-8")
    # Auch das (unsignierte) Manifest entfernt der Angreifer: uebrig bleibt nur
    # die Seiten-Authentifizierung von SQLCipher mit dem Datenbankschluessel.
    m.backup.with_name(m.backup.name + ".json").unlink()
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m)
    assert exc.value.code == "RESTORE_BACKUP_UNREADABLE"
    assert m.b.fingerprint() == before and not m.b.pending.exists()


def test_db_key_cannot_be_replaced_outside_the_packaged_build(machines):
    """Im Quellbetrieb liest niemand die Ablage des Datenbankschluessels: ein
    abweichender Schluessel waere nach dem Tausch nicht verfuegbar -> ablehnen."""
    m = machines
    before = m.b.fingerprint()
    with pytest.raises(recovery.RecoveryError) as exc:
        _stage(m, packaged=False)
    assert exc.value.code == "RESTORE_KEYS_NOT_INSTALLABLE"
    assert m.b.fingerprint() == before and not m.b.pending.exists()
