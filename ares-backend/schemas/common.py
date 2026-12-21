from pydantic import BaseModel, ConfigDict
from typing import Optional


class BaseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class MessageResponse(BaseModel):
    message: str


class PaginatedResponse(BaseModel):
    total: int
    items: list


# MONEY-COLUMN-WIDTH-001: Betragsspalten sind BIGINT (SQLite INTEGER / Postgres
# bigint), also vorzeichenbehaftet 64 Bit. Ein Python-int ausserhalb dieses
# Bereichs ist auf keiner Plattform speicherbar und endete sonst als HTTP 500
# beim Schreiben; am API-Rand wird er mit 422 abgelehnt.
PERSISTABLE_INT_MAX = 2**63 - 1
PERSISTABLE_INT_MIN = -(2**63)


# ── H-219 C-G1-19 (SG1-G3): eine serverseitige Passwort-Policy fuer alle Setzpfade ──
# Benutzeranlage, Bootstrap, Einladung, Admin-Reset, Self-Service-Wechsel,
# Passwort-Reset und Kundenportal-Zugang pruefen ueber password_policy_violation --
# keine eigene Zahl mehr in einem Router oder Schema (test_h219_auth_guard_fail_closed).
# Bestehende Hashes bleiben gueltig; die Regel greift nur beim Setzen. Die
# Mindestlaenge 10 ist der bisher strengste, bereits ausgelieferte Wert
# (Benutzeranlage); Anhebung oder Pruefung gegen kompromittierte Passwoerter ist
# ein Owner-/Security-Entscheid (H-218/H-219). Hier (Schema-Blatt) statt in einem
# eigenen Modul, damit kein Setzpfad eine neue Abhaengigkeit braucht.
PASSWORD_MIN_CHARS = 10
# bcrypt verarbeitet hoechstens 72 Byte (UTF-8); laengere Eingaben wuerden beim
# Hashen einen ValueError (unbehandelter 500) ausloesen (SEC-006).
PASSWORD_MAX_BYTES = 72

PASSWORD_TOO_SHORT = "password_too_short"
PASSWORD_TOO_LONG = "password_too_long"

_MESSAGES = {
    PASSWORD_TOO_SHORT: f"Das Passwort muss mindestens {PASSWORD_MIN_CHARS} Zeichen lang sein.",
    PASSWORD_TOO_LONG: f"Das Passwort ist zu lang (höchstens {PASSWORD_MAX_BYTES} Byte).",
}


def password_policy_violation(value: str | None) -> tuple[str, str] | None:
    """``None`` wenn das Passwort gesetzt werden darf, sonst ``(code, Meldung)``.

    Zeichen werden als Unicode-Codepunkte gezaehlt, die Obergrenze in UTF-8-Byte
    (Mehrbyte-Zeichen zaehlen entsprechend mehrfach).
    """
    text = value or ""
    if len(text) < PASSWORD_MIN_CHARS:
        return PASSWORD_TOO_SHORT, _MESSAGES[PASSWORD_TOO_SHORT]
    if len(text.encode("utf-8")) > PASSWORD_MAX_BYTES:
        return PASSWORD_TOO_LONG, _MESSAGES[PASSWORD_TOO_LONG]
    return None
