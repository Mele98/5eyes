"""K-05 (Kaeuferpruefung H-282): Wiederherstellungsschluessel der Desktop-Installation.

Befund: Datenbankschluessel (SQLCipher) und Master-KEK liegen in der
Desktop-Installation ausschliesslich DPAPI-geschuetzt im Benutzer-Scope
(``config.ensure_packaged_db_key`` / ``config.ensure_tenant_master_kek``).
Geht der PC oder das Windows-Konto verloren, sind die Ablagen unlesbar -- und
damit auch jede Sicherung, weil sie mit demselben Datenbankschluessel
verschluesselt ist und die Mandanten-DEKs nur mit der Master-KEK aufgehen.

Dieses Modul erzeugt eine Wiederherstellungsdatei: genau das Schluesselmaterial,
das eine Sicherung auf einem NEUEN Rechner braucht (Datenbankschluessel,
Master-KEK, optional der Signaturschluessel der Sicherungen), verschluesselt
mit einer vom Admin gewaehlten Passphrase:

    Schluessel  = scrypt(Passphrase, Salt 16 Byte, N=2^17, r=8, p=1) -> 32 Byte
    Geheimtext  = AES-256-GCM(Schluessel, Nonce 12 Byte, Nutzlast-JSON,
                  AAD = kanonischer Kopf der Datei)

Der Kopf (Format, Zeitpunkt, KDF-Parameter, Inhaltsnamen) ist als AAD
gebunden; jede Aenderung an Kopf oder Geheimtext faellt beim Oeffnen auf.
Schluessel stehen nie im Klartext auf der Platte oder im Log; der Kopf nennt
nur die NAMEN der enthaltenen Schluessel, keine Fingerabdruecke (ein
Fingerabdruck einer schwachen Passphrase-KEK waere ein Rateorakel an der
Passphrase vorbei).

Der Exportstand (Zeitpunkt + gesalzener scrypt-Fingerabdruck des Materials)
liegt neben den Schluesselablagen; solange er fehlt oder nicht zum aktuellen
Material passt, warnt die Administration.

Importkanten: ``config``, ``services.backup`` und ``services.erasure_restore``
(die Wiederanwendung von Loeschungen nach einem Restore wird hier fuer
``services.maintenance`` durchgereicht; Architektur-Ratsche Fan-out).

K-06 (zweiter Teil des Moduls): Bausteine der Wiederherstellung im Produkt.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import (
    DB_KEY_STORE_ENTROPY,
    DB_KEY_STORE_MAGIC,
    EXPLICIT_KEYS_AT_IMPORT,
    KEK_STORE_ENTROPY,
    KEK_STORE_MAGIC,
    PACKAGED_BUILD,
    RESTORE_MARKER_FILE,
    RESTORE_MARKER_SCHEME,
    RESTORE_PENDING_DIR,
    RESTORE_RECOVERY_STATUS_FILE,
    RESTORE_RESULT_FILE,
    RESTORE_STAGED_DB,
    WindowsDpapi,
    _is_fernet_key,
    _read_db_key_store,
    _read_kek_store,
    db_key_format_ok,
    effective_tenant_master_kek,
    restore_db_file,
    settings,
)
from services import backup as backup_engine
from services.erasure_restore import (  # noqa: F401 -- reapply_* fuer services.maintenance
    ERASURE_LEDGER_FILENAME,
    reapply_erasures_after_restore,
)

RECOVERY_FORMAT = "ares-recovery-key/1"
RECOVERY_FILE_SUFFIX = ".ares-recovery.json"
RECOVERY_STATUS_FILE = RESTORE_RECOVERY_STATUS_FILE  # eine Quelle: config (Einspielen beim Start)
RECOVERY_STATUS_SCHEME = "ares-recovery-key-status/1"
MIN_PASSPHRASE_LENGTH = 12
MAX_PASSPHRASE_LENGTH = 1024
MAX_RECOVERY_FILE_BYTES = 64 * 1024

SCRYPT_N = 2 ** 17
SCRYPT_R = 8
SCRYPT_P = 1
# Grenzen beim OEFFNEN einer Datei (Schutz vor Speicher-/Zeitbombe ueber
# manipulierte Parameter; die Parameter sind zusaetzlich per AAD gebunden).
_SCRYPT_N_MIN = 2 ** 15
_SCRYPT_N_MAX = 2 ** 20
_FINGERPRINT_N = 2 ** 14
_KEY_NAMES = ("db_key", "tenant_master_kek", "backup_hmac_key")

MSG_NOT_DESKTOP = (
    "Der Wiederherstellungsschlüssel gehört zur Desktop-Installation. In dieser "
    "Betriebsart verwaltet der Betreiber die Schlüssel ausserhalb von Ares."
)
MSG_NO_KEYS = (
    "Diese Installation hat keinen Schlüssel, der exportiert werden könnte. "
    "Es wurde nichts exportiert."
)
MSG_PASSPHRASE_SHORT = (
    f"Die Passphrase muss mindestens {MIN_PASSPHRASE_LENGTH} Zeichen lang sein."
)
MSG_PASSPHRASE_LONG = "Die Passphrase ist zu lang."
MSG_PASSPHRASE_TRIVIAL = (
    "Die Passphrase ist zu einfach (nur ein wiederholtes Zeichen). Bitte eine "
    "längere Wortfolge wählen."
)
MSG_FILE_INVALID = (
    "Das ist keine gültige Wiederherstellungsdatei von Ares. Es wurde nichts verändert."
)
MSG_FILE_UNDECRYPTABLE = (
    "Die Passphrase ist falsch oder die Wiederherstellungsdatei wurde verändert "
    "bzw. ist beschädigt. Es wurde nichts verändert."
)
WARNING_NOT_EXPORTED = (
    "Es wurde noch kein Wiederherstellungsschlüssel exportiert. Die Schlüssel "
    "dieser Installation sind an dieses Windows-Konto auf diesem PC gebunden: "
    "Geht der PC oder das Windows-Konto verloren, lassen sich auch vorhandene "
    "Sicherungen nicht mehr öffnen – alle Daten wären verloren. Bitte unter "
    "«Datenbank & Wartung» einen Wiederherstellungsschlüssel exportieren und "
    "getrennt vom PC aufbewahren."
)
WARNING_STALE = (
    "Die Schlüssel dieser Installation haben sich seit dem letzten Export des "
    "Wiederherstellungsschlüssels geändert. Die exportierte Datei öffnet neue "
    "Sicherungen nicht mehr. Bitte unter «Datenbank & Wartung» erneut exportieren."
)
WARNING_STATUS_UNREADABLE = (
    "Der Exportstand des Wiederherstellungsschlüssels lässt sich nicht lesen. "
    "Ohne exportierten Wiederherstellungsschlüssel sind bei Verlust des PCs oder "
    "des Windows-Kontos alle Daten verloren. Bitte unter «Datenbank & Wartung» "
    "erneut exportieren."
)


class RecoveryError(Exception):
    """Fachlicher Abbruch mit deutscher Meldung (nie mit Schluesselmaterial)."""

    def __init__(self, code: str, message: str, http_status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(value: Any, *, length: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID) from exc
    if length is not None and len(raw) != length:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    return raw


def _scrypt(secret: bytes, salt: bytes, *, n: int, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    # cryptography statt hashlib.scrypt: dieselbe Bibliothek wie AES-GCM und die
    # Mandanten-DEKs, mit eigenem OpenSSL (unabhaengig vom Python der EXE).
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(secret)


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _header(document: dict) -> dict:
    return {k: v for k, v in document.items() if k != "ciphertext"}


# ---------------------------------------------------------------------------
# Geltungsbereich und Schluesselmaterial
# ---------------------------------------------------------------------------

def _store_paths(cfg) -> dict[str, Path]:
    """Konfigurierte DPAPI-Ablagen (Desktop-Shell setzt sie beim Start)."""
    stores: dict[str, Path] = {}
    for name, attr in (("tenant_master_kek", "tenant_master_kek_file"), ("db_key", "db_key_file")):
        raw = str(getattr(cfg, attr, "") or "").strip()
        if raw:
            stores[name] = Path(raw).expanduser()
    return stores


def recovery_applicable(cfg=None) -> bool:
    """True nur in der Desktop-Installation: Schluessel liegen in DPAPI-Ablagen.

    Server-/Mehrfirmenbetrieb (Schluessel aus Umgebung, Tresor oder Provider)
    ist ausgenommen -- dort verwaltet der Betreiber die Schluessel, und ein
    Firmen-Admin darf installationsweite Schluessel nie exportieren."""
    cfg = cfg if cfg is not None else settings
    if getattr(cfg, "server_profile", False):
        return False
    if str(getattr(cfg, "deployment_mode", "single_company")) != "single_company":
        return False
    url = str(getattr(cfg, "database_url", None) or "").strip().lower()
    if url.startswith(("postgresql://", "postgresql+")):
        return False
    return bool(_store_paths(cfg))


def collect_key_material(cfg=None) -> dict[str, Any]:
    """Das Material, das eine Sicherung auf einem neuen Rechner braucht."""
    cfg = cfg if cfg is not None else settings
    sqlcipher = bool(getattr(cfg, "db_use_sqlcipher", False) and getattr(cfg, "db_key", None))
    return {
        "db_use_sqlcipher": sqlcipher,
        "db_key": str(cfg.db_key) if sqlcipher else "",
        "tenant_master_kek": str(getattr(cfg, "tenant_master_kek", "") or "").strip(),
        "backup_hmac_key": str(getattr(cfg, "backup_hmac_key", "") or "").strip(),
    }


def _contents(material: dict[str, Any]) -> list[str]:
    return [name for name in _KEY_NAMES if material.get(name)]


def check_passphrase(passphrase: Any) -> str:
    text = passphrase if isinstance(passphrase, str) else ""
    if len(text.strip()) < MIN_PASSPHRASE_LENGTH:
        raise RecoveryError("RECOVERY_PASSPHRASE_TOO_SHORT", MSG_PASSPHRASE_SHORT)
    if len(text) > MAX_PASSPHRASE_LENGTH:
        raise RecoveryError("RECOVERY_PASSPHRASE_TOO_LONG", MSG_PASSPHRASE_LONG)
    if len(set(text)) < 2:
        raise RecoveryError("RECOVERY_PASSPHRASE_TRIVIAL", MSG_PASSPHRASE_TRIVIAL)
    return text


# ---------------------------------------------------------------------------
# Dateiformat
# ---------------------------------------------------------------------------

def build_recovery_document(passphrase: str, material: dict[str, Any], *, created_at: str | None = None,
                            scrypt_n: int = SCRYPT_N) -> dict[str, Any]:
    """Verschluesselt ``material`` mit der Passphrase (siehe Modul-Docstring)."""
    text = check_passphrase(passphrase)
    contents = _contents(material)
    if not contents:
        raise RecoveryError("RECOVERY_NO_KEYS", MSG_NO_KEYS, 409)
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    document: dict[str, Any] = {
        "format": RECOVERY_FORMAT,
        "product": "Ares",
        "created_at": created_at or _now_iso(),
        "contents": contents,
        "kdf": {"name": "scrypt", "n": int(scrypt_n), "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64(salt)},
        "cipher": {"name": "AES-256-GCM", "nonce": _b64(nonce)},
    }
    payload = {
        "v": 1,
        "created_at": document["created_at"],
        "db_use_sqlcipher": bool(material.get("db_use_sqlcipher")),
        **{name: str(material.get(name) or "") for name in _KEY_NAMES},
    }
    key = _scrypt(text.encode("utf-8"), salt, n=int(scrypt_n))
    document["ciphertext"] = _b64(_aesgcm(key).encrypt(nonce, _canonical(payload), _canonical(document)))
    return document


def serialize_recovery_document(document: dict[str, Any]) -> bytes:
    return (json.dumps(document, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("ascii")


def _parse_document(document: Any) -> dict[str, Any]:
    if isinstance(document, (bytes, bytearray)):
        if len(document) > MAX_RECOVERY_FILE_BYTES:
            raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
        try:
            document = bytes(document).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID) from exc
    if isinstance(document, str):
        if len(document) > MAX_RECOVERY_FILE_BYTES:
            raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
        try:
            document = json.loads(document.lstrip("﻿"))
        except ValueError as exc:
            raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID) from exc
    if not isinstance(document, dict) or document.get("format") != RECOVERY_FORMAT:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    return document


def open_recovery_document(document: Any, passphrase: Any) -> dict[str, Any]:
    """Oeffnet eine Wiederherstellungsdatei; liefert das Schluesselmaterial.

    Falsche Passphrase und jede Veraenderung (Kopf oder Geheimtext) enden in
    derselben Meldung -- die Datei verraet nicht, welches von beiden zutrifft."""
    doc = _parse_document(document)
    if not isinstance(passphrase, str) or not passphrase or len(passphrase) > MAX_PASSPHRASE_LENGTH:
        raise RecoveryError("RECOVERY_FILE_UNDECRYPTABLE", MSG_FILE_UNDECRYPTABLE)
    kdf, cipher = doc.get("kdf"), doc.get("cipher")
    if not isinstance(kdf, dict) or not isinstance(cipher, dict):
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    n, r, p = kdf.get("n"), kdf.get("r"), kdf.get("p")
    if (
        kdf.get("name") != "scrypt" or cipher.get("name") != "AES-256-GCM"
        or not isinstance(n, int) or isinstance(n, bool) or n < _SCRYPT_N_MIN or n > _SCRYPT_N_MAX or n & (n - 1)
        or r != SCRYPT_R or p != SCRYPT_P
    ):
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    salt = _unb64(kdf.get("salt"), length=16)
    nonce = _unb64(cipher.get("nonce"), length=12)
    ciphertext = _unb64(doc.get("ciphertext"))
    key = _scrypt(passphrase.encode("utf-8"), salt, n=n)
    try:
        plain = _aesgcm(key).decrypt(nonce, ciphertext, _canonical(_header(doc)))
    except Exception as exc:  # noqa: BLE001 -- InvalidTag und jeder andere Fehler: nicht oeffenbar
        raise RecoveryError("RECOVERY_FILE_UNDECRYPTABLE", MSG_FILE_UNDECRYPTABLE) from exc
    try:
        payload = json.loads(plain.decode("utf-8"))
    except ValueError as exc:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID) from exc
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    return {
        "db_use_sqlcipher": bool(payload.get("db_use_sqlcipher")),
        **{name: str(payload.get(name) or "") for name in _KEY_NAMES},
        "created_at": str(payload.get("created_at") or ""),
    }


# ---------------------------------------------------------------------------
# Exportstand (neben den Schluesselablagen; ohne Schluesselmaterial)
# ---------------------------------------------------------------------------

def _status_file(cfg) -> Path | None:
    stores = _store_paths(cfg)
    anchor = stores.get("tenant_master_kek") or stores.get("db_key")
    return anchor.parent / RECOVERY_STATUS_FILE if anchor is not None else None


def material_fingerprint(material: dict[str, Any], salt: bytes) -> str:
    """Gesalzener scrypt-Fingerabdruck: erkennt geaendertes Material, ohne ein
    billiges Rateorakel fuer eine (theoretisch) schwache KEK zu hinterlassen."""
    body = _canonical({name: str(material.get(name) or "") for name in _KEY_NAMES})
    return _scrypt(body, salt, n=_FINGERPRINT_N).hex()


def _write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def record_export(material: dict[str, Any], *, cfg=None, exported_at: str | None = None,
                  source: str = "export") -> dict[str, Any]:
    cfg = cfg if cfg is not None else settings
    path = _status_file(cfg)
    salt = secrets.token_bytes(16)
    state = {
        "scheme": RECOVERY_STATUS_SCHEME,
        "exported_at": exported_at or _now_iso(),
        "source": source,
        "contents": _contents(material),
        "fingerprint_salt": _b64(salt),
        "fingerprint": material_fingerprint(material, salt),
    }
    if path is not None:
        _write_atomic(path, (json.dumps(state, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("ascii"))
    return state


def recovery_key_status(cfg=None) -> dict[str, Any]:
    """Exportstand fuer Administration und Compliance-Status (fail-closed:
    alles ausser einem passenden, lesbaren Exportstand ist eine Warnung)."""
    cfg = cfg if cfg is not None else settings
    if not recovery_applicable(cfg):
        return {"applicable": False, "exported": False, "current": False, "exported_at": None,
                "contents": [], "warning": None}
    material = collect_key_material(cfg)
    result: dict[str, Any] = {"applicable": True, "exported": False, "current": False, "exported_at": None,
                              "contents": _contents(material), "warning": WARNING_NOT_EXPORTED}
    path = _status_file(cfg)
    try:
        if path is None or not path.exists():
            return result
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("scheme") != RECOVERY_STATUS_SCHEME:
            raise ValueError("scheme")
        salt = base64.b64decode(str(state["fingerprint_salt"]).encode("ascii"), validate=True)
        expected = str(state["fingerprint"])
        exported_at = str(state["exported_at"])
    except Exception:  # noqa: BLE001 -- unlesbarer Stand ist kein Nachweis
        result["warning"] = WARNING_STATUS_UNREADABLE
        return result
    result["exported"] = True
    result["exported_at"] = exported_at
    result["current"] = hmac.compare_digest(material_fingerprint(material, salt), expected)
    result["warning"] = None if result["current"] else WARNING_STALE
    return result


def export_recovery_key(passphrase: Any, *, cfg=None) -> dict[str, Any]:
    """Erzeugt die Wiederherstellungsdatei und vermerkt den Export.

    Rueckgabe: ``filename``, ``content`` (verschluesselte Datei als Text, fuer den Download),
    ``exported_at``, ``contents`` (Namen) und ``sha256`` der Dateibytes. Die
    Datei wird NICHT auf dem Rechner abgelegt -- der Admin speichert sie
    ausserhalb des PCs; hier bleibt nur der Exportstand ohne Schluessel."""
    cfg = cfg if cfg is not None else settings
    if not recovery_applicable(cfg):
        raise RecoveryError("RECOVERY_NOT_DESKTOP", MSG_NOT_DESKTOP, 409)
    material = collect_key_material(cfg)
    document = build_recovery_document(passphrase, material)
    # Gegenprobe vor der Ausgabe: die Datei muss sich mit der Passphrase oeffnen
    # und genau das aktuelle Material liefern (sonst waere sie eine Scheinsicherheit).
    reopened = open_recovery_document(serialize_recovery_document(document), passphrase)
    if any(not hmac.compare_digest(str(reopened[name]).encode("utf-8"), str(material[name]).encode("utf-8"))
           for name in _KEY_NAMES):
        raise RecoveryError("RECOVERY_SELF_CHECK_FAILED",
                            "Die Wiederherstellungsdatei liess sich nicht gegenprüfen. Es wurde nichts exportiert.", 500)
    state = record_export(material, cfg=cfg, exported_at=document["created_at"])
    stamp = document["created_at"][:19].replace("-", "").replace(":", "").replace("T", "-")
    content = serialize_recovery_document(document)
    return {
        "status": "ok",
        "filename": f"ares-wiederherstellung-{stamp}{RECOVERY_FILE_SUFFIX}",
        "content": content.decode("ascii"),
        "exported_at": state["exported_at"],
        "contents": state["contents"],
        "sha256": hashlib.sha256(content).hexdigest(),
    }


# ---------------------------------------------------------------------------
# K-06 (Kaeuferpruefung H-282): Wiederherstellung im Produkt -- Vorbereitung.
#
# Die laufende Anwendung ersetzt ihre Datenbank nicht selbst (offene
# Verbindungen, Schluessel schon beim Import geladen). ``services.maintenance.
# stage_restore`` prueft die Sicherung mit der bestehenden Restore-Logik
# (``restore_backup``: Pruefsumme, Signatur, Einzelfirmen-Gate, integrity_check,
# Loeschjournal) in eine Kopie unter ``restore-pending`` neben der Datenbank;
# die Bausteine hier pruefen die Schluessel, legen neue DPAPI-Ablagen an und
# schreiben zuletzt die Marke. Eingespielt wird beim naechsten Start
# (``config.apply_pending_restore``), mit Sicherheitskopie des bisherigen Stands.
# ---------------------------------------------------------------------------

MSG_RESTORE_NOT_SUPPORTED = (
    "Die Wiederherstellung im Produkt gibt es nur in der Einzelfirmen-Installation "
    "mit lokaler Datenbank. In dieser Betriebsart stellt der Betreiber Sicherungen wieder her."
)
MSG_BACKUP_NOT_FOUND = "Die Sicherungsdatei wurde nicht gefunden. Es wurde nichts verändert."
MSG_BACKUP_IS_LIVE = (
    "Die gewählte Datei ist die laufende Datenbank, keine Sicherung. Es wurde nichts verändert."
)
MSG_CHECKSUM_MISSING = (
    "Zur Sicherung fehlt die Prüfsummen-Datei (.sha256). Bitte die Sicherung zusammen mit "
    "ihren Begleitdateien aus demselben Ordner bereitstellen. Es wurde nichts verändert."
)
MSG_CHECKSUM_MISMATCH = (
    "Die Sicherung stimmt nicht mit ihrer Prüfsumme überein: Sie wurde verändert oder ist "
    "beschädigt. Es wurde nichts verändert."
)
MSG_SIGNATURE_INVALID = (
    "Die Signatur der Sicherung fehlt oder ist ungültig: Die Sicherung wurde verändert oder "
    "stammt nicht aus dieser Installation. Es wurde nichts verändert."
)
MSG_BACKUP_UNREADABLE = (
    "Die Sicherung lässt sich mit dem vorhandenen Schlüssel nicht öffnen oder ist beschädigt. "
    "Stammt sie von einem anderen PC oder Windows-Konto, wird die zugehörige "
    "Wiederherstellungsdatei mit Passphrase benötigt. Es wurde nichts verändert."
)
MSG_KEK_MISMATCH = (
    "Der Schlüssel passt nicht zu dieser Sicherung: Die geschützten Kundendaten liessen sich "
    "damit nicht lesen. Stammt die Sicherung von einem anderen PC oder Windows-Konto, wird die "
    "zugehörige Wiederherstellungsdatei mit Passphrase benötigt. Es wurde nichts verändert."
)
MSG_PROVIDER_WRAPPED = (
    "Die Sicherung stammt aus einem Serverbetrieb mit externem Schlüsseldienst und lässt sich "
    "in der Desktop-Installation nicht wiederherstellen. Es wurde nichts verändert."
)
MSG_MODE_MISMATCH = (
    "Die Wiederherstellungsdatei gehört zu einer Installation mit anderer "
    "Datenbankverschlüsselung als diese. Es wurde nichts verändert."
)
MSG_KEYS_NOT_INSTALLABLE = (
    "Die Schlüssel aus der Wiederherstellungsdatei weichen von denen dieser Installation ab, "
    "und diese Installation bezieht ihre Schlüssel aus der Konfiguration statt aus dem "
    "geschützten Windows-Speicher. Ares kann sie deshalb nicht übernehmen. Es wurde nichts verändert."
)
MSG_MULTI_COMPANY = (
    "Die Sicherung enthält mehr als eine Firma und passt nicht zu dieser "
    "Einzelfirmen-Installation. Es wurde nichts verändert."
)
MSG_STAGING_FAILED = (
    "Die Wiederherstellung konnte nicht vorbereitet werden. Es wurde nichts verändert."
)
MSG_RESTORE_STAGED = (
    "Die Sicherung wurde geprüft und vorbereitet. Sie wird beim nächsten Start von Ares "
    "eingespielt; der bisherige Stand bleibt als Sicherheitskopie erhalten. Bitte Ares jetzt "
    "beenden und neu starten."
)
_VERIFY_MESSAGES = {
    "sha256_sidecar_missing": ("RESTORE_CHECKSUM_MISSING", MSG_CHECKSUM_MISSING),
    "sha256_mismatch": ("RESTORE_CHECKSUM_MISMATCH", MSG_CHECKSUM_MISMATCH),
    "hmac_sidecar_missing": ("RESTORE_SIGNATURE_INVALID", MSG_SIGNATURE_INVALID),
    "hmac_mismatch": ("RESTORE_SIGNATURE_INVALID", MSG_SIGNATURE_INVALID),
    "integrity_check_failed": ("RESTORE_BACKUP_UNREADABLE", MSG_BACKUP_UNREADABLE),
}


def restore_supported(cfg=None) -> bool:
    cfg = cfg if cfg is not None else settings
    if getattr(cfg, "server_profile", False):
        return False
    if str(getattr(cfg, "deployment_mode", "single_company")) != "single_company":
        return False
    return restore_db_file(cfg) is not None


def verification_error(exc: BaseException) -> RecoveryError:
    """Uebersetzt einen Pruefabbruch der Backup-Engine in die deutsche Meldung."""
    reason = getattr(exc, "reason", None)
    if isinstance(exc, FileNotFoundError):
        return RecoveryError("RESTORE_BACKUP_NOT_FOUND", MSG_BACKUP_NOT_FOUND, 404)
    code, message = _VERIFY_MESSAGES.get(str(reason), ("RESTORE_BACKUP_UNREADABLE", MSG_BACKUP_UNREADABLE))
    return RecoveryError(code, message, 422)


def resolve_backup_file(raw: Any, *, backup_dir: Path, live_db: Path) -> Path:
    """Sicherungsdatei aus Pfad oder blossem Dateinamen (im Sicherungsordner)."""
    text = str(raw or "").strip().strip('"')
    if not text or "\x00" in text:
        raise RecoveryError("RESTORE_BACKUP_NOT_FOUND", MSG_BACKUP_NOT_FOUND, 404)
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = backup_dir / candidate.name
    try:
        candidate = candidate.resolve()
        if not candidate.is_file():
            raise RecoveryError("RESTORE_BACKUP_NOT_FOUND", MSG_BACKUP_NOT_FOUND, 404)
        if live_db.exists() and candidate.samefile(live_db):
            raise RecoveryError("RESTORE_BACKUP_IS_LIVE_DB", MSG_BACKUP_IS_LIVE, 422)
    except OSError as exc:
        raise RecoveryError("RESTORE_BACKUP_NOT_FOUND", MSG_BACKUP_NOT_FOUND, 404) from exc
    return candidate


def prepare_restore_keys(recovery_document: Any, passphrase: Any, *, cfg=None, packaged: bool | None = None,
                         explicit: dict | None = None) -> dict[str, Any]:
    """Schluessel fuer die Sicherung: aus der Wiederherstellungsdatei, sonst die
    dieser Installation. ``replace`` nennt die Ablagen, die neu anzulegen sind;
    weicht ein Schluessel ab und laesst sich nicht uebernehmen, wird abgelehnt."""
    cfg = cfg if cfg is not None else settings
    packaged = PACKAGED_BUILD if packaged is None else packaged
    explicit = EXPLICIT_KEYS_AT_IMPORT if explicit is None else explicit
    current = collect_key_material(cfg)
    if recovery_document is None or (isinstance(recovery_document, str) and not recovery_document.strip()):
        return {"material": current, "used_recovery_file": False, "replace": []}
    recovered = open_recovery_document(recovery_document, passphrase)
    if not recovered["tenant_master_kek"]:
        raise RecoveryError("RECOVERY_FILE_INVALID", MSG_FILE_INVALID)
    if bool(recovered["db_use_sqlcipher"]) != bool(current["db_use_sqlcipher"]):
        raise RecoveryError("RESTORE_ENCRYPTION_MODE_MISMATCH", MSG_MODE_MISMATCH, 409)
    stores = _store_paths(cfg)
    replace: list[str] = []
    if not hmac.compare_digest(recovered["tenant_master_kek"].encode("utf-8"),
                               current["tenant_master_kek"].encode("utf-8")):
        if "tenant_master_kek" not in stores or explicit.get("tenant_master_kek") \
                or not _is_fernet_key(recovered["tenant_master_kek"]):
            raise RecoveryError("RESTORE_KEYS_NOT_INSTALLABLE", MSG_KEYS_NOT_INSTALLABLE, 409)
        replace.append("tenant_master_kek")
    if recovered["db_use_sqlcipher"] and not hmac.compare_digest(
            recovered["db_key"].encode("utf-8"), str(current["db_key"]).encode("utf-8")):
        if "db_key" not in stores or not packaged or explicit.get("db_key") \
                or not db_key_format_ok(recovered["db_key"]):
            raise RecoveryError("RESTORE_KEYS_NOT_INSTALLABLE", MSG_KEYS_NOT_INSTALLABLE, 409)
        replace.append("db_key")
    material = {
        "db_use_sqlcipher": bool(recovered["db_use_sqlcipher"]),
        "db_key": recovered["db_key"] if recovered["db_use_sqlcipher"] else "",
        "tenant_master_kek": recovered["tenant_master_kek"],
        # Signaturschluessel der Quelle, sonst der dieser Installation (dann gilt
        # deren Pflicht zur Signaturpruefung unveraendert).
        "backup_hmac_key": recovered["backup_hmac_key"] or current["backup_hmac_key"],
    }
    return {"material": material, "used_recovery_file": True, "replace": replace}


def reset_pending_dir(live_db: Path) -> Path:
    """Leerer Vorbereitungsordner neben der Datenbank (eine fruehere, nicht
    eingespielte Vorbereitung wird verworfen -- zuerst ihre Marke)."""
    pending = live_db.parent / RESTORE_PENDING_DIR
    discard_pending(pending)
    pending.mkdir(parents=True, exist_ok=True)
    return pending


def discard_pending(pending: Path) -> bool:
    if not pending.exists():
        return False
    marker = pending / RESTORE_MARKER_FILE
    if marker.exists():
        marker.unlink()  # zuerst: ohne Marke wird nie eingespielt
    for entry in sorted(pending.rglob("*"), reverse=True):
        if entry.is_dir():
            entry.rmdir()
        else:
            entry.unlink()
    pending.rmdir()
    return True


def copy_erasure_ledger(live_db: Path, pending: Path) -> None:
    """PRIV-005: das Loeschjournal liegt neben der Datenbank; fuer die
    Wiederanwendung in ``restore_backup`` muss es neben der vorbereiteten Kopie liegen."""
    ledger = live_db.parent / ERASURE_LEDGER_FILENAME
    if ledger.is_file():
        shutil.copyfile(ledger, pending / ERASURE_LEDGER_FILENAME)


def verify_staged_database(staged_db: Path, material: dict[str, Any]) -> dict[str, Any]:
    """Die Master-KEK muss die Mandantenschluessel der Sicherung oeffnen --
    sonst waere die wiederhergestellte Datenbank lesbar, ihre geschuetzten
    Kundendaten aber nicht (genau der Befund K-05)."""
    from cryptography.fernet import Fernet

    conn = backup_engine._open_connection(  # noqa: SLF001 -- ein Schluesselpfad fuer Backup und Restore
        f"file:{staged_db.as_posix()}?mode=ro", uri=True, db_key=material.get("db_key") or None)
    try:
        has_tenants = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tenants'").fetchone() is not None
        rows = conn.execute(
            "SELECT id, encrypted_dek, kek_version FROM tenants WHERE encrypted_dek IS NOT NULL AND encrypted_dek != ''"
        ).fetchall() if has_tenants else []
    finally:
        conn.close()
    kek = str(material.get("tenant_master_kek") or "")
    checked = 0
    for _tenant_id, encrypted_dek, kek_version in rows:
        if kek_version == 3:
            raise RecoveryError("RESTORE_PROVIDER_WRAPPED", MSG_PROVIDER_WRAPPED, 409)
        try:
            Fernet(effective_tenant_master_kek(kek.encode("utf-8"))).decrypt(str(encrypted_dek).encode("utf-8"))
        except Exception as exc:  # noqa: BLE001 -- InvalidToken, leere/ungueltige KEK: passt nicht
            raise RecoveryError("RESTORE_KEK_MISMATCH", MSG_KEK_MISMATCH, 422) from exc
        checked += 1
    return {"tenant_keys_checked": checked}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def finish_staging(pending: Path, keys: dict[str, Any], *, backup_file: Path, requested_by: str | None,
                   requested_by_name: str | None, cfg=None, protector=None,
                   before_marker=None) -> dict[str, Any]:
    """Neue Schluesselablagen (DPAPI) und Exportstand in den Vorbereitungsordner,
    zuletzt die Marke. Erst die Marke macht die Vorbereitung gueltig.

    ``before_marker(marker)`` (Codex H-287): letzter Schreibzugriff auf die
    laufende Datenbank (Protokoll) -- unmittelbar VOR der Marke, denn ab der
    Marke sperrt ``database._restore_write_fence`` jeden Schreiber. Scheitert
    er, entsteht keine Marke (der Aufrufer verwirft die Vorbereitung)."""
    cfg = cfg if cfg is not None else settings
    material, replace = keys["material"], list(keys["replace"])
    files: dict[str, dict[str, str]] = {RESTORE_STAGED_DB: {"target": "database"}}
    if replace:
        protector = protector if protector is not None else WindowsDpapi()
        if not protector.available():
            raise RecoveryError("RESTORE_KEYS_NOT_INSTALLABLE", MSG_KEYS_NOT_INSTALLABLE, 409)
        stores = _store_paths(cfg)
        if "tenant_master_kek" in replace:
            name = stores["tenant_master_kek"].name
            (pending / name).write_bytes(
                KEK_STORE_MAGIC + protector.protect(material["tenant_master_kek"].encode("ascii"), KEK_STORE_ENTROPY))
            if not hmac.compare_digest(_read_kek_store(pending / name, protector).encode("ascii"),
                                       material["tenant_master_kek"].encode("ascii")):
                raise RecoveryError("RESTORE_STAGING_FAILED", MSG_STAGING_FAILED, 500)
            files[name] = {"target": "kek_store"}
        if "db_key" in replace:
            name = stores["db_key"].name
            (pending / name).write_bytes(
                DB_KEY_STORE_MAGIC + protector.protect(material["db_key"].encode("ascii"), DB_KEY_STORE_ENTROPY))
            if not hmac.compare_digest(_read_db_key_store(pending / name, protector).encode("ascii"),
                                       material["db_key"].encode("ascii")):
                raise RecoveryError("RESTORE_STAGING_FAILED", MSG_STAGING_FAILED, 500)
            files[name] = {"target": "db_key_store"}
    if keys["used_recovery_file"] and "tenant_master_kek" in _store_paths(cfg):
        # Der Admin hat eben bewiesen, dass er eine passende Wiederherstellungsdatei
        # samt Passphrase besitzt: Exportstand fuer die Schluessel NACH dem Einspielen.
        active = {**material, "backup_hmac_key": str(getattr(cfg, "backup_hmac_key", "") or "").strip()}
        salt = secrets.token_bytes(16)
        state = {
            "scheme": RECOVERY_STATUS_SCHEME, "exported_at": _now_iso(), "source": "restore",
            "contents": _contents(active), "fingerprint_salt": _b64(salt),
            "fingerprint": material_fingerprint(active, salt),
        }
        (pending / RECOVERY_STATUS_FILE).write_bytes(
            (json.dumps(state, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("ascii"))
        files[RECOVERY_STATUS_FILE] = {"target": "recovery_status"}
    for name, entry in files.items():
        entry["sha256"] = _sha256_file(pending / name)
    marker = {
        "scheme": RESTORE_MARKER_SCHEME,
        "staged_at": _now_iso(),
        "backup_file_name": backup_file.name,
        "backup_sha256": _sha256_file(backup_file),
        "requested_by": requested_by,
        "requested_by_name": requested_by_name,
        "used_recovery_file": bool(keys["used_recovery_file"]),
        "keys_replaced": replace,
        "files": files,
    }
    if before_marker is not None:
        before_marker(marker)
    _write_atomic(pending / RESTORE_MARKER_FILE,
                  (json.dumps(marker, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("ascii"))
    return marker


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


_PUBLIC_MARKER_KEYS = ("staged_at", "backup_file_name", "backup_sha256", "requested_by_name",
                       "used_recovery_file", "keys_replaced")
_PUBLIC_RESULT_KEYS = _PUBLIC_MARKER_KEYS + ("status", "reason", "at", "safety_copy")


def restore_status(cfg=None) -> dict[str, Any]:
    """Vorbereitete und zuletzt eingespielte Wiederherstellung (ohne Pfade/Schluessel)."""
    cfg = cfg if cfg is not None else settings
    db_file = restore_db_file(cfg) if restore_supported(cfg) else None
    if db_file is None:
        return {"supported": False, "pending": None, "last": None}
    marker = _read_json(db_file.parent / RESTORE_PENDING_DIR / RESTORE_MARKER_FILE)
    last = _read_json(db_file.parent / RESTORE_RESULT_FILE)
    return {
        "supported": True,
        "pending": {k: marker.get(k) for k in _PUBLIC_MARKER_KEYS} if marker else None,
        "last": {k: last.get(k) for k in _PUBLIC_RESULT_KEYS} if last else None,
    }


def cancel_pending_restore(cfg=None) -> bool:
    cfg = cfg if cfg is not None else settings
    db_file = restore_db_file(cfg) if restore_supported(cfg) else None
    if db_file is None:
        return False
    return discard_pending(db_file.parent / RESTORE_PENDING_DIR)


def pending_restore_audit(cfg=None) -> dict[str, Any] | None:
    """Ergebnis des letzten Einspielens, solange es noch nicht protokolliert ist."""
    cfg = cfg if cfg is not None else settings
    db_file = restore_db_file(cfg)
    last = _read_json(db_file.parent / RESTORE_RESULT_FILE) if db_file is not None else None
    return last if last and last.get("audit_pending") else None


def mark_restore_audited(cfg=None) -> None:
    cfg = cfg if cfg is not None else settings
    db_file = restore_db_file(cfg)
    if db_file is None:
        return
    path = db_file.parent / RESTORE_RESULT_FILE
    last = _read_json(path)
    if last and last.get("audit_pending"):
        last["audit_pending"] = False
        _write_atomic(path, (json.dumps(last, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("ascii"))
