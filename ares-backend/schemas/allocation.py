import math

from pydantic_core import PydanticCustomError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from datetime import date
from typing import Literal, Optional
from core.chf_amount import normalize_chf_amount_text
from core.fee_agreement import (
    FeeAgreementInvalid,
    fee_model_json_from_agreement,
    normalize_fee_agreement,
    parse_fee_model_json,
)
from core.external_holdings_rule import isin_is_valid, normalize_isin
from core.presentation_rounding import STORAGE_EXPONENT, display_decimals
from schemas.common import PERSISTABLE_INT_MAX, BaseResponse
from services.cma_validation import (
    parse_correlation_matrix_json,
    parse_inflation_path_json,
    parse_sub_asset_class_assumptions_json,
    validate_equity_kgv_parameters,
    validate_nelson_siegel_parameters,
)

# Zulaessiges Vokabular fuer AllocationPreferencesPayload.tilts/.bands.
# Sicherheits-Fix (2026-08-03, Berater-Audit "Restriktionen & Tilts"): unbekannte
# Keys/Values wurden bisher STILLSCHWEIGEND ignoriert (kein Fehler, keine Wirkung) --
# ein Tippfehler im Frontend (z.B. "tabacco" statt "tobacco") fuehrte dazu, dass eine
# vom Berater gesetzte Restriktion/Tilt komplett wirkungslos blieb, ohne jede
# Rueckmeldung. Diese Vokabulare sind bewusst dupliziert (statt aus services.*
# importiert), damit schemas/ als reine Leaf-Schicht ohne Abhaengigkeit auf services/
# bleibt; sie muessen synchron gehalten werden mit:
# - services/portfolio_engine_house_matrix.py (Themen-Keys der Tilts, ~Zeile 640)
# - services/portfolio_engine_payload.py (thematic_map + tilt_mode, ~Zeile 813-829)
# - services/portfolio_engine.py:_bucket_key (Bucket-Aliase der Bands, ~Zeile 415-429)
_VALID_TILT_KEYS = frozenset({"fossil", "defense", "tobacco", "alcohol", "gaming", "nuclear"})
# ESG-PREMIUM-CRITERIA-001 (Owner-Entscheid 2026-10-14): "allow" = "bewusst
# zulassen" -- uebersteuert ein Negativ-Screening fuer dieses Thema und
# verlangt eine dokumentierte Begruendung in tiltReasons[theme] (siehe
# AllocationPreferencesPayload.validate_allow_reasons und
# services/portfolio_engine_payload.py::effective_theme_screening).
_VALID_TILT_VALUES = frozenset({"exclude", "underweight", "neutral", "allow", "overweight"})
_TILT_REASON_MAX_LENGTH = 2000
_VALID_BAND_KEYS = frozenset(
    {
        "equities",
        "bonds",
        "real_estate",
        "alternatives",
        "liquidity",
        "Aktien",
        "Obligationen",
        "Immobilien",
        "Alternative",
        "Liquiditaet",
        "Liquidität",
    }
)

# Restliche Sektionen von AllocationPreferencesPayload -- gleicher Sicherheits-Fix
# wie oben (2026-08, Fortsetzung "Restriktionen & Tilts"): vorher wurden diese
# Sektionen als ungeprueftes dict durchgereicht, ein Tippfehler blieb wirkungslos
# ohne Fehlermeldung. Vokabular muss synchron gehalten werden mit den Konsumenten
# in services/portfolio_engine_house_matrix.py, services/portfolio_engine_payload.py
# und services/portfolio_engine_mc_simulation.py.
_VALID_POLICY_KEYS = frozenset({"esg", "universe", "homeBias", "hedging"})
_VALID_PRODUCT_KEYS = frozenset(
    {"noDerivatives", "noLeverage", "noStructured", "listedOnly", "fundsOnly"}
)
_VALID_LIMITS_KEYS = frozenset(
    {"singlePosition", "singleIssuer", "minReserve", "maxIlliquid"}
)
_VALID_GEO_KEYS = frozenset(
    {"chFocus", "noEm", "hedgingRequired", "chfOnly", "noUsd"}
)
_VALID_ASSET_CLASS_KEYS = frozenset(
    {
        "equitiesGeo",
        "equitiesLargeCap",
        "equitiesSmid",
        "bondsDuration",
        "bondsInvestmentGrade",
        "bondsHighYield",
        "bondsEmerging",
        "realestateMarket",
        "realestateFunds",
        "realestateDirect",
        "altsGold",
        "altsLiquidAlts",
        "altsHedge",
        "altsPe",
        "altsCrypto",
        "liquidityInstrument",
        "liquidityReserveTarget",
    }
)
_VALID_SIMULATION_KEYS = frozenset(
    {
        "stressMultiplier",
        "rebalanceMode",
        "monteCarloRuns",
        "transactionCostBps",
        "crisisMode",
        "crisisStrength",
        "tailRisk",
        "cornishFisher",
    }
)
# SIM-HORIZON-FROM-RISK-PROFILE-001 (CIO-Entscheid 2026-10-18): der Prognose-
# Horizont wird aus Risikoprofil, Zielen und Lebenserwartung hergeleitet und ist
# keine Praeferenz mehr. Alt-Snapshots/-Clients senden diese Keys noch: sie
# werden OHNE Validierung verworfen (kein Crash auf Altwerten, nie persistiert).
IGNORED_LEGACY_SIMULATION_KEYS = frozenset({"horizonYears", "horizonExplicit"})


def preferences_json_without_ignored_keys(raw: str | None) -> str | None:
    """Gespeicherten Praeferenz-Snapshot (json.dumps(..., sort_keys=True))
    ohne ignorierte Alt-Keys -- fuer den Drift-Vergleich mit dem normalisierten
    Live-Stand. Unveraendert, wenn nichts zu entfernen ist oder kein JSON."""
    import json

    try:
        parsed = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return raw
    simulation = parsed.get("simulation") if isinstance(parsed, dict) else None
    if not isinstance(simulation, dict) or not (
        IGNORED_LEGACY_SIMULATION_KEYS & simulation.keys()
    ):
        return raw
    for key in IGNORED_LEGACY_SIMULATION_KEYS:
        simulation.pop(key, None)
    return json.dumps(parsed, sort_keys=True, default=str)

_VALID_POLICY_VALUES = {
    "esg": frozenset(
        {
            "none",
            "best_in_class",
            "impact",
            "net_zero",
            "esg_integration",
            "negative_screening",
        }
    ),
    "universe": frozenset({"funds_only", "listed_only", "standard", "extended"}),
    "homeBias": frozenset({"ch_focus", "none", "europe_focus", "global"}),
    "hedging": frozenset({"none", "hedged", "chf_only", "risk_budget"}),
}
_VALID_ASSET_CLASS_CHOICES = {
    # CH, backwards-compatible umlaut spelling, and the currently supported
    # DE jurisdiction vocabulary.
    "equitiesGeo": frozenset(
        {
            "Schweiz Fokus",
            "Deutschland Fokus",
            "Global",
            "Europa",
            "Schwellenländer",
            "Schwellenlaender",
        }
    ),
    "bondsDuration": frozenset({"Langfristig", "Kurzfristig", "Gemischt"}),
    "realestateMarket": frozenset({"Schweiz", "Deutschland", "Ausland", "Gemischt"}),
    "liquidityInstrument": frozenset({"Geldmarktfonds", "Kontoguthaben", "Festgeld"}),
}
_ASSET_CLASS_BOOLEAN_KEYS = frozenset(
    {
        "equitiesLargeCap",
        "equitiesSmid",
        "bondsInvestmentGrade",
        "bondsHighYield",
        "bondsEmerging",
        "realestateFunds",
        "realestateDirect",
        "altsGold",
        "altsLiquidAlts",
        "altsHedge",
        "altsPe",
        "altsCrypto",
    }
)
_VALID_REBALANCE_MODES = frozenset(
    {"band", "bands", "calendar", "jaehrlich", "none", "off", "aus"}
)
_VALID_BOOLEAN_SPELLINGS = frozenset(
    {"1", "true", "yes", "on", "0", "false", "no", "off"}
)


def _validate_choice(*, section: str, key: str, value, allowed: frozenset[str]) -> None:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(
            f"{section}.{key} hat den ungueltigen Wert {value!r} "
            f"(erlaubt: {sorted(allowed)})"
        )


def _validate_strict_bool(*, section: str, key: str, value) -> None:
    if type(value) is not bool:
        raise ValueError(f"{section}.{key} muss true oder false sein")


def _parse_finite_number(
    *,
    section: str,
    key: str,
    value,
    allow_empty: bool = False,
    percent: bool = False,
    currency: bool = False,
) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_empty:
            return None
        raise ValueError(f"{section}.{key} muss eine Zahl sein")
    if type(value) is bool or not isinstance(value, (int, float, str)):
        raise ValueError(f"{section}.{key} muss eine Zahl sein")
    raw = str(value).strip()
    if currency:
        # CHF-AMOUNT-THOUSANDS-001: "50.000"/"50,000" sind Tausendertrenner
        # (CHF hat nie drei Nachkommastellen) -- frueher CHF 50 statt 50'000.
        normalized = normalize_chf_amount_text(raw)
        if normalized is None:
            raise ValueError(
                f"{section}.{key} muss ein CHF-Betrag sein (z.B. 50'000 oder 50'000.50)"
            )
        raw = normalized
    if percent:
        raw = raw.replace("%", "")
    raw = raw.replace("'", "").replace(" ", "").replace(",", ".")
    try:
        parsed = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{section}.{key} muss eine Zahl sein") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{section}.{key} muss eine endliche Zahl sein")
    return parsed


def _validate_number_range(
    *,
    section: str,
    key: str,
    value,
    minimum: float,
    maximum: float | None = None,
    allow_empty: bool = False,
    percent: bool = False,
    currency: bool = False,
) -> None:
    parsed = _parse_finite_number(
        section=section,
        key=key,
        value=value,
        allow_empty=allow_empty,
        percent=percent,
        currency=currency,
    )
    if parsed is None:
        return
    if parsed < minimum or (maximum is not None and parsed > maximum):
        upper = f" und {maximum:g}" if maximum is not None else ""
        raise ValueError(
            f"{section}.{key} muss zwischen {minimum:g}{upper} liegen"
        )


def _validate_integer_range(
    *,
    section: str,
    key: str,
    value,
    minimum: int,
    maximum: int,
) -> None:
    if type(value) is int:
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        digits = raw[1:] if raw[:1] in {"+", "-"} else raw
        if not digits or not digits.isdigit():
            raise ValueError(f"{section}.{key} muss eine ganze Zahl sein")
        parsed = int(raw)
    else:
        raise ValueError(f"{section}.{key} muss eine ganze Zahl sein")
    if parsed < minimum or parsed > maximum:
        raise ValueError(
            f"{section}.{key} muss zwischen {minimum} und {maximum} liegen"
        )


class TargetAllocationCreate(BaseModel):
    # SCHEMA-04: bps-Felder auf [0,10000] begrenzt (vorher bare int → negative/
    # absurde Quoten passierten bis zur Summen-/Band-Prüfung bzw. Engine).
    target_equities_bps: int = Field(ge=0, le=10000)
    target_bonds_bps: int = Field(ge=0, le=10000)
    target_real_estate_bps: int = Field(ge=0, le=10000)
    target_alternatives_bps: int = Field(ge=0, le=10000)
    target_liquidity_bps: int = Field(ge=0, le=10000)
    band_equities_min_bps: int = Field(ge=0, le=10000)
    band_equities_max_bps: int = Field(ge=0, le=10000)
    band_bonds_min_bps: int = Field(ge=0, le=10000)
    band_bonds_max_bps: int = Field(ge=0, le=10000)
    band_real_estate_min_bps: int = Field(ge=0, le=10000)
    band_real_estate_max_bps: int = Field(ge=0, le=10000)
    band_alternatives_min_bps: int = Field(ge=0, le=10000)
    band_alternatives_max_bps: int = Field(ge=0, le=10000)
    band_liquidity_min_bps: int = Field(ge=0, le=10000)
    band_liquidity_max_bps: int = Field(ge=0, le=10000)
    # TA-LEGACY-FABRICATION-001 (CERT-TA-WRITE-LIFECYCLE-001, 2026-10-09): kept
    # on the wire schema for backward API compatibility, but
    # routers/allocation.py::create_target_allocation no longer persists this
    # client-supplied value -- it is always discarded and recomputed
    # server-side from the NEW targets actually being saved. A client value
    # (e.g. a stale UI pre-fill from the previous allocation) must never be
    # trusted as risk evidence.
    risky_fraction_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    based_on_assessment_id: Optional[str] = None
    policy_id: str
    # Kontrollrunde 2026-09-21 (Data-Classification-Gate-Coverage-Audit):
    # dieser Endpunkt war nie an das Phase-0-Gate (enforce_data_classification)
    # angeschlossen.
    data_classification: Literal["synthetic", "real"] = "synthetic"
    # MANUAL-SAVE-DEADEND-001 (2026-10-14): Pflicht-Begruendung jeder
    # manuellen Uebersteuerung (FIDLEG Art. 13). Optional im Schema, damit
    # der Router eine deutsche 422-Meldung mit der Qualitaetspruefung
    # (services.override_reason_quality) liefern kann statt eines generischen
    # "field required".
    override_reason: Optional[str] = Field(default=None, max_length=2000)
    # ALLOC-EDITOR-STALE-001 (2026-10-21): Optimistic Concurrency. ID (und
    # optional Version) der Allokation, die der Editor bearbeitet hat.
    # Pflicht, sobald eine aktuelle Allokation existiert (Router -> 409
    # [allocation_version_missing]); Abweichung -> 409
    # [allocation_version_conflict]. Siehe services/allocation_concurrency.py.
    # Write-only (exclude=True): Tokens werden nie mitserialisiert, damit ein
    # aus model_dump() abgeleiteter Folge-Request sie bewusst neu setzen muss.
    expected_current_allocation_id: Optional[str] = Field(
        default=None, max_length=64, exclude=True,
    )
    expected_current_allocation_version: Optional[int] = Field(
        default=None, ge=0, exclude=True,
    )

    @model_validator(mode="after")
    def validate_alloc(self):
        total = (
            self.target_equities_bps + self.target_bonds_bps
            + self.target_real_estate_bps + self.target_alternatives_bps
            + self.target_liquidity_bps
        )
        if total != 10000:
            raise ValueError(f"Allokation muss 10000 BP ergeben (aktuell: {total})")
        # Band checks
        checks = [
            (self.band_equities_min_bps, self.target_equities_bps, self.band_equities_max_bps, "Aktien"),
            (self.band_bonds_min_bps, self.target_bonds_bps, self.band_bonds_max_bps, "Obligationen"),
            (self.band_real_estate_min_bps, self.target_real_estate_bps, self.band_real_estate_max_bps, "Immobilien"),
            (self.band_alternatives_min_bps, self.target_alternatives_bps, self.band_alternatives_max_bps, "Alternative"),
            (self.band_liquidity_min_bps, self.target_liquidity_bps, self.band_liquidity_max_bps, "Liquidität"),
        ]
        for lo, target, hi, name in checks:
            if lo > hi:
                raise ValueError(f"{name}: Bandbreite ungültig – Min {lo} BP ist grösser als Max {hi} BP")
            if not (lo <= target <= hi):
                raise ValueError(f"{name}: Ziel {target} muss zwischen Min {lo} und Max {hi} liegen")
        return self


class ChannelPublicationReference(BaseModel):
    """P5b / N-925-04: eine Kanalzeile des Beratungsentscheids."""
    channel: str
    artifact_id: str
    channel_sequence: int
    channel_payload_hash: str
    render_hash: Optional[str] = None
    parameter_set_hash: str
    goal_metric_payload_hash: str
    created_at: str


class DecisionEnvelopeReference(BaseModel):
    """P5b / N-925-04 (Vertrag §8 Tier 1): Envelope-Bezug der Soll-Allokation
    fuer API, Classic und React -- Pruefnummer und Fassung nur fuer einen
    auslieferbaren Entscheid; sonst Zustand und Grund."""
    state: Literal["deliverable", "sealed_not_deliverable", "none"]
    reason_code: Optional[str] = None
    pruefnummer: Optional[str] = None
    fassung: Optional[int] = None
    envelope_hash: Optional[str] = None
    parameter_set_hash: Optional[str] = None
    goal_metric_payload_hash: Optional[str] = None
    ic_release_status: Optional[str] = None
    channel_publications: list[ChannelPublicationReference] = Field(default_factory=list)


class TargetAllocationResponse(BaseResponse):
    id: str
    mandate_id: str
    version: int
    is_current: int
    target_equities_bps: int
    target_bonds_bps: int
    target_real_estate_bps: int
    target_alternatives_bps: int
    target_liquidity_bps: int
    band_equities_min_bps: int
    band_equities_max_bps: int
    band_bonds_min_bps: int
    band_bonds_max_bps: int
    band_real_estate_min_bps: int
    band_real_estate_max_bps: int
    band_alternatives_min_bps: int
    band_alternatives_max_bps: int
    band_liquidity_min_bps: int
    band_liquidity_max_bps: int
    risky_fraction_bps: Optional[int]
    risky_fraction_bps_at_generation: Optional[int] = None
    risk_budget_bps_at_generation: Optional[int] = None
    limiting_factor: Optional[str] = None
    goal_achievability_json: Optional[str] = None
    sub_allocations_json: Optional[str] = None
    effective_constraints_json: Optional[str] = None
    allocation_context_hash: Optional[str] = None
    context_artifacts_required: int = 0
    based_on_assessment_id: Optional[str]
    capital_market_assumptions_id: Optional[str] = None
    # C8 audit anchors
    preferences_json: Optional[str] = None
    input_snapshot_hash: Optional[str] = None
    advisory_wealth_at_generation_rappen: Optional[int] = None
    total_wealth_at_generation_rappen: Optional[int] = None
    reserve_needed_at_generation_rappen: Optional[int] = None
    external_reserve_at_generation_rappen: Optional[int] = None
    reserve_funding_ledger_hash: Optional[str] = None
    # Active allocation decision audit. These fields already exist on the ORM
    # model; declaring them here prevents FastAPI's response_model filtering
    # from hiding the Optimizer panel in the client.
    optimization_method: Optional[str] = None
    optimization_objective_value_milli: Optional[int] = None
    optimization_iterations: Optional[int] = None
    optimization_seed: Optional[int] = None
    optimization_status: Optional[str] = None
    # Phase 6: persistierte Stress-Auswertungen als JSON-String. None bei
    # house_matrix-Modus. FE deserialisiert clientseitig.
    stress_evaluations_json: Optional[str] = None
    # Phase 6.2: persistierter Solver-Reasoning-Trace (JSON-Liste).
    optimizer_reasoning_json: Optional[str] = None
    # V3 Sprint 2.1: Verknuepfung zur optimizer_runs-Zeile (nur stochastic-Modus
    # mit converged Solver). NULL bei house_matrix oder shadow_stochastic.
    optimization_run_id: Optional[str] = None
    shadow_optimization_json: Optional[str] = None
    # OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001: gehashter Driver-Snapshot.
    goal_driver_evidence_json: Optional[str] = None
    # MANUAL-SAVE-DEADEND-001: nur in der Antwort des manuellen Speicherns
    # gesetzt -- Bandbreiten ausserhalb der Hausmatrix-Zeile (persistiert in
    # effective_constraints_json/optimizer_reasoning_json).
    manual_override_warnings: list[str] = Field(default_factory=list)
    # CCX-P4: Publikationsstatus (Serverwahrheit, nie im Client berechnet).
    # PUBLISHED nur fuer die gueltig publizierte Allokation; jede andere --
    # generiert oder manuell -- ist ein Entwurf (DRAFT), eine publizierte, aber
    # nicht mehr gueltige PUBLICATION_INVALID. ``approved_by``/``approved_at``
    # unten sind Altfelder der Tabelle und keine Freigabe.
    publication_status: str = "DRAFT"
    # P5b / N-925-04: Envelope-Bezug und gespeicherter Risikoparametersatz (M-2).
    decision_envelope: Optional[DecisionEnvelopeReference] = None
    risk_parameter_set: Optional[dict] = None
    policy_id: str
    set_by: str
    set_at: str
    approved_by: Optional[str]
    approved_at: Optional[str]
    created_at: str
    updated_at: str


class OptimizerRunResponse(BaseResponse):
    """V3 Sprint 2: ein einzelner persistierter Solver-Lauf."""
    id: str
    mandate_id: str
    target_allocation_id: Optional[str] = None
    run_at: str
    optimizer_mode: str  # 'shadow_stochastic' | 'stochastic'
    role: str            # 'shadow' | 'active'
    method: str          # 'stochastic' | 'fallback_house_matrix'
    status: str          # converged | converged_robustified | diverged | diverged_infeasible | fallback_house_matrix
    seed: int
    n_paths: int
    n_iterations: int
    n_starts_attempted: int
    objective_value_milli: Optional[int] = None
    weights_bps_json: str
    constraint_violations_json: Optional[str] = None
    reasoning_json: Optional[str] = None
    stress_evaluations_json: Optional[str] = None
    restart_results_json: Optional[str] = None
    robustification_json: Optional[str] = None
    # OPTIMIZER-OBJECTIVE-CONTRACT-FREEZE-001: None = Bestand ohne Nachweis.
    objective_contract_version: Optional[str] = None
    objective_contract_hash: Optional[str] = None
    objective_contract_json: Optional[str] = None
    set_by: Optional[str] = None
    created_at: str


class HouseMatrixResponse(BaseResponse):
    id: str
    policy_id: str
    score_from: int
    score_to: int
    profile_name: str
    liq_min_bps: int
    liq_target_bps: int
    liq_max_bps: int
    bonds_min_bps: int
    bonds_target_bps: int
    bonds_max_bps: int
    equity_min_bps: int
    equity_target_bps: int
    equity_max_bps: int
    real_estate_min_bps: int
    real_estate_target_bps: int
    real_estate_max_bps: int
    alt_min_bps: int
    alt_target_bps: int
    alt_max_bps: int
    equity_minimum_bps: int
    max_risky_fraction_bps: int


# Sprint U-P7 (2026-05-20): Admin-CRUD für OptimizerPolicy + HouseMatrix.
# Foundation für Backtest (Phase 2): Versionierung erlaubt parallele Varianten,
# jeder Edit erzeugt eine neue Policy-Row (Snapshot-fähig).
class HouseMatrixRowInput(BaseModel):
    score_from: int = Field(..., ge=1, le=10)
    score_to: int = Field(..., ge=1, le=10)
    profile_name: str = Field(..., min_length=1, max_length=80)
    liq_min_bps: int = Field(..., ge=0, le=10000)
    liq_target_bps: int = Field(..., ge=0, le=10000)
    liq_max_bps: int = Field(..., ge=0, le=10000)
    bonds_min_bps: int = Field(..., ge=0, le=10000)
    bonds_target_bps: int = Field(..., ge=0, le=10000)
    bonds_max_bps: int = Field(..., ge=0, le=10000)
    equity_min_bps: int = Field(..., ge=0, le=10000)
    equity_target_bps: int = Field(..., ge=0, le=10000)
    equity_max_bps: int = Field(..., ge=0, le=10000)
    real_estate_min_bps: int = Field(..., ge=0, le=10000)
    real_estate_target_bps: int = Field(..., ge=0, le=10000)
    real_estate_max_bps: int = Field(..., ge=0, le=10000)
    alt_min_bps: int = Field(..., ge=0, le=10000)
    alt_target_bps: int = Field(..., ge=0, le=10000)
    alt_max_bps: int = Field(..., ge=0, le=10000)
    equity_minimum_bps: int = Field(0, ge=0, le=10000)
    max_risky_fraction_bps: int = Field(..., ge=0, le=10000)

    @model_validator(mode="after")
    def _validate_bands_and_sum(self):
        if not (1 <= self.score_from <= self.score_to <= 10):
            raise ValueError(f"score_from ({self.score_from}) muss <= score_to ({self.score_to}) und in [1,10] sein")
        target_sum = (
            self.liq_target_bps + self.bonds_target_bps + self.equity_target_bps
            + self.real_estate_target_bps + self.alt_target_bps
        )
        if abs(target_sum - 10000) > 5:  # ±0.05% Toleranz
            raise ValueError(f"Summe Target-Quoten muss 10000 bps (100%) sein, ist {target_sum}")
        for prefix in ("liq", "bonds", "equity", "real_estate", "alt"):
            mn = getattr(self, f"{prefix}_min_bps")
            tg = getattr(self, f"{prefix}_target_bps")
            mx = getattr(self, f"{prefix}_max_bps")
            if not (mn <= tg <= mx):
                raise ValueError(f"{prefix}: min({mn}) <= target({tg}) <= max({mx}) verletzt")
        if self.equity_minimum_bps > self.equity_max_bps:
            raise ValueError(f"equity_minimum_bps ({self.equity_minimum_bps}) darf equity_max_bps ({self.equity_max_bps}) nicht überschreiten")
        return self


FeeKey = Literal[
    "default_advisory_fee_bps", "management_fee_bps", "custody_fee_bps",
    "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps",
]


class FeeScheduleInput(BaseModel):
    """H-324 P1-1 (d): Gebuehrenstaffel (H-314 §2). Stufen ``[bis_rappen|null,
    bps]`` (letzte offen), Minimum und Pauschale in Rappen. Die inhaltliche
    Pruefung (FEE_SCHEDULE_INVALID) macht ``core.fee_agreement`` -- eine Regel."""

    model_config = ConfigDict(extra="forbid", strict=True)

    applies_to: Literal["management_fee_bps", "default_advisory_fee_bps"]
    mode: Literal["marginal", "whole"]
    tiers: list[list[Optional[int]]] = Field(..., min_length=1, max_length=20)
    minimum_fee_rappen: Optional[int] = Field(None, ge=0)
    flat_fee_rappen: Optional[int] = Field(None, ge=0)
    # H-329 N1: Waehrung der Betraege; Format prueft core.fee_agreement (eine Regel).
    currency: str = Field("CHF", min_length=3, max_length=3)


class FeeAgreementInput(BaseModel):
    """H-206 S3: typisierte Gebuehrenvereinbarung (Basispunkte, keine Defaults).

    Leer = nicht erfasst; ``0`` = bewusst keine Gebuehr; ``not_applicable``
    = ausdruecklich nicht anwendbar. Unbekannte Felder werden abgelehnt."""

    model_config = ConfigDict(extra="forbid", strict=True)

    default_advisory_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    management_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    custody_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    platform_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    onboarding_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    entry_fee_bps: Optional[int] = Field(None, ge=0, le=10000)
    not_applicable: list[FeeKey] = Field(default_factory=list)
    schedule: Optional[FeeScheduleInput] = None  # H-324 P1-1 (d)

    @model_validator(mode="after")
    def _validate_agreement(self):
        try:
            normalize_fee_agreement(self.model_dump(exclude_none=True))
        except FeeAgreementInvalid as exc:
            raise ValueError(str(exc)) from exc
        return self

    def to_fee_model_json(self) -> Optional[str]:
        return fee_model_json_from_agreement(normalize_fee_agreement(self.model_dump(exclude_none=True)))


def _strict_fee_model_json(value: Optional[str]) -> Optional[str]:
    """H-206 S3: ``fee_model_json`` nur noch kanonisch und streng geprueft
    (keine Aliase, keine unbekannten Schluessel, ganze bps 0..10000)."""
    if value is None:
        return None
    try:
        agreement = parse_fee_model_json(value, allow_legacy=False)
    except FeeAgreementInvalid as exc:
        raise ValueError(str(exc)) from exc
    return fee_model_json_from_agreement(agreement)


class OptimizerPolicyCreate(BaseModel):
    policy_name: str = Field(..., min_length=1, max_length=120)
    optimizer_engine: str = "goal_based_v1"
    max_real_estate_bps: int = Field(2000, ge=0, le=10000)
    max_alternatives_bps: int = Field(1000, ge=0, le=10000)
    min_liquidity_bps: int = Field(0, ge=0, le=10000)
    fee_model_json: Optional[str] = None
    fee_agreement: Optional[FeeAgreementInput] = None
    notes: Optional[str] = None
    house_matrix_rows: list[HouseMatrixRowInput] = Field(default_factory=list)

    @field_validator("fee_model_json")
    @classmethod
    def _validate_fee_model_json(cls, value):
        return _strict_fee_model_json(value)

    @model_validator(mode="after")
    def _merge_fee_agreement(self):
        if self.fee_agreement is not None:
            if self.fee_model_json is not None:
                raise ValueError("Bitte entweder fee_agreement oder fee_model_json angeben, nicht beides.")
            self.fee_model_json = self.fee_agreement.to_fee_model_json()
        return self

    @model_validator(mode="after")
    def _validate_score_coverage(self):
        # House-Matrix-Rows müssen Score 1..10 vollständig + ohne Lücken/Overlaps abdecken
        if not self.house_matrix_rows:
            # Leerer Create ist nur als Entwurf zulaessig; es werden KEINE
            # Default-Seeds angelegt. Aktivierung verlangt eine vollstaendige
            # House Matrix (POLICY-ACTIVATION-COMPLETENESS-001).
            return self
        rows = sorted(self.house_matrix_rows, key=lambda r: r.score_from)
        if rows[0].score_from != 1:
            raise ValueError(f"Erste House-Matrix-Row muss score_from=1 haben, ist {rows[0].score_from}")
        if rows[-1].score_to != 10:
            raise ValueError(f"Letzte House-Matrix-Row muss score_to=10 haben, ist {rows[-1].score_to}")
        for prev, curr in zip(rows, rows[1:]):
            if curr.score_from != prev.score_to + 1:
                raise ValueError(
                    f"Score-Lücke/Overlap zwischen score_to={prev.score_to} und nächstem "
                    f"score_from={curr.score_from} (erwarte {prev.score_to + 1})"
                )
        return self


class OptimizerPolicyUpdate(BaseModel):
    """Editiert nur Policy-Level-Felder. House-Matrix-Rows via separatem Endpoint."""
    policy_name: Optional[str] = None
    optimizer_engine: Optional[str] = None
    max_real_estate_bps: Optional[int] = Field(None, ge=0, le=10000)
    max_alternatives_bps: Optional[int] = Field(None, ge=0, le=10000)
    min_liquidity_bps: Optional[int] = Field(None, ge=0, le=10000)
    fee_model_json: Optional[str] = None
    fee_agreement: Optional[FeeAgreementInput] = None
    notes: Optional[str] = None

    @field_validator("fee_model_json")
    @classmethod
    def _validate_fee_model_json(cls, value):
        return _strict_fee_model_json(value)

    @model_validator(mode="after")
    def _merge_fee_agreement(self):
        if self.fee_agreement is not None:
            if self.fee_model_json is not None:
                raise ValueError("Bitte entweder fee_agreement oder fee_model_json angeben, nicht beides.")
            # Eine leere Vereinbarung loescht die Saetze ausdruecklich ("{}"),
            # statt als "nicht gesetzt" ignoriert zu werden.
            self.fee_model_json = self.fee_agreement.to_fee_model_json() or "{}"
        return self


class HouseMatrixRowsReplace(BaseModel):
    """Bulk-Update: ersetzt ALLE Rows einer Policy auf einmal (Atomic)."""
    rows: list[HouseMatrixRowInput] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _validate_score_coverage(self):
        rows = sorted(self.rows, key=lambda r: r.score_from)
        if rows[0].score_from != 1:
            raise ValueError(f"Erste Row muss score_from=1 haben")
        if rows[-1].score_to != 10:
            raise ValueError(f"Letzte Row muss score_to=10 haben")
        for prev, curr in zip(rows, rows[1:]):
            if curr.score_from != prev.score_to + 1:
                raise ValueError(
                    f"Score-Lücke/Overlap zwischen {prev.score_to} und {curr.score_from}"
                )
        return self


class OptimizerPolicyResponse(BaseResponse):
    id: str
    policy_name: str
    version: int
    is_current: int
    valid_from: str
    valid_to: Optional[str] = None
    optimizer_engine: str
    max_real_estate_bps: int
    max_alternatives_bps: int
    min_liquidity_bps: int
    fee_model_json: Optional[str] = None
    notes: Optional[str] = None
    created_by: str
    created_at: str
    updated_at: str
    # H-206: kanonisch gelesene Gebuehrenvereinbarung (Aliase migriert) und
    # IC-Freigabe-Bindung der Risikoparameter (nur Anzeige; massgeblich ist
    # core/risk_parameter_set.py::ic_release_for).
    fee_agreement: Optional[dict] = None
    fee_agreement_error: Optional[str] = None
    ic_release_ref: Optional[str] = None
    ic_released_at: Optional[str] = None

    @model_validator(mode="after")
    def _read_fee_agreement(self):
        if self.fee_agreement is None and self.fee_agreement_error is None:
            try:
                self.fee_agreement = parse_fee_model_json(self.fee_model_json, allow_legacy=True)
            except FeeAgreementInvalid as exc:
                self.fee_agreement_error = str(exc)
        return self


class FeeSchedulePreviewRequest(BaseModel):
    """H-324 P1-1 (d): Vorschau der Staffel fuer einen Beispielbetrag (Admin)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    fee_agreement: dict
    amount_rappen: int = Field(..., ge=1, le=10**13)


class FeeSchedulePreviewResponse(BaseModel):
    valid: bool
    reason_code: Optional[str] = None
    message: Optional[str] = None
    fee_rappen: Optional[int] = None
    effective_bps: Optional[int] = None
    text: Optional[str] = None
    tiers_text: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)


# ── H-324 P2-9: typisierte Backtest-Antwort (W4-2 relative Kennzahlen) ───────
# ``extra="allow"``: die bestehende, untypisierte Antwort bleibt vollstaendig;
# typisiert sind die neuen Bloecke (OpenAPI/TS-Typen fuer App und Reporting).

class _BacktestOpen(BaseModel):
    model_config = ConfigDict(extra="allow")


class BacktestWindowOut(_BacktestOpen):
    label: str
    start_year: Optional[int] = None
    end_year: Optional[int] = None
    years: Optional[int] = None
    # H-340 C-H340-04: fehlende volle gemeinsame Jahre in der Spanne (nur Standard).
    gap_years: list[int] = Field(default_factory=list)
    span_text: Optional[str] = None  # H-340: Zeitraum als Kundentext
    reason_code: Optional[str] = None
    note: Optional[str] = None


class BacktestWindowsOut(_BacktestOpen):
    full_years: Optional[int] = None  # Anzahl voller Kalenderjahre
    standard: Optional[BacktestWindowOut] = None
    rolling_5: Optional[BacktestWindowOut] = None
    rolling_10: Optional[BacktestWindowOut] = None


class BacktestNotShownOut(_BacktestOpen):
    reason_code: str
    keys: list[str] = Field(default_factory=list)
    text: str


class BacktestRelativeBasisOut(_BacktestOpen):
    periods: Optional[int] = None
    periods_per_year: Optional[int] = None
    active_mean_bps: Optional[float] = None
    te_bps: Optional[int] = None
    ir_x100: Optional[int] = None
    cagr_diff_bps: Optional[int] = None
    reason_code: Optional[str] = None
    ir_status: Optional[dict] = None
    note: Optional[str] = None
    not_shown: Optional[BacktestNotShownOut] = None


class BacktestRelativeWindowOut(_BacktestOpen):
    gross: Optional[BacktestRelativeBasisOut] = None
    net: Optional[BacktestRelativeBasisOut] = None


class BacktestRelativeMetricsOut(_BacktestOpen):
    available: bool
    note: Optional[str] = None
    daily_note: Optional[str] = None
    standard: Optional[BacktestRelativeWindowOut] = None
    rolling_5: Optional[BacktestRelativeWindowOut] = None
    rolling_10: Optional[BacktestRelativeWindowOut] = None


class BacktestAnnualRowOut(_BacktestOpen):
    year: int
    strategy_gross_bps: int
    strategy_net_bps: int
    benchmark_gross_bps: Optional[int] = None
    benchmark_net_bps: Optional[int] = Field(
        None,
        description=(
            "Benchmark auf der Netto-Seite des Vergleichs. Ohne eigene Benchmark-Gebuehr gleich "
            "benchmark_gross_bps (Beschriftung «vor Gebuehren»); dann ist comparison.net_equivalent "
            "false und active_net_bps null (H-336, docs/methodology/2026-12-27-gebuehrenstaffel-waehrung.md)."
        ),
    )
    active_gross_bps: Optional[int] = None
    active_net_bps: Optional[int] = None


class BacktestAnnualTableOut(_BacktestOpen):
    rows: list[BacktestAnnualRowOut] = Field(default_factory=list)
    rounding_note: bool = False
    rounding_note_text: Optional[str] = None
    intro_text: Optional[str] = None  # H-340: nennt eine Lücke statt «jedes Kalenderjahr»
    partial_periods: list[dict] = Field(default_factory=list)


class BacktestComparisonOut(_BacktestOpen):
    net_equivalent: bool
    reason_code: Optional[str] = None
    text: Optional[str] = None
    not_shown_text: Optional[str] = None
    group_labels: dict[str, str] = Field(default_factory=dict)
    benchmark_labels: dict[str, str] = Field(default_factory=dict)


class BacktestFeeScheduleOut(_BacktestOpen):
    start_effective_bps: int
    vat_rate_bps: Optional[int] = None
    text: str


class StrategyBacktestResponse(_BacktestOpen):
    mandate_id: Optional[str] = None
    windows: Optional[BacktestWindowsOut] = None
    annual_table: Optional[BacktestAnnualTableOut] = None
    relative_metrics: Optional[BacktestRelativeMetricsOut] = None
    comparison: Optional[BacktestComparisonOut] = None
    fee_schedule: Optional[BacktestFeeScheduleOut] = None


class OptimizerPolicyDetailResponse(OptimizerPolicyResponse):
    house_matrix_rows: list[HouseMatrixResponse] = Field(default_factory=list)


class CapitalMarketAssumptionCreate(BaseModel):
    assumption_set_name: str = "Standard"
    valid_from: str
    valid_until: Optional[str] = None
    bonds_chf_ig_return_bps: Optional[int] = None
    bonds_chf_ig_vol_bps: Optional[int] = None
    bonds_fx_hedged_return_bps: Optional[int] = None
    bonds_fx_hedged_vol_bps: Optional[int] = None
    bonds_hy_return_bps: Optional[int] = None
    bonds_hy_vol_bps: Optional[int] = None
    equity_ch_return_bps: Optional[int] = None
    equity_ch_vol_bps: Optional[int] = None
    equity_intl_return_bps: Optional[int] = None
    equity_intl_vol_bps: Optional[int] = None
    equity_em_return_bps: Optional[int] = None
    equity_em_vol_bps: Optional[int] = None
    real_estate_ch_return_bps: Optional[int] = None
    real_estate_ch_vol_bps: Optional[int] = None
    alternatives_gold_return_bps: Optional[int] = None
    alternatives_gold_vol_bps: Optional[int] = None
    liquidity_return_bps: Optional[int] = None
    liquidity_vol_bps: Optional[int] = None
    inflation_path_json: Optional[str] = None
    correlation_matrix_json: Optional[str] = None
    sub_asset_class_assumptions_json: Optional[str] = None
    # Sprint 6 Phase 2 (2026-05-17): Nelson-Siegel Yield-Curve fuer Bonds.
    # Wenn alle 4 gesetzt: Engine nutzt yield_at(maturity) statt fixe Returns.
    bonds_ns_beta0_bps: Optional[int] = None
    bonds_ns_beta1_bps: Optional[int] = None
    bonds_ns_beta2_bps: Optional[int] = None
    bonds_ns_lambda_x100: Optional[int] = None
    # Sprint 7 (2026-05-17): KGV-Mean-Reversion fuer Equity-Returns.
    # Wenn alle 3 gesetzt: Engine addiert MR-Adjustment auf equity_*_return_bps.
    equity_kgv_current_x10: Optional[int] = None
    equity_kgv_fair_x10: Optional[int] = None
    equity_kgv_alpha_x100: Optional[int] = None
    # Sprint 8 (2026-05-17): Risikopraemien-Modell fuer RE + Alternatives.
    # Wenn gesetzt UND NS-Curve aktiv: re_return = NS.short_rate + premium.
    real_estate_risk_premium_bps: Optional[int] = None
    alternatives_risk_premium_bps: Optional[int] = None
    equities_skewness_bps: Optional[int] = None
    equities_excess_kurt_bps: Optional[int] = None
    bonds_skewness_bps: Optional[int] = None
    bonds_excess_kurt_bps: Optional[int] = None
    real_estate_skewness_bps: Optional[int] = None
    real_estate_excess_kurt_bps: Optional[int] = None
    alternatives_skewness_bps: Optional[int] = None
    alternatives_excess_kurt_bps: Optional[int] = None
    liquidity_skewness_bps: Optional[int] = None
    liquidity_excess_kurt_bps: Optional[int] = None
    source: Optional[str] = "Portfolio Management intern"
    source_date: Optional[str] = None
    notes: Optional[str] = None
    # Jurisdiction-aware CMA fields are writable/versioned model inputs, not
    # response-only metadata. Omitting them here made a partial DE update drop
    # all home-market moments in the next current snapshot.
    status: Optional[Literal[
        "provisional", "data_derived", "committee_approved"
    ]] = None
    source_detail: Optional[str] = None
    computed_at: Optional[str] = None
    computed_by: Optional[str] = None
    equity_home_return_bps: Optional[int] = None
    equity_home_vol_bps: Optional[int] = None
    bonds_home_ig_return_bps: Optional[int] = None
    bonds_home_ig_vol_bps: Optional[int] = None
    real_estate_home_return_bps: Optional[int] = None
    real_estate_home_vol_bps: Optional[int] = None

    @field_validator(
        "bonds_chf_ig_return_bps",
        "bonds_chf_ig_vol_bps",
        "bonds_fx_hedged_return_bps",
        "bonds_fx_hedged_vol_bps",
        "bonds_hy_return_bps",
        "bonds_hy_vol_bps",
        "equity_ch_return_bps",
        "equity_ch_vol_bps",
        "equity_intl_return_bps",
        "equity_intl_vol_bps",
        "equity_em_return_bps",
        "equity_em_vol_bps",
        "real_estate_ch_return_bps",
        "real_estate_ch_vol_bps",
        "alternatives_gold_return_bps",
        "alternatives_gold_vol_bps",
        "liquidity_return_bps",
        "liquidity_vol_bps",
        "equity_home_return_bps",
        "equity_home_vol_bps",
        "bonds_home_ig_return_bps",
        "bonds_home_ig_vol_bps",
        "real_estate_home_return_bps",
        "real_estate_home_vol_bps",
        "real_estate_risk_premium_bps",
        "alternatives_risk_premium_bps",
        "equities_skewness_bps",
        "equities_excess_kurt_bps",
        "bonds_skewness_bps",
        "bonds_excess_kurt_bps",
        "real_estate_skewness_bps",
        "real_estate_excess_kurt_bps",
        "alternatives_skewness_bps",
        "alternatives_excess_kurt_bps",
        "liquidity_skewness_bps",
        "liquidity_excess_kurt_bps",
        mode="before",
    )
    @classmethod
    def _reject_boolean_market_inputs(cls, value):
        if isinstance(value, bool):
            raise ValueError("CMA-Renditen müssen als Basispunkte erfasst werden.")
        return value

    @field_validator(
        "bonds_ns_beta0_bps",
        "bonds_ns_beta1_bps",
        "bonds_ns_beta2_bps",
        "bonds_ns_lambda_x100",
        "equity_kgv_current_x10",
        "equity_kgv_fair_x10",
        "equity_kgv_alpha_x100",
        mode="before",
    )
    @classmethod
    def _reject_boolean_advanced_model_parameters(cls, value):
        if isinstance(value, bool):
            raise ValueError(
                "Advanced-CMA-Modellparameter müssen numerisch skaliert "
                "erfasst werden."
            )
        return value

    @model_validator(mode="after")
    def _validate_cma(self):
        # SCHEMA-03: Volatilitäten dürfen NICHT negativ sein — eine negative Varianz
        # erzeugt in der Kovarianz-/Cholesky-Konstruktion der Monte-Carlo NaN/komplexe
        # Werte (stiller Fehler statt klarer 422). Returns/Prämien dürfen negativ sein.
        _vol_fields = (
            "bonds_chf_ig_vol_bps", "bonds_fx_hedged_vol_bps", "bonds_hy_vol_bps",
            "equity_ch_vol_bps", "equity_intl_vol_bps", "equity_em_vol_bps",
            "real_estate_ch_vol_bps", "alternatives_gold_vol_bps", "liquidity_vol_bps",
            "equity_home_vol_bps", "bonds_home_ig_vol_bps",
            "real_estate_home_vol_bps",
        )
        # Kontrollrunde 2026-09-23: nur eine UNTERE Schranke war je Feld
        # geprueft -- ein Tippfehler (Prozent statt Basispunkte, zusaetzliche
        # Nullen, z.B. 500000 statt 500) passierte klaglos und floss
        # unbegrenzt in jede nachfolgende Optimierung/Simulation ein.
        # Grosszuegig genug fuer jede fachlich plausible 10-Jahres-Annahme,
        # eng genug fuer eine zuverlaessige Tippfehler-Erkennung.
        _RETURN_MAX_BPS = 10_000  # +100% p.a.
        _VOL_MAX_BPS = 20_000  # 200% p.a.
        for f in _vol_fields:
            v = getattr(self, f, None)
            if v is not None and v < 0:
                raise ValueError(f"{f} darf nicht negativ sein (Volatilität >= 0).")
            if v is not None and v > _VOL_MAX_BPS:
                raise ValueError(
                    f"{f}={v} unplausibel hoch (Maximum {_VOL_MAX_BPS} bps / "
                    "200%) -- Tippfehler pruefen."
                )
        for field_name in type(self).model_fields:
            if not field_name.endswith("_return_bps"):
                continue
            value = getattr(self, field_name, None)
            if value is not None and value <= -10_000:
                raise ValueError(
                    f"{field_name} muss grösser als -100 % sein."
                )
            if value is not None and value > _RETURN_MAX_BPS:
                raise ValueError(
                    f"{field_name}={value} unplausibel hoch (Maximum "
                    f"{_RETURN_MAX_BPS} bps / +100%) -- Tippfehler pruefen."
                )
        if self.valid_until is not None and self.valid_from and self.valid_until < self.valid_from:
            raise ValueError("valid_until darf nicht vor valid_from liegen.")
        # Shared strict parser: missing optional payloads remain valid, while
        # any present malformed/non-finite/non-PSD model input fails before DB
        # persistence. Runtime engines call the exact same parser.
        parse_correlation_matrix_json(self.correlation_matrix_json)
        # ADR-6a (CMA-INFLATION-PATH-DOMAIN-001): inflation_path_json war das
        # EINZIGE optionale CMA-JSON-Feld ohne gemeinsamen Parser -- als
        # freier String durchgereicht, mit Wertebereich und Jahresform
        # ungeprueft. Eine Reihe von -20000 bps (-200 %/Jahr) drehte damit
        # die Verbindlichkeit eines realen Ausgabenziels ins Negative.
        parse_inflation_path_json(self.inflation_path_json)
        parse_sub_asset_class_assumptions_json(
            self.sub_asset_class_assumptions_json,
            require_complete=False,
        )
        validate_nelson_siegel_parameters(self)
        validate_equity_kgv_parameters(self)
        return self


class CapitalMarketAssumptionResponse(BaseResponse):
    id: str
    assumption_set_name: str
    version: int
    valid_from: str
    valid_until: Optional[str]
    is_current: int
    bonds_chf_ig_return_bps: Optional[int]
    bonds_chf_ig_vol_bps: Optional[int]
    bonds_fx_hedged_return_bps: Optional[int]
    bonds_fx_hedged_vol_bps: Optional[int]
    bonds_hy_return_bps: Optional[int]
    bonds_hy_vol_bps: Optional[int]
    equity_ch_return_bps: Optional[int]
    equity_ch_vol_bps: Optional[int]
    equity_intl_return_bps: Optional[int]
    equity_intl_vol_bps: Optional[int]
    equity_em_return_bps: Optional[int]
    equity_em_vol_bps: Optional[int]
    real_estate_ch_return_bps: Optional[int]
    real_estate_ch_vol_bps: Optional[int]
    alternatives_gold_return_bps: Optional[int]
    alternatives_gold_vol_bps: Optional[int]
    liquidity_return_bps: Optional[int]
    liquidity_vol_bps: Optional[int]
    inflation_path_json: Optional[str]
    correlation_matrix_json: Optional[str]
    sub_asset_class_assumptions_json: Optional[str]
    # Sprint 6 Phase 2: Nelson-Siegel Yield-Curve fuer Bonds
    bonds_ns_beta0_bps: Optional[int] = None
    bonds_ns_beta1_bps: Optional[int] = None
    bonds_ns_beta2_bps: Optional[int] = None
    bonds_ns_lambda_x100: Optional[int] = None
    # Sprint 7: KGV-Mean-Reversion fuer Equity-Returns
    equity_kgv_current_x10: Optional[int] = None
    equity_kgv_fair_x10: Optional[int] = None
    equity_kgv_alpha_x100: Optional[int] = None
    # Sprint 8: Risikopraemien fuer RE + Alternatives
    real_estate_risk_premium_bps: Optional[int] = None
    alternatives_risk_premium_bps: Optional[int] = None
    equities_skewness_bps: Optional[int] = None
    equities_excess_kurt_bps: Optional[int] = None
    bonds_skewness_bps: Optional[int] = None
    bonds_excess_kurt_bps: Optional[int] = None
    real_estate_skewness_bps: Optional[int] = None
    real_estate_excess_kurt_bps: Optional[int] = None
    alternatives_skewness_bps: Optional[int] = None
    alternatives_excess_kurt_bps: Optional[int] = None
    liquidity_skewness_bps: Optional[int] = None
    liquidity_excess_kurt_bps: Optional[int] = None
    source: Optional[str]
    source_date: Optional[str] = None
    notes: Optional[str]
    created_at: str
    # WP3 (Jurisdiktions-Verwaltung + CMA-Freigabe, 2026-07-31): additive
    # Felder aus WP1 (models/allocation.py::CapitalMarketAssumption), damit
    # /jurisdictions/{code}/cma/compute-candidate und
    # /capital-market-assumptions/{id}/approve die vollstaendige Zeile
    # zurueckgeben koennen. NULL fuer alle Bestands-CH-Zeilen (Backwards-
    # Compat, kein Verhaltens-Change fuer bestehende Response-Konsumenten).
    jurisdiction: Optional[str] = None
    status: Optional[str] = None
    source_detail: Optional[str] = None
    computed_at: Optional[str] = None
    computed_by: Optional[str] = None
    equity_home_return_bps: Optional[int] = None
    equity_home_vol_bps: Optional[int] = None
    bonds_home_ig_return_bps: Optional[int] = None
    bonds_home_ig_vol_bps: Optional[int] = None
    real_estate_home_return_bps: Optional[int] = None
    real_estate_home_vol_bps: Optional[int] = None
    tenant_id: Optional[str] = None


class SubAssetClassAssumptionResponse(BaseModel):
    asset_class: str
    sub_asset_class: str
    expected_return_bps: int
    expected_volatility_bps: int
    source: str
    # LIQUIDITY-INSTRUMENT-MODEL-001: nur bei nicht freigegebenem Code-Default.
    approval_status: Optional[str] = None
    evidence_sha256: Optional[str] = None


class AllocationBandOverridePayload(BaseModel):
    # extra="forbid": ein Tippfehler im Feldnamen (z.B. "target_bp" statt
    # "target_bps") ueberlebte bisher unbemerkt als wirkungslose Zusatz-Info.
    model_config = ConfigDict(extra="forbid")

    # bps im gueltigen Bereich 0..10000 (0..100%). Ohne diese Guards erreichten
    # negative/ueberzogene/verdrehte Band-Overrides den Optimizer und erzeugten eine
    # unloesbare oder korrupte Restriktion.
    min_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    target_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    max_bps: Optional[int] = Field(default=None, ge=0, le=10000)

    @field_validator("min_bps", "target_bps", "max_bps", mode="before")
    @classmethod
    def validate_strict_bps_type(cls, value):
        if value is not None and type(value) is not int:
            raise ValueError("Band-bps muessen ganze Zahlen sein")
        return value

    @model_validator(mode="after")
    def validate_band_order(self):
        lo, tg, hi = self.min_bps, self.target_bps, self.max_bps
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"min_bps ({lo}) darf max_bps ({hi}) nicht ueberschreiten")
        if tg is not None:
            if lo is not None and tg < lo:
                raise ValueError(f"target_bps ({tg}) darf nicht unter min_bps ({lo}) liegen")
            if hi is not None and tg > hi:
                raise ValueError(f"target_bps ({tg}) darf nicht ueber max_bps ({hi}) liegen")
        return self


class AllocationPreferencesPayload(BaseModel):
    # extra="forbid": ein unbekannter Top-Level-Key blieb bisher stillschweigend
    # wirkungslos liegen (z.B. Tippfehler oder veraltetes Frontend-Feld).
    model_config = ConfigDict(extra="forbid")

    policy: dict = Field(default_factory=dict)
    tilts: dict = Field(default_factory=dict)
    product: dict = Field(default_factory=dict)
    limits: dict = Field(default_factory=dict)
    geo: dict = Field(default_factory=dict)
    assetClasses: dict = Field(default_factory=dict)
    bands: dict[str, AllocationBandOverridePayload] = Field(default_factory=dict)
    simulation: dict = Field(default_factory=dict)
    # BAND-DEVIATION-REASON-REQUIRED-001 (Produktentscheid 2026-10-14): eine
    # Mandatsbandbreite ausserhalb der Hausmatrix-Bandbreite des Risikoprofils
    # braucht eine dokumentierte Begruendung. Hier nur Typ/Laenge -- die
    # Qualitaetspruefung (validate_override_reason_quality) sitzt im
    # Freigabe-Gate, damit Entwuerfe weiterhin berechnet werden koennen.
    # None wird von _normalize_preferences() aus dem Snapshot entfernt.
    bandDeviationReason: Optional[str] = Field(default=None, max_length=2000)

    # CMA-CURRENCY-GUARD-001: dokumentierte Bestaetigung des Beraters, dass
    # die Strategie trotz Kapitalmarktannahmen in fremder Waehrungsbasis
    # freigegeben werden soll. Qualitaetspruefung im Freigabe-Gate.
    cmaCurrencyMismatchReason: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("bandDeviationReason", "cmaCurrencyMismatchReason", mode="before")
    @classmethod
    def validate_band_deviation_reason_type(cls, value, info):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{info.field_name} muss ein Text sein")
        return value

    # ESG-PREMIUM-CRITERIA-001: Begruendung je Thema fuer "allow" (Pflicht)
    # bzw. optional fuer andere bewusste Abweichungen. Leer = Key wird von
    # services.portfolio_engine._normalize_preferences() nicht ausgegeben
    # (Drift-Stabilitaet des gespeicherten preferences_json-Snapshots).
    tiltReasons: dict = Field(default_factory=dict)

    @field_validator("policy")
    @classmethod
    def validate_policy(cls, value: dict) -> dict:
        for key, item in value.items():
            if key not in _VALID_POLICY_KEYS:
                raise ValueError(
                    f"Unbekannter Policy-Key '{key}' (erlaubt: {sorted(_VALID_POLICY_KEYS)})"
                )
            _validate_choice(
                section="policy",
                key=key,
                value=item,
                allowed=_VALID_POLICY_VALUES[key],
            )
        return value

    @field_validator("tilts")
    @classmethod
    def validate_tilts(cls, value: dict) -> dict:
        for key, mode in value.items():
            if key not in _VALID_TILT_KEYS:
                raise ValueError(
                    f"Unbekannter Tilt-Key '{key}' (erlaubt: {sorted(_VALID_TILT_KEYS)})"
                )
            _validate_choice(
                section="tilts",
                key=key,
                value=mode,
                allowed=_VALID_TILT_VALUES,
            )
        return value

    @field_validator("tiltReasons")
    @classmethod
    def validate_tilt_reasons(cls, value: dict) -> dict:
        for key, reason in value.items():
            if key not in _VALID_TILT_KEYS:
                raise ValueError(
                    f"Unbekannter tiltReasons-Key '{key}' (erlaubt: {sorted(_VALID_TILT_KEYS)})"
                )
            if not isinstance(reason, str):
                raise ValueError(f"tiltReasons.{key} muss ein Text sein")
            if len(reason) > _TILT_REASON_MAX_LENGTH:
                raise ValueError(
                    f"tiltReasons.{key} ist zu lang (max. {_TILT_REASON_MAX_LENGTH} Zeichen)"
                )
        return value

    @model_validator(mode="after")
    def validate_allow_reasons(self):
        """'Bewusst zulassen' ist eine dokumentationspflichtige Abweichung
        (FIDLEG Art. 13 / Greenwashing-Schutz): ohne qualitativ ausreichende
        Begruendung wird der Wert fail-closed abgelehnt -- gleiche Pruefung
        wie bei jedem anderen Berater-Override."""
        from services.override_reason_quality import (
            OverrideReasonQualityError,
            validate_override_reason_quality,
        )

        for key, mode in self.tilts.items():
            if mode != "allow":
                continue
            try:
                validate_override_reason_quality(self.tiltReasons.get(key))
            except OverrideReasonQualityError as exc:
                raise ValueError(
                    f"Tilt '{key}' = 'allow' (bewusst zulassen) verlangt eine dokumentierte "
                    f"Begruendung in tiltReasons.{key}: {exc}"
                ) from exc
        return self

    @field_validator("product")
    @classmethod
    def validate_product(cls, value: dict) -> dict:
        for key, item in value.items():
            if key not in _VALID_PRODUCT_KEYS:
                raise ValueError(
                    f"Unbekannter Product-Key '{key}' (erlaubt: {sorted(_VALID_PRODUCT_KEYS)})"
                )
            _validate_strict_bool(section="product", key=key, value=item)
        return value

    @field_validator("limits")
    @classmethod
    def validate_limits(cls, value: dict) -> dict:
        for key, item in value.items():
            if key not in _VALID_LIMITS_KEYS:
                raise ValueError(
                    f"Unbekannter Limits-Key '{key}' (erlaubt: {sorted(_VALID_LIMITS_KEYS)})"
                )
            if key in {"singlePosition", "singleIssuer", "maxIlliquid"}:
                _validate_number_range(
                    section="limits",
                    key=key,
                    value=item,
                    minimum=0,
                    maximum=100,
                    allow_empty=True,
                    percent=True,
                )
            else:
                _validate_number_range(
                    section="limits",
                    key=key,
                    value=item,
                    minimum=0,
                    allow_empty=True,
                    currency=True,
                )
        return value

    @field_validator("geo")
    @classmethod
    def validate_geo(cls, value: dict) -> dict:
        for key, item in value.items():
            if key not in _VALID_GEO_KEYS:
                raise ValueError(
                    f"Unbekannter Geo-Key '{key}' (erlaubt: {sorted(_VALID_GEO_KEYS)})"
                )
            _validate_strict_bool(section="geo", key=key, value=item)
        return value

    @field_validator("assetClasses")
    @classmethod
    def validate_asset_classes(cls, value: dict) -> dict:
        for key, item in value.items():
            if key not in _VALID_ASSET_CLASS_KEYS:
                raise ValueError(
                    f"Unbekannter AssetClasses-Key '{key}' (erlaubt: {sorted(_VALID_ASSET_CLASS_KEYS)})"
                )
            if key in _ASSET_CLASS_BOOLEAN_KEYS:
                _validate_strict_bool(section="assetClasses", key=key, value=item)
            elif key == "liquidityReserveTarget":
                _validate_number_range(
                    section="assetClasses",
                    key=key,
                    value=item,
                    minimum=0,
                    allow_empty=True,
                    currency=True,
                )
            else:
                _validate_choice(
                    section="assetClasses",
                    key=key,
                    value=item,
                    allowed=_VALID_ASSET_CLASS_CHOICES[key],
                )
        return value

    @field_validator("bands")
    @classmethod
    def validate_band_keys(cls, value: dict) -> dict:
        for key in value:
            if key not in _VALID_BAND_KEYS:
                raise ValueError(
                    f"Unbekannter Bandbreiten-Key '{key}' (erlaubt: {sorted(_VALID_BAND_KEYS)})"
                )
        return value

    @field_validator("simulation")
    @classmethod
    def validate_simulation(cls, value: dict) -> dict:
        value = {
            key: item
            for key, item in value.items()
            if key not in IGNORED_LEGACY_SIMULATION_KEYS
        }
        for key, item in value.items():
            if key not in _VALID_SIMULATION_KEYS:
                raise ValueError(
                    f"Unbekannter Simulation-Key '{key}' (erlaubt: {sorted(_VALID_SIMULATION_KEYS)})"
                )
            if key == "stressMultiplier":
                _validate_number_range(
                    section="simulation",
                    key=key,
                    value=item,
                    minimum=0.25,
                    maximum=2.5,
                )
            elif key == "rebalanceMode":
                _validate_choice(
                    section="simulation",
                    key=key,
                    value=item,
                    allowed=_VALID_REBALANCE_MODES,
                )
            elif key == "monteCarloRuns":
                # The runtime intentionally clamps legacy low/high requests to
                # 250..2500 paths. Preserve that public compatibility while
                # rejecting zero, negative, fractional and absurd payloads.
                _validate_integer_range(
                    section="simulation",
                    key=key,
                    value=item,
                    minimum=1,
                    maximum=1_000_000,
                )
            elif key == "transactionCostBps":
                _validate_integer_range(
                    section="simulation",
                    key=key,
                    value=item,
                    minimum=0,
                    maximum=200,
                )
            elif key in {"crisisMode", "crisisStrength"}:
                if key == "crisisMode" and type(item) is bool:
                    continue
                _validate_number_range(
                    section="simulation",
                    key=key,
                    value=item,
                    minimum=0,
                    maximum=1,
                )
            else:
                if type(item) is bool:
                    continue
                if not isinstance(item, str) or item.strip().lower() not in _VALID_BOOLEAN_SPELLINGS:
                    raise ValueError(
                        f"simulation.{key} muss true/false oder eine bekannte Bool-Schreibweise sein"
                    )
        return value


class BuildingBlockResponse(BaseResponse):
    id: str
    policy_id: str
    asset_class: str
    sub_asset_class: str
    universe: str
    advisory: int
    risky_fraction_bps: int
    contribution_standard_bps: Optional[int]
    contribution_alternative_bps: Optional[int]
    is_active: int
    created_at: str
    updated_at: str
    # REF-BASIS-001 (Codex-Audit 2026-09-05): additives Feld, damit
    # GET /building-blocks/current sichtbar macht, ob eine Zeile eine
    # geteilte (jurisdiction=None) oder laenderspezifische Referenzzeile ist
    # -- identisches Nullable-Pattern wie CapitalMarketAssumptionResponse.jurisdiction.
    jurisdiction: Optional[str] = None


class TargetAllocationGenerateRequest(BaseModel):
    preferences: Optional[AllocationPreferencesPayload] = None


# Phase 6: Sensitivity-Analyse fuer ein einzelnes Goal.
# OD-FE-2: nur 5 diskrete Stufen, +/-20% in 5%-Schritten = {-20,-10,0,10,20}.
_ALLOWED_SENSITIVITY_DELTAS = (-20, -10, 0, 10, 20)

# GOAL-SENSITIVITY-COMMON-BASELINE-001: die Obergrenze des Horizont-Deltas ist
# nicht nur eine Eingabepruefung, sondern bestimmt den Szenario-Horizont, auf
# dem die Engine den GEMEINSAMEN Monte-Carlo-Cube aller Slider-Schritte baut
# (services/portfolio_engine.py::evaluate_goal_sensitivity). Deshalb eine
# geteilte Konstante statt eines Literals an zwei Stellen: driften die beiden
# auseinander, akzeptiert die API ein Delta, fuer das der Cube zu kurz ist --
# und der Horizont-Slider wuerde wieder pro Schritt neu geseedet, genau der
# Befund, den dieser Mechanismus behebt.
MAX_SENSITIVITY_HORIZON_DELTA_YEARS = 10


class AllocationSensitivityRequest(BaseModel):
    goal_id: str
    target_delta_pct: int
    # Sprint U-P5 Fix H9: Horizon-Delta optional (Backwards-Compat: 0)
    horizon_delta_years: int = 0

    @model_validator(mode="after")
    def validate_delta(self):
        if self.target_delta_pct not in _ALLOWED_SENSITIVITY_DELTAS:
            allowed = ", ".join(str(d) for d in _ALLOWED_SENSITIVITY_DELTAS)
            raise ValueError(
                f"target_delta_pct muss einer von [{allowed}] sein "
                f"(erhalten: {self.target_delta_pct})"
            )
        limit = MAX_SENSITIVITY_HORIZON_DELTA_YEARS
        if self.horizon_delta_years < -limit or self.horizon_delta_years > limit:
            raise ValueError(
                f"horizon_delta_years muss in [-{limit}, +{limit}] sein "
                f"(erhalten: {self.horizon_delta_years})"
            )
        return self


class AllocationSensitivityResponse(BaseModel):
    goal_id: str
    delta_pct: int
    analysis_basis: str = (
        "live_reoptimization_common_scenarios_current_inputs_v3"
    )
    allocation_context_hash: Optional[str] = None
    live_model_input_hash: Optional[str] = None
    baseline_model_input_hash: Optional[str] = None
    modified_model_input_hash: Optional[str] = None
    # RESERVE-FUNDING-LEDGER-001: je Goal-Set kompilierter Reserve-Ledger.
    baseline_reserve_funding_ledger: Optional[dict] = None
    modified_reserve_funding_ledger: Optional[dict] = None
    scenario_pairing_basis: Optional[str] = None
    fx_basis: Optional[dict] = None
    capital_market_assumptions_id: Optional[str] = None
    solver_seed: Optional[int] = None
    wealth_basis: Optional[str] = None
    constraint_basis: Optional[str] = None
    external_foundation_basis: Optional[str] = None
    # Sprint U-P5 Fix H9: Horizon-Delta exponiert
    horizon_delta_years: int = 0
    horizon_years_baseline: Optional[int] = None
    horizon_years_new: Optional[int] = None
    solver_horizon_years_baseline: Optional[int] = None
    solver_horizon_years_new: Optional[int] = None
    # GOAL-SENSITIVITY-PUBLICATION-001: Optional, weil ein reines Renditeziel
    # keinen Zielbetrag hat. Vorher war das Feld Pflicht, und der Fallback in
    # evaluate_goal_sensitivity() fuellte es fuer Renditeziele mit dem rohen
    # bps-Wert -- die Classic-UI zeigte daraus "CHF 6" statt "6.00% p.a.".
    target_amount_rappen_baseline: Optional[int] = None
    target_amount_rappen_new: Optional[int] = None
    target_return_bps_baseline: Optional[int] = None
    target_return_bps_new: Optional[int] = None
    objective_value_milli_baseline: Optional[int]
    objective_value_milli_new: Optional[int]
    delta_objective_pct: Optional[float]
    # GOAL-SENSITIVITY-PUBLICATION-001: warum keine Richtungsaussage vorliegt.
    # Ein leeres delta_objective_pct ohne Begruendung ist im Frontend von
    # "0 % Veraenderung" nicht zu unterscheiden.
    delta_objective_unavailable_reason: Optional[str] = None
    weights_bps_baseline: dict[str, int]
    weights_bps_new: dict[str, int]
    status_baseline: str
    status_new: str


class AllocationBucketResponse(BaseModel):
    asset_class: str
    current_weight_bps: int
    current_amount_rappen: int
    target_weight_bps: int
    target_amount_rappen: int
    delta_weight_bps: int
    band_min_bps: int
    band_max_bps: int
    # KN5 / N-917R4-02: Basis des Ist-Vergleichs und die Liquiditaetsreserve
    # ausserhalb der Strategie (services/portfolio_engine_payload._bucket_rows).
    # ``current_weight_bps`` ist der Strategieanteil auf der Strategiebasis
    # (``current_strategy_amount_rappen``); ``current_amount_rappen`` bleibt der
    # tatsaechliche Bestand. Reservefelder nur bei Liquiditaet (sonst None).
    comparison_basis: Optional[str] = None
    current_strategy_amount_rappen: Optional[int] = None
    reserve_rappen: Optional[int] = None
    reserve_funded_rappen: Optional[int] = None
    reserve_gap_rappen: Optional[int] = None


class AllocationSubBucketResponse(BaseModel):
    asset_class: str
    sub_asset_class: str
    target_weight_bps: int
    within_bucket_weight_bps: Optional[int] = None
    risky_fraction_bps: Optional[int] = None
    rationale: str


class AssetClassAssumptionResponse(BaseModel):
    asset_class: str
    current_weight_bps: int
    target_weight_bps: int
    risky_fraction_bps: int
    expected_return_bps: int
    expected_volatility_bps: int
    liquidity_profile: str
    market_data_role: str


class AllocationSimulationEventResponse(BaseModel):
    year: int
    mode: str
    breached_buckets: list[str]
    turnover_rappen: int
    notes: str


class AllocationSimulationResponse(BaseModel):
    horizon_years: int
    start_year: int
    year_labels: list[int]
    rebalance_mode: str
    stress_multiplier: float
    current_mix_series_rappen: list[int]
    target_mix_series_rappen: list[int]
    downside_series_rappen: list[int]
    upside_series_rappen: list[int]
    real_target_series_rappen: list[int]
    inflation_series_bps: list[int]
    rebalancing_events: list[AllocationSimulationEventResponse]
    # RESERVE-FUNDING-LEDGER-001: SOLL-Pfade enthalten das Reservekonto (Konsumenten
    # schlagen external_reserve_rappen dann NICHT erneut auf).
    reserve_accounting_basis: Optional[str] = None
    external_reserve_balance_series_rappen: list[int] = Field(default_factory=list)
    # A-8: Vertrag der Serien oben. ``plan_scope_goal_outflows_v1``: die
    # Abfluesse aller Ausgabenziele sind abgezogen (wie im Faecher der
    # Pfadsimulation); Zusatz ``_after_wealth_tax``: nach modellierter
    # Vermoegenssteuer. ``goal_outflow_series_rappen[t]`` = abgezogene
    # Zielabfluesse im Kalenderjahr ``start_year + t`` -- fuer Konsumenten,
    # die eine eigene Vergleichslinie auf derselben Basis rechnen.
    projection_basis: Optional[str] = None
    goal_outflow_series_rappen: list[int] = Field(default_factory=list)


class GoalShortfallResponse(BaseModel):
    """R-00d (H-307 Q4): Fehlbetrag je Ziel aus dem gespeicherten Snapshot
    (core/goal_metric_contract.goal_shortfall_entries); dieselbe Quelle fuer
    App, Reporting und PDF. ``shortfall_p25_rappen`` None = nicht bewertet."""
    goal_id: str
    metric_id: str
    metric_label: str
    evaluation_status: str
    not_evaluated_reason: Optional[str] = None
    shortfall_p25_rappen: Optional[int] = None
    currency: Optional[str] = None
    as_of: Optional[str] = None
    value_basis: str
    value_basis_label: str
    target_value_mode: str
    cost_basis: dict = Field(default_factory=dict)
    snapshot_version: str
    # H-310c (7.1/7.5): Ziel, Quelle der Auswertung (optimizer|simulation) mit
    # ihrer Erfolgswahrscheinlichkeit (Bindung) und Bezugsgroesse.
    label: Optional[str] = None
    source: Optional[str] = None
    success_probability_ppm: Optional[int] = None
    reference_kind: Optional[str] = None
    reference_rappen: Optional[int] = None
    # mcq2 (P25): Anzeigewert auf die Genauigkeit der Simulation (>= 2 SE; 0 bleibt 0).
    shortfall_p25_display_rappen: Optional[int] = None


class GoalAnalysisResponse(BaseModel):
    goal_id: str
    label: str
    goal_type: str
    goal_scope: str
    value_mode: Optional[str] = None
    hardness: Optional[str] = None
    rank: int
    weight_bps: int
    target_amount_rappen: int
    target_wealth_rappen: Optional[int] = None
    target_return_bps: Optional[int] = None
    # H301-02: None = nicht bewertet (Faelligkeit nach Pfadende), nie 0 als Ersatz.
    projected_value_rappen: Optional[int] = None
    achievement_score: Optional[int] = None
    # P5c / N-930-01: M-3-Status (core/goal_metric_contract.GOAL_STATUS_DISPLAY),
    # ohne M-3 "nicht_bewertbar"; Wort und Farbe aus derselben Tabelle.
    status: str
    status_label: Optional[str] = None
    status_tone: Optional[str] = None
    status_color: Optional[str] = None
    status_bg: Optional[str] = None
    start_date: Optional[str] = None
    target_date: Optional[str] = None
    horizon_years: Optional[int] = None
    is_ongoing: Optional[int] = None
    frequency: Optional[str] = None
    timing_label: Optional[str] = None
    success_rate_pct: Optional[int] = None
    path_success_rate_pct: Optional[int] = None
    # mcq4 (N1): exakte IST-Wkt. (Zaehler/Nenner) -- Quelle DER Anzeige (format_probability).
    path_success_probability: Optional[float] = None
    # GOAL-STATUS-BY-SUCCESS-001: kanonische Erfolgs-Wkt. (Optimizer-Evidenz,
    # sonst Simulation) + Quelle; Gewicht wie im Bericht (Goal.weight_bps roh).
    success_probability: Optional[float] = None
    success_probability_pct: Optional[int] = None
    success_probability_source: Optional[str] = None
    success_weight_bps: Optional[int] = None
    funded_ratio_p50: Optional[float] = None
    median_achievement_pct: Optional[int] = None
    pessimistic_shortfall_rappen: Optional[int] = None
    evaluation_note: Optional[str] = None
    # H301-02: "evaluated" | "not_evaluated" (Grund typisiert, z.B. due_after_path_end).
    evaluation_status: Optional[str] = None
    not_evaluated_reason: Optional[str] = None
    projected_value_p10_rappen: Optional[int] = None
    projected_value_p50_rappen: Optional[int] = None
    projected_value_p90_rappen: Optional[int] = None
    # R-00d: gespeicherter Fehlbetrag (None = kein Snapshot fuer dieses Ziel).
    goal_shortfall: Optional[GoalShortfallResponse] = None
    # mcq2 (A1, CIO 01.01.2027): Nachbewertung -- Pfadzahl der Quelle, Genauigkeits-
    # satz je Quelle, Hinweis bei knappem Entscheid, Anzeigewert des Fehlbetrags.
    # Ohne Deklaration verwarf pydantic sie lautlos (App ohne Satz, Rohbetrag).
    success_probability_n_paths: Optional[int] = None
    success_precision_note: Optional[str] = None
    status_reevaluation_note: Optional[str] = None
    shortfall_p25_display_rappen: Optional[int] = None
    # mcq3 (B9): Ziel ohne Betrag ("no_amount_target") -> App zeigt SOLL und IST
    # «entfällt (kein Betrag)»; ohne Deklaration verwarf pydantic den Grund (IST mit CHF-Betrag).
    shortfall_not_evaluated_reason: Optional[str] = None


class MonteCarloGoalSummaryResponse(BaseModel):
    goal_id: str
    label: str
    years: int
    # H301-02: Kennzahlen None, wenn evaluation_status == "not_evaluated".
    success_rate_pct: Optional[int] = None
    funded_ratio_p50: Optional[float] = None
    median_achievement_pct: Optional[int] = None
    pessimistic_shortfall_rappen: Optional[int] = None
    projected_value_p10_rappen: Optional[int] = None
    projected_value_p50_rappen: Optional[int] = None
    projected_value_p90_rappen: Optional[int] = None
    score: Optional[int] = None
    evaluation_note: Optional[str] = None
    evaluation_status: Optional[str] = None
    not_evaluated_reason: Optional[str] = None
    # mcq2 (A1): Zaehler/Nenner der Zielmessung und Rundungsstufe des P25 (>= 2 SE).
    success_paths: Optional[int] = None
    sample_paths: Optional[int] = None
    shortfall_p25_display_step_rappen: Optional[int] = None


class MonteCarloResponse(BaseModel):
    model_basis: dict = Field(default_factory=dict)
    simulations: int
    seed: int
    horizon_years: int
    start_year: int
    year_labels: list[int]
    current_p10_series_rappen: list[int]
    current_p50_series_rappen: list[int]
    current_p90_series_rappen: list[int]
    target_p10_series_rappen: list[int]
    target_p50_series_rappen: list[int]
    target_p90_series_rappen: list[int]
    # F23: Total-Vermoegen-Pfade (Gesamtvermoegen inkl. Liabilities). Leer wenn
    # der Aufrufer kein total_summary uebergibt; ansonsten parallel zu den
    # advisory-Pfaden mit gleicher Zeitachse.
    total_current_p10_series_rappen: list[int] = Field(default_factory=list)
    total_current_p50_series_rappen: list[int] = Field(default_factory=list)
    total_current_p90_series_rappen: list[int] = Field(default_factory=list)
    total_target_p10_series_rappen: list[int] = Field(default_factory=list)
    total_target_p50_series_rappen: list[int] = Field(default_factory=list)
    total_target_p90_series_rappen: list[int] = Field(default_factory=list)
    current_annualized_return_p50_bps: int
    target_annualized_return_p50_bps: int
    target_var_95_1y_bps: int
    target_cvar_95_1y_bps: int
    target_loss_probability_1y_pct: int
    # H-399 D2: exaktes p = k/n je Anzeigequote; angezeigt wird nur
    # format_probability(p) (App fmtProb), nie das geklemmte *_pct.
    target_loss_probability_1y: Optional[float] = Field(default=None, ge=0, le=1)
    current_loss_probability_1y: Optional[float] = Field(default=None, ge=0, le=1)
    target_downside_probability: Optional[float] = Field(default=None, ge=0, le=1)
    target_depletion_probability: Optional[float] = Field(default=None, ge=0, le=1)
    current_depletion_probability: Optional[float] = Field(default=None, ge=0, le=1)
    target_max_drawdown_p50_bps: int
    target_max_drawdown_p95_bps: int
    target_downside_probability_pct: int
    # K-25a: 1-Jahres-Volatilitaet der Simulation (Nenner der Sharpe-Ratio wie
    # im PDF) und risikofreier Satz aus der CMA des Laufs samt Quelle. Fehlt
    # der Satz, weist die Anzeige keine Sharpe-Ratio aus (Grund im Feld
    # risk_free_missing_reason); es gibt keinen Ersatzwert.
    target_volatility_1y_bps: Optional[int] = None
    current_volatility_1y_bps: Optional[int] = None
    risk_free_bps: Optional[int] = None
    risk_free_source: Optional[str] = None
    risk_free_missing_reason: Optional[str] = None
    # DECUM-DEPLETION-001: #96 Verzehr-/Sequence-of-Returns-Kennzahl. Die Engine
    # (services/portfolio_engine_mc_simulation.py::_sequence_of_returns_depletion)
    # liefert diese vier Felder immer im Rohdict, aber pydantic v2's Default
    # extra="ignore" verwarf sie bisher lautlos, weil sie hier nie deklariert
    # waren -- das Frontend las dann "undefined" und rechnete es als 0% Verzehr-
    # Risiko (gefaehrlicher Falsch-Negativ). *_probability_pct ist Optional statt
    # ein hartes int, obwohl die Engine sie nie als None liefert: so bleibt ein
    # kuenftig fehlender Schluessel (z.B. Legacy-Cache) als "nicht verfuegbar"
    # sichtbar statt lautlos zu 0 zu werden. *_median_year ist None, wenn KEIN
    # simulierter Pfad vor Horizontende erschoepft war -- das ist ein valider,
    # haeufiger Fall (v.a. in der Akkumulation), keine fehlende Angabe.
    # H-316: Vergleich IST gegen SOLL (gleichwertig nur mit Gebuehr beider Seiten).
    comparison_label: Optional[str] = None
    target_depletion_probability_pct: Optional[int] = Field(default=None, ge=0, le=100)
    target_depletion_median_year: Optional[int] = None
    current_depletion_probability_pct: Optional[int] = Field(default=None, ge=0, le=100)
    current_depletion_median_year: Optional[int] = None
    goal_summaries: list[MonteCarloGoalSummaryResponse]
    current_goal_summaries: list[MonteCarloGoalSummaryResponse] = Field(default_factory=list)
    # RESERVE-FUNDING-LEDGER-001: SOLL-Pfade enthalten das Reservekonto (Konsumenten
    # schlagen external_reserve_rappen dann NICHT erneut auf).
    reserve_accounting_basis: Optional[str] = None
    external_reserve_balance_series_rappen: list[int] = Field(default_factory=list)
    # H-375 (mcq): Seed-/Ziehungs-/Kernversion, Rechennachweis (SHA-256 der
    # wirksamen Eingaben) und Grundlagen der Anzeige-Rundung (core/mc_precision.py).
    # Ohne Deklaration verwarf pydantic sie lautlos (wie DECUM-DEPLETION-001).
    seed_scheme: Optional[str] = None
    draw_scheme: Optional[str] = None
    mc_model_version: Optional[str] = None
    calculation_digest: Optional[str] = None
    display_precision: Optional[dict] = None
    # mcq2 (A1): Plan-Solvenz derselben Pfade (Zaehler, Nenner, Ziele).
    target_plan_solvency: Optional[dict] = None


class LiveRebalancingPositionResponse(BaseModel):
    id: str
    # H-306 AUD-DC-15: Titel ausserhalb der Empfehlung haben kein Produkt (None)
    # und tragen holding_origin "external_holding" (Aktion REVIEW).
    product_id: Optional[str] = None
    isin: Optional[str] = None
    holding_origin: Optional[str] = None
    product_name: str
    asset_class: str
    sub_asset_class: Optional[str] = None
    target_weight_bps: int
    # HANDOFF-MATH-001: SOLL auf der Live-Basis (IST + Delta = SOLL);
    # run_target_amount_rappen ist der historische Betrag des Runs.
    target_amount_rappen: int
    run_target_amount_rappen: Optional[int] = None
    current_weight_bps: int
    current_market_value_rappen: int
    delta_weight_bps: int
    rebalance_amount_rappen: int
    reference_price_date: Optional[str] = None
    reference_price_rappen: Optional[int] = None
    reference_recalibrated: bool = False
    latest_price_date: Optional[str] = None
    latest_price_rappen: Optional[int] = None
    price_change_bps: Optional[int] = None
    holding_present: bool = False
    holding_source: Optional[str] = None
    holding_as_of_date: Optional[str] = None
    holding_units_milli: Optional[int] = None
    current_units_milli: Optional[int] = None
    holding_market_value_rappen: Optional[int] = None
    holding_avg_cost_price_rappen: Optional[int] = None
    holding_depot_bank: Optional[str] = None
    holding_custody_account_number: Optional[str] = None
    holding_notes: Optional[str] = None
    valuation_basis: Optional[str] = None
    implied_units_milli: Optional[int] = None
    price_age_days: Optional[int] = None
    price_is_fresh: Optional[bool] = None
    rebalance_action: str
    rebalance_action_code: str
    rebalance_action_label: str


class LiveRebalancingBucketResponse(BaseModel):
    asset_class: str
    current_weight_bps: int
    target_weight_bps: int
    band_min_bps: int
    band_max_bps: int
    current_market_value_rappen: int
    target_market_value_rappen: int
    delta_weight_bps: int
    rebalance_amount_rappen: int
    breached: bool
    breach_bps: int
    # H-310b: Punktband = verlangte Reserve in CHF-Rappen (Toleranz +/- CHF 1).
    fixed_reserve_rappen: Optional[int] = None


class LiveRebalancingResponse(BaseModel):
    as_of_date: Optional[str] = None
    reference_anchor_date: Optional[str] = None
    methodology: str
    live_total_value_rappen: int
    priced_positions_count: int
    stale_positions_count: int
    missing_prices_count: int
    holding_positions_count: int = 0
    implied_positions_count: int = 0
    recalibrated_positions_count: int = 0
    turnover_required_rappen: int
    # H-306 AUD-DC-15: Fremdtitel in der Basis; external_unvalued_count > 0 =
    # Basis unvollstaendig (nicht bewertbare Titel fehlen darin).
    external_positions_count: int = 0
    external_total_value_rappen: int = 0
    external_unvalued_count: int = 0
    breached_asset_classes: list[str]
    action_summary: list[str]
    market_data_quality: dict = Field(default_factory=dict)
    bucket_drifts: list[LiveRebalancingBucketResponse]
    position_drifts: list[LiveRebalancingPositionResponse]


class OptimizerConstraintResponse(BaseModel):
    """V3 Sprint 1d (Plan §6): strukturierter Constraint-Slack pro Constraint.

    Nur in shadow_stochastic / stochastic Modus befuellt; sonst leere Liste.
    """
    code: str
    label: str
    value_bps: int
    limit_bps: int
    slack_bps: int
    is_binding: bool
    is_violated: bool


class OptimizerGoalDriverResponse(BaseModel):
    """V3 Sprint 1d (Plan §6): Goal-Driver fuer 'welches Ziel treibt den Solver'.

    rank ist der 1-basierte Rang in absteigender Sortierung (1 = groesster
    Treiber), gebildet aus dem ROHEN Beitrag -- nicht aus einem der Felder
    unten. Nur in shadow_stochastic / stochastic Modus befuellt.

    OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001 (2026-10-13)
    -------------------------------------------------------
    `services/portfolio_engine_optimizer_integration.py` berechnete das
    verlustfreie Paar (`_decimal`, `_binary64_hex`) bereits -- aber dieses
    Schema deklarierte es NICHT, und Pydantic verwirft unbekannte Felder beim
    Serialisieren STILL. Gemessen: beide Felder kamen nie an einem Konsumenten
    an, und der Monolith zeigte das verlustbehaftete Milli-Feld.

    Die Folge war die Pathologie, die das Audit beschreibt -- vier materiell
    verschiedene Zustaende mit demselben Nachweis:

        roh 0        -> milli 0     "vollstaendig erfuellt"
        roh 4e-12    -> milli 0     "minimaler Miss"
        roh 4e-5     -> milli 0     "kleiner materieller Shortfall"
        roh 0.00049  -> milli 0     "groesserer materieller Shortfall"

    Nachgemessen am echten Konverter: die verlustfreien Felder unterscheiden
    alle fuenf Testwerte (5 von 5), das Milli-Feld keinen (1 von 5).
    """
    goal_id: str
    label: str
    target_kind: str
    hardness_key: str
    weight_bps: int
    # LEGACY, deprecated: *1000 Fixed-Point. Kollabiert kleine, materiell
    # verschiedene Beitraege auf denselben Integer (auch auf 0). Bleibt fuer
    # bestehende Konsumenten unveraendert erhalten; fuer JEDE Entscheidung
    # oder Delta-Rechnung sind die beiden Felder darunter zu verwenden
    # (Zielvertrag Punkt 7 des Audits: nur als klar markiertes Legacy-Feld).
    weighted_objective_contribution_milli: Optional[int] = None
    # Kanonische verlustfreie Darstellung. `repr(float)` ist der kuerzeste
    # Dezimalstring, der den exakten binary64-Wert zurueckliest; `float.hex()`
    # ist bit-exakt. BEIDE sind None, wenn der Wert nicht endlich oder nicht
    # vorhanden ist -- ein ausdruecklicher "unavailable"-Zustand, der NICHT
    # als 0 gelesen werden darf (Zielvertrag Punkt 4: exakte Null,
    # positives Sub-Epsilon und unavailable bleiben verschiedene Zustaende).
    weighted_objective_contribution_decimal: Optional[str] = None
    weighted_objective_contribution_binary64_hex: Optional[str] = None
    rank: int
    # GOAL-ACHIEVABILITY-ATTRIBUTION-001 (Reparaturvertrag Punkt 5): was der
    # Beitrag ist -- der gewichtete Verlustterm dieses Ziels, ausdruecklich
    # KEIN marginaler/kausaler Zielanteil. Seit Engine v10 auf dem
    # priorisierten Scope des Ziels (derselbe Term wie im Solver); alte
    # gespeicherte Zeilen tragen weiter ``..._under_joint_path``.
    evaluation_scope: str = "weighted_loss_component_under_priority_scope"

    @model_validator(mode="after")
    def _lossless_pair_is_one_value(self):
        """OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001: Decimal und Hex sind EIN Wert.

        Beide fehlen (unavailable) oder beide sind da, endlich, kanonisch
        (``repr(float)`` bzw. ``float.hex()``) und bit-gleich -- inklusive
        Vorzeichen (``-0.0`` ist nicht ``0.0``). Zwei widerspruechliche
        "verlustfreie" Werte sind kein Nachweis.
        """
        decimal_text = self.weighted_objective_contribution_decimal
        hex_text = self.weighted_objective_contribution_binary64_hex
        if decimal_text is None and hex_text is None:
            return self
        if decimal_text is None or hex_text is None:
            raise ValueError("goal_driver_lossless_pair_incomplete")
        try:
            from_decimal = float(decimal_text)
            from_hex = float.fromhex(hex_text)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("goal_driver_lossless_pair_unparseable") from exc
        if not (math.isfinite(from_decimal) and math.isfinite(from_hex)):
            raise ValueError("goal_driver_lossless_pair_not_finite")
        if repr(from_decimal) != decimal_text or from_hex.hex() != hex_text:
            raise ValueError("goal_driver_lossless_pair_not_canonical")
        if from_decimal.hex() != hex_text:
            raise ValueError("goal_driver_lossless_pair_contradictory")
        return self


class AllocationMethodCandidateResponse(BaseModel):
    method: str
    role: str  # "active" | "shadow"
    status: Optional[str] = None
    weights_bps: dict[str, int]
    objective_value_milli: Optional[int] = None
    terminal_wealth_p10_rappen: Optional[int] = None
    terminal_wealth_p50_rappen: Optional[int] = None
    terminal_wealth_p90_rappen: Optional[int] = None
    feasible: Optional[bool] = None
    constraint_violations: list[str] = Field(default_factory=list)


class AllocationMethodComparisonResponse(BaseModel):
    """V3 Sprint 1 Shadow-Stochastic: Methodenvergleich House Matrix vs. Solver.

    Wird nur befuellt, wenn settings.optimizer_mode == 'shadow_stochastic'.
    objective_value_milli_* und objective_delta_pct sind nur dann gesetzt, wenn
    beide Methoden Apples-to-Apples unter demselben Context bewertet wurden
    (Sprint 1b/Commit 3 — siehe V3-Codeplan §5.6).
    """
    active_method: str
    shadow_method: Optional[str] = None
    shadow_status: Optional[str] = None
    active_weights_bps: dict[str, int]
    shadow_weights_bps: Optional[dict[str, int]] = None
    weight_deltas_bps: dict[str, int] = Field(default_factory=dict)
    objective_value_milli_active: Optional[int] = None
    objective_value_milli_shadow: Optional[int] = None
    objective_delta_pct: Optional[float] = None
    advisory_note: str
    candidates: list[AllocationMethodCandidateResponse] = Field(default_factory=list)


class TargetAllocationGenerateResponse(BaseModel):
    target_allocation: TargetAllocationResponse
    house_matrix_profile: str
    # BAND-DEVIATION-REASON-REQUIRED-001: (policy-bereinigte) Hausmatrix-
    # Bandbreite je Bucket, {bucket: {min_bps, max_bps}}.
    house_matrix_bands: dict[str, dict[str, int]] = Field(default_factory=dict)
    score_bucket: int
    advisory_wealth_rappen: int
    investable_advisory_wealth_rappen: Optional[int] = None
    # Phase 6 FE-Optimizer-Panel: Stress-Auswertungen aus dem Solver (Phase 5.2).
    # Schluessel: scenario_name -> dict mit end_wealth_rappen,
    # min_year_wealth_rappen, max_drawdown_bps. None wenn House-Matrix-Modus
    # oder Solver gefallback ist.
    stress_evaluations: Optional[dict] = None
    # V3 Sprint 1: Methodenvergleich House Matrix vs. Shadow Stochastic.
    # Nur befuellt im 'shadow_stochastic' Modus; sonst None.
    allocation_method_comparison: Optional[AllocationMethodComparisonResponse] = None
    # V3 Sprint 1d (Plan §5.3 / §6): Strukturierte Constraint-Slacks der aktiven
    # Allocation. Nur befuellt wenn Solver lief (shadow_stochastic / stochastic);
    # sonst leere Liste. 'is_binding' / 'is_violated' macht fuer den Berater
    # sichtbar, welche Leitplanke wirklich begrenzt.
    optimizer_constraints: list[OptimizerConstraintResponse] = Field(default_factory=list)
    # V3 Sprint 1d (Plan §5.4 / §6): Goal-Driver-Liste fuer 'welches Ziel treibt
    # den Shortfall'. Sortiert absteigend nach dem ROHEN Beitrag -- nicht nach
    # dem Milli-Feld, das kleine Beitraege alle auf 0 kollabieren liesse und
    # die Reihenfolge damit beliebig machen wuerde
    # (OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001).
    # Nur befuellt wenn Solver lief; sonst leere Liste.
    optimizer_goal_drivers: list[OptimizerGoalDriverResponse] = Field(default_factory=list)
    # OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001: Zustand der persistierten
    # Driver-Evidenz (verified | unverifiable | unavailable | corrupt |
    # not_applicable, Hash, Vertragsbindung). Unterscheidet "keine Driver"
    # von "Driver nicht abspielbar".
    optimizer_goal_driver_evidence: Optional[dict] = None
    # OPTIMIZER-OBJECTIVE-CONTRACT-FREEZE-001: versionsgenau verifizierter
    # Objective-Vertrag der Allokation (Status, Version, Hash).
    objective_contract_evidence: Optional[dict] = None
    # C6: explizit benannte Basis fuer Target-/Sim-/MC-Berechnung
    # (= Beratungsvermoegen abzueglich externer Reserve).
    strategy_base_rappen: Optional[int] = None
    total_wealth_rappen: int
    # K-24 (H-282): Reinvermoegen mit Vorzeichen (Aktiven - alle Verbindlichkeiten);
    # negativ = ueberschuldet. total_wealth_rappen bleibt die auf >= 0 gekappte Basis.
    net_wealth_rappen: Optional[int] = None
    recurring_income_rappen: int = 0
    recurring_expense_rappen: int = 0
    capital_inflow_rappen: int = 0
    capital_outflow_rappen: int = 0
    recurring_net_cashflow_rappen: int = 0
    capital_net_cashflow_rappen: int = 0
    annual_net_cashflow_rappen: int
    cashflow_projection_series_rappen: list[int]
    recurring_cashflow_projection_series_rappen: list[int] = Field(default_factory=list)
    reserve_needed_rappen: int
    external_reserve_rappen: int = 0
    # RESERVE-FUNDING-LEDGER-001: Herkunft/Release der externen Reserve.
    reserve_funding_ledger: Optional[dict] = None
    # INFLOW-CERTAINTY-001: Info-Sensitivitaet "mit Zufluss" fuer unsichere
    # Vermoegenszufluesse (nicht eingerechnet). None = keine unsicheren Zufluesse.
    uncertain_inflow_sensitivity: Optional[dict] = None
    # PENSION-TRANSFER-LEDGER-001: persistierter, beim Laden verifizierter
    # PensionTransferLedgerSnapshotV1 (None ohne externe Vorsorge).
    pension_transfer_ledger_snapshot: Optional[dict] = None
    # RESERVE-LEDGER-SNAPSHOT-001: Historical Replay vs. Live-Preview
    # (mode/status verified|stale|unverifiable, snapshot_hash, live_preview).
    reserve_funding_ledger_replay: Optional[dict] = None
    # RESERVE-CEILING-001: gespeicherter ReserveSplitSnapshotV1 (intern/extern/
    # absorbiert/Deckungsluecke, Ceiling bps+Rappen) und Replay-Status mit
    # getrennter Neubewertung (live_re_evaluation, Drift).
    reserve_split: Optional[dict] = None
    reserve_split_replay: Optional[dict] = None
    # REPORTING-BASIS-DURABILITY-001: Replay der gespeicherten Reporting-
    # Methodik (status verified|stale|not_persisted, divergent_keys,
    # live_preview). Nur beim Laden einer gespeicherten Allokation gesetzt.
    reporting_model_basis_replay: Optional[dict] = None
    risk_budget_bps: int
    risky_fraction_total_bps: int
    risky_fraction_headroom_bps: int
    limiting_factor: Optional[str] = None
    goal_achievability: list[dict] = Field(default_factory=list)
    goal_achievability_basis_id: Optional[str] = None
    goal_analysis_basis_id: str = "implementation_projection_v2"
    model_basis: dict = Field(default_factory=dict)
    messages: list[dict] = Field(default_factory=list)
    # RISK-CAPACITY-PLAUSIBILITY-001: Fragebogen <-> erfasste Finanzdaten
    # (Hinweis, Reason-Code RISK_CAPACITY_INCONSISTENT; aendert nichts).
    risk_capacity_plausibility: Optional[dict] = None
    # KNOWLEDGE-GAP-ASSET-CLASS-001: SAA-Anlageklassen ohne dokumentierte
    # Kenntnis/Aufklaerung (Reason-Code KNOWLEDGE_GAP_ASSET_CLASS; Hinweis).
    knowledge_asset_class_check: Optional[dict] = None
    # CMA-CURRENCY-GUARD-001: status ok|mismatch|acknowledged|not_applicable, reason_code
    # CMA_CURRENCY_MISMATCH, released, message, Waehrungen, Bestaetigung.
    cma_currency_guard: Optional[dict] = None
    asset_class_risky_weights_bps: dict[str, int]
    expected_return_bps: int
    expected_volatility_bps: int
    capital_market_assumption_set: Optional[str] = None
    capital_market_source: Optional[str] = None
    reasoning: list[str]
    # SIM-HORIZON-FROM-RISK-PROFILE-001: hergeleiteter Prognosehorizont
    # {years, sources, components, sentence} -- reine Anzeige, nicht editierbar.
    projection_horizon: Optional[dict] = None
    buckets: list[AllocationBucketResponse]
    sub_allocations: list[AllocationSubBucketResponse]
    asset_class_assumptions: list[AssetClassAssumptionResponse]
    sub_asset_class_assumptions_reference: list[SubAssetClassAssumptionResponse]
    simulation: AllocationSimulationResponse
    monte_carlo: MonteCarloResponse
    goal_analysis: list[GoalAnalysisResponse]
    current_goal_analysis: list[GoalAnalysisResponse] = Field(default_factory=list)
    live_rebalancing: Optional[LiveRebalancingResponse] = None


class IstProjectionCmaReference(BaseModel):
    """Wirksame CMA-Version (dieselbe Aufloesung wie der Allokationspfad)."""
    id: str
    assumption_set_name: str
    version: int
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    jurisdiction: Optional[str] = None


class IstProjectionBasisResponse(BaseModel):
    """H9 Nachtrag 2: serverseitige Basis der IST-Vermoegensprojektion.

    Unabhaengig vom Strategie-Zustand: Renditeannahmen je Anlageklasse aus der
    wirksamen CMA (Anlageklassen-Ebene, keine Gewichtung mit einer Soll-
    Sub-Allokation) und die FX-normalisierte Gesamtvermoegens-Basis
    (Liability-Kaskade wie ``total_allocation``) aus den aktuellen Positionen.
    """
    mandate_id: str
    cma: IstProjectionCmaReference
    expected_return_bps: dict[str, int]
    total_base_rappen: int
    foundation_in_net_wealth_rappen: int
    projection_basis: dict


# ── CCX-P4 Allocation-Publish ────────────────────────────────────────────────


class AllocationPublicationStateResponse(BaseModel):
    """Aktive Publikation (vor der Auslieferung neu geprueft)."""
    status: str
    reason_code: Optional[str] = None
    publication_id: Optional[str] = None
    publication_sequence: Optional[int] = None
    target_allocation_id: Optional[str] = None
    envelope_id: Optional[str] = None
    published_envelope_hash: Optional[str] = None
    validation_hash: Optional[str] = None
    approval_hash: Optional[str] = None
    approved_at: Optional[str] = None
    approved_by: Optional[str] = None
    approval_mode: Optional[str] = None
    # Sichtbare Kennzeichnung, z. B. "Einzelfreigabe (eine berechtigte Person)".
    approval_mode_label: Optional[str] = None
    # N-910-02: Basis der Freigabe -- aktive Publish-Berechtigte und die
    # Tenant-Konfiguration "Ein-Personen-Firma" zum Zeitpunkt (im approval_hash).
    eligible_approver_count: Optional[int] = None
    single_person_firm: Optional[int] = None


class PublicationFreshnessCause(BaseModel):
    """KN-B / E2E2-05: eine Ursache der Veraltung."""
    kind: str
    text: str
    currencies: list[str] = Field(default_factory=list)


class PublicationFreshnessResponse(BaseModel):
    """KN-B / E2E2-05: abgeleitete Frische der aktiven Publikation.
    ``status``: FRESH | STALE | UNKNOWN | null (keine bzw. aus anderem Grund
    ungueltige Publikation)."""
    status: Optional[str] = None
    reason_code: Optional[str] = None
    message: Optional[str] = None
    causes: list[PublicationFreshnessCause] = Field(default_factory=list)


class AllocationPublicationOverviewResponse(BaseModel):
    """CCX-P4: Publikationsstatus der aktuellen Soll-Allokation fuer die
    Masken. ``can_publish`` nur, wenn alle Pruefungen gruen sind;
    ``blocker_codes`` sind katalogisierte Reason-Codes."""
    mandate_id: str
    target_allocation_id: Optional[str] = None
    envelope_id: Optional[str] = None
    envelope_hash: Optional[str] = None
    publication_status: str
    validation_status: str
    validation_hash: str
    blocker_codes: list[str] = Field(default_factory=list)
    can_publish: bool
    already_published: bool
    prepared_by: Optional[str] = None
    active_publication: AllocationPublicationStateResponse
    freshness: Optional[PublicationFreshnessResponse] = None
    decision_envelope: Optional[DecisionEnvelopeReference] = None


class AllocationPublishRequest(BaseModel):
    """CCX-P4: Freigabe genau des geprueften Stands (Approval-Binding)."""
    target_allocation_id: str = Field(min_length=1, max_length=64)
    validation_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    single_approver_attestation: bool = False
    attestation_reason: Optional[str] = Field(default=None, max_length=1000)


class PublicationInboxItem(BaseModel):
    """ROL-05: eine zur Freigabe vorgelegte Akte, datenminimiert -- Mandat,
    Kundenname (ROL-b, CTO-Entscheid H-187: die freigebende Person darf die
    Akte identifizieren), vorbereitende Person und die zu publizierende
    Soll-Allokation; keine weiteren Personalien, keine Vermoegenswerte oder
    Kundendokumente."""
    mandate_id: str
    mandate_number: Optional[str] = None
    client_name: Optional[str] = None
    mandate_type: Optional[str] = None
    prepared_by: Optional[str] = None
    prepared_by_name: Optional[str] = None
    sealed_at: Optional[str] = None
    target_allocation_id: Optional[str] = None
    validation_hash: str
    can_publish: bool
    blocker_codes: list[str] = Field(default_factory=list)
    targets_bps: dict[str, int] = Field(default_factory=dict)
    bands_bps: dict[str, list[int]] = Field(default_factory=dict)


class PublicationInboxApproveRequest(BaseModel):
    """ROL-05: Vier-Augen-Freigabe aus der Inbox -- genau der gepruefte Stand
    (keine Einzelfreigabe; die bleibt der Ein-Personen-Firma im Mandat)."""
    target_allocation_id: str = Field(min_length=1, max_length=64)
    validation_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class AllocationPublicationResponse(BaseModel):
    """CCX-P4: geschriebener Publikationsentscheid."""
    publication_id: str
    mandate_id: str
    target_allocation_id: str
    envelope_id: str
    publication_sequence: int
    validation_hash: str
    approval_hash: str
    approval_mode: str
    approval_mode_label: str
    approved_at: str
    approved_by: str
    published_envelope_hash: str
    eligible_approver_count: int
    single_person_firm: int


# K3 / N-915-06: Titel ausserhalb der Empfehlung (Fremdbestand) an einem Depot.
ExternalHoldingAssetClass = Literal["Aktien", "Obligationen", "Immobilien", "Alternative Anlagen", "Liquidität"]


class ExternalHoldingItem(BaseModel):
    """Ein gehaltener Titel, der nicht in der Empfehlung steht. Marktwert und
    Stichtag duerfen fehlen -- der Titel ist dann "nicht bewertbar" (kein
    Ersatzwert)."""

    label: str = Field(..., min_length=1, max_length=120)
    isin: Optional[str] = Field(default=None, max_length=20)
    asset_class: ExternalHoldingAssetClass
    currency: str = Field(..., min_length=3, max_length=3)
    market_value_rappen: Optional[int] = Field(default=None, ge=1, le=PERSISTABLE_INT_MAX)
    valuation_date: Optional[date] = None

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        text = " ".join(str(value).split())
        if not text:
            raise PydanticCustomError("external_label", "Bezeichnung fehlt.")
        return text

    @field_validator("currency")
    @classmethod
    def _currency(cls, value: str) -> str:
        text = str(value).strip().upper()
        if not text.isalpha() or len(text) != 3:
            raise PydanticCustomError("external_currency", "Währung als dreistelliger Code (ISO 4217).")
        return text

    @field_validator("isin")
    @classmethod
    def _isin(cls, value: Optional[str]) -> Optional[str]:
        isin = normalize_isin(value)
        if isin and not isin_is_valid(isin):
            raise PydanticCustomError("external_isin", "ISIN ungültig (Format oder Prüfziffer).")
        return isin

    @model_validator(mode="after")
    def _storage_factor(self):
        # N-937-01: Speicherbetrag immer mit Faktor 100 (N-894-01, auch JPY);
        # mehr Nachkommastellen als die Waehrung hat (JPY: 0) -> ungueltig.
        step = 10 ** max(0, STORAGE_EXPONENT - display_decimals(self.currency))
        if self.market_value_rappen is not None and self.market_value_rappen % step:
            raise PydanticCustomError(
                "external_market_value_precision",
                "Marktwert mit mehr Nachkommastellen als die Währung (Speicherung mit Faktor 100).",
            )
        return self


class ExternalHoldingsUpdate(BaseModel):
    items: list[ExternalHoldingItem] = Field(default_factory=list, max_length=200)


class ExternalHoldingValuation(BaseModel):
    label: str
    isin: Optional[str] = None
    asset_class: Optional[str] = None
    currency: Optional[str] = None
    market_value_rappen: Optional[int] = None
    valuation_date: Optional[str] = None
    amount_base_rappen: Optional[int] = None
    status: str
    status_text: str


class ExternalHoldingsDepot(BaseModel):
    wealth_position_id: str
    depot_label: str
    items: list[ExternalHoldingValuation]


class ExternalHoldingsResponse(BaseModel):
    mandate_id: str
    base_currency: str
    depots: list[ExternalHoldingsDepot]
    total_base_rappen: int
    unvalued_count: int


# ---------------------------------------------------------------------------
# H-316 (Owner-Konzept H-315): Gebuehr je Vergleichsseite (IST je Depot,
# Benchmark je Mandat). Grenzen hier und in core.fee_agreement (422 statt
# stillem Klemmen); Sätze in ganzen Basispunkten.
# ---------------------------------------------------------------------------
class SideFeeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    annual_bps: int = Field(..., ge=0, le=500, description="Satz p.a. in Basispunkten (0 bis 500 = 0 % bis 5 %)")
    vat_status: Literal["plus_vat", "incl_vat", "no_vat"]
    vat_rate_bps: Optional[int] = Field(None, ge=1, le=3000, description="MWST-Satz in Basispunkten (810 = 8.1 %)")
    fee_origin: Literal["client_statement", "assumed_user_input"] = "assumed_user_input"
    as_of: Optional[date] = None


class BenchmarkFeeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    annual_bps: int = Field(..., ge=0, le=500)
    vat_status: Literal["plus_vat", "incl_vat", "no_vat"] = "no_vat"
    vat_rate_bps: Optional[int] = Field(None, ge=1, le=3000)
    product_costs_bps: Optional[int] = Field(None, ge=0, le=500,
                                             description="Produktkosten (TER) -- offengelegt, nicht abgezogen")
    as_of: Optional[date] = None


class ProviderFeeUpdate(BaseModel):
    """``fee`` = null entfernt die Angabe (dann «nicht erfasst»)."""

    model_config = ConfigDict(extra="forbid")

    fee: Optional[SideFeeInput] = None


class BenchmarkFeeUpdate(BaseModel):
    """``fee`` = null: Benchmark als Index vor Kosten."""

    model_config = ConfigDict(extra="forbid")

    fee: Optional[BenchmarkFeeInput] = None


class ProviderFeeDepot(BaseModel):
    wp_id: str
    label: str
    depot_bank: Optional[str] = None
    value_rappen: int
    currency: str
    fee: Optional[dict] = None
    invalid: bool = False
    fee_text: Optional[str] = None
    age_note: Optional[str] = None


class ProviderFeesResponse(BaseModel):
    mandate_id: str
    status: Literal["recorded", "partial", "not_recorded", "invalid"]
    status_text: str
    depot_count: int
    recorded_count: int
    missing: list[str]
    same_currency: bool
    depots: list[ProviderFeeDepot]


class BenchmarkFeeResponse(BaseModel):
    mandate_id: str
    fee: Optional[dict] = None
    invalid: bool = False
    text: str

# ---------------------------------------------------------------------------
# H-206 S1/S2: Referenzpakete der Risikoparameter und ihre IC-Freigabe
# ---------------------------------------------------------------------------
class ReferencePackageImport(BaseModel):
    """Inhalt einer per Dateiauswahl gelesenen Paketdatei -- kein Dateipfad."""

    model_config = ConfigDict(extra="forbid")

    filename: Optional[str] = Field(None, max_length=255)
    content: str = Field(..., min_length=2, max_length=1_000_000)


class ReferencePackageApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seen_sha256: str = Field(..., min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class ReferencePackageReason(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=10, max_length=2000)


class ReferencePackageDecisionOut(BaseResponse):
    seq: int
    decision: str
    actor_id: str
    actor_role_snapshot: str
    decided_at: str
    reason: Optional[str] = None
    package_hash: str
    event_hash: str


class ReferencePackageOut(BaseResponse):
    id: str
    package_id: str
    package_version: int
    format_version: str
    content_sha256: str
    source_filename: Optional[str] = None
    status: str
    prepared_by: str
    prepared_at: str
    submitted_by: Optional[str] = None
    submitted_at: Optional[str] = None
    released_by: Optional[str] = None
    released_at: Optional[str] = None
    rejected_by: Optional[str] = None
    rejected_at: Optional[str] = None
    rejection_reason: Optional[str] = None
    revoked_by: Optional[str] = None
    revoked_at: Optional[str] = None
    revocation_reason: Optional[str] = None
    superseded_at: Optional[str] = None
    superseded_by_id: Optional[str] = None
    materialized_policy_id: Optional[str] = None
    summary: dict = Field(default_factory=dict)
    decisions: list[ReferencePackageDecisionOut] = Field(default_factory=list)


class ReferencePackageImportResult(BaseModel):
    package: ReferencePackageOut
    created: bool


class ReferencePackageApproveResult(BaseModel):
    package: ReferencePackageOut
    policy_id: str
    policy_version: int


class ReferencePackageRevokeResult(BaseModel):
    package: ReferencePackageOut
    unbound_policy_ids: list[str]
