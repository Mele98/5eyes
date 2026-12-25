"""H-226 B7 (ADR-016 E7): Zustellung von Ereignissen an Systeme des Instituts.

Ereignisse entstehen in ``services.audit`` (Outbox, gleiche Transaktion wie die
Wirkung). Dieser Dienst plant und stellt sie im Worker zu:

* **Inhalt (AC-18):** ``{"id", "type", "timestamp", "data": {"object_type",
  "object_id", "audit_hash"}}`` -- nur opake Referenzen; Details holt der
  Empfaenger ueber die autorisierte API (``/api/v1``).
* **Signatur (AC-17):** Standard-Webhooks, asymmetrisch ``v1a`` (Ed25519) ueber
  ``{webhook-id}.{webhook-timestamp}.{body}``; oeffentliche Schluessel und das
  Toleranzfenster unter ``GET /api/v1/events/signing-keys``. Bilaterales HMAC ist
  nicht freigegeben.
* **Ziel (AC-16):** nur ``https`` auf Port 443, Host aus der Allowlist des
  Instituts, keine Zugangsdaten in der URL, keine Weiterleitungen. Der Name wird
  aufgeloest; jede Adresse muss oeffentlich routbar sein, sonst Abbruch. Die
  Verbindung geht an die geprueften Adresse (kein zweites Aufloesen, kein
  DNS-Rebinding), TLS prueft Zertifikat und Hostnamen.
* **Zustellung (AC-48):** Zeitlimit, Wiederholungen nach dem Plan des Instituts
  mit Jitter, danach Dead-Letter; ein Ziel wird nach N Fehlschlaegen in Folge
  abgeschaltet. Jeder Versuch steht unveraenderlich im Zustell-Audit (AC-47).
"""
from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import random
import socket
import ssl
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy.orm import Session

from config import assert_restore_writes_allowed, parse_event_allowlist, parse_event_retry_schedule, settings
from core.reason_codes import DomainError, ReasonCode
from database import check_worker_fence, system_session
from models.integration import EventDelivery, EventDeliveryAttempt, EventOutbox, EventSubscription
from models.machine_auth import MachineClient
from services import dual_control
from services.audit import EVENT_TYPES

SIGNATURE_SCHEME = "standard-webhooks-v1a"
_BATCH = 100
_USER_AGENT = "Ares-Webhooks/1"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# --- Signatur -------------------------------------------------------------------

def _private_key() -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(settings.events_signing_key.encode("utf-8"), password=None)
    except (ValueError, TypeError) as exc:
        raise DomainError(ReasonCode.WEBHOOK_SIGNATURE_MODE_UNAPPROVED,
                          "Signaturschluessel der Ereigniszustellung ist nicht lesbar.", http_status=503) from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise DomainError(ReasonCode.WEBHOOK_SIGNATURE_MODE_UNAPPROVED,
                          "Signaturschluessel ist kein Ed25519-Schluessel.", http_status=503)
    return key


def public_key_text(private_key: Ed25519PrivateKey | None = None) -> str:
    raw = (private_key or _private_key()).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return "whpk_" + base64.b64encode(raw).decode("ascii")


def signing_keys() -> dict:
    return {"signature_scheme": SIGNATURE_SCHEME, "tolerance_seconds": int(settings.events_replay_tolerance_seconds),
            "keys": [{"kid": settings.events_signing_kid, "alg": "Ed25519", "public_key": public_key_text()}]}


def sign(event_id: str, timestamp: int, body: bytes, private_key: Ed25519PrivateKey | None = None) -> str:
    content = f"{event_id}.{timestamp}.".encode("utf-8") + body
    return "v1a," + base64.b64encode((private_key or _private_key()).sign(content)).decode("ascii")


def verify(public_key: str, headers: dict, body: bytes, *, tolerance_seconds: int, now: int | None = None) -> bool:
    """Referenz fuer Empfaenger: Signatur, Zeitfenster. Den Replay-Speicher
    (gesehene ``webhook-id``) fuehrt der Empfaenger."""
    try:
        event_id, timestamp = headers["webhook-id"], int(headers["webhook-timestamp"])
        raw_key = base64.b64decode(public_key.removeprefix("whpk_"), validate=True)
        key = Ed25519PublicKey.from_public_bytes(raw_key)
    except (KeyError, ValueError, TypeError):
        return False
    current = int(time.time()) if now is None else now
    if abs(current - timestamp) > tolerance_seconds:
        return False
    content = f"{event_id}.{timestamp}.".encode("utf-8") + body
    for candidate in str(headers.get("webhook-signature", "")).split():
        version, _, value = candidate.partition(",")
        if version != "v1a":
            continue
        try:
            key.verify(base64.b64decode(value, validate=True), content)
            return True
        except Exception:  # noqa: BLE001 -- jede ungueltige Signatur gilt als ungueltig
            continue
    return False


def event_body(row: EventOutbox) -> bytes:
    payload = {"id": row.id, "type": row.event_type, "timestamp": row.created_at,
               "data": {"object_type": row.object_type, "object_id": row.object_id, "audit_hash": row.audit_hash}}
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


# --- Ziel -----------------------------------------------------------------------

@dataclass(frozen=True)
class Target:
    host: str
    path: str
    address: str


def check_target_url(url: str) -> tuple[str, str]:
    """Struktur und Allowlist (ohne Aufloesung). Rueckgabe: (Host, Pfad)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise DomainError(ReasonCode.WEBHOOK_TARGET_NOT_ALLOWED, "Zieladresse ist ungueltig.",
                          http_status=422) from exc
    host = (parts.hostname or "").lower().rstrip(".")
    if (parts.scheme != "https" or parts.username or parts.password or parts.fragment
            or port not in (None, 443) or host not in parse_event_allowlist(settings.events_target_allowlist)):
        raise DomainError(ReasonCode.WEBHOOK_TARGET_NOT_ALLOWED,
                          "Zieladresse ist nicht freigegeben (https, Port 443, Host in events.target_allowlist).",
                          http_status=422)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return host, path


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


def resolve_target(url: str, resolver: Callable = socket.getaddrinfo) -> Target:
    host, path = check_target_url(url)
    try:
        infos = resolver(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise DomainError(ReasonCode.WEBHOOK_TARGET_NOT_ALLOWED, "Ziel nicht aufloesbar.", http_status=422) from exc
    addresses = sorted({info[4][0] for info in infos})
    if not addresses or not all(_public(address) for address in addresses):
        raise DomainError(ReasonCode.WEBHOOK_TARGET_NOT_ALLOWED,
                          "Ziel loest auf eine nicht oeffentliche Adresse auf.", http_status=422)
    return Target(host=host, path=path, address=addresses[0])


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Verbindet an die geprueften Adresse; TLS prueft Zertifikat und Hostnamen."""

    def __init__(self, target: Target, timeout: float) -> None:
        super().__init__(target.host, 443, timeout=timeout, context=ssl.create_default_context())
        self._address = target.address

    def connect(self) -> None:  # noqa: D401
        sock = socket.create_connection((self._address, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def send_https(target: Target, headers: dict, body: bytes, timeout: float) -> int:
    connection = _PinnedHTTPSConnection(target, timeout)
    try:
        connection.request("POST", target.path, body=body, headers=headers)
        response = connection.getresponse()
        response.read(4096)
        return int(response.status)
    finally:
        connection.close()


# --- Abonnements (Vier-Augen, C-H270-01) -----------------------------------------
# Anlegen und Wieder-Aktivieren eines Webhook-Ziels sind Vier-Augen-Entscheide
# zweier angemeldeter Personen (services/dual_control): Person A stellt den
# Antrag, Person B gibt ihn in einer eigenen Anfrage frei; erst dann entsteht
# bzw. wirkt das Abonnement. Abschalten bleibt sofort moeglich (sichere
# Richtung); eine automatische Abschaltung (AC-48) wird nur per neuem
# Vier-Augen-Entscheid wieder aufgehoben.

def _prepare_subscription(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    if set(params) - {"source_client_id", "target_url", "event_types"}:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: source_client_id, target_url, event_types.",
                          http_status=422)
    source_client_id = str(params.get("source_client_id") or "").strip()
    target_url = str(params.get("target_url") or "").strip()
    event_types = params.get("event_types")
    check_target_url(target_url)
    types = sorted({str(t) for t in event_types}) if isinstance(event_types, list) else []
    if not types or set(types) - set(EVENT_TYPES.values()):
        raise DomainError(ReasonCode.API_BODY_INVALID, "Unbekannter Ereignistyp.", http_status=422)
    if db.query(MachineClient).filter(MachineClient.client_id == source_client_id,
                                      MachineClient.tenant_id == tenant_id).one_or_none() is None:
        raise DomainError(ReasonCode.MACHINE_CLIENT_UNKNOWN, "Integrationsclient im Mandanten unbekannt.",
                          http_status=404)
    return f"{source_client_id}|{target_url}", {"source_client_id": source_client_id, "target_url": target_url,
                                                "event_types": types}


def _execute_subscription(db: Session, request, params: dict) -> dict:
    now = _iso_now()
    row = EventSubscription(id=str(uuid.uuid4()), tenant_id=request.tenant_id,
                            source_client_id=params["source_client_id"], target_url=params["target_url"],
                            event_types=json.dumps(params["event_types"]), status="active", consecutive_failures=0,
                            requested_by=request.requested_by_user_id, approved_by=request.decided_by_user_id,
                            created_at=now, updated_at=now)
    db.add(row)
    db.flush()
    return {"subscription_id": row.id, "status": row.status}


def create_subscription(db: Session, current_user, *, source_client_id: str, target_url: str,
                        event_types) -> "dual_control.DualControlRequest":
    """Antrag auf ein neues Webhook-Ziel durch die angemeldete Person
    ``current_user`` (Person A). Wirksam erst nach ``approve_request`` einer
    anderen angemeldeten Person (dual_control). Committet nicht."""
    return dual_control.create_request(db, current_user, "webhook_subscribe", {
        "source_client_id": source_client_id, "target_url": target_url, "event_types": list(event_types)})


def _prepare_reactivation(db: Session, tenant_id: str, params: dict) -> tuple[str, dict]:
    subscription_id = str(params.get("subscription_id") or "").strip()
    if set(params) - {"subscription_id"} or not subscription_id:
        raise DomainError(ReasonCode.API_BODY_INVALID, "Erwartet: subscription_id.", http_status=422)
    row = db.query(EventSubscription).filter(EventSubscription.id == subscription_id,
                                             EventSubscription.tenant_id == tenant_id).one_or_none()
    if row is None:
        raise DomainError(ReasonCode.API_OBJECT_NOT_FOUND, "Abonnement im Mandanten unbekannt.", http_status=404)
    if row.status != "disabled":
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED, "Nur ein abgeschaltetes Abonnement kann wieder "
                          "aktiviert werden.", http_status=409)
    check_target_url(row.target_url)
    # Bindung an den Stand: aendert sich das Abonnement bis zur Freigabe, sperrt sie.
    return f"{row.id}|{row.target_url}|{row.event_types}|{row.disabled_reason}|{row.updated_at}", {
        "subscription_id": row.id}


def _execute_reactivation(db: Session, request, params: dict) -> dict:
    row = db.query(EventSubscription).filter(EventSubscription.id == params["subscription_id"],
                                             EventSubscription.tenant_id == request.tenant_id).one()
    row.status, row.disabled_reason, row.consecutive_failures = "active", None, 0
    row.updated_at = _iso_now()
    db.flush()
    return {"subscription_id": row.id, "status": row.status}


dual_control.register_action(dual_control.ActionSpec(
    name="webhook_subscribe",
    prepare=_prepare_subscription, execute=_execute_subscription))
dual_control.register_action(dual_control.ActionSpec(
    name="webhook_reactivate",
    prepare=_prepare_reactivation, execute=_execute_reactivation))


def set_subscription_status(db: Session, row: EventSubscription, status: str, reason: str | None = None) -> None:
    """Nur Abschalten (Betreiber oder automatisch); Wieder-Aktivieren ist der
    Vier-Augen-Entscheid ``webhook_reactivate``."""
    if status != "disabled":
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_APPROVED, "Wieder-Aktivieren nur per Vier-Augen-Entscheid "
                          "(webhook_reactivate).", http_status=409)
    row.status = status
    row.disabled_reason = reason
    row.updated_at = _iso_now()
    db.flush()


# --- Planung und Zustellung (Worker) --------------------------------------------

def plan_deliveries(db: Session, *, now: int | None = None) -> int:
    """Je aktivem Abonnement: Ereignisse seines Mandanten und seiner Typen ab
    Anlage des Abonnements, die noch keine Zustellung haben."""
    current = int(time.time()) if now is None else now
    created = 0
    for subscription in db.query(EventSubscription).filter(EventSubscription.status == "active").all():
        types = json.loads(subscription.event_types)
        delivered = db.query(EventDelivery.event_id).filter(EventDelivery.subscription_id == subscription.id)
        events = db.query(EventOutbox).filter(
            EventOutbox.tenant_id == subscription.tenant_id, EventOutbox.event_type.in_(types),
            EventOutbox.created_at >= subscription.created_at, ~EventOutbox.id.in_(delivered),
        ).order_by(EventOutbox.created_at, EventOutbox.id).limit(_BATCH).all()
        for event in events:
            db.add(EventDelivery(id=str(uuid.uuid4()), tenant_id=subscription.tenant_id, event_id=event.id,
                                 subscription_id=subscription.id, status="pending", attempts=0,
                                 next_attempt_at=current, created_at=_iso_now()))
            created += 1
    db.flush()
    return created


def _retry_delay(attempts: int, schedule: tuple[int, ...]) -> int:
    base = schedule[min(attempts, len(schedule)) - 1]
    return max(1, int(base * random.uniform(0.8, 1.2)))


def _record(db: Session, delivery: EventDelivery, host: str, outcome: str, status_code: int | None,
            error_class: str | None) -> None:
    db.add(EventDeliveryAttempt(id=str(uuid.uuid4()), tenant_id=delivery.tenant_id, delivery_id=delivery.id,
                                event_id=delivery.event_id, attempt_no=delivery.attempts, target_host=host,
                                status_code=status_code, outcome=outcome, error_class=error_class,
                                attempted_at=_iso_now()))


def deliver_one(db: Session, delivery: EventDelivery, *, now: int, sender: Callable = send_https,
                resolver: Callable = socket.getaddrinfo) -> str:
    subscription = db.get(EventSubscription, delivery.subscription_id)
    event = db.get(EventOutbox, delivery.event_id)
    schedule = parse_event_retry_schedule(settings.events_retry_schedule_seconds)
    delivery.attempts += 1
    if subscription is None or event is None or subscription.status != "active":
        delivery.status = "dead"
        _record(db, delivery, "-", "refused", None, "subscription_inactive")
        return "dead"
    try:
        target = resolve_target(subscription.target_url, resolver)
    except DomainError:
        delivery.status = "dead"
        _record(db, delivery, urlsplit(subscription.target_url).hostname or "-", "refused", None, "target_refused")
        set_subscription_status(db, subscription, "disabled", "target_refused")
        return "dead"
    check_worker_fence(db)  # H-226 B8: nie senden, wenn die Worker-Lease verloren ist
    body = event_body(event)
    timestamp = int(time.time())
    headers = {"content-type": "application/json", "user-agent": _USER_AGENT, "webhook-id": event.id,
               "webhook-timestamp": str(timestamp), "webhook-signature": sign(event.id, timestamp, body)}
    status_code, error_class = None, None
    try:
        status_code = sender(target, headers, body, float(settings.events_delivery_timeout_seconds))
    except socket.timeout:
        error_class = "timeout"
    except ssl.SSLError:
        error_class = "tls"
    except OSError:
        error_class = "connection"
    except http.client.HTTPException:
        error_class = "protocol"
    except Exception:  # noqa: BLE001 -- nie den Durchlauf abbrechen; zaehlt als Fehlschlag
        error_class = "unexpected"
    # C-H272-01: nach der externen Wirkung erneut pruefen. Ging die Lease
    # waehrend des Netzaufrufs verloren, wird nichts festgeschrieben; der neue
    # Worker sendet dasselbe Ereignis mit derselben ``webhook-id`` erneut --
    # Empfaenger deduplizieren vertraglich ueber diese ID (Standard Webhooks).
    check_worker_fence(db)
    if status_code is not None and 200 <= status_code < 300:
        delivery.status, delivery.delivered_at = "delivered", _iso_now()
        subscription.consecutive_failures = 0
        _record(db, delivery, target.host, "delivered", status_code, None)
        return "delivered"
    if status_code is not None:
        error_class = "redirect_refused" if 300 <= status_code < 400 else f"http_{status_code}"
    subscription.consecutive_failures += 1
    if delivery.attempts > len(schedule):
        delivery.status = "dead"
        _record(db, delivery, target.host, "dead", status_code, error_class)
        outcome = "dead"
    else:
        delivery.next_attempt_at = now + _retry_delay(delivery.attempts, schedule)
        _record(db, delivery, target.host, "retry", status_code, error_class)
        outcome = "retry"
    if subscription.consecutive_failures >= int(settings.events_disable_after_failures):
        set_subscription_status(db, subscription, "disabled", "failure_threshold")
    return outcome


def dispatch_due(db: Session, *, now: int | None = None, sender: Callable = send_https,
                 resolver: Callable = socket.getaddrinfo) -> dict[str, int]:
    """Faellige Zustellungen; je Zustellung eine Transaktion. Unter PostgreSQL
    mit Zeilensperre (SKIP LOCKED), damit ein zweiter Worker nie doppelt sendet."""
    current = int(time.time()) if now is None else now
    counts = {"delivered": 0, "retry": 0, "dead": 0}
    ids = [row.id for row in db.query(EventDelivery.id).filter(
        EventDelivery.status == "pending", EventDelivery.next_attempt_at <= current,
    ).order_by(EventDelivery.next_attempt_at).limit(_BATCH).all()]
    for delivery_id in ids:
        query = db.query(EventDelivery).filter(EventDelivery.id == delivery_id, EventDelivery.status == "pending",
                                               EventDelivery.next_attempt_at <= current)
        delivery = query.with_for_update(skip_locked=True).one_or_none()
        if delivery is None:
            db.rollback()
            continue
        counts[deliver_one(db, delivery, now=current, sender=sender, resolver=resolver)] += 1
        db.commit()
    return counts


def run_cycle() -> dict[str, int]:
    """Ein Worker-Durchlauf ueber alle Mandanten (Systemsitzung, AC-65)."""
    # K-06 (Codex H-287): keine Planung/Zustellung, solange eine
    # Wiederherstellung vorbereitet ist (typisiert, vor jeder Aussenwirkung).
    assert_restore_writes_allowed("event_delivery")
    with system_session() as db:
        planned = plan_deliveries(db)
        db.commit()
        counts = dispatch_due(db)
    return {"planned": planned, **counts}
