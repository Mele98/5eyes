"""H-226 B2c: Register der Schluesselversionen (AC-50/AC-51) -- Vollzug durch den Migrator.

Eine neue Schluesselversion ist ein Vier-Augen-Entscheid zweier angemeldeter
Personen (``/admin/dual-control/requests``, Aktion ``kek_version_register`` mit
``{"version": "<v>"}``; Rollen: ``governance.dual_control_policy`` bzw.
``kms.dual_control``). Diese CLI nimmt keine Personenangaben entgegen: sie
vollzieht einen freigegebenen Antrag genau einmal und nur bis zu seinem Ablauf.

Laeuft mit der Datenbankverbindung des Migrators (Schema-Owner; unter
PostgreSQL darf nur er registrieren) und der Provider-Konfiguration des
Serverprofils. Der konfigurierte Provider verpackt einen Zufallswert unter der
Version; gespeichert werden nur Umschlag und Hash. Web, Worker und Migrator
verwenden im Serverprofil nur registrierte Versionen, deren Pruefumschlag der
Provider wieder oeffnet.

    python scripts/kek_versions.py register --request-id <antrag>
    python scripts/kek_versions.py list

Erstinstallation (K-07): Solange keine einzige Schluesselversion registriert
ist, startet der Web-Prozess nicht (``KEK_VERSION_UNREGISTERED``) -- es gibt
also noch keine angemeldeten Personen, die den Antrag oben stellen koennten.
Genau fuer diesen Zustand, und nur fuer ihn, gibt es die Erstregistrierung als
Schluesselzeremonie zweier Betriebspersonen in zwei getrennten Aufrufen::

    KEK_BOOTSTRAP_CODE=<Code A> python scripts/kek_versions.py bootstrap-request --operator <A>
    KEK_BOOTSTRAP_CODE=<Code B> python scripts/kek_versions.py bootstrap-approve \
        --request-id <antrag> --operator <B>

``KEK_BOOTSTRAP_POLICY`` (Institutswert zu ``kms.dual_control``) nennt die
Gueltigkeit des Antrags und je Betriebsperson den SHA-256 ihres persoenlichen
Codes: ``{"request_ttl_seconds": 3600, "operators": {"<name>": "<sha256>", ...}}``.
Der Code kommt nur aus der Umgebung (Secret-Mount), nie aus Argumenten. Jede
Person kennt nur ihren eigenen Code; ein Aufruf nimmt genau einen entgegen.
Registriert wird die konfigurierte ``KEK_CURRENT_VERSION`` des konfigurierten
Providers. Sobald irgendeine Schluesselversion registriert ist, sperrt die
Erstregistrierung dauerhaft (``KEK_VERSION_ALREADY_REGISTERED``); jede weitere
Version braucht den Vier-Augen-Entscheid zweier angemeldeter Personen.

Ausgegeben werden nie Schluesselmaterial, Umschlag, PIN oder Code.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _row(row) -> dict:
    return {"provider_identity": row.provider_identity, "version": row.version, "request_id": row.request_id,
            "requested_by": row.requested_by, "approved_by": row.approved_by, "created_at": row.created_at}


def register_kek_version(db, request_id: str):
    """Vollzieht den freigegebenen Antrag ``request_id`` (Aktion
    ``kek_version_register``). Committet nicht."""
    from core.kek_provider import require_current_provider
    from core.reason_codes import DomainError, ReasonCode
    from models.integration import KekKeyVersion
    from services import dual_control

    request = dual_control.approved_request(db, request_id, "kek_version_register")
    if request.expires_at < int(time.time()):
        raise DomainError(ReasonCode.DUAL_CONTROL_EXPIRED, "Der Antrag ist abgelaufen.", http_status=409)
    if db.query(KekKeyVersion).filter(KekKeyVersion.request_id == request.id).first() is not None:
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_PENDING, "Der Antrag wurde bereits vollzogen.",
                          http_status=409)
    version = json.loads(request.payload)["version"]
    return _store_version(db, require_current_provider(), version, request)


def _store_version(db, provider, version: str, request):
    """Pruefumschlag vom Provider erzeugen und wieder oeffnen lassen, dann die
    Zeile an den freigegebenen Antrag binden. Committet nicht."""
    from sqlalchemy.exc import IntegrityError

    from core.db_integrity import raise_if_check_violation
    from core.kek_provider import KekProviderError, make_check_envelope, verify_check_envelope
    from core.reason_codes import ReasonCode
    from models.integration import KekKeyVersion

    envelope, digest = make_check_envelope(provider, version)
    verify_check_envelope(provider, version, envelope, digest)
    if db.query(KekKeyVersion).filter(KekKeyVersion.provider_identity == provider.identity,
                                      KekKeyVersion.version == version).first() is not None:
        raise KekProviderError(ReasonCode.KEK_VERSION_ALREADY_REGISTERED,
                               f"Schluesselversion {version!r} ist bereits registriert.", http_status=409)
    row = KekKeyVersion(id=str(uuid.uuid4()), provider_identity=provider.identity, version=version,
                        check_envelope=envelope, check_digest=digest, request_id=request.id,
                        requested_by=request.requested_by_user_id, approved_by=request.decided_by_user_id,
                        created_at=datetime.now(timezone.utc).isoformat())
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)
        raise
    return row


# --- K-07: Erstregistrierung ohne laufenden Web-Prozess ---------------------------
# Kein Eintrag in ``dual_control.ACTIONS``: ueber die Web-API laesst sich diese
# Aktion weder beantragen noch freigeben oder ablehnen (DUAL_CONTROL_ACTION_UNKNOWN),
# und ``register`` vollzieht nur ``kek_version_register``.
BOOTSTRAP_ACTION = "kek_version_bootstrap"
BOOTSTRAP_POLICY_ENV = "KEK_BOOTSTRAP_POLICY"
BOOTSTRAP_CODE_ENV = "KEK_BOOTSTRAP_CODE"
BOOTSTRAP_CODE_MIN_LENGTH = 32
_OPERATOR = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def bootstrap_policy() -> tuple[int, dict[str, str]]:
    """(Gueltigkeit in Sekunden, {Betriebsperson: SHA-256 ihres Codes}) aus
    ``KEK_BOOTSTRAP_POLICY`` -- oder Sperre. Mindestens zwei Personen, jede mit
    eigenem Code; Ares setzt keinen Standard."""
    from core.reason_codes import DomainError, ReasonCode

    try:
        data = json.loads(os.environ.get(BOOTSTRAP_POLICY_ENV) or "")
        ttl, operators = data["request_ttl_seconds"], data["operators"]
        ok = (isinstance(ttl, int) and not isinstance(ttl, bool) and ttl >= 1 and isinstance(operators, dict)
              and len(operators) >= 2
              and all(isinstance(name, str) and _OPERATOR.fullmatch(name) and isinstance(digest, str)
                      and _SHA256.fullmatch(digest) for name, digest in operators.items())
              and len(set(operators.values())) == len(operators))
    except (ValueError, TypeError, KeyError):
        ok = False
    if not ok:
        raise DomainError(ReasonCode.KEY_DUAL_CONTROL_UNDEFINED,
                          "Regel der Erstregistrierung fehlt oder ist unvollstaendig (KEK_BOOTSTRAP_POLICY: "
                          "request_ttl_seconds und mindestens zwei Betriebspersonen mit je eigenem Code).",
                          http_status=503)
    return ttl, dict(operators)


def _bootstrap_operator(operators: dict[str, str], name: str) -> str:
    """Prueft Name und persoenlichen Code (nur aus der Umgebung); liefert die
    Personenreferenz. Unbekannter Name und falscher Code sind nicht unterscheidbar."""
    from core.reason_codes import DomainError, ReasonCode

    code = os.environ.get(BOOTSTRAP_CODE_ENV) or ""
    expected = operators.get(name, "0" * 64)
    supplied = hashlib.sha256(code.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(supplied, expected) or name not in operators \
            or len(code) < BOOTSTRAP_CODE_MIN_LENGTH:
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE,
                          "Betriebsperson oder Code der Erstregistrierung ist nicht zugelassen.", http_status=403)
    return f"bootstrap:{name}"


def _bootstrap_target(db):
    """Provider und Version, sofern die Erstregistrierung zulaessig ist: nur
    im Serverprofil, nur fuer registrierungspflichtige Provider und nur, solange
    das Register leer ist. Unter PostgreSQL gesperrt gegen gleichzeitige Laeufe."""
    from sqlalchemy import text

    from config import settings
    from core.kek_provider import KekProviderError, require_current_provider
    from core.reason_codes import ReasonCode
    from models.integration import KekKeyVersion

    provider = require_current_provider()
    if not settings.server_profile or not getattr(provider, "requires_registration", False):
        raise KekProviderError(ReasonCode.KEK_PROVIDER_UNAVAILABLE,
                               "Erstregistrierung nur im Serverprofil mit registrierungspflichtigem Provider.",
                               http_status=409)
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"LOCK TABLE {KekKeyVersion.__tablename__} IN SHARE ROW EXCLUSIVE MODE"))
    if db.query(KekKeyVersion).first() is not None:
        raise KekProviderError(ReasonCode.KEK_VERSION_ALREADY_REGISTERED,
                               "Es ist bereits eine Schluesselversion registriert; weitere Versionen nur ueber "
                               "den Vier-Augen-Entscheid kek_version_register.", http_status=409)
    return provider, provider.current_version()


def _bootstrap_payload(provider, version: str) -> dict:
    return {"provider_identity": provider.identity, "version": version}


def _bootstrap_audit(db, request, person: str, what: str, action: str) -> None:
    from services.audit import log

    log(db, user_id=person, user_name=person, table_name="dual_control_requests", record_id=request.id,
        action=action, field_name=f"{BOOTSTRAP_ACTION}:{what}",
        new_value=f"{request.subject_ref} {request.payload_sha256}", tenant_id=request.tenant_id)


def bootstrap_request(db, operator: str):
    """Schritt 1 der Erstregistrierung: Antrag der Betriebsperson A. Committet nicht."""
    from core.reason_codes import DomainError, ReasonCode
    from models.integration import DualControlRequest
    from models.tenant import DEFAULT_TENANT_ID, Tenant
    from services import dual_control

    ttl, operators = bootstrap_policy()
    person = _bootstrap_operator(operators, operator)
    provider, version = _bootstrap_target(db)
    # Der Antrag braucht einen Mandanten als Anker (Fremdschluessel); der
    # Migrator legt den Standardmandanten an, bevor er wegen der fehlenden
    # Schluesselversion sperrt.
    tenant = db.get(Tenant, DEFAULT_TENANT_ID) or db.query(Tenant).order_by(Tenant.created_at, Tenant.id).first()
    if tenant is None:
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          "Das Schema ist noch nicht eingerichtet; zuerst den Migrator laufen lassen.",
                          http_status=409)
    canonical = _bootstrap_payload(provider, version)
    request = DualControlRequest(
        id=str(uuid.uuid4()), tenant_id=tenant.id, action=BOOTSTRAP_ACTION, subject_ref=f"kek:{version}",
        payload=json.dumps(canonical, ensure_ascii=False, sort_keys=True),
        payload_sha256=dual_control.payload_digest(canonical), status="pending",
        requested_by_user_id=person, requested_person=person,
        requested_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        expires_at=int(time.time()) + ttl)
    db.add(request)
    db.flush()
    _bootstrap_audit(db, request, person, "request", "CREATE")
    return request


def bootstrap_approve(db, request_id: str, operator: str):
    """Schritt 2: Freigabe durch eine andere Betriebsperson B und Registrierung
    in derselben Transaktion. Committet nicht."""
    from core.reason_codes import DomainError, ReasonCode
    from models.integration import DualControlRequest
    from services import dual_control

    _ttl, operators = bootstrap_policy()
    person = _bootstrap_operator(operators, operator)
    provider, version = _bootstrap_target(db)
    request = (db.query(DualControlRequest).filter(DualControlRequest.id == request_id)
               .with_for_update().one_or_none())
    if request is None or request.action != BOOTSTRAP_ACTION:
        raise DomainError(ReasonCode.DUAL_CONTROL_REQUEST_UNKNOWN, "Antrag unbekannt.", http_status=404)
    if request.status != "pending":
        raise DomainError(ReasonCode.DUAL_CONTROL_NOT_PENDING, "Ueber diesen Antrag wurde bereits entschieden.",
                          http_status=409)
    if request.requested_person == person:
        raise DomainError(ReasonCode.DUAL_CONTROL_SAME_PERSON,
                          "Antrag und Freigabe muessen von zwei verschiedenen Personen stammen.", http_status=403)
    if request.requested_person.removeprefix("bootstrap:") not in operators:
        raise DomainError(ReasonCode.DUAL_CONTROL_ACTOR_NOT_ELIGIBLE,
                          "Die antragstellende Betriebsperson ist nicht mehr zugelassen.", http_status=403)
    if request.expires_at < int(time.time()):
        raise DomainError(ReasonCode.DUAL_CONTROL_EXPIRED, "Der Antrag ist abgelaufen.", http_status=409)
    canonical = _bootstrap_payload(provider, version)
    if request.subject_ref != f"kek:{version}" or dual_control.payload_digest(canonical) != request.payload_sha256:
        raise DomainError(ReasonCode.DUAL_CONTROL_STATE_CHANGED,
                          "Der Antrag passt nicht mehr zu Provider oder Schluesselversion.", http_status=409)
    request.status = "approved"
    request.decided_by_user_id = person
    request.decided_person = person
    request.decided_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    db.flush()
    row = _store_version(db, provider, version, request)
    _bootstrap_audit(db, request, person, "approve", "APPROVE")
    return row


def _session():
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    from database import SessionLocal
    from services.tenant_context import set_operator_bypass

    db = SessionLocal()
    set_operator_bypass(db, True)  # Antraege stehen unter RLS; der Migrator liest sie ausdruecklich
    return db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("--request-id", required=True)
    sub.add_parser("list")
    boot = sub.add_parser("bootstrap-request")
    boot.add_argument("--operator", required=True)
    boot = sub.add_parser("bootstrap-approve")
    boot.add_argument("--request-id", required=True)
    boot.add_argument("--operator", required=True)
    args = parser.parse_args(argv)

    from sqlalchemy.exc import IntegrityError

    from core.reason_codes import DomainError
    from models.integration import KekKeyVersion

    db = _session()
    try:
        if args.command == "register":
            out = _row(register_kek_version(db, args.request_id))
        elif args.command == "bootstrap-request":
            request = bootstrap_request(db, args.operator)
            out = {"request_id": request.id, "subject_ref": request.subject_ref,
                   "requested_by": request.requested_by_user_id, "expires_at": request.expires_at}
        elif args.command == "bootstrap-approve":
            out = _row(bootstrap_approve(db, args.request_id, args.operator))
        else:
            out = [_row(r) for r in db.query(KekKeyVersion).order_by(KekKeyVersion.provider_identity,
                                                                     KekKeyVersion.created_at)]
        db.commit()
    except DomainError as exc:
        db.rollback()
        print(json.dumps({"error": str(exc.reason_code)}))
        return 2
    except IntegrityError:
        db.rollback()
        print(json.dumps({"error": "DB_CHECK_CONSTRAINT_VIOLATION"}))
        return 2
    finally:
        db.close()
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
