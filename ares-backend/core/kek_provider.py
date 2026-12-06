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
* ``pkcs11`` / ``kmip`` / ``kms`` -- Backends des Instituts; in diesem Release
  nicht enthalten, der Start verweigert (config, ``KEK_PROVIDER_UNAVAILABLE``).

Ausfall: Jeder Fehler des Providers sperrt typisiert (HTTP 503); es gibt keinen
Rueckfall auf Klartext oder einen lokalen Ersatzschluessel (E13). Entpackte
Schluessel haelt dieses Modul nicht vor; der Lesecache des PII-Tresors gilt nur
innerhalb einer Transaktion.
"""
from __future__ import annotations

import base64
import os
import re
import threading
from dataclasses import dataclass
from typing import Protocol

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

    def current_version(self) -> str: ...

    def wrap(self, version: str, dek: bytes, aad: bytes) -> bytes: ...

    def unwrap(self, version: str, blob: bytes, aad: bytes) -> bytes: ...


class LocalKeyringProvider:
    """Software-Schluesselbund (nur Entwicklung/Test, siehe Modulkopf)."""

    provider_id = "local"

    def __init__(self, keyring: dict[str, bytes], current: str) -> None:
        if current not in keyring:
            raise KekProviderError(ReasonCode.KEK_LOCAL_KEYRING_INVALID,
                                   "Die aktuelle Schluesselversion fehlt im Schluesselbund.")
        self._keys = dict(keyring)
        self._current = current

    def current_version(self) -> str:
        return self._current

    def _aead(self, version: str):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = self._keys.get(version)
        if key is None:
            raise KekProviderError(ReasonCode.KEK_VERSION_UNKNOWN,
                                   f"Schluesselversion {version!r} ist im Schluesselbund nicht vorhanden.")
        return AESGCM(key)

    def wrap(self, version: str, dek: bytes, aad: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._aead(version).encrypt(nonce, dek, aad)

    def unwrap(self, version: str, blob: bytes, aad: bytes) -> bytes:
        from cryptography.exceptions import InvalidTag

        aead = self._aead(version)
        try:
            return aead.decrypt(blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], aad)
        except InvalidTag as exc:
            raise KekProviderError(ReasonCode.KEK_UNWRAP_REJECTED,
                                   "Der Schluesselumschlag passt nicht zu Kontext oder Version.") from exc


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


def wrap_key(provider: KekProvider, dek: bytes, ctx: KeyContext) -> str:
    version = provider.current_version()
    blob = provider.wrap(version, dek, ctx.aad(provider.provider_id, version))
    return f"{ENVELOPE_PREFIX}{provider.provider_id}.{version}.{_b64e(blob)}"


def unwrap_key(provider: KekProvider, envelope: str, ctx: KeyContext) -> bytes:
    provider_id, version, blob = parse_envelope(envelope)
    if provider_id != provider.provider_id:
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                               f"Der Schluessel ist beim Provider {provider_id!r} verpackt, "
                               f"konfiguriert ist {provider.provider_id!r}.")
    return provider.unwrap(version, blob, ctx.aad(provider_id, version))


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
    if kind != "local":
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                               f"Schluesselprovider {kind!r} ist in diesem Release nicht enthalten.")
    raw = str(getattr(cfg, "kek_local_keyring", "") or "")
    current = str(getattr(cfg, "kek_current_version", "") or "")
    key = (kind, raw, current)
    with _CACHE_LOCK:
        provider = _CACHE.get(key)
        if provider is None:
            try:
                keyring = parse_local_keyring(raw)
            except ValueError as exc:
                raise KekProviderError(ReasonCode.KEK_LOCAL_KEYRING_INVALID, str(exc)) from exc
            provider = LocalKeyringProvider(keyring, current)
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
