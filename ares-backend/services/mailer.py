"""E-Mail-Versand (E1, 2026-06-14) — stdlib-only (smtplib/email), keine Dependency.

Aktuell genutzt fuer Einladungs-/Onboarding-Mails. Dependency- und config-soft:
ist SMTP nicht aktiviert/konfiguriert, liefert `send_invite_email` False und der
Aufrufer faellt auf Link-Copy zurueck — NIE ein 500 wegen Mail-Problemen.

Kontrollrunde 2026-09-21 (Mailer-Audit)
----------------------------------------
Dieses Modul validierte `to_email` bisher gar nicht selbst -- es verliess
sich vollstaendig auf Pydantic-EmailStr in den Aufruf-Schemas. Ein Aufrufer
ohne EmailStr (gefunden: schemas/users.py::BootstrapAdminRequest.email war
als reiner `str` deklariert, anders als jedes Schwester-Feld) konnte damit
zwei echte Probleme auf `to_email` durchreichen:
1) Komma-separierte Adresse ("a@b.ch, angreifer@evil.com") -- smtplib.
   send_message() (ohne explizite to_addrs) leitet die Envelope-Empfaenger
   per email.utils.getaddresses() aus dem To-Header ab, der Komma-getrennte
   Adressen splittet: eine verdeckte Zweit-Zustellung (z.B. Passwort-Reset-
   Link) an eine vom Angreifer kontrollierte Adresse, ohne dass die
   sichtbare To-Adresse das verraet.
2) Rohes CR/LF in der Adresse -- EmailMessage.__setitem__ wirft dafuer ein
   ungefangenes ValueError, das die eigene "nie ein 500"-Zusicherung dieses
   Moduls bricht (bricht insbesondere den bewusst generischen Anti-
   Enumeration-Response von /auth/password-reset/request).
Fix: eine eigene, defensive Format-Pruefung HIER (nicht nur in den
aufrufenden Schemas) -- schliesst die Luecke unabhaengig davon, ob ein
kuenftiger Aufrufer EmailStr korrekt verwendet.
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage

from config import settings

logger = logging.getLogger(__name__)

# Nur EIN einzelnes, syntaktisch plausibles Adress-Token -- kein Komma/
# Semikolon (Envelope-Multi-Recipient-Injection), kein Whitespace/CR/LF
# (Header-Injection). Bewusst kein vollstaendiger RFC-5322-Parser (der
# selbst wieder eine eigene Fehlerklasse waere) -- nur die Zeichen
# ausschliessen, die smtplib/email als Trenner bzw. Header-Grenze lesen.
_SINGLE_SAFE_EMAIL_RE = re.compile(r"^[^\s,;\r\n]+@[^\s,;\r\n]+\.[^\s,;\r\n]+$")


def _is_safe_single_recipient(to_email: str) -> bool:
    return bool(_SINGLE_SAFE_EMAIL_RE.match(to_email))


def mail_configured() -> bool:
    """True, wenn SMTP eingeschaltet UND minimal konfiguriert ist."""
    return bool(
        getattr(settings, "smtp_enabled", False)
        and str(getattr(settings, "smtp_host", "")).strip()
        and str(getattr(settings, "smtp_from", "")).strip()
    )


MISSING_SENDER_MESSAGE = (
    "E-Mail nicht versendet: SMTP_FROM fehlt. Es gibt keinen eingebauten "
    "Absender; die freigegebene Absenderadresse (Owner-Wert) als SMTP_FROM "
    "konfigurieren. Bis dahin faellt der Aufrufer auf Link-Copy zurueck."
)


def _sender_missing() -> bool:
    """SMTP ist eingeschaltet und hat einen Host, aber keinen Absender."""
    return bool(
        getattr(settings, "smtp_enabled", False)
        and str(getattr(settings, "smtp_host", "")).strip()
        and not str(getattr(settings, "smtp_from", "") or "").strip()
    )


def _not_configured() -> bool:
    """True = nicht senden. Ein fehlender Absender wird laut gemeldet
    (fail-closed mit klarer Meldung statt eines erfundenen Absenders)."""
    if _sender_missing():
        logger.error(MISSING_SENDER_MESSAGE)
        return True
    return not mail_configured()


def _send(msg: EmailMessage) -> bool:
    host = str(settings.smtp_host).strip()
    port = int(getattr(settings, "smtp_port", 587) or 587)
    timeout = int(getattr(settings, "smtp_timeout_seconds", 10) or 10)
    user = str(getattr(settings, "smtp_user", "") or "")
    password = str(getattr(settings, "smtp_password", "") or "")
    use_tls = bool(getattr(settings, "smtp_use_tls", True))
    try:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            if use_tls:
                server.starttls(context=ssl.create_default_context())
            if user:
                server.login(user, password)
            server.send_message(msg)
        return True
    except Exception as exc:  # pragma: no cover - Netzwerk/Server-spezifisch
        logger.warning("E-Mail-Versand fehlgeschlagen (Fallback Link-Copy): %s", exc)
        return False


def _build_invite_message(to_email: str, full_name: str, invite_link: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Ihr Zugang zu Ares — Konto aktivieren"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    greeting = (full_name or "").strip() or "willkommen"
    text = (
        f"Hallo {greeting},\n\n"
        "Sie wurden zu Ares eingeladen. Bitte aktivieren Sie Ihr Konto ueber den "
        "folgenden Link und setzen Sie Ihr Passwort. Danach richten Sie die "
        "Zwei-Faktor-Authentifizierung ein.\n\n"
        f"{invite_link}\n\n"
        "Der Link ist 7 Tage gueltig und nur einmal verwendbar.\n\n"
        "Falls Sie diese Einladung nicht erwartet haben, ignorieren Sie diese "
        "E-Mail.\n\n"
        "— Ares"
    )
    msg.set_content(text)
    return msg


def _build_client_activation_message(to_email: str, full_name: str, link: str, ttl_hours: int) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Ihr Kundenportal bei Ares — Zugang aktivieren"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    greeting = (full_name or "").strip() or "Guten Tag"
    msg.set_content(
        f"Guten Tag {greeting},\n\n"
        "für Sie wurde ein Zugang zum Kundenportal eingerichtet. Bitte aktivieren Sie "
        "ihn über den folgenden Link und setzen Sie dabei Ihr persönliches Passwort. "
        "Nur Sie kennen dieses Passwort – auch Ihre Beratungsperson nicht.\n\n"
        f"{link}\n\n"
        f"Der Link ist {ttl_hours} Stunden gültig und nur einmal verwendbar. Geben Sie ihn "
        "nicht weiter.\n\n"
        "Falls Sie diesen Zugang nicht erwartet haben, ignorieren Sie diese E-Mail.\n\n"
        "— Ares"
    )
    return msg


def send_client_activation_email(to_email: str | None, full_name: str, link: str, ttl_hours: int) -> bool:
    """K-27: Aktivierungslink des Kundenportals direkt an die Kundin oder den
    Kunden. True nur bei tatsaechlichem Versand (sonst zeigt der Aufrufer den Link)."""
    if _not_configured():
        return False
    to_email = (to_email or "").strip()
    if not to_email or not _is_safe_single_recipient(to_email):
        return False
    return _send(_build_client_activation_message(to_email, full_name, link, ttl_hours))


def send_invite_email(to_email: str | None, full_name: str, invite_link: str) -> bool:
    """Versendet die Einladung. Liefert True nur bei tatsaechlichem Versand,
    sonst False (nicht konfiguriert, keine Adresse, oder Versandfehler) —
    der Aufrufer zeigt dann den Link zum manuellen Versenden."""
    if _not_configured():
        return False
    to_email = (to_email or "").strip()
    if not to_email or not _is_safe_single_recipient(to_email):
        return False
    return _send(_build_invite_message(to_email, full_name, invite_link))


def _build_compromise_notice_message(to_email: str, full_name: str, since: str, admin_name: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Ares — Ihr Freigabekonto wurde als kompromittiert gemeldet"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    greeting = (full_name or "").strip() or "Guten Tag"
    msg.set_content(
        f"Hallo {greeting},\n\n"
        f"{admin_name or 'Ein Administrator'} hat Ihr Ares-Konto als kompromittiert gemeldet "
        f"(wirksam ab {since}). Das Konto ist gesperrt; Ihre Freigaben ab diesem Zeitpunkt "
        "gelten nicht mehr.\n\n"
        "Wenn Sie das nicht nachvollziehen koennen, wenden Sie sich bitte direkt an die Firma.\n\n"
        "— Ares"
    )
    return msg


def send_compromise_notice_email(to_email: str | None, full_name: str, since: str, admin_name: str) -> bool:
    """C-890-01 N-897-16: Benachrichtigung der betroffenen Person, wenn SMTP
    konfiguriert ist. True nur bei tatsaechlichem Versand."""
    if _not_configured():
        return False
    to_email = (to_email or "").strip()
    if not to_email or not _is_safe_single_recipient(to_email):
        return False
    return _send(_build_compromise_notice_message(to_email, full_name, since, admin_name))


def _build_password_reset_message(to_email: str, full_name: str, reset_link: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = "Ares — Passwort zuruecksetzen"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    greeting = (full_name or "").strip() or "Hallo"
    text = (
        f"Hallo {greeting},\n\n"
        "Es wurde ein Zuruecksetzen Ihres Ares-Passworts angefordert. Setzen Sie "
        "Ihr neues Passwort ueber den folgenden Link:\n\n"
        f"{reset_link}\n\n"
        "Der Link ist 2 Stunden gueltig und nur einmal verwendbar.\n\n"
        "Falls Sie das nicht angefordert haben, ignorieren Sie diese E-Mail — Ihr "
        "Passwort bleibt unveraendert.\n\n"
        "— Ares"
    )
    msg.set_content(text)
    return msg


def send_password_reset_email(to_email: str | None, full_name: str, reset_link: str) -> bool:
    """Versendet die Passwort-Reset-Mail. True nur bei tatsaechlichem Versand
    (sonst False — der Aufrufer gibt aus Sicherheitsgruenden trotzdem eine
    generische Erfolgsmeldung zurueck, um Konto-Enumeration zu verhindern)."""
    if _not_configured():
        return False
    to_email = (to_email or "").strip()
    if not to_email or not _is_safe_single_recipient(to_email):
        return False
    return _send(_build_password_reset_message(to_email, full_name, reset_link))
