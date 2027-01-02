"""Schluesselring des Installationssiegels (core/install_seal.py) aus der
Konfiguration -- die eine Quelle der Master-KEK ist ``services.tenant_crypto``.

* aktueller Schluessel: ``settings.tenant_master_kek`` (wie die Mandanten-DEKs)
* ausgemusterte Schluessel: ``settings.tenant_master_kek_retired`` (Leerraum
  oder Komma getrennt), nur zum Pruefen alter Siegel nach einer KEK-Rotation

Ein ungueltiger ausgemusterter Eintrag ist ein Konfigurationsfehler und macht
den Ring unbrauchbar (fail-closed), nie wird er still uebergangen.
"""
from __future__ import annotations

import re
from functools import lru_cache

from config import settings
from core.install_seal import Keyring, SealKeyUnavailable, keyring
from services.tenant_crypto import TenantCryptoError, _configured_master_kek, _resolve_master_kek


def _retired_raw() -> tuple[str, ...]:
    raw = str(getattr(settings, "tenant_master_kek_retired", "") or "")
    return tuple(part for part in re.split(r"[\s,]+", raw) if part)


@lru_cache(maxsize=8)
def _ring(current: str, retired: tuple[str, ...]) -> Keyring:
    # Ableitung mit hohem Work-Factor (Passphrase-KEK): je Konfiguration einmal.
    try:
        current_kek = _resolve_master_kek(current) if current else None
        retired_keks = [_resolve_master_kek(r) for r in retired]
    except (TenantCryptoError, RuntimeError, ValueError) as exc:
        raise SealKeyUnavailable(str(exc)) from exc
    return keyring(current_kek, retired_keks)


def install_keyring() -> Keyring:
    """Ring der Installation; ``SealKeyUnavailable`` ohne aktuellen Schluessel."""
    current = _configured_master_kek()
    if not current:
        raise SealKeyUnavailable("Kein Installationsschlüssel (Master-KEK) konfiguriert")
    return _ring(current, _retired_raw())
