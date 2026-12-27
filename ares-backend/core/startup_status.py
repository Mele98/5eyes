"""S4b (H-208 / C-H207-06): typisierter Startstatus fuer die Desktop-Shell.

Stdlib-Blatt. Die Shell (ares-desktop/main.js) erzeugt pro Backend-Start eine
private, zufaellige Statusdatei und eine nicht erratbare Korrelations-ID und
uebergibt nur Pfad und ID (``STARTUP_STATUS_FILE``,
``STARTUP_CORRELATION_ID``). Bricht der Start ab, schreibt das Backend genau
dieses begrenzte JSON (``config.write_startup_failure_status``) -- ohne
Datenbankpfade, Schluessel, Benutzernamen oder Tracebacks. Die Shell prueft
Datei, Schema, Korrelation und Grund gegen dieselbe Liste
(``STARTUP_REASONS``; Test sichert den Gleichlauf mit main.js).
"""
from __future__ import annotations

import json
from typing import Any

STARTUP_STATUS_SCHEMA = "ares-startup-status/1"
STARTUP_STATUS_KEYS = ("correlation_id", "message_key", "reason_code", "retryable", "schema")
MAX_STARTUP_STATUS_BYTES = 1024
CORRELATION_ID_LENGTH = 32
FALLBACK_STARTUP_REASON = "BACKEND_STARTUP_FAILED"
_HEX = frozenset("0123456789abcdef")

# reason_code -> (message_key, retryable). Die deutschen Texte stehen in der
# Shell (describeBackendExit), die nur diese Codes kennt.
STARTUP_REASONS: dict[str, tuple[str, bool]] = {
    "PACKAGED_DB_KEY_STORE_MISSING_FOR_EXISTING_DB": ("db_key_store_missing_existing_db", False),
    "PACKAGED_DB_KEY_STORE_UNREADABLE": ("db_key_store_unreadable", False),
    "PACKAGED_DB_KEY_CONFLICT": ("db_key_conflict", False),
    "PACKAGED_DB_ENCRYPTION_UNAVAILABLE": ("db_encryption_unavailable", False),
    "PACKAGED_DB_KEY_LOCATION_MISSING": ("db_key_location_missing", False),
    "PACKAGED_DB_KEY_INVALID": ("db_key_invalid", False),
    "PACKAGED_DB_KEY_STORE_CREATE_FAILED": ("db_key_store_create_failed", True),
    "PACKAGED_DB_UNENCRYPTED_REFUSED": ("db_unencrypted_refused", False),
    "PACKAGED_SECRET_KEY_UNAVAILABLE": ("secret_key_unavailable", False),
    "PACKAGED_SECRET_KEY_STORE_CREATE_FAILED": ("secret_key_store_create_failed", True),
    "TENANT_KEK_UNAVAILABLE": ("tenant_kek_unavailable", False),
    "DEPLOYMENT_MODE_INVALID": ("deployment_mode_invalid", False),
    "AUTHENTICATION_GUARD_UNAVAILABLE": ("auth_guard_unavailable", True),
    "PRE_MIGRATION_BACKUP_FAILED": ("pre_migration_backup_failed", True),
    "BACKEND_STARTUP_FAILED": ("backend_startup_failed", True),
}


def correlation_id_ok(value: Any) -> bool:
    return isinstance(value, str) and len(value) == CORRELATION_ID_LENGTH and set(value) <= _HEX


def startup_reason_for(exc: BaseException) -> str:
    """Grund eines Startabbruchs: der an der Ausnahme getragene Code
    (``startup_reason_code``), sonst der generische Grund."""
    code = getattr(exc, "startup_reason_code", None)
    return code if isinstance(code, str) and code in STARTUP_REASONS else FALLBACK_STARTUP_REASON


def build_startup_status(correlation_id: Any, reason_code: Any) -> dict[str, Any] | None:
    """Geschlossenes Statusobjekt oder ``None`` bei ungueltiger Korrelation."""
    if not correlation_id_ok(correlation_id):
        return None
    code = reason_code if isinstance(reason_code, str) and reason_code in STARTUP_REASONS else FALLBACK_STARTUP_REASON
    message_key, retryable = STARTUP_REASONS[code]
    return {
        "schema": STARTUP_STATUS_SCHEMA,
        "correlation_id": correlation_id,
        "reason_code": code,
        "message_key": message_key,
        "retryable": retryable,
    }


def encode_startup_status(status: dict[str, Any]) -> bytes:
    data = json.dumps(status, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(data) > MAX_STARTUP_STATUS_BYTES:
        raise ValueError("Startstatus zu gross")
    return data


__all__ = [
    "CORRELATION_ID_LENGTH",
    "FALLBACK_STARTUP_REASON",
    "MAX_STARTUP_STATUS_BYTES",
    "STARTUP_REASONS",
    "STARTUP_STATUS_KEYS",
    "STARTUP_STATUS_SCHEMA",
    "build_startup_status",
    "correlation_id_ok",
    "encode_startup_status",
    "startup_reason_for",
]
