"""Sprint T4 (2026-06-08): Tenant-Admin-API.

Endpoints fuer Tenant-Verwaltung (Tier 2 / Shared-Cloud only). In Tier 1 +
Tier 3 sind diese Endpoints deaktiviert via settings.tenant_admin_ui_enabled.

# Sicherheit
- Alle Endpoints require_super_admin (role='super_admin')
- Zusaetzlich: 503 wenn settings.tenant_admin_ui_enabled=False
- Tenant-Aenderungen werden auditiert via services.audit.log

# Workflow (Tier 2)
1. Super-Admin (Ares-Operator) erstellt Tenant via POST /tenants
2. Super-Admin erstellt einen Tenant-Admin-User via existing /auth
3. Super-Admin weist den User dem Tenant zu via PUT /users/{id}/tenant
4. Tenant-Admin loggt sich ein, sieht nur seinen Tenant (via Auth-Layer T2+T3)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from core.db_integrity import raise_if_check_violation
from sqlalchemy.orm import Session

from config import settings
from database import (
    DEPLOYMENT_MANIFEST_ACTION,
    DEPLOYMENT_MANIFEST_TABLE,
    DEPLOYMENT_MODE_CHANGED,
    TenantDeploymentError,
    assert_single_company_database,
    assert_tenant_creation_allowed,
    current_deployment_mode,
    get_db,
    new_uuid,
    tenant_session_for_engine,
)
from models.client_login import ClientLogin
from models.clients import Client
from models.tenant import DEFAULT_TENANT_ID, Tenant
from models.users import User
from schemas.tenants import (
    TenantCreate,
    TenantResponse,
    TenantSelfResponse,
    TenantSelfServiceUpdate,
    TenantUpdate,
    UserAssignTenantRequest,
)
from core.minimum_risk_score import InvalidMinRiskScoreError, normalized_min_risk_score_bps  # PK-17, C-H376-03
from core.reason_codes import DomainError, ReasonCode
from services.allocation_publication_approval import publication_approver_ids
from services.audit import log
# H12: IP-Helfer aus dem Service statt aus routers.auth (Router importieren keine
# Router; haelt den Fan-out trotz der neuen Kante zur Approval-Zaehlung konstant).
from services.auth import extract_client_ip as _extract_client_ip, require_admin, require_super_admin
from services.quota import compute_tenant_usage
from services.refresh_tokens import revoke_all_for_user
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer Tenant-Admin-Aktionen.

router = APIRouter(prefix="/tenants", tags=["Tenants"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )[:-3] + "Z"


def _check_tenant_admin_ui_enabled() -> None:
    """Sprint T4: gemeinsamer Pre-Check fuer alle Tenant-Endpoints.

    Wenn settings.tenant_admin_ui_enabled=False (Tier 1 + 3) → 503.
    In Tier 2 (Shared-Cloud) ist es True, dann erlauben.
    """
    if not getattr(settings, "tenant_admin_ui_enabled", False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Tenant-Admin-API ist nur in Tier-2-Deployments aktiv. "
                "In Tier 1 / Tier 3 gibt es genau einen Tenant ('main')."
            ),
        )


@router.get("/me", response_model=TenantSelfResponse)
def get_my_tenant(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """2026-08-01 (Onboarding): liefert die eigene Firma (current_user.
    tenant_id) -- TIER-UNABHAENGIG, im Gegensatz zu GET /tenants/{id}
    (Tier 2 only via _check_tenant_admin_ui_enabled). Muss VOR der
    /{tenant_id}-Route registriert sein, sonst matcht FastAPI 'me' als
    tenant_id-Pfadparameter.

    2026-08-09 (Roadmap #24-Rest): liefert zusaetzlich die aktuelle
    Auslastung (current_users/current_mandates), damit das Frontend eine
    Soft-Limit-Warnung VOR dem harten 409-Block anzeigen kann."""
    tenant_id = getattr(current_user, "tenant_id", None) or DEFAULT_TENANT_ID
    tenant = db.query(Tenant).filter(
        Tenant.id == tenant_id, Tenant.deleted_at.is_(None),
    ).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Eigene Firma nicht gefunden")
    usage = compute_tenant_usage(db, tenant_id)
    payload = TenantResponse.model_validate(tenant).model_dump()
    payload.update(usage)
    payload["licensed_max_users"] = _self_service_user_limit()
    payload["user_limit_block"] = _user_limit_block()
    return TenantSelfResponse(**payload)


LICENSE_USER_LIMIT_UNCONFIGURED = "LICENSE_USER_LIMIT_UNCONFIGURED"


def _self_service_user_limit() -> int | None:
    """K-10: Benutzerzahl, bis zu der der Firmen-Admin die Grenze selbst
    anheben darf -- die installierte Lizenz im Einzelfirmenbetrieb. ``None`` im
    Mehrfirmenbetrieb (dort legt der Betreiber max_users je Firma fest) und
    solange kein Lizenzwert gesetzt ist (Codex H-287, C-H283-13-02: kein
    erfundener Zahlenwert; siehe ``_user_limit_block``)."""
    if current_deployment_mode() != "single_company":
        return None
    raw = getattr(settings, "licensed_max_users", None)
    # Strikt: nur eine echte ganze Zahl >= 1 ist ein Lizenzwert. bool, 0,
    # negative Werte und alles andere gelten als "nicht gesetzt".
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def _user_limit_block() -> str | None:
    """Typisierter Sperrgrund der Selbstbedienung: im Einzelfirmenbetrieb
    ohne gesetzten Lizenzwert ``LICENSE_USER_LIMIT_UNCONFIGURED``."""
    if current_deployment_mode() != "single_company":
        return None
    return None if _self_service_user_limit() is not None else LICENSE_USER_LIMIT_UNCONFIGURED


def _user_limit_change(db: Session, tenant: Tenant, updates: dict) -> tuple[int | None, int] | None:
    """K-10 (Kaeuferpruefung H-282): (alt, neu) der Benutzergrenze, falls der
    Firmen-Admin sie aendert. Vorher war eine neue Firma fest auf einen
    Benutzer begrenzt und im Einzelfirmenbetrieb konnte niemand die Grenze
    anheben (PUT /tenants/{id} ist dort abgeschaltet).

    Regeln, alle VOR jeder Aenderung geprueft:
    * nur im Einzelfirmenbetrieb (sonst 403: der Betreiber legt fest);
    * nur mit gesetztem Lizenzwert (sonst 409 LICENSE_USER_LIMIT_UNCONFIGURED);
    * hoechstens die installierte Lizenz (409);
    * nie unter die Zahl der bereits aktiven Benutzer (409)."""
    if updates.get("max_users") is None:
        updates.pop("max_users", None)
        return None
    new = int(updates["max_users"])
    if current_deployment_mode() != "single_company":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Im Mehrfirmenbetrieb legt der Betreiber die Benutzerzahl der Firma fest.",
        )
    licensed = _self_service_user_limit()
    if licensed is None:
        # Codex H-287 (C-H283-13-02): fail-closed, auch fuer ein Senken oder
        # denselben Wert -- ohne Lizenzwert gibt es keine Selbstbedienung.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": LICENSE_USER_LIMIT_UNCONFIGURED,
                "message": (
                    "Für diese Installation ist keine Benutzerlizenz hinterlegt. "
                    "Die Benutzerzahl kann erst geändert werden, wenn der Betreiber "
                    "den Lizenzwert gesetzt hat (Einstellung LICENSED_MAX_USERS)."
                ),
            },
        )
    if new > licensed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Die installierte Lizenz erlaubt höchstens {licensed} Benutzer "
                f"(gewünscht: {new}). Für mehr Benutzer ist eine grössere Lizenz nötig."
            ),
        )
    current = compute_tenant_usage(db, tenant.id)["current_users"]
    if new < current:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Die Benutzerzahl kann nicht unter die Zahl der aktiven Benutzer "
                f"gesenkt werden (aktiv: {current}, gewünscht: {new})."
            ),
        )
    raw_old = getattr(tenant, "max_users", None)
    old = int(raw_old) if raw_old is not None else None
    return (old, new) if old != new else None


def _audit_user_limit(db: Session, user: User, tenant: Tenant, request: Request,
                      old: int | None, new: int) -> None:
    """Eigener Audit-Eintrag mit altem und neuem Wert (Lizenzumfang)."""
    log(
        db, user_id=user.id, user_name=user.full_name, table_name="tenants", record_id=tenant.id,
        action="UPDATE", field_name="tenant.max_users",
        old_value="unbegrenzt" if old is None else str(old), new_value=str(new),
        ip_address=_extract_client_ip(request), tenant_id=tenant.id,
    )


def _single_person_firm_change(db: Session, tenant: Tenant, updates: dict) -> tuple[int, int] | None:
    """CCX-P4 N-910-02: (alt, neu) der Konfiguration "Ein-Personen-Firma",
    falls sie sich aendert.

    H12 N-910-15: Das Setzen auf 1 ist nur plausibel, wenn der Mandant genau
    EINEN aktiven Publish-Berechtigten hat (dieselbe Zaehlung wie die
    Einzelfreigabe); sonst 409 ``CCX_SINGLE_PERSON_FIRM_IMPLAUSIBLE`` -- vor
    jeder Aenderung und ohne Audit-Eintrag einer Aenderung. Das Zuruecksetzen
    auf 0 ist immer zulaessig (konservative Richtung)."""
    if updates.get("single_person_firm") is None:
        updates.pop("single_person_firm", None)
        return None
    old, new = int(getattr(tenant, "single_person_firm", 0) or 0), int(bool(updates["single_person_firm"]))
    if new == 1 and old != 1:
        approvers = publication_approver_ids(db, tenant.id)
        if len(approvers) != 1:
            raise DomainError(
                ReasonCode.CCX_SINGLE_PERSON_FIRM_IMPLAUSIBLE,
                "Ein-Personen-Firma kann nur gesetzt werden, wenn genau eine aktive Person "
                f"Soll-Allokationen publizieren darf (heute: {len(approvers)}).",
                http_status=409, extra={"eligible_approver_count": len(approvers)},
            )
    return (old, new) if old != new else None


def _apply_vat_setting(db: Session, user: User, tenant: Tenant, request: Request, updates: dict) -> None:
    """K-25c: MWST-Status der Firma setzen (auditiert, alt -> neu).

    Nicht steuerpflichtig -> kein Satz. Steuerpflichtig: der Satz kommt aus
    DIESER Anfrage oder ist der bereits ausdruecklich erfasste Satz der Firma.

    S14-02 (Codex H-287): fehlt beides, antwortet der Pfad 422
    ``VAT_RATE_REQUIRED`` -- fuer kein Land (auch nicht die Schweiz) wird ein
    Satz eingesetzt. Ein erfasster Satz bleibt bei Aenderungen stehen, die die
    MWST nicht betreffen; eingefrorene Kostenausweise rechnet nichts neu."""
    liable_in, rate_in = updates.pop("vat_liable", None), updates.pop("vat_rate_bps", None)
    if liable_in is None and rate_in is None:
        return
    old = (int(getattr(tenant, "vat_liable", 0) or 0), getattr(tenant, "vat_rate_bps", None))
    liable = old[0] == 1 if liable_in is None else bool(liable_in)
    rate = None
    if liable:
        rate = rate_in if rate_in is not None else (old[1] if old[0] == 1 else None)
        if rate is None:
            raise HTTPException(status_code=422, detail={
                "reason_code": ReasonCode.VAT_RATE_REQUIRED.value,
                "message": (
                    "MWST-Satz fehlt: Bitte erfassen Sie den Satz Ihrer Firma in "
                    "Basispunkten (vat_rate_bps). Ares setzt keinen Satz ein."
                ),
                "field": "vat_rate_bps",
            })
    elif rate_in is not None:
        raise HTTPException(status_code=422, detail="Ein MWST-Satz ist nur für eine mehrwertsteuerpflichtige Firma zulässig.")
    new = (1 if liable else 0, rate)
    if new == old:
        return
    tenant.vat_liable, tenant.vat_rate_bps = new
    log(
        db, user_id=user.id, user_name=user.full_name, table_name="tenants", record_id=tenant.id,
        action="UPDATE", field_name="tenant.vat", old_value=f"liable={old[0]};rate_bps={old[1]}",
        new_value=f"liable={new[0]};rate_bps={new[1]}",
        ip_address=_extract_client_ip(request), tenant_id=tenant.id,
    )


def _apply_longevity_quantile(db: Session, user: User, tenant: Tenant, request: Request, updates: dict) -> None:
    """W4-4 (H-314): Planungsstandard der Lebensdauer setzen, auditiert mit
    altem und neuem Wert. ``None`` aendert nichts (kein Zuruecksetzen auf einen
    still angenommenen Wert). Bestehende Empfehlungen werden ueber den
    Pruefwert veraltet (typisierter Grund «Planungsstandard der Lebensdauer
    geändert»)."""
    new = updates.pop("longevity_planning_quantile_bps", None)
    if new is None:
        return
    old = int(getattr(tenant, "longevity_planning_quantile_bps", None) or 5000)
    if int(new) == old:
        return
    tenant.longevity_planning_quantile_bps = int(new)
    log(
        db, user_id=user.id, user_name=user.full_name, table_name="tenants", record_id=tenant.id,
        action="UPDATE", field_name="tenant.longevity_planning_quantile_bps",
        old_value=str(old), new_value=str(int(new)),
        ip_address=_extract_client_ip(request), tenant_id=tenant.id,
    )


def _apply_min_risk_score(db: Session, user: User, tenant: Tenant, request: Request, updates: dict) -> None:
    """PK-17 (H-323 B3): Mindestscore fuer VV-Mandate setzen, auditiert mit
    altem und neuem Wert. Nicht gesendet aendert nichts; 0 entfernt die
    Schwelle (gespeichert NULL = Kapitalschutz-Loesung wie bisher)."""
    if "min_risk_score_for_mandate_bps" not in updates:
        return
    # Schema (StrictInt 0..10000 oder null) hat den Typ geprueft; der Leser
    # bleibt die eine Regel (0/null -> keine Schwelle).
    new = normalized_min_risk_score_bps(updates.pop("min_risk_score_for_mandate_bps"))
    try:
        old = normalized_min_risk_score_bps(getattr(tenant, "min_risk_score_for_mandate_bps", None))
        old_text = "keine" if old is None else str(old)
    except InvalidMinRiskScoreError:  # C-H376-03: ungueltiger Bestand ist korrigierbar
        old, old_text = object(), "ungültig"
    if new == old:
        return
    tenant.min_risk_score_for_mandate_bps = new
    log(
        db, user_id=user.id, user_name=user.full_name, table_name="tenants", record_id=tenant.id,
        action="UPDATE", field_name="tenant.min_risk_score_for_mandate_bps",
        old_value=old_text, new_value="keine" if new is None else str(new),
        ip_address=_extract_client_ip(request), tenant_id=tenant.id,
    )


def _audit_single_person_firm(db: Session, user: User, tenant: Tenant, request: Request,
                              old: int, new: int) -> None:
    """Eigener Audit-Eintrag mit altem und neuem Wert (Governance der
    Einzelfreigabe; Mandant gebunden)."""
    log(
        db, user_id=user.id, user_name=user.full_name, table_name="tenants", record_id=tenant.id,
        action="UPDATE", field_name="tenant.single_person_firm", old_value=str(old), new_value=str(new),
        ip_address=_extract_client_ip(request), tenant_id=tenant.id,
    )


@router.put("/me", response_model=TenantResponse)
def update_my_tenant(
    body: TenantSelfServiceUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """2026-08-01 (Onboarding): erlaubt einem normalen Firmen-Admin (nicht
    super_admin), Firmenname/Standort der EIGENEN Firma zu pflegen --
    z.B. nachtraeglich, falls bei der Ersteinrichtung (/auth/bootstrap-admin)
    nichts oder etwas Falsches angegeben wurde. Bewusst schmaleres Schema
    (TenantSelfServiceUpdate) als das super_admin-only PUT /tenants/{id}:
    kein Zugriff auf hosting_tier/license_status etc.

    K-10 (Kaeuferpruefung H-282): im Einzelfirmenbetrieb hebt der Firmen-Admin
    hier auch die Benutzerzahl (max_users) an -- hoechstens bis zur
    installierten Lizenz (GET /tenants/me: licensed_max_users), auditiert."""
    tenant_id = getattr(current_user, "tenant_id", None) or DEFAULT_TENANT_ID
    tenant = db.query(Tenant).filter(
        Tenant.id == tenant_id, Tenant.deleted_at.is_(None),
    ).first()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Eigene Firma nicht gefunden")
    updates = body.model_dump(exclude_unset=True)
    single_person_change = _single_person_firm_change(db, tenant, updates)
    user_limit_change = _user_limit_change(db, tenant, updates)
    _apply_vat_setting(db, current_user, tenant, request, updates)
    _apply_longevity_quantile(db, current_user, tenant, request, updates)
    _apply_min_risk_score(db, current_user, tenant, request, updates)
    for field, value in updates.items():
        setattr(tenant, field, int(value) if field == "single_person_firm" else value)
    tenant.updated_at = _now_iso()
    if single_person_change is not None:
        _audit_single_person_firm(db, current_user, tenant, request, *single_person_change)
    if user_limit_change is not None:
        _audit_user_limit(db, current_user, tenant, request, *user_limit_change)
    log(
        db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="tenants", record_id=tenant.id, action="UPDATE",
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    db.refresh(tenant)
    return tenant


@router.post(
    "",
    response_model=TenantResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_tenant(
    body: TenantCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Erstellt einen neuen Tenant (Lizenz-Nehmer).

    Pre-Check: settings.tenant_admin_ui_enabled muss True sein (Tier 2).
    """
    _check_tenant_admin_ui_enabled()
    # Tier-1-Einzelfirmen-Gate: derselbe Pre-Check wie der Default-Seed
    # (database.ensure_default_tenant). single_company -> 409.
    try:
        assert_tenant_creation_allowed(db)
    except TenantDeploymentError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    # Slug-Konflikt-Check
    existing = db.query(Tenant).filter(Tenant.slug == body.slug).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Slug '{body.slug}' ist bereits vergeben.",
        )
    now = _now_iso()
    tenant = Tenant(
        id=new_uuid(),
        display_name=body.display_name,
        slug=body.slug,
        hosting_tier=body.hosting_tier,
        license_status=body.license_status,
        license_valid_until=body.license_valid_until,
        max_users=body.max_users,
        max_mandates=body.max_mandates,
        storage_quota_mb=body.storage_quota_mb,
        default_retrocession_reimbursement=1 if body.default_retrocession_reimbursement else 0,
        home_jurisdiction=body.home_jurisdiction,
        default_presentation_mode=body.default_presentation_mode,
        discretionary_management_licensed=1 if body.discretionary_management_licensed else 0,
        is_active=1,
        created_at=now,
        updated_at=now,
    )
    db.add(tenant)
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="tenants",
        record_id=tenant.id,
        action="CREATE",
        ip_address=_extract_client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        # 2026-07-25 (Generalaudit, Wave 13): der Pre-Check oben ist TOCTOU-
        # racy -- analog zum bereits gefixten client_number-Fund in
        # routers/clients.py::create_client. Der UNIQUE-Constraint auf
        # slug (models/tenant.py) verhindert zuverlaessig ein Duplikat,
        # gab dem VERLIERENDEN Request bisher aber einen 500 statt 409.
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        raise HTTPException(status_code=409, detail=f"Slug '{body.slug}' ist bereits vergeben.")
    db.refresh(tenant)
    return tenant


@router.get("", response_model=list[TenantResponse])
def list_tenants(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Listet alle aktiven Tenants. Tier 2 only."""
    _check_tenant_admin_ui_enabled()
    rows = (
        db.query(Tenant)
        .filter(Tenant.deleted_at.is_(None))
        .order_by(Tenant.created_at.desc())
        .all()
    )
    return rows


@router.get("/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Liest einen einzelnen Tenant."""
    _check_tenant_admin_ui_enabled()
    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
        .first()
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant nicht gefunden",
        )
    return tenant


@router.put("/{tenant_id}", response_model=TenantResponse)
def update_tenant(
    tenant_id: str,
    body: TenantUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Partial-Update eines Tenants. Tier 2 only."""
    _check_tenant_admin_ui_enabled()
    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
        .first()
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant nicht gefunden",
        )
    updates = body.model_dump(exclude_unset=True)
    single_person_change = _single_person_firm_change(db, tenant, updates)
    _apply_vat_setting(db, current_user, tenant, request, updates)
    _apply_longevity_quantile(db, current_user, tenant, request, updates)
    _apply_min_risk_score(db, current_user, tenant, request, updates)
    for field, value in updates.items():
        setattr(tenant, field, int(value) if field == "single_person_firm" else value)
    tenant.updated_at = _now_iso()
    if single_person_change is not None:
        _audit_single_person_firm(db, current_user, tenant, request, *single_person_change)
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="tenants",
        record_id=tenant.id,
        action="UPDATE",
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    db.refresh(tenant)
    return tenant


@router.put("/{tenant_id}/users/{user_id}/assign", response_model=dict)
def assign_user_to_tenant(
    tenant_id: str,
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Weist einen User einem Tenant zu (Super-Admin only)."""
    _check_tenant_admin_ui_enabled()
    tenant = (
        db.query(Tenant)
        .filter(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
        .first()
    )
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant nicht gefunden")
    user = (
        db.query(User)
        .filter(User.id == user_id, User.deleted_at.is_(None))
        .first()
    )
    if user is None:
        raise HTTPException(status_code=404, detail="User nicht gefunden")
    # 2026-07-26 (Generalaudit-Nachtrag): Guard gegen stille Verwaisung --
    # Client.tenant_id/ClientLogin bleiben beim ALTEN Tenant stehen (kein
    # Cross-Tenant-Leak), wuerden fuer den User nach der Neuzuweisung aber
    # unsichtbar (Tenant-Filter matcht client.tenant_id gegen den NEUEN
    # user.tenant_id, kein Treffer mehr). Blockiert die Neuzuweisung mit
    # klarer Fehlermeldung statt die Dateninkonsistenz stillschweigend
    # zu erzeugen -- Admin muss die Kunden zuerst umziehen oder den
    # Advisor-Owner wechseln.
    if user.tenant_id and str(user.tenant_id).strip() != str(tenant_id).strip():
        active_clients = db.query(Client).filter(
            Client.advisor_id == user.id,
            Client.deleted_at.is_(None),
        ).count()
        if active_clients > 0:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"User betreut noch {active_clients} aktive Kunden im bisherigen "
                    "Tenant -- Neuzuweisung wuerde diese fuer den User unsichtbar machen. "
                    "Bitte zuerst die Kunden umziehen oder den Advisor-Owner wechseln."
                ),
            )
        active_login = db.query(ClientLogin).filter(
            ClientLogin.user_id == user.id,
            ClientLogin.is_active == 1,
        ).first()
        if active_login is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "User ist als aktiver Kunden-Login mit einem Client im bisherigen "
                    "Tenant verknuepft -- Neuzuweisung wuerde diese Verknuepfung "
                    "inkonsistent machen."
                ),
            )
    # AUTH-TEN-03 (Codex-Audit 2026-08-25): ein VOR der Zuweisung bereits
    # ausgestellter Refresh-Token blieb bisher gueltig und wechselte
    # stillschweigend in den neuen Mandanten-Scope, ohne dass sich der User
    # erneut authentisieren musste -- Session-Uebernahme ohne Login. Widerruf
    # nur wenn sich tenant_id tatsaechlich AENDERT (nicht bei einer No-Op-
    # Neuzuweisung auf denselben Tenant).
    tenant_actually_changing = str(getattr(user, "tenant_id", None) or "").strip() != str(tenant_id).strip()
    user.tenant_id = tenant_id
    user.updated_at = _now_iso()
    if tenant_actually_changing:
        user.token_revoked_before = _now_iso()
        revoke_all_for_user(db, user.id)
    # Sprint T4: audit_log.action ist auf festes ENUM begrenzt; wir nutzen
    # 'UPDATE' weil der User-Datensatz aktualisiert wird (tenant_id-Spalte).
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="users",
        record_id=user.id,
        action="UPDATE",
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return {
        "ok": True,
        "user_id": user.id,
        "tenant_id": tenant_id,
        "assigned_at": user.updated_at,
    }


# ---------------------------------------------------------------------------
# Tier-1-Einzelfirmen-Gate: Moduswechsel + Startpruefung (CH-RC 27.11.2026)
# ---------------------------------------------------------------------------
# Zaehl-/Anlageregeln zentral in database.py. Hier (Tenant-Domaene, von main.py
# ohnehin importiert) haelt der Start den Modus unveraenderlich: ein Wechsel von
# deployment_mode verlangt deployment_mode_change_confirmation="<alt>-><neu>" und
# wird im hash-verketteten Audit-Manifest (audit_log, table_name=
# 'deployment_manifest', field_name='deployment_mode') festgehalten.
# E-4 (Audit H-284): Aktion des Eintrags ist DEPLOYMENT_MANIFEST_ACTION
# ('UPDATE'); DEPLOYMENT_MODE_CHANGED bleibt der Sperrcode des Startabbruchs.
# Gelesen und geschrieben wird im Mandantenkontext 'main' (Start ohne Benutzer,
# kein Operator-Bypass): der Manifest-Eintrag traegt immer tenant_id='main',
# die Hashkette laeuft ueber die Zaehlerzeile, die Firmenzahl (tenants) ist
# nicht mandantengebunden.
_startup_logger = logging.getLogger(__name__)


def recorded_deployment_mode(db: Session) -> str | None:
    """Zuletzt im Audit-Manifest festgehaltener Modus (None = nie gewechselt,
    die Instanz laeuft seit Beginn im Default single_company)."""
    row = db.execute(
        text(
            "SELECT new_value FROM audit_log WHERE table_name = :t AND field_name = 'deployment_mode' "
            "AND action IN (:a, :legacy) ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        # :legacy -- Datenbanken ohne CHECK (nur Tests mit create_all) trugen den Sperrcode als Aktion.
        {"t": DEPLOYMENT_MANIFEST_TABLE, "a": DEPLOYMENT_MANIFEST_ACTION, "legacy": DEPLOYMENT_MODE_CHANGED},
    ).first()
    return row[0] if row is not None else None


def enforce_deployment_mode_at_startup(target_engine: Engine | None = None) -> None:
    """Beim Start (main.py-lifespan, nach init_db): Moduswechsel nur mit
    Bestaetigung und Audit-Eintrag, danach Firmenzahl pruefen. Jeder Verstoss
    bricht den Start mit typisiertem Fehler ab."""
    mode = current_deployment_mode()
    with tenant_session_for_engine(DEFAULT_TENANT_ID, target_engine) as db:
        recorded = recorded_deployment_mode(db) or "single_company"
        if mode != recorded:
            expected = f"{recorded}->{mode}"
            confirmation = str(getattr(settings, "deployment_mode_change_confirmation", "") or "").strip()
            if confirmation != expected:
                raise TenantDeploymentError(
                    DEPLOYMENT_MODE_CHANGED,
                    f"deployment_mode wurde von {recorded} auf {mode} geaendert. Der Modus ist "
                    "unveraenderlich; ein bewusster Wechsel verlangt "
                    f"deployment_mode_change_confirmation={expected}.",
                )
            if mode == "single_company":
                assert_single_company_database(db)
            log(
                db,
                user_id="system",
                user_name="System (Start)",
                table_name=DEPLOYMENT_MANIFEST_TABLE,
                record_id="deployment_mode",
                action=DEPLOYMENT_MANIFEST_ACTION,
                field_name="deployment_mode",
                old_value=recorded,
                new_value=mode,
                tenant_id=DEFAULT_TENANT_ID,
            )
            db.commit()
            _startup_logger.warning("Tier-1-Gate: deployment_mode %s -> %s bestaetigt und protokolliert", recorded, mode)
        assert_single_company_database(db)
