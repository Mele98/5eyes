"""H-226 B2 (ADR-016 E13, H-226 §8.1): Schluesselprovider fuer Daten-Schluessel.

Ein Daten-Schluessel (DEK, z. B. der Kundenschluessel des PII-Tresors) wird
nie im Klartext neben den Daten gespeichert, sobald ein Schluesselprovider
konfiguriert ist. Gespeichert wird ein Umschlag::

    akw1.<provider>.<schluesselversion>.<base64url(nonce || ciphertext)>

Die Zusatzdaten (AAD) binden Zweck, Subjekt (z. B. Kunden-ID), Provider und
Schluesselversion. Ein Umschlag, der einem anderen Kunden untergeschoben oder
auf eine andere Version umetikettiert wird, laesst sich nicht entpacken
(``KEK_UNWRAP_REJECTED``).

Provider:

* ``local`` -- Software-Schluesselbund (AES-256-GCM) fuer Entwicklung und Test.
  Die KEK ist exportierbar; in Produktion verweigert (``KEK_PROVIDER_NOT_APPROVED``,
  config).
* ``pkcs11`` -- HSM des Instituts ueber PKCS#11 (AES-256-GCM im Token, Schluessel
  je Version unter ``<label-praefix><version>``, nur nicht exportierbar und
  sensitiv zugelassen; H-226 B2b).
* ``kmip`` / ``kms`` -- in diesem Release nicht enthalten, der Start verweigert
  (config, ``KEK_PROVIDER_UNAVAILABLE``).

Identitaet (H-226 B2c, AC-50): Der PKCS#11-Provider prueft vor dem Laden den
SHA-256 der Bibliothek und vor jeder Operation die Seriennummer des Tokens
(feste Konfiguration). Im Serverprofil verwendet er nur Schluesselversionen, die
im Register ``kek_key_versions`` (Vier-Augen, AC-51) stehen und deren
Pruefumschlag er in diesem Prozess wieder geoeffnet hat
(``verify_check_envelope``); ein untergeschobenes HSM ohne den echten
Schluessel erhaelt so nie einen Klartext-Schluessel (``KEK_VERSION_UNVERIFIED``).

Ausfall: Jeder Fehler des Providers sperrt typisiert (HTTP 503); es gibt keinen
Rueckfall auf Klartext oder einen lokalen Ersatzschluessel (E13). Entpackte
Schluessel haelt dieses Modul nicht vor; der Lesecache des PII-Tresors gilt nur
innerhalb einer Transaktion.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from pathlib import Path
from dataclasses import dataclass
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config import parse_local_keyring, settings
from core.reason_codes import DomainError, ReasonCode

ENVELOPE_PREFIX = "akw1."
_TOKEN = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_NONCE_BYTES = 12


class KekProviderError(DomainError):
    """Schluesselprovider nicht nutzbar oder Umschlag abgewiesen -- fail-closed."""

    default_http_status = 503


@dataclass(frozen=True)
class KeyContext:
    """Bindung eines Daten-Schluessels: wofuer und fuer wen."""

    purpose: str
    subject_id: str

    def aad(self, provider_id: str, version: str) -> bytes:
        for part in (self.purpose, self.subject_id, provider_id, version):
            if not part or "|" in part:
                raise KekProviderError(ReasonCode.KEK_ENVELOPE_INVALID, "Unzulaessiger Schluesselkontext.")
        return f"ares-kek|v1|{self.purpose}|{self.subject_id}|{provider_id}|{version}".encode("utf-8")


class KekProvider(Protocol):
    provider_id: str
    identity: str
    requires_registration: bool
    verified_versions: set[str]

    def current_version(self) -> str: ...

    def wrap(self, version: str, dek: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, version: str, blob: bytes, aad: bytes) -> bytes: ...


class LocalKeyringProvider:
    """Software-Schluesselbund (nur Entwicklung/Test, siehe Modulkopf)."""

    provider_id = "local"
    identity = "local"
    # Exportierbarer Schluesselbund, in Produktion ohnehin verweigert.
    requires_registration = False

    def __init__(self, keyring: dict[str, bytes], current: str) -> None:
        if current not in keyring:
            raise KekProviderError(ReasonCode.KEK_LOCAL_KEYRING_INVALID,
                                   "Die aktuelle Schluesselversion fehlt im Schluesselbund.")
        self._keys = dict(keyring)
        self._current = current
        self.verified_versions: set[str] = set()

    def current_version(self) -> str:
        return self._current

    def _aead(self, version: str):
        key = self._keys.get(version)
        if key is None:
            raise KekProviderError(ReasonCode.KEK_VERSION_UNKNOWN,
                                   f"Schluesselversion {version!r} ist im Schluesselbund nicht vorhanden.")
        return AESGCM(key)

    def wrap(self, version: str, dek: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._aead(version).encrypt(nonce, dek, aad)

    def unwrap(self, version: str, blob: bytes, aad: bytes) -> bytes:
        aead = self._aead(version)
        try:
            return aead.decrypt(blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], aad)
        except InvalidTag as exc:
            raise KekProviderError(ReasonCode.KEK_UNWRAP_REJECTED,
                                   "Der Schluesselumschlag passt nicht zu Kontext oder Version.") from exc


class Pkcs11Provider:
    """HSM ueber PKCS#11 (H-226 B2b). AES-256-GCM laeuft im Token; der Schluessel
    verlaesst das HSM nie. Zugelassen sind nur Schluessel mit CKA_SENSITIVE=true
    und CKA_EXTRACTABLE=false (``KEK_KEY_EXPORTABLE``). Jede Sitzung ist kurz
    (oeffnen, anmelden, eine Operation, schliessen); Fehler des Tokens sperren
    typisiert (``KEK_PROVIDER_UNAVAILABLE``), ohne PIN oder Pfad in der Meldung."""

    provider_id = "pkcs11"
    requires_registration = True

    def __init__(self, library: str, token_label: str, pin: str, key_label_prefix: str, current: str, *,
                 token_serial: str, library_sha256: str) -> None:
        if not token_serial.strip() or not library_sha256.strip():
            raise KekProviderError(ReasonCode.KEK_PROVIDER_IDENTITY_MISMATCH,
                                   "Seriennummer des Tokens und Pruefsumme der Bibliothek sind Pflicht.")
        # Vor dem Laden: eine ausgetauschte Bibliothek fuehrt nie Code im Prozess aus.
        try:
            digest = hashlib.sha256(Path(library).read_bytes()).hexdigest()
        except OSError as exc:
            raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                                   "PKCS#11-Bibliothek ist nicht lesbar.") from exc
        if not hmac.compare_digest(digest, library_sha256.strip().lower()):
            raise KekProviderError(ReasonCode.KEK_PROVIDER_IDENTITY_MISMATCH,
                                   "Die PKCS#11-Bibliothek entspricht nicht der freigegebenen Pruefsumme.")
        try:
            import pkcs11
        except ImportError as exc:
            raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                                   "PKCS#11-Unterstuetzung ist in dieser Installation nicht vorhanden.") from exc
        self._p11 = pkcs11
        self._serial = token_serial.strip()
        self.identity = f"pkcs11:{self._serial}"
        self.verified_versions: set[str] = set()
        try:
            self._lib = pkcs11.lib(library)
        except Exception as exc:  # noqa: BLE001 -- jede Ladeursache sperrt gleich
            raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                                   "PKCS#11-Bibliothek konnte nicht geladen werden.") from exc
        self._token_label = token_label
        self._pin = pin
        self._prefix = key_label_prefix
        self._current = current
        self._lock = threading.Lock()

    def current_version(self) -> str:
        return self._current

    def _key(self, session, version: str):
        p11 = self._p11
        try:
            key = session.get_key(object_class=p11.ObjectClass.SECRET_KEY, key_type=p11.KeyType.AES,
                                  label=f"{self._prefix}{version}")
        except p11.exceptions.NoSuchKey as exc:
            raise KekProviderError(ReasonCode.KEK_VERSION_UNKNOWN,
                                   f"Schluesselversion {version!r} ist im HSM nicht vorhanden.") from exc
        except p11.exceptions.MultipleObjectsReturned as exc:
            raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                                   f"Schluesselversion {version!r} ist im HSM mehrdeutig.") from exc
        if not key[p11.Attribute.SENSITIVE] or key[p11.Attribute.EXTRACTABLE]:
            raise KekProviderError(ReasonCode.KEK_KEY_EXPORTABLE,
                                   f"Schluesselversion {version!r} ist exportierbar oder nicht sensitiv.")
        return key

    def _run(self, operation):
        p11 = self._p11
        with self._lock:
            try:
                token = self._lib.get_token(token_label=self._token_label)
                if token_serial_of(token) != self._serial:
                    raise KekProviderError(ReasonCode.KEK_PROVIDER_IDENTITY_MISMATCH,
                                           "Das Token traegt nicht die freigegebene Seriennummer.")
                with token.open(user_pin=self._pin) as session:
                    return operation(session)
            except KekProviderError:
                raise
            except p11.exceptions.PKCS11Error as exc:
                raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                                       f"HSM-Operation fehlgeschlagen ({type(exc).__name__}).") from exc

    def wrap(self, version: str, dek: bytes, aad: bytes) -> bytes:
        p11 = self._p11
        nonce = os.urandom(_NONCE_BYTES)

        def operation(session):
            sealed = self._key(session, version).encrypt(
                dek, mechanism=p11.Mechanism.AES_GCM, mechanism_param=p11.GCMParams(nonce, aad, 128))
            return nonce + bytes(sealed)

        return self._run(operation)

    def unwrap(self, version: str, blob: bytes, aad: bytes) -> bytes:
        p11 = self._p11
        rejected = (p11.exceptions.EncryptedDataInvalid, p11.exceptions.EncryptedDataLenRange,
                    p11.exceptions.DataInvalid, p11.exceptions.DataLenRange)

        def operation(session):
            key = self._key(session, version)
            try:
                return bytes(key.decrypt(blob[_NONCE_BYTES:], mechanism=p11.Mechanism.AES_GCM,
                                         mechanism_param=p11.GCMParams(blob[:_NONCE_BYTES], aad, 128)))
            except rejected as exc:
                raise KekProviderError(ReasonCode.KEK_UNWRAP_REJECTED,
                                       "Der Schluesselumschlag passt nicht zu Kontext oder Version.") from exc
            except p11.exceptions.PKCS11Error as exc:
                # Hersteller melden einen GCM-Tag-Fehler unterschiedlich (oft als
                # allgemeinen Funktionsfehler). Selbsttest mit demselben Schluessel:
                # funktioniert das Token, war der Umschlag falsch -- sonst Ausfall.
                if self._self_test(key):
                    raise KekProviderError(ReasonCode.KEK_UNWRAP_REJECTED,
                                           "Der Schluesselumschlag passt nicht zu Kontext oder Version.") from exc
                raise

        return self._run(operation)

    def _self_test(self, key) -> bool:
        p11 = self._p11
        sample, nonce, aad = os.urandom(32), os.urandom(_NONCE_BYTES), b"ares-kek|self-test"
        try:
            sealed = key.encrypt(sample, mechanism=p11.Mechanism.AES_GCM,
                                 mechanism_param=p11.GCMParams(nonce, aad, 128))
            opened = key.decrypt(bytes(sealed), mechanism=p11.Mechanism.AES_GCM,
                                 mechanism_param=p11.GCMParams(nonce, aad, 128))
        except p11.exceptions.PKCS11Error:
            return False
        return bytes(opened) == sample


def token_serial_of(token) -> str:
    """Seriennummer eines PKCS#11-Tokens als Text (Feld ist mit Leerzeichen aufgefuellt)."""
    serial = getattr(token, "serial", b"")
    if isinstance(serial, (bytes, bytearray)):
        serial = bytes(serial).decode("ascii", "replace")
    return str(serial).strip()


def is_wrapped(value: object) -> bool:
    return isinstance(value, str) and value.startswith(ENVELOPE_PREFIX)


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def parse_envelope(value: str) -> tuple[str, str, bytes]:
    """(provider, version, blob) eines Umschlags; sonst ``KEK_ENVELOPE_INVALID``."""
    parts = value.split(".") if is_wrapped(value) else []
    if len(parts) != 4 or not _TOKEN.fullmatch(parts[1]) or not _TOKEN.fullmatch(parts[2]):
        raise KekProviderError(ReasonCode.KEK_ENVELOPE_INVALID, "Der Schluesselumschlag ist beschaedigt.")
    try:
        blob = _b64d(parts[3])
    except (ValueError, TypeError) as exc:
        raise KekProviderError(ReasonCode.KEK_ENVELOPE_INVALID, "Der Schluesselumschlag ist beschaedigt.") from exc
    if len(blob) <= _NONCE_BYTES:
        raise KekProviderError(ReasonCode.KEK_ENVELOPE_INVALID, "Der Schluesselumschlag ist beschaedigt.")
    return parts[1], parts[2], blob


def _require_verified(provider: KekProvider, version: str) -> None:
    """AC-50: Im Serverprofil nur registrierte und in diesem Prozess gepruefte
    Versionen (siehe Modulkopf)."""
    if getattr(provider, "requires_registration", False) and server_profile_active() \
            and version not in getattr(provider, "verified_versions", ()):
        raise KekProviderError(ReasonCode.KEK_VERSION_UNVERIFIED,
                               f"Schluesselversion {version!r} ist nicht registriert oder noch nicht geprueft.")


def _wrap_with(provider: KekProvider, version: str, dek: bytes, ctx: KeyContext) -> str:
    blob = provider.wrap(version, dek, ctx.aad(provider.provider_id, version))
    return f"{ENVELOPE_PREFIX}{provider.provider_id}.{version}.{_b64e(blob)}"


def _unwrap_unchecked(provider: KekProvider, envelope: str, ctx: KeyContext) -> tuple[str, bytes]:
    provider_id, version, blob = parse_envelope(envelope)
    if provider_id != provider.provider_id:
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                               f"Der Schluessel ist beim Provider {provider_id!r} verpackt, "
                               f"konfiguriert ist {provider.provider_id!r}.")
    return version, provider.unwrap(version, blob, ctx.aad(provider_id, version))


def wrap_key(provider: KekProvider, dek: bytes, ctx: KeyContext) -> str:
    version = provider.current_version()
    _require_verified(provider, version)
    return _wrap_with(provider, version, dek, ctx)


def unwrap_key(provider: KekProvider, envelope: str, ctx: KeyContext) -> bytes:
    _require_verified(provider, parse_envelope(envelope)[1])
    return _unwrap_unchecked(provider, envelope, ctx)[1]


CHECK_PURPOSE = "kek_version_check"


def make_check_envelope(provider: KekProvider, version: str) -> tuple[str, str]:
    """Pruefumschlag fuer die Registrierung: (Umschlag, SHA-256 des Zufallswerts).
    Der Zufallswert selbst wird nirgends gespeichert."""
    sample = os.urandom(32)
    envelope = _wrap_with(provider, version, sample, KeyContext(CHECK_PURPOSE, version))
    return envelope, hashlib.sha256(sample).hexdigest()


def verify_check_envelope(provider: KekProvider, version: str, envelope: str, digest: str) -> None:
    """Der Provider muss den registrierten Pruefumschlag oeffnen und den Wert mit
    dem gespeicherten Hash liefern; erst dann gilt die Version als geprueft."""
    try:
        opened_version, sample = _unwrap_unchecked(provider, envelope, KeyContext(CHECK_PURPOSE, version))
    except KekProviderError as exc:
        if exc.reason_code != ReasonCode.KEK_UNWRAP_REJECTED:
            raise
        opened_version, sample = None, b""
    if opened_version != version or not hmac.compare_digest(hashlib.sha256(sample).hexdigest(), digest):
        raise KekProviderError(ReasonCode.KEK_PROVIDER_IDENTITY_MISMATCH,
                               f"Der Provider kann den Pruefumschlag der Version {version!r} nicht oeffnen.")
    provider.verified_versions.add(version)


def needs_rewrap(provider: KekProvider, value: str) -> bool:
    """True fuer Klartext (Altbestand) und fuer Umschlaege einer alten Version."""
    if not is_wrapped(value):
        return True
    provider_id, version, _ = parse_envelope(value)
    return provider_id != provider.provider_id or version != provider.current_version()


def rewrap_key(provider: KekProvider, value: str, ctx: KeyContext, *, plaintext_key: bytes | None = None) -> str:
    """Neuer Umschlag unter der aktuellen Version. Klartext-Altbestand wird ueber
    ``plaintext_key`` verpackt; ein Umschlag wird erst entpackt (AAD geprueft)."""
    dek = plaintext_key if not is_wrapped(value) else unwrap_key(provider, value, ctx)
    if dek is None:
        raise KekProviderError(ReasonCode.KEK_ENVELOPE_INVALID, "Klartext-Altbestand ohne Schluessel.")
    return wrap_key(provider, dek, ctx)


_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple, KekProvider] = {}


def configured_provider(cfg) -> KekProvider | None:
    """Provider aus der Konfiguration; ``None`` ohne Provider (Desktop-Standard).

    Die Konfiguration selbst prueft ``config`` beim Start (``_kek_problem``); hier
    wird nur noch gebaut. Nicht enthaltene Backends sperren typisiert."""
    kind = str(getattr(cfg, "kek_provider", "") or "")
    if not kind:
        return None
    if kind not in ("local", "pkcs11"):
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                               f"Schluesselprovider {kind!r} ist in diesem Release nicht enthalten.")
    current = str(getattr(cfg, "kek_current_version", "") or "")
    if kind == "local":
        raw = str(getattr(cfg, "kek_local_keyring", "") or "")
        key: tuple = (kind, raw, current)
    else:
        key = (kind, str(getattr(cfg, "kek_pkcs11_library", "") or ""),
               str(getattr(cfg, "kek_pkcs11_token_label", "") or ""),
               str(getattr(cfg, "kek_pkcs11_pin", "") or ""),
               str(getattr(cfg, "kek_pkcs11_key_label_prefix", "") or ""), current,
               str(getattr(cfg, "kek_pkcs11_token_serial", "") or ""),
               str(getattr(cfg, "kek_pkcs11_library_sha256", "") or ""))
    with _CACHE_LOCK:
        provider = _CACHE.get(key)
        if provider is None:
            if kind == "local":
                try:
                    keyring = parse_local_keyring(key[1])
                except ValueError as exc:
                    raise KekProviderError(ReasonCode.KEK_LOCAL_KEYRING_INVALID, str(exc)) from exc
                provider = LocalKeyringProvider(keyring, current)
            else:
                provider = Pkcs11Provider(*key[1:6], token_serial=key[6], library_sha256=key[7])
            _CACHE.clear()
            _CACHE[key] = provider
        return provider


def require_provider(cfg) -> KekProvider:
    provider = configured_provider(cfg)
    if provider is None:
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNDECIDED,
                               "Verpackter Schluessel, aber kein Schluesselprovider konfiguriert.")
    return provider


def current_provider() -> KekProvider | None:
    """Provider der laufenden Konfiguration (zur Aufrufzeit gelesen)."""
    return configured_provider(settings)


def require_current_provider() -> KekProvider:
    return require_provider(settings)


def server_profile_active() -> bool:
    return bool(getattr(settings, "server_profile", False))
