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

Importkanten: nur ``config`` und ``services.erasure_restore`` (die
Wiederanwendung von Loeschungen nach einem Restore wird hier fuer
``services.maintenance`` durchgereicht; Architektur-Ratsche Fan-out).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import settings
from services.erasure_restore import reapply_erasures_after_restore  # noqa: F401 -- fuer services.maintenance

RECOVERY_FORMAT = "ares-recovery-key/1"
RECOVERY_FILE_SUFFIX = ".ares-recovery.json"
RECOVERY_STATUS_FILE = "recovery-key-status.json"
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
