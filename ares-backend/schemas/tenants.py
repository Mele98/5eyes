"""Sprint T4 (2026-06-08): Tenant-API-Schemas.

Pydantic-Schemas fuer Tenant-Admin-Endpoints. Verwendet von:
- routers/tenants.py
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from core.minimum_risk_score import (
    MIN_RISK_SCORE_STATE_INVALID,
    MIN_RISK_SCORE_STATE_NONE,
    InvalidMinRiskScoreError,
    read_min_risk_score_setting,
)
from core.customer_terms import MIN_RISK_SCORE_INVALID_MESSAGE

from models.tenant import (
    ALLOWED_LICENSE_STATUS,
    ALLOWED_PRESENTATION_MODES,
    ALLOWED_TIERS,
    LICENSE_STATUS_TRIAL,
    TIER_1_SELF_HOSTED,
)


class TenantCreate(BaseModel):
    """Request-Body fuer POST /tenants (super_admin only)."""

    display_name: str = Field(..., min_length=1, max_length=200)
    slug: str = Field(..., min_length=2, max_length=80,
                       pattern=r"^[a-z0-9][a-z0-9\-]*[a-z0-9]$")
    hosting_tier: str = Field(default=TIER_1_SELF_HOSTED)
    license_status: str = Field(default=LICENSE_STATUS_TRIAL)
    license_valid_until: Optional[str] = None
    max_users: Optional[int] = Field(default=1, ge=0)
    max_mandates: Optional[int] = Field(default=None, ge=0)
    storage_quota_mb: Optional[int] = Field(default=None, ge=1)
    # 2026-07-27 (Retrozessions-Feature): firmenweite Vorbelegung fuer neue
    # Interessenkonflikt-Offenlegungen, siehe models/tenant.py.
    default_retrocession_reimbursement: bool = False
    # 2026-08-01 (Onboarding): Land der lizenznehmenden Firma, siehe
    # models/tenant.py. None = "CH" (Default fuer bestehende/neue Firmen
    # ohne explizite Angabe).
    home_jurisdiction: Optional[str] = None
    # 2026-08-02 (HUD-Polish): firmenweiter Default fuer die UI-"Maske",
    # siehe models/tenant.py. None = "wealthmanagement".
    default_presentation_mode: Optional[str] = None
    # 2026-08-09 (FINIG-Gate): siehe models/tenant.py +
    # services/tenant_licensing.py. Default False -- neue Firmen muessen die
    # FINIG-Bewilligung/AO-Anschluss explizit bestaetigen, bevor sie
    # mandate_type="Vermögensverwaltung" ueberhaupt waehlen duerfen (Opt-in,
    # kein Opt-out). Bestandsfirmen sind ueber die DB-Migration bereits auf
    # True gesetzt -- betrifft nur Firmen, die AB JETZT neu angelegt werden.
    discretionary_management_licensed: bool = False

    @field_validator("hosting_tier")
    @classmethod
    def _validate_tier(cls, v: str) -> str:
        if v not in ALLOWED_TIERS:
            raise ValueError(
                f"hosting_tier muss eines von {ALLOWED_TIERS} sein, war: {v!r}"
            )
        return v

    @field_validator("license_status")
    @classmethod
    def _validate_license_status(cls, v: str) -> str:
        if v not in ALLOWED_LICENSE_STATUS:
            raise ValueError(
                f"license_status muss eines von {ALLOWED_LICENSE_STATUS} sein, war: {v!r}"
            )
        return v

    @field_validator("default_presentation_mode")
    @classmethod
    def _validate_presentation_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in ALLOWED_PRESENTATION_MODES:
            raise ValueError(
                f"default_presentation_mode muss eines von {ALLOWED_PRESENTATION_MODES} sein, war: {v!r}"
            )
        return v


class TenantUpdate(BaseModel):
    """Request-Body fuer PUT /tenants/{id} (Partial-Update)."""

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    hosting_tier: Optional[str] = None
    license_status: Optional[str] = None
    license_valid_until: Optional[str] = None
    finma_outsourcing_notified_at: Optional[str] = None
    avv_signed_at: Optional[str] = None
    max_users: Optional[int] = Field(default=None, ge=0)
    max_mandates: Optional[int] = Field(default=None, ge=0)
    storage_quota_mb: Optional[int] = Field(default=None, ge=1)
    is_active: Optional[int] = Field(default=None, ge=0, le=1)
    default_retrocession_reimbursement: Optional[bool] = None
    home_jurisdiction: Optional[str] = None
    default_presentation_mode: Optional[str] = None
    # 2026-08-09 (FINIG-Gate): nur super_admin darf das setzen (PUT /tenants/{id},
    # nicht Teil von TenantSelfServiceUpdate -- eine Firma kann sich die
    # Bewilligung nicht selbst attestieren).
    discretionary_management_licensed: Optional[bool] = None
    # E1 Nachhaltigkeitspraeferenzen: Review-Frist in Monaten (Hauspolitik,
    # keine gesetzliche Frist); None = Default 36.
    sustainability_review_months: Optional[int] = Field(default=None, ge=6, le=120)
    # CCX-P3-FX (N-909-07): Kursfrische in Tagen (NULL = Default 5) und
    # maximales Alter manueller Bewertungen (NULL = Bestaetigungspflicht).
    fx_max_age_days: Optional[int] = Field(default=None, ge=1, le=31)
    manual_valuation_max_age_days: Optional[int] = Field(default=None, ge=1, le=3650)
    # CCX-P4 N-910-02: ausdrueckliche Konfiguration "Ein-Personen-Firma"
    # (auditiert); Voraussetzung jeder Einzelfreigabe der Allokations-Publikation.
    single_person_firm: Optional[bool] = None
    # K-25c: MWST-Status der Firma (auditiert). vat_rate_bps in Basispunkten;
    # beim Einschalten ausdruecklich anzugeben (S14-02: kein eingebauter Satz).
    vat_liable: Optional[bool] = None
    vat_rate_bps: Optional[int] = Field(default=None, ge=1, le=3000)
    # W4-4 (H-314): Planungsstandard der Lebensdauer (Quantil in bp: Median
    # 5000, 80-%-Wert 8000, 90-%-Wert 9000; core.longevity_policy). Auditiert.
    longevity_planning_quantile_bps: Optional[Literal[5000, 8000, 9000]] = None
    # PK-17: Mindestscore VV-Mandate in bp der Score-Skala (0 oder null = keine
    # Schwelle; fehlendes Feld = unveraendert). C-H376-03: nur echte Ganzzahlen
    # (StrictInt: kein bool, kein Text, kein Float) -> sonst 422.
    min_risk_score_for_mandate_bps: Optional[StrictInt] = Field(default=None, ge=0, le=10000)

    @field_validator("hosting_tier")
    @classmethod
    def _validate_tier(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in ALLOWED_TIERS:
            raise ValueError(f"hosting_tier ungueltig: {v!r}")
        return v

    @field_validator("license_status")
    @classmethod
    def _validate_license_status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in ALLOWED_LICENSE_STATUS:
            raise ValueError(f"license_status ungueltig: {v!r}")
        return v

    @field_validator("default_presentation_mode")
    @classmethod
    def _validate_presentation_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in ALLOWED_PRESENTATION_MODES:
            raise ValueError(f"default_presentation_mode ungueltig: {v!r}")
        return v


class TenantResponse(BaseModel):
    """Public Tenant-Response fuer API-Endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    slug: str
    hosting_tier: str
    license_status: str
    license_valid_until: Optional[str] = None
    finma_outsourcing_notified_at: Optional[str] = None
    avv_signed_at: Optional[str] = None
    max_users: Optional[int] = None
    max_mandates: Optional[int] = None
    storage_quota_mb: Optional[int] = None
    default_retrocession_reimbursement: int = 0
    home_jurisdiction: Optional[str] = None
    default_presentation_mode: Optional[str] = None
    discretionary_management_licensed: int = 1
    sustainability_review_months: Optional[int] = None
    fx_max_age_days: Optional[int] = None
    manual_valuation_max_age_days: Optional[int] = None
    single_person_firm: int = 0
    vat_liable: int = 0
    vat_rate_bps: Optional[int] = None
    longevity_planning_quantile_bps: int = 5000
    # C-H385-02: gelesen ueber den Leser des Rechengates (read_min_risk_score_setting).
    # «invalid» = ungueltig gespeichert, Korrektur erforderlich (Schwelle None,
    # Sperrgrund RISK_SCORE_FIRM_MINIMUM_INVALID) -- nie «keine Schwelle».
    min_risk_score_for_mandate_bps: Optional[int] = None
    min_risk_score_for_mandate_state: Literal["none", "set", "invalid"] = "none"
    min_risk_score_for_mandate_block: Optional[str] = None
    # A1200b F3: Sperrtext aus core/customer_terms (eine Quelle fuer Maske und 409).
    min_risk_score_for_mandate_block_text: Optional[str] = None
    is_active: int
    created_at: str
    updated_at: str

    @model_validator(mode="wrap")
    @classmethod
    def _read_min_risk_score(cls, data, handler):
        """Der gespeicherte Rohwert geht vor jeder Typumwandlung durch den
        fachlichen Leser (sonst wuerde «2600» still zu 2600, -1/10001 blieben).
        Die eigene Ausgabe ist idempotent (FastAPI validiert response_model
        erneut): ein «invalid» mit Sperrgrund bleibt «invalid»; jeder andere
        Widerspruch zwischen Zustand und Wert ist ein Fehler."""
        key, state_key, block_key = ("min_risk_score_for_mandate_bps", "min_risk_score_for_mandate_state",
                                     "min_risk_score_for_mandate_block")
        if isinstance(data, dict):
            values = dict(data)
        else:
            values = {name: getattr(data, name) for name in cls.model_fields if hasattr(data, name)}
        state, bps, block = read_min_risk_score_setting(values.get(key))
        given = values.get(state_key)
        if (given == MIN_RISK_SCORE_STATE_INVALID and state == MIN_RISK_SCORE_STATE_NONE
                and values.get(block_key) == InvalidMinRiskScoreError.code):
            state, block = MIN_RISK_SCORE_STATE_INVALID, values[block_key]
        elif given is not None and (given != state or values.get(block_key) != block):
            raise ValueError(f"Mindestscore: Zustand {given!r} passt nicht zum Wert {values.get(key)!r}")
        values.update({key: bps, state_key: state, block_key: block,
                       "min_risk_score_for_mandate_block_text": MIN_RISK_SCORE_INVALID_MESSAGE if block else None})
        return handler(values)


class TenantSelfResponse(TenantResponse):
    """2026-08-09 (Roadmap #24-Rest, Soft-Limit-Warn-UI): Response fuer
    GET /tenants/me -- erweitert TenantResponse um die aktuelle Auslastung,
    damit das Frontend eine Warnschwelle (z.B. ab 80%) anzeigen kann, BEVOR
    der harte 409-Block (services/quota.py::assert_within_quota) greift.
    Nur hier, nicht auf TenantResponse selbst, da list_tenants/get_tenant
    (Operator-Endpoints) das nicht pro Zeile brauchen und die zusaetzlichen
    COUNT-Queries dort unnoetigen Overhead waeren."""

    current_users: int = 0
    current_mandates: int = 0
    # K-10 (Kaeuferpruefung H-282): Benutzerzahl, bis zu der der Firmen-Admin
    # max_users selbst anheben darf (installierte Lizenz, Einzelfirmenbetrieb).
    # None = keine Selbstbedienung (Mehrfirmenbetrieb: der Betreiber legt fest).
    licensed_max_users: Optional[int] = None
    # Codex H-287 (C-H283-13-02): typisierter Sperrgrund, wenn im
    # Einzelfirmenbetrieb kein Lizenzwert gesetzt ist
    # ("LICENSE_USER_LIMIT_UNCONFIGURED"); sonst None.
    user_limit_block: Optional[str] = None


class UserAssignTenantRequest(BaseModel):
    """Request-Body fuer PUT /users/{user_id}/tenant."""

    tenant_id: str = Field(..., min_length=1, max_length=100)


class TenantSelfServiceUpdate(BaseModel):
    """2026-08-01 (Onboarding): Request-Body fuer PUT /tenants/me.

    Bewusst SCHMALER als TenantUpdate (kein hosting_tier/license_status
    etc.) -- ein normaler Firmen-Admin (nicht super_admin) darf NUR die
    eigene Firmenidentitaet/den eigenen Standort pflegen. Funktioniert
    TIER-UNABHAENGIG (im Gegensatz zu PUT /tenants/{id}, das in Tier 1/3 per
    settings.tenant_admin_ui_enabled deaktiviert ist).

    K-10: einzige Kapazitaetsangabe ist max_users -- nur im
    Einzelfirmenbetrieb und nur bis zur installierten Lizenz."""

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    home_jurisdiction: Optional[str] = None
    default_presentation_mode: Optional[str] = None
    # E1 Nachhaltigkeitspraeferenzen: Review-Frist in Monaten (Hauspolitik,
    # keine gesetzliche Frist); None = Default 36.
    sustainability_review_months: Optional[int] = Field(default=None, ge=6, le=120)
    # CCX-P3-FX (N-909-07): Kursfrische in Tagen (NULL = Default 5) und
    # maximales Alter manueller Bewertungen (NULL = Bestaetigungspflicht).
    fx_max_age_days: Optional[int] = Field(default=None, ge=1, le=31)
    manual_valuation_max_age_days: Optional[int] = Field(default=None, ge=1, le=3650)
    # CCX-P4 N-910-02: ausdrueckliche Konfiguration "Ein-Personen-Firma"
    # (auditiert); Voraussetzung jeder Einzelfreigabe der Allokations-Publikation.
    single_person_firm: Optional[bool] = None
    # K-10 (Kaeuferpruefung H-282): Benutzerzahl der eigenen Firma. Nur im
    # Einzelfirmenbetrieb und nur bis zur installierten Lizenz
    # (settings.licensed_max_users); die Pruefung liegt im Router.
    max_users: Optional[int] = Field(default=None, ge=1)
    # K-25c: MWST-Status der Firma (auditiert). vat_rate_bps in Basispunkten;
    # beim Einschalten ausdruecklich anzugeben (S14-02: kein eingebauter Satz).
    vat_liable: Optional[bool] = None
    vat_rate_bps: Optional[int] = Field(default=None, ge=1, le=3000)
    # W4-4 (H-314): Planungsstandard der Lebensdauer (Quantil in bp: Median
    # 5000, 80-%-Wert 8000, 90-%-Wert 9000; core.longevity_policy). Auditiert.
    longevity_planning_quantile_bps: Optional[Literal[5000, 8000, 9000]] = None
    # PK-17: Mindestscore VV-Mandate in bp der Score-Skala (0 oder null = keine
    # Schwelle; fehlendes Feld = unveraendert). C-H376-03: nur echte Ganzzahlen
    # (StrictInt: kein bool, kein Text, kein Float) -> sonst 422.
    min_risk_score_for_mandate_bps: Optional[StrictInt] = Field(default=None, ge=0, le=10000)

    @field_validator("default_presentation_mode")
    @classmethod
    def _validate_presentation_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if v not in ALLOWED_PRESENTATION_MODES:
            raise ValueError(f"default_presentation_mode ungueltig: {v!r}")
        return v
