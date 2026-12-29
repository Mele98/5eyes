from pydantic import BaseModel, Field, model_validator
from typing import Literal, Optional
from schemas.common import BaseResponse


class StrategySnapshotCreate(BaseModel):
    snapshot_date: str
    advisory_assets_rappen: int
    risk_profile_score: int
    risk_profile_label: str
    soll_equities_bps: int = Field(ge=0, le=10000)
    soll_bonds_bps: int = Field(ge=0, le=10000)
    soll_real_estate_bps: int = Field(ge=0, le=10000)
    soll_liquidity_bps: int = Field(ge=0, le=10000)
    soll_alternatives_bps: int = Field(ge=0, le=10000)
    band_equities_lo_bps: Optional[int] = None
    band_equities_hi_bps: Optional[int] = None
    band_bonds_lo_bps: Optional[int] = None
    band_bonds_hi_bps: Optional[int] = None
    band_real_estate_lo_bps: Optional[int] = None
    band_real_estate_hi_bps: Optional[int] = None
    band_liquidity_lo_bps: Optional[int] = None
    band_liquidity_hi_bps: Optional[int] = None
    band_alternatives_lo_bps: Optional[int] = None
    band_alternatives_hi_bps: Optional[int] = None
    advisor_note: Optional[str] = None
    goals_summary_json: Optional[str] = None
    # Kontrollrunde 2026-09-21 (Data-Classification-Gate-Coverage-Audit):
    # dieser Endpunkt war nie an das Phase-0-Gate (enforce_data_classification)
    # angeschlossen.
    data_classification: Literal["synthetic", "real"] = "synthetic"

    @model_validator(mode="after")
    def check_bps_sum(self):
        total = (
            self.soll_equities_bps
            + self.soll_bonds_bps
            + self.soll_real_estate_bps
            + self.soll_liquidity_bps
            + self.soll_alternatives_bps
        )
        # SCHEMA-02: explizit raise statt assert (assert wird unter `python -O` gestrippt).
        if abs(total - 10000) > 50:
            raise ValueError(
                f"BPS-Summe {total} weicht mehr als 50 BPS von 10000 ab (Rundungsfehler erlaubt)."
            )
        return self


class StrategySnapshotResponse(BaseResponse):
    id: str
    mandate_id: str
    snapshot_date: str
    advisory_assets_rappen: int
    risk_profile_score: int
    risk_profile_label: str
    soll_equities_bps: int
    soll_bonds_bps: int
    soll_real_estate_bps: int
    soll_liquidity_bps: int
    soll_alternatives_bps: int
    band_equities_lo_bps: Optional[int]
    band_equities_hi_bps: Optional[int]
    band_bonds_lo_bps: Optional[int]
    band_bonds_hi_bps: Optional[int]
    band_real_estate_lo_bps: Optional[int]
    band_real_estate_hi_bps: Optional[int]
    band_liquidity_lo_bps: Optional[int]
    band_liquidity_hi_bps: Optional[int]
    band_alternatives_lo_bps: Optional[int]
    band_alternatives_hi_bps: Optional[int]
    advisor_note: Optional[str]
    goals_summary_json: Optional[str]
    created_by: str
    created_at: str
    updated_at: str


class DriftResult(BaseModel):
    snapshot_id: str
    snapshot_date: str
    advisory_assets_rappen: int
    risk_profile_label: str
    original: dict
    drifted: dict
    delta: dict
    bands: dict
    status: dict
    chart_years: list
    chart_strategy: list
    chart_spi_proxy: list
    chart_conservative: list
    has_drift_data: bool
    # D1-8 (H-328 P1-1): Grund, wenn keine Drift berechnet wird (fail-closed).
    unavailable_reason: Optional[str] = None
