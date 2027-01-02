"""PDF-Report-Endpoints — Anlagestrategie, Risikoprofil als PDF-Download.

Spec: docs/planning/2026-05-17-sprint-5-pdf-engine.md §4 Phase 2
Sprint 11 Phase 5: Logging + Fallback-Sektionen + Portfolio-PDF
"""
from __future__ import annotations
from core.goal_metric_contract import canonical_goal_rows, goal_status_fields
from core.fee_agreement import benchmark_side_fee_query as _benchmark_side_fee_query, forecast_cost_fields, with_fee_parity  # R-00c / H-316

import base64
import dataclasses
import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import (
    BACKTEST_WITHHELD_NOTE,
    annual_returns_release_required,
    backtest_customer_release,
    backtest_withheld,
    get_db,
    require_backtest_customer_release,
    validity_day,
)
from core.preference_labels import preference_label
from models.clients import Client, ClientRepresentation

logger = logging.getLogger(__name__)
from core.http_filenames import content_disposition
from models.mandates import Mandate
from models.review import ConflictOfInterestDisclosure, ContractDocument, Product
from models.users import User
from services.audit import log as audit_log, release_block_audit
from services.auth import extract_client_ip as _extract_client_ip
from services.auth import READONLY_ROLE, get_current_user, get_mandate_for_user_or_404, require_admin, set_tenant_context
from services.advisory_decision_envelope import decision_freshness_for_allocation, persist_freshness_drift
# CCX-P4: Kunden-PDFs lesen nur den publizierten Stand -- ein Entwurf traegt das
# Wasserzeichen "Entwurf -- Soll-Allokation nicht publiziert" und wird nie als
# finale (signierbare) Fassung archiviert.
from services.allocation_publication_gate import (
    AllocationVersionConflict,
    assert_report_allocation_matches,
    customer_document_watermark,
)
from core.client_signature_proof import zurich_day
from core.customer_terms import mandate_role_texts  # pk69i (A1182f P2-A)
from core.customer_terms import (
    CONTRACT_LEGACY_UNVERIFIABLE_TEXT,
    CONTRACT_NEW_VERSION_TEXT,
    CONTRACT_PARTIES_CHANGED_TEXT,
    CONTRACT_SIGNED_CONTENT_CHANGED_TEXT,
    DOCUMENT_SIGNED_CONTENT_CHANGED_TEXT,
    contract_default_texts,
    BACKTEST_WINDOW_NOT_ALLOWED_TEXT,
    DEPLETION_WITH_RESERVE_SUFFIX,
    READONLY_VIEW_MODE,
    cost_display_amounts,
    normalize_mode,
    protocol_cost_disclosure_line,
    protocol_suitability_warning_line,
    swiss_date_text,
)
from urllib.parse import quote

from services import document_archive as contract_chain  # pk69g: Fassungen des Beratungsvertrags
from services.document_archive import (
    archive_generated_pdf,
    content_hash_for,
    current_preference_binding,
)
from services.cost_disclosure import build_cost_disclosure, fee_agreement_missing
from core import sustainability_preference as sustainability
from core.reason_codes import DomainError, ReasonCode
from services.portfolio_engine_payload import ESG_CUSTOMER_CLAIM_LABELS, run_ter_lookup
from services.depot_check import fixed_reserve_notes, wealth_basis_breakdown
from services.portfolio_data_release_gate import holdings_age_note, mark_stale_external_values
from services.recommendation_release_gate import (
    contract_and_strategy_wording,
    firm_display_name,
    assert_run_evidence as _assert_run_evidence,
    assert_sustainability_preference_floor as _assert_floor,
    current_run_id as _current_run_id,
    document_strategy_binding as _document_binding,
    preference_state as _preference_state,
)
from services.audit import gate_block_audit
# H-179 L2/L3: Vertragsvorlage, Datenschutzabschnitt, Zuwendungen der Depotbank,
# Gruende der Empfehlung (Art. 15 FIDLEG), W033-Restinhalte.
from services.recommendation_release_gate import (
    CONTRACT_DOCUMENT_TYPE,
    DEPOT_BANK_REQUIRED_MANDATE_TYPES,
    RATIONALE_MANDATE_TYPES,
    contract_layer_findings,
    contract_template_binding,
    contract_template_state,
    depot_bank_inducement_state,
    latest_advice_rationale,
    ADVICE_RATIONALE_ERASED,
    ADVICE_RATIONALE_ERASED_TEXT,
    ADVICE_RATIONALE_TAMPERED,
    PROTOCOL_BIB_KEY,
    approved_text,
    privacy_section_state,
    resolve_owner_content,
    w033_state,
)
# CCX-P3-FX (N-909-01/-13): strikte FX-Basis und Druckpruefung ueber die Druck-Fassade.
from services.print_fx_gate import assert_print_fx_basis_current, load_fx_basis
from services.allocation_publication_gate import (
    CHANNEL_PDF,
    evaluate_channel_envelope,
    record_channel_publication,
    require_channel_envelope,
)
from services.portfolio_engine import run_exclusion_evidence_status
from sqlalchemy import text as sql_text
from services.pdf import ReportLabRenderer
# KN7: Advisory-Report-Dokument auf Modulebene (vorher funktionslokal in
# get_advisory_report_pdf); liefert auch den Suitability-Audit fuer den
# Beratungsentscheid -- keine neue Import-Kante.
from services.pdf.documents.advisory_report import (
    PROTOCOL_TEXT_TAMPERED,
    AdvisoryLogIntegrityFailed,
    assert_shown_entries_intact,
    conflict_text_view,
    customer_protocol_entry,
    objective_customer_label,
    ProtocolReader,
    render_advisory_report_pdf,
    suitability_compliance_for_mandate,
)
from services.recommendation_release_gate import (
    CLIENT_INFORMATION_DOCUMENT_TYPE,
    CLIENT_INFORMATION_REGIME_UNSUPPORTED,
    CLIENT_INFORMATION_SEAT_REGIMES,
    CLIENT_INFORMATION_TEMPLATE_VERSION,
    CLIENT_INFORMATION_TENANT_DATA_MISSING,
    CHANNEL_CLIENT_PDF,
    CHANNEL_SIGNATURE,
    SUPERVISION_LABELS,
    assert_client_output_product_release,
    assert_kyc_review_release_eligible,
    kyc_release_is_draft,
    legal_profile_hash,
    legal_profile_missing_fields,
    load_tenant_legal_profile,
    mandate_tenant_id,
)
from core.presentation_rounding import format_amount_minor, format_bps_as_pct, presentation_amounts
from services.recommendation_run_resolver import (
    NO_CURRENT_RECOMMENDATION_MARKER,
    resolve_current_recommendation_run,
)
from services.house_matrix_benchmark import resolve_house_matrix_reference
from services.pdf.base import (
    depletion_note,
    optimization_disclosure_state,
    optimization_objective_mode,
    resolve_pdf_jurisdiction,
    AnlagestrategieData,
    BacktestData,
    ContractSignoffData,
    CostDisclosurePDFData,
    DepotCheckData,
    KundeninformationData,
    PDFContext,
    PortfolioData,
    ProtokollData,
    RisikoprofilData,
    VertragData,
)

router = APIRouter(tags=["PDF Reports"])


_P5_DECISION_CACHE = "p5_channel_decision"


def _channel_decision(db: Session, mandate: Mandate, *, refresh: bool = False):
    """N-925-08: das Kanal-Gate je PDF-Aufruf genau EINMAL auswerten (Kontext,
    Entwurfsentscheid und Archiv lesen dasselbe Ergebnis). ``refresh`` beim
    Kontextaufbau (erster Schritt jeder Route)."""
    cache = db.info.setdefault(_P5_DECISION_CACHE, {})
    key = str(mandate.id)
    if refresh or key not in cache:
        cache[key] = evaluate_channel_envelope(db, mandate)
    return cache[key]


# ROL-b (CTO-Entscheid H-187): ein Kunden-PDF, das die Rolle "Lesend" abruft,
# ist eine Ansicht -- auditiert, sichtbar gekennzeichnet, nie archiviert (kein
# neues contract_documents, nicht signierbar). Archiviert wird nur, wenn ein
# Mitarbeiter mit Schreibrecht ein Dokument abgibt.
READONLY_VIEW_AUDIT_FIELD = "client_pdf_readonly_view"


def _ctx_mode(ctx) -> str:
    """H-193: final ist nur der ausdruecklich gesetzte Modus "none" (fail-closed)."""
    return normalize_mode(getattr(ctx, "watermark_mode", None))


def _readonly_pdf_view(db: Session, mandate: Mandate, current_user: User, document: str | None) -> bool:
    """True fuer die Rolle "Lesend"; schreibt dann den Abruf ins Audit-Log
    (Tabelle mandates, Aktion EXPORT, Dokument) und committet ihn sofort,
    damit er auch bei einer spaeteren fachlichen Sperre (409) erhalten bleibt."""
    if getattr(current_user, "role", None) != READONLY_ROLE:
        return False
    audit_log(
        db, user_id=current_user.id, user_name=current_user.full_name,
        table_name="mandates", record_id=mandate.id, action="EXPORT",
        field_name=READONLY_VIEW_AUDIT_FIELD, new_value=document or "Kunden-PDF",
        mandate_id=mandate.id,
    )
    db.commit()
    return True


def _build_pdf_context(mandate: Mandate, current_user: User, db: Session, *,
                       draft_check: bool = True, allocation_free: bool = False,
                       document: str | None = None) -> PDFContext:
    """Sammelt PDFContext-Daten aus Mandant + Client + User.

    Mandate-Anzeige: <Client.name> [<mandate_number>] — falls Client
    nicht ladbar (Test-Setup) Fallback auf mandate_number.

    ROL-b: fuer die Rolle "Lesend" wird der Abruf auditiert und das PDF als
    Ansicht markiert (``watermark_mode="ansicht"``, keine Pruefnummer im Fuss);
    ``_archive_final`` legt nur ``watermark_mode == "none"`` ab.
    """
    view_only = _readonly_pdf_view(db, mandate, current_user, document)
    pre_contract_draft = draft_check and kyc_release_is_draft(db, mandate)
    # CCX-P3-FX (N-909-01): keine Request-weite Ersatzkurs-Quelle mehr. PDF-
    # Datenaufbereitungen rechnen mit der strikten, gebundenen FX-Basis
    # (services.fx_basis.load_fx_basis) und sperren typisiert vor dem Rendern.

    client = db.query(Client).filter(Client.id == mandate.client_id).first()
    client_name = _client_display_name(client) if client else None
    mandate_number = str(getattr(mandate, "mandate_number", "") or "")
    if client_name:
        mandate_name = f"{client_name} [{mandate_number}]" if mandate_number else client_name
    else:
        mandate_name = mandate_number or f"Mandat {mandate.id}"

    advisor_name = getattr(current_user, "full_name", None) or getattr(current_user, "email", None) or "Berater"
    # KN3-B / E2E3-04: Firmenkopf aus den Firmenangaben des Mandanten, nie der
    # Beratername (der erscheint als eigene Berater-Zeile bzw. als Autor).
    advisor_org = firm_display_name(db, mandate)
    base_currency = str(getattr(mandate, "base_currency", "CHF") or "CHF").upper()
    # N-925R-02: Dokumente ohne Allokation (Risikoprofil, Vertrag,
    # Kundeninformation) tragen keinen Entscheid-Fuss.
    decision = None if allocation_free else _channel_decision(db, mandate, refresh=True)
    # pk69e (A1182b P1-1): Vertrag nur mit Kundenunterschrift auf dem Vertrag;
    # «vereinbarte Strategie» zusaetzlich nur fuer die unterschriebene Fassung
    # dieses Laufs (versiegelter Entscheid, Soll-Allokation).
    # pk69i: dieselbe Regel wie die App (contract_and_strategy_wording).
    concluded, agreed = contract_and_strategy_wording(db, str(mandate.id), decision)
    return PDFContext(
        mandate_name=mandate_name,
        advisor_name=advisor_name,
        advisor_org=advisor_org,
        report_date=date.today(),
        audit_hash=_audit_hash_for_mandate(mandate),
        locale="de-CH",
        base_currency=base_currency,
        mandate_type=getattr(mandate, "mandate_type", None),
        jurisdiction=resolve_pdf_jurisdiction(mandate),
        contract_concluded=concluded,
        strategy_agreed=agreed,
        # N-897-12: ohne jede KYC-Bestaetigung als Entwurf vor Vertragsabschluss.
        # ROL-b: Abruf durch "Lesend" -> Ansicht (Vorrang).
        watermark_mode=(READONLY_VIEW_MODE if view_only
                        else "vorvertrag" if pre_contract_draft else "none"),
        # H-193 Fixrunde 1 (N-939-05): die Ansicht verdeckt den Grund nicht.
        view_reason=("vorvertrag" if view_only and pre_contract_draft else None),
        # CCX P5: Pruefnummer des auslieferbaren, versiegelten Entscheids (Fuss).
        decision_ref=({"allocation_free": True} if decision is None
                      else _view_decision_ref(decision.footer_ref(), view_only or pre_contract_draft)),
    )


def _with_draft_reason(ctx: PDFContext, mode: str) -> PDFContext:
    """Setzt einen Entwurfsgrund, wenn noch keiner gesetzt ist (ein bereits
    gesetzter Entwurfsmodus hat Vorrang). N-939-05: bei einer Ansicht durch
    "Lesend" bleibt der Modus "ansicht"; der Grund wird als ``view_reason``
    mitgefuehrt und neben "Ansicht – nicht abgegeben" gedruckt."""
    current = _ctx_mode(ctx)
    if current == "none":
        return dataclasses.replace(
            ctx, watermark_mode=mode, decision_ref=_view_decision_ref(ctx.decision_ref, True))
    if current == READONLY_VIEW_MODE and not getattr(ctx, "view_reason", None):
        return dataclasses.replace(ctx, view_reason=mode)
    return ctx


def _view_decision_ref(ref: dict | None, not_final: bool) -> dict | None:
    """ROL-b / H-193: Ansicht und jeder Entwurf tragen keine Pruefnummer, nur den
    IC-Vermerk; ein Dokument ohne Allokation behaelt seinen Fuss ohne Entscheid."""
    if not not_final or (ref or {}).get("allocation_free"):
        return ref
    return {k: v for k, v in (ref or {}).items() if k == "ic_release_status"} or None


def _mark_unpublished(ctx: PDFContext, db: Session, mandate: Mandate) -> PDFContext:
    """CCX-P4: ein Kunden-PDF, das die Soll-Allokation traegt, ist nur final,
    wenn genau diese Allokation gueltig publiziert ist (tiefe Pruefung inkl.
    Frische). Sonst Entwurf: Wasserzeichen und nie archiviert (``_archive_final``
    legt nur ``watermark_mode == "none"`` ab) -- damit auch nicht signierbar."""
    view_only = _ctx_mode(ctx) == READONLY_VIEW_MODE
    mode = customer_document_watermark(db, mandate)
    if mode is None:
        # CCX P5: publiziert heisst noch nicht auslieferbar -- FX jetzt,
        # Parametersatz und Zielkennzahl muessen zum versiegelten Entscheid
        # passen. Sonst 409 mit Ursache (kein Entwurf, kein Fallback).
        decision = _channel_decision(db, mandate)
        if decision.applicable and not decision.ok:
            require_channel_envelope(db, mandate, channel=CHANNEL_PDF, user=None, decision=decision)
        if _ctx_mode(ctx) != "none":  # ROL-b: Ansicht/Entwurf bleibt ohne Pruefnummer
            return ctx
        return dataclasses.replace(ctx, decision_ref=decision.footer_ref())
    if view_only:
        # N-939-05: "nicht publiziert" bleibt als Grund sichtbar (Vorrang vor
        # "vorvertrag" wie beim Berater).
        return dataclasses.replace(ctx, view_reason=mode)
    return dataclasses.replace(ctx, watermark_mode=mode, decision_ref=_view_decision_ref(ctx.decision_ref, True))


def _mark_fee_draft(ctx: PDFContext) -> PDFContext:
    """EXE-P (H-187) / N-935-03/-04: ohne Gebuehrenvereinbarung ist ein Kunden-
    PDF mit Kostenteil ein Entwurf (Wasserzeichen ``gebuehren``, nie archiviert).
    Wie bei den uebrigen Entwuerfen keine Pruefnummer im Fuss, nur der
    IC-Vermerk; ein Dokument ohne Allokation behaelt seinen Fuss ohne Entscheid.
    Ein bereits gesetzter Entwurfsmodus hat Vorrang; eine Ansicht fuehrt den
    Grund mit (N-939-05)."""
    return _with_draft_reason(ctx, "gebuehren")


def _attach_provisional_notice(ctx: PDFContext, db: Session, mandate: Mandate) -> PDFContext:
    """WP-B (2026-08-01): haengt das Provisorik-Warnbanner-Dict (falls
    vorhanden) an einen bereits gebauten PDFContext.

    Bewusst NICHT in `_build_pdf_context()` selbst -- jener Helper wird von
    ALLEN PDF-Endpoints genutzt (auch risikoprofil/vertrag/contract_signoff/
    protokoll/depotcheck, die nicht CMA-abhaengig sind und ausserhalb des
    WP-B-Scopes liegen). Ein zusaetzlicher DB-Query dort waere fuer diese
    Dokumenttypen reiner Overhead ohne Wirkung. Nur die 5 betroffenen
    Endpoints rufen diese Funktion explizit auf.

    Fuer CH ist `resolve_pdf_provisional_notice` ein DB-freier Kurzschluss,
    daher hier trotzdem risikofrei aufrufbar.
    """
    from dataclasses import replace

    from services.pdf.provisional_notice import resolve_pdf_provisional_notice

    _enforce_cma_currency_release(db, mandate)
    notice = resolve_pdf_provisional_notice(db, mandate)
    if notice is None:
        return ctx
    return replace(ctx, provisional_notice=notice)


def _enforce_cma_currency_release(db: Session, mandate: Mandate) -> None:
    """CMA-CURRENCY-GUARD-001: CMA-abhaengige Kundendokumente nur, wenn die
    Waehrungsbasis der Kapitalmarktannahmen zur Basiswaehrung passt oder der
    Berater die Abweichung dokumentiert bestaetigt hat -- sonst 409."""
    from services.cma_currency_guard import (
        CmaCurrencyMismatchError,
        enforce_release,
        evaluate_for_current_allocation,
    )

    try:
        guard = evaluate_for_current_allocation(db, mandate)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if guard is None:
        return
    try:
        enforce_release(guard, context="document")
    except CmaCurrencyMismatchError as exc:
        raise HTTPException(status_code=409, detail=exc.http_detail()) from exc


def _audit_hash_for_mandate(mandate: Mandate) -> str:
    """SHA-256 ueber stabile Mandate-Felder fuer Reporting-Audit-Trail.

    Felder muessen real im Mandate-Model existieren (siehe models/mandates.py).
    """
    seed = json.dumps({
        "mandate_id": str(mandate.id or ""),
        "mandate_number": str(getattr(mandate, "mandate_number", "") or ""),
        "mandate_type": str(getattr(mandate, "mandate_type", "") or ""),
        "status": str(getattr(mandate, "status", "") or ""),
        "investment_universe": str(getattr(mandate, "investment_universe", "") or ""),
        "updated_at": str(getattr(mandate, "updated_at", "") or ""),
    }, sort_keys=True)
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _client_display_name(client: Client | None) -> str:
    if client is None:
        return ""
    first = str(getattr(client, "first_name", "") or "").strip()
    last = str(getattr(client, "last_name", "") or "").strip()
    return " ".join(part for part in (first, last) if part).strip() or str(
        getattr(client, "client_number", "") or ""
    )


def _bucket_key(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    aliases = {
        "aktien": "equities",
        "equities": "equities",
        "obligationen": "bonds",
        "anleihen": "bonds",
        "bonds": "bonds",
        "immobilien": "real_estate",
        "real estate": "real_estate",
        "real_estate": "real_estate",
        "alternative": "alternatives",
        "alternativen": "alternatives",
        "alternatives": "alternatives",
        "alternative anlagen": "alternatives",  # pk69g (A1182d P3-3): Etikett der App/Depot-Check
        "liquiditaet": "liquidity",
        "liquidität": "liquidity",
        "liquides vermoegen": "liquidity",
        "liquides vermögen": "liquidity",
        "cash": "liquidity",
        "liquidity": "liquidity",
    }
    return aliases.get(raw)


def _target_allocation_weights(ta_obj) -> dict[str, int]:
    return {
        "equities": int(getattr(ta_obj, "target_equities_bps", 0) or 0),
        "bonds": int(getattr(ta_obj, "target_bonds_bps", 0) or 0),
        "real_estate": int(getattr(ta_obj, "target_real_estate_bps", 0) or 0),
        "alternatives": int(getattr(ta_obj, "target_alternatives_bps", 0) or 0),
        "liquidity": int(getattr(ta_obj, "target_liquidity_bps", 0) or 0),
    }


def _target_allocation_bands(ta_obj) -> dict[str, tuple[int, int]]:
    return {
        "equities": (
            int(getattr(ta_obj, "band_equities_min_bps", 0) or 0),
            int(getattr(ta_obj, "band_equities_max_bps", 0) or 0),
        ),
        "bonds": (
            int(getattr(ta_obj, "band_bonds_min_bps", 0) or 0),
            int(getattr(ta_obj, "band_bonds_max_bps", 0) or 0),
        ),
        "real_estate": (
            int(getattr(ta_obj, "band_real_estate_min_bps", 0) or 0),
            int(getattr(ta_obj, "band_real_estate_max_bps", 0) or 0),
        ),
        "alternatives": (
            int(getattr(ta_obj, "band_alternatives_min_bps", 0) or 0),
            int(getattr(ta_obj, "band_alternatives_max_bps", 0) or 0),
        ),
        "liquidity": (
            int(getattr(ta_obj, "band_liquidity_min_bps", 0) or 0),
            int(getattr(ta_obj, "band_liquidity_max_bps", 0) or 0),
        ),
    }


def _advisory_wealth_positions(mandate: Mandate, db: Session) -> tuple[list[dict], dict[str, int], int]:
    from models.wealth import WealthPosition
    from services.wealth_position_semantics import canonical_assignment

    # FX-DRIFT-001 (Audit-Finding, 2026-10-07): diese Beratungsvermoegen-Tabelle
    # las current_value_rappen bisher roh, ohne JEDE FX-Konvertierung, obwohl
    # sie in eine Spalte "Betrag ({base_currency})" gerendert wird -- das genaue
    # Gegenteil des bereits 2026-08-07 gefixten Doppel-FX-Bugs (jener konvertierte
    # zu VIEL, dieser gar nicht). Seit BASE-CURRENCY-HARDCODED-001 (2026-09-27)
    # koennen Mandate eine Nicht-CHF-base_currency haben, wodurch Positionen in
    # Fremdwaehrung real vorkommen. convert_rappen() nutzt ohne explizite
    # `source` die bereits von _build_pdf_context() aktivierte Request-FX-Quelle
    # (set_active_fx_source) -- kein zusaetzlicher DB-Query noetig.
    target_currency = str(getattr(mandate, "base_currency", "CHF") or "CHF").upper()
    rows = (
        db.query(WealthPosition)
        .filter(
            WealthPosition.client_id == mandate.client_id,
            WealthPosition.is_active == 1,
            WealthPosition.deleted_at.is_(None),
        )
        .all()
    )
    # P2-3 (Audit-Finding, 2026-10-07): exaktes String-Match umging die
    # Legacy-Alias-Normalisierung (canonical_assignment), die
    # portfolio_engine.py fuer denselben Vergleich anwendet -- eine Position
    # mit einem fruehen Legacy-Label (z.B. "Beratungsvermoegen" ohne Umlaut)
    # haette hier gefehlt, obwohl die SAA-Engine sie korrekt zuordnet.
    rows = [row for row in rows if canonical_assignment(getattr(row, "assignment", None)) == "Beratungsvermögen"]
    # CCX-P3-FX (N-909-01): strikte Basis (belegte, frische Kurse; Ersatzkurs =
    # fehlend) -> FxBasisError CCX_FX_BASIS_* vor dem Rendern/Archivieren.
    basis = load_fx_basis(db, target_currency, {getattr(r, "currency", None) for r in rows},
                          tenant_id=getattr(mandate, "tenant_id", None))
    split_fields = {
        "equities": ("alloc_equities_bps", "Aktien"),
        "bonds": ("alloc_bonds_bps", "Obligationen"),
        "real_estate": ("alloc_real_estate_bps", "Immobilien"),
        "alternatives": ("alloc_alternatives_bps", "Alternative Anlagen"),
        "liquidity": ("alloc_liquidity_bps", "Liquidität"),
    }
    positions: list[dict] = []
    current_amounts = {bucket: 0 for bucket in split_fields}
    total = 0
    for row in rows:
        raw_value = int(getattr(row, "current_value_rappen", 0) or 0)
        value = basis.convert(raw_value, getattr(row, "currency", None)).converted_amount_minor
        if value <= 0:
            continue
        total += value
        any_split = False
        for bucket, (attr, label) in split_fields.items():
            bps = int(getattr(row, attr, 0) or 0)
            if bps <= 0:
                continue
            any_split = True
            amount = int(round(value * bps / 10000))
            current_amounts[bucket] += amount
            positions.append({
                "asset_class": bucket,
                "sub_asset_class": label,
                "current_amount_rappen": amount,
            })
        if not any_split:
            bucket = _bucket_key(getattr(row, "position_type", None)) or "liquidity"
            current_amounts[bucket] += value
            positions.append({
                "asset_class": bucket,
                "sub_asset_class": str(getattr(row, "label", "") or getattr(row, "position_type", "") or bucket),
                "current_amount_rappen": value,
            })
    current_bps = {
        bucket: int(round(amount / total * 10000)) if total > 0 else 0
        for bucket, amount in current_amounts.items()
    }
    return positions, current_bps, total


def _advisory_wealth_from_capture(mandate: Mandate, db: Session) -> int | None:
    """H12 N-910-11 (CTO-/Codex-Entscheid): Beratungsvermoegen fuer Risikoprofil
    und allgemeinen Vertrag aus der Vermoegenserfassung -- aktive Positionen mit
    Zuordnung Beratungsvermoegen, in Mandats-Basiswaehrung ueber die strikte
    FX-Basis (P3; Ersatzkurs/veraltet -> ``CCX_FX_BASIS_*`` vor dem Rendern).
    Dieselbe Summe wie ``advisory_wealth_at_generation_rappen`` der Engine
    (positive Werte, auch externe Vorsorge), aber zum Druckzeitpunkt statt zum
    Generierungszeitpunkt. Ohne Positionen: ``None`` (keine Zeile)."""
    _positions, _bps, total = _advisory_wealth_positions(mandate, db)
    return total or None


def _largest_remainder_split(total: int, weights: list[int], labels: list[str]) -> list[int]:
    """Ganzzahlige Aufteilung nach Largest Remainder (Hamilton), Tie-Break
    groesseres Gewicht, dann Label -- dieselbe Regel wie
    services.sub_allocation_apportionment.apportion_bps, hier nur fuer die
    Franken-Rundung der PDF-Darstellung (bewusst lokal: keine zusaetzliche
    Modulabhaengigkeit des Routers, Architektur-Ratsche)."""
    clean = [max(0, int(w)) for w in weights]
    weight_sum = sum(clean)
    total = int(total)
    if weight_sum <= 0 or total <= 0:
        return [0] * len(clean)
    floors = [total * w // weight_sum for w in clean]
    remainders = [total * w % weight_sum for w in clean]
    order = sorted(range(len(clean)), key=lambda i: (-remainders[i], -clean[i], str(labels[i]), i))
    for i in order[: total - sum(floors)]:
        floors[i] += 1
    return floors


def _generation_date_label(created_at) -> str:
    """N-858-8: Generierungsdatum in Europe/Zurich (created_at ist UTC)."""
    from zoneinfo import ZoneInfo

    raw = str(created_at or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:10] or "Generierung"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo("Europe/Zurich")).strftime("%d.%m.%Y")


def _strategy_basis_from_allocation(
    ta_obj, engine_payload: dict | None, current_advisory_wealth_rappen: int | None, currency: str = "CHF",
    mandate_type: str | None = None,
) -> dict:
    """Pruefrunde #858 N-858-2: Strategiebasis und Reserve aus EINEM Zeitpunkt.

    ``build_target_payload_from_allocation`` rechnet ``strategy_base_rappen``
    mit dem AKTUELLEN Beratungsvermoegen, das PDF zeigt aber das Vermoegen bei
    Generierung. Die Differenz beider Werte als Reserve war nach einer
    Vermoegensaenderung falsch (bei Anstieg still 0). Quelle ist deshalb der
    gespeicherte Generierungs-Snapshot der TargetAllocation
    (``external_reserve_at_generation_rappen``); nur Altbestaende ohne
    Snapshot fallen auf die Payload-Reserve zurueck. Weicht das aktuelle
    Beratungsvermoegen ab, wird darauf ausdruecklich hingewiesen.
    """
    payload = engine_payload if isinstance(engine_payload, dict) else {}
    current = int(current_advisory_wealth_rappen or 0)
    # I-02 (Integrationsprobe 2026-11-07): ein Snapshot von 0 ist ein Betrag,
    # kein fehlender Wert -- nur None (Altbestand) faellt aufs aktuelle
    # Beratungsvermoegen zurueck (wie N-858-11).
    snapshot = getattr(ta_obj, "advisory_wealth_at_generation_rappen", None)
    advisory = int(snapshot) if snapshot is not None else current
    has_basis = snapshot is not None or bool(advisory)
    stored = getattr(ta_obj, "external_reserve_at_generation_rappen", None)
    reserve = int(stored) if stored is not None else int(payload.get("external_reserve_rappen") or 0)
    reserve = min(max(0, reserve), max(0, advisory))
    ccy = str(currency or "CHF").upper()  # N-858-6: Mandatswaehrung, nicht fest CHF
    amount = lambda r: format_amount_minor(r, ccy)  # noqa: E731  (G7: Half-up statt round())
    notes = []
    roles = mandate_role_texts(mandate_type)  # pk69i (A1182f P2-A)
    if advisory and reserve >= advisory:
        # N-858-7: alles in der Reserve -- Basis 0 sichtbar machen statt die
        # Reserve still auf 0 zu setzen.
        notes.append(
            f"Die Liquiditätsreserve ({amount(reserve)}) umfasst {roles['wealth_object'].replace('das ', 'das ganze ', 1)}: "
            "keine investierbare Strategiebasis."
        )
    if has_basis and current and abs(current - advisory) >= 100:
        date_label = _generation_date_label(getattr(ta_obj, "created_at", None))
        notes.append(
            f"Strategie berechnet auf {roles['wealth_inline']} {amount(advisory)} per {date_label}; "
            f"aktuelles {roles['wealth_inline']} {amount(current)}. Für aktuelle Beträge die "
            "Anlagestrategie neu berechnen."
        )
    note = " ".join(notes) or None
    return {
        "advisory_wealth_rappen": advisory if has_basis else None,
        "strategy_base_rappen": advisory - reserve if has_basis else None,
        "external_reserve_rappen": reserve,
        "note": note,
    }


def _strategy_presentation_amounts(
    advisory_wealth_rappen: int | None,
    strategy_base_rappen: int | None,
    target_alloc_bps: dict[str, int],
    raw_sub_allocations: list | None,
) -> dict:
    """Live-Test 2026-11 H2/H3: EINE Rechenbasis fuer alle Betraege im PDF.

    Die SAA-Gewichte beziehen sich auf die Strategiebasis (Beratungsvermoegen
    minus externe Liquiditaetsreserve, ``portfolio_engine.
    _investable_advisory_wealth_rappen``) -- so rechnen App-Buckets und
    Produktempfehlung. Das PDF rechnete Hauptklassen dagegen auf dem vollen
    Beratungsvermoegen und Subklassen aus der Produktempfehlung (andere
    Basis, EM im CH-Produkt). Reine Darstellung: Gewichte bleiben unveraendert.

    Rundung in ganzen Franken nach Largest Remainder, damit Subklassen exakt
    auf die Klasse, Klassen exakt auf die Strategiebasis und Strategiebasis +
    Reserve exakt auf das Beratungsvermoegen summieren.
    """
    advisory = max(0, int(advisory_wealth_rappen or 0))
    # N-858-7: None = keine Angabe (Rueckfall auf das Beratungsvermoegen),
    # 0 = alles in der Reserve (Basis 0, Reserve = Beratungsvermoegen).
    base = advisory if strategy_base_rappen is None else max(0, int(strategy_base_rappen))
    if base > advisory:
        base = advisory
    # G7: dieselbe Regel wie die App (core.presentation_rounding.presentation_amounts):
    # Half-up auf ganze Franken (vorher round() = Banker's Rounding), Klassen per
    # Largest Remainder auf die Strategiebasis.
    buckets = [b for b, bps in (target_alloc_bps or {}).items() if int(bps or 0) > 0]
    units = presentation_amounts(advisory, base, [int(target_alloc_bps[b]) for b in buckets], buckets)
    advisory_chf, base_chf, reserve_chf = units["advisory_units"], units["base_units"], units["reserve_units"]
    bucket_chf = units["bucket_units"]
    bucket_amounts = {b: chf * 100 for b, chf in zip(buckets, bucket_chf)}

    by_bucket: dict[str, list[dict]] = {}
    for item in raw_sub_allocations or []:
        if not isinstance(item, dict):
            continue
        bucket = _bucket_key(item.get("asset_class"))
        bps = int(item.get("target_weight_bps") or 0)
        sub = str(item.get("sub_asset_class") or "").strip()
        if not bucket or not sub or bps <= 0:
            continue
        by_bucket.setdefault(bucket, []).append({
            "asset_class": bucket, "sub_asset_class": sub, "target_weight_bps": bps,
        })
    sub_allocations: list[dict] = []
    for bucket, rows in by_bucket.items():
        total_chf = bucket_amounts.get(bucket, 0) // 100
        split = _largest_remainder_split(
            total_chf, [r["target_weight_bps"] for r in rows], [r["sub_asset_class"] for r in rows],
        )
        for row, chf in zip(rows, split):
            sub_allocations.append({**row, "target_amount_rappen": chf * 100})

    return {
        "bucket_amounts_rappen": bucket_amounts,
        "strategy_base_rappen": base_chf * 100 if advisory else None,
        "external_reserve_rappen": reserve_chf * 100,
        "sub_allocations": sub_allocations,
    }


def _other_wealth_positions(mandate: Mandate, db: Session) -> list[dict]:
    """Nicht-Beratungsvermoegen-Positionen fuer die Anlagestrategie-PDF's
    "Anderes Vermoegen"-Tabelle. Analoges FX-DRIFT-001/P2-3-Fix wie
    _advisory_wealth_positions() oben (siehe deren Docstring) -- als eigene
    Funktion extrahiert (statt inline in _build_anlagestrategie_data), damit
    sie direkt unit-testbar ist, ohne die volle Strategie-Decision-Anchor-
    Pipeline (TargetAllocation/CMA/RiskAssessment) mitzuseeden."""
    from models.wealth import WealthPosition
    from services.wealth_position_semantics import canonical_assignment, is_liability_assignment

    other_wealth_positions: list[dict] = []
    client_id = getattr(mandate, "client_id", None)
    if not client_id:
        return other_wealth_positions
    target_currency = str(getattr(mandate, "base_currency", "CHF") or "CHF").upper()
    rows = (
        db.query(WealthPosition)
        .filter(
            WealthPosition.client_id == client_id,
            WealthPosition.is_active == 1,
            WealthPosition.deleted_at.is_(None),
        )
        .all()
    )
    rows = [
        wp for wp in rows
        if canonical_assignment(getattr(wp, "assignment", None)) != "Beratungsvermögen"
    ]
    # CCX-P3-FX (N-909-01): strikte Basis, sonst typisierte Sperre.
    basis = load_fx_basis(db, target_currency, {getattr(wp, "currency", None) for wp in rows},
                          tenant_id=getattr(mandate, "tenant_id", None))
    for wp in rows:
        raw_amt = int(getattr(wp, "current_value_rappen", 0) or 0)
        amt = basis.convert(raw_amt, getattr(wp, "currency", None)).converted_amount_minor
        if amt == 0:
            continue
        other_wealth_positions.append({
            "label": str(getattr(wp, "label", "—") or "—"),
            "amount_rappen": amt,
            "kind": str(getattr(wp, "position_type", "") or ""),
            # Live-Test 2026-11 H1: Betraege sind immer >= 0, die Richtung
            # laeuft ueber das Assignment (LIABILITY-PUBLICATION-001). Ohne
            # dieses Flag summierte die PDF-Tabelle eine Hypothek als Aktivum
            # (ETW 500k + Hypothek 300k = "Total Anderes Vermoegen 800k"
            # statt netto 200k wie in der App).
            "is_liability": bool(is_liability_assignment(getattr(wp, "assignment", None))),
        })
    return other_wealth_positions


def _latest_target_allocation(mandate: Mandate, db: Session):
    from models.allocation import TargetAllocation

    current_rows = (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .order_by(TargetAllocation.version.desc(), TargetAllocation.created_at.desc())
        .limit(2)
        .all()
    )
    if len(current_rows) > 1:
        raise ValueError(
            "Mehrere aktuelle Soll-Allokationen gefunden; vor der "
            "PDF-Erstellung muss der Strategie-Stand bereinigt werden."
        )
    # A historic non-current allocation is an audit record, never a valid
    # substitute for the customer's active strategy.
    return current_rows[0] if current_rows else None


def _assert_report_allocation_context(
    mandate: Mandate, db: Session, expected_allocation_id: str | None
) -> None:
    """ALLOC-EDITOR-STALE-001: ein Strategie-PDF darf nur aus genau der
    Allokation entstehen, die der Browser anzeigt. Abweichung -> 409
    ``... [allocation_report_context_stale]``. Ohne Token keine Pruefung;
    die Persistenz-Staleness (Risikoprofil/Inputs) prueft weiterhin der
    Payload-Pfad fail-closed."""
    # Direktaufrufe (Tests/interne Pfade) uebergeben den Query-Default
    # (FieldInfo) statt None -- nur echte Zeichenketten sind ein Token.
    if not isinstance(expected_allocation_id, str) or not expected_allocation_id.strip():
        return
    try:
        current = _latest_target_allocation(mandate, db)
        assert_report_allocation_matches(current, expected_allocation_id)
    except (AllocationVersionConflict, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _require_strategy_decision_anchors(mandate: Mandate, db: Session):
    """Load the exact, publishable decision chain for a strategy report."""
    from models.allocation import CapitalMarketAssumption, OptimizerPolicy
    from models.profiling import RiskAssessment

    allocation = _latest_target_allocation(mandate, db)
    if allocation is None:
        raise ValueError(
            "Keine aktuelle Soll-Allokation vorhanden; bitte die Strategie "
            "neu berechnen, bevor ein Strategiebericht erstellt wird."
        )
    if int(getattr(allocation, "context_artifacts_required", 0) or 0) != 1:
        raise ValueError(
            "Die aktuelle Soll-Allokation ist ein Legacy-Artefakt ohne "
            "vollständige Entscheidungskontexte; bitte Strategie neu berechnen."
        )

    policy_id = str(getattr(allocation, "policy_id", "") or "").strip()
    policy = (
        db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
        if policy_id
        else None
    )
    if policy is None:
        raise ValueError(
            "Die von der Soll-Allokation referenzierte Optimizer-Policy fehlt; "
            "bitte Strategie neu berechnen."
        )
    if int(getattr(policy, "is_current", 0) or 0) != 1:
        raise ValueError(
            "Die von der Soll-Allokation referenzierte Optimizer-Policy ist "
            "nicht mehr aktuell; bitte Strategie neu berechnen."
        )

    assessment_id = str(
        getattr(allocation, "based_on_assessment_id", "") or ""
    ).strip()
    assessment = (
        db.query(RiskAssessment)
        .filter(
            RiskAssessment.id == assessment_id,
            RiskAssessment.mandate_id == mandate.id,
            RiskAssessment.deleted_at.is_(None),
        )
        .first()
        if assessment_id
        else None
    )
    if assessment is None:
        raise ValueError(
            "Das von der Soll-Allokation referenzierte Risikoprofil fehlt oder "
            "gehört nicht zu diesem Mandat; bitte Strategie neu berechnen."
        )
    if int(getattr(assessment, "is_current", 0) or 0) != 1:
        raise ValueError(
            "Das von der Soll-Allokation referenzierte Risikoprofil ist nicht "
            "mehr aktuell; bitte Strategie neu berechnen."
        )

    cma_id = str(
        getattr(allocation, "capital_market_assumptions_id", "") or ""
    ).strip()
    snapshot_cma = (
        db.query(CapitalMarketAssumption)
        .filter(
            CapitalMarketAssumption.id == cma_id,
            CapitalMarketAssumption.deleted_at.is_(None),
        )
        .first()
        if cma_id
        else None
    )
    if snapshot_cma is None:
        raise ValueError(
            "Der von der Soll-Allokation referenzierte CMA-Snapshot fehlt; "
            "aktuelle Ersatzannahmen sind unzulässig. Bitte Strategie neu "
            "berechnen."
        )
    return allocation, policy, assessment, snapshot_cma


def _mc_has_distribution(mc: dict) -> bool:
    """N-873-04: Der MC-Erzeuger liefert fuer leere bzw. einelementige
    Stichproben den Platzhalter 0 (``_percentile([])``, ``_stddev_bps`` bei
    < 2 Werten). Bei weniger als zwei Pfaden oder Horizont < 1 Jahr ist eine
    0 also kein gerechneter Wert. Altpayloads ohne diese Angaben gelten als
    vollstaendig (keine Aussage moeglich)."""
    for key, minimum in (("simulations", 2), ("horizon_years", 1)):
        raw = mc.get(key)
        if raw is None:
            continue
        try:
            if int(raw) < minimum:
                return False
        except (TypeError, ValueError):
            return False
    return True


def _optional_mc_bps(mc: dict, key: str) -> int | None:
    """MC-Kennzahl in bps; None nur bei fehlendem Wert, 0 bleibt 0 (N-858-12).
    Ohne auswertbare Verteilung (N-873-04) ist jede Kennzahl None."""
    if not _mc_has_distribution(mc):
        return None
    raw = mc.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    return int(raw)


def _knowledge_map_from_json(raw) -> dict[str, bool]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, bool] = {}
    for key, value in parsed.items():
        if isinstance(value, dict):
            result[str(key)] = bool(
                value.get("known")
                or value.get("informed")
                or value.get("has_experience")
            )
        else:
            result[str(key)] = bool(value)
    return result


def _build_anlagestrategie_data(mandate: Mandate, db: Session) -> AnlagestrategieData:
    """Extrahiert AnlagestrategieData aus DB-Models — Sprint 11 erweitert.

    Die Strategie-Anker sind fail-closed; nur optionale Anzeige-Sektionen
    verwenden defensive Defaults.

    Sprint U-P1 Fix C2+C5: Risk-Metrics (expected_return, expected_vol, MC,
    Goal-Analysis) kommen jetzt aus build_target_payload_from_allocation
    (echtes √(w'Σw) + echte Monte-Carlo) statt aus stress_evaluations_json +
    linearer Vol-Summe.
    """
    target_alloc_bps: dict[str, int] = {}
    bucket_bands: dict[str, tuple] = {}
    bucket_amounts: dict[str, int] = {}
    cma_return = 0
    cma_vol = 0
    advisory_wealth = None
    ta_obj = None
    engine_payload: dict | None = None
    allocation_preferences: dict = {}
    advisory_positions, current_allocation_bps, current_advisory_wealth = _advisory_wealth_positions(mandate, db)

    # ---- TargetAllocation + Engine-Payload (Single-Source-of-Truth) ----
    # Preflight before any defensive report enrichment: this is the immutable
    # strategy decision chain, and failures must reach the route as HTTP 409.
    ta_obj, policy, assessment_obj, snapshot_cma = (
        _require_strategy_decision_anchors(mandate, db)
    )
    target_alloc_bps = _target_allocation_weights(ta_obj)
    bucket_bands = _target_allocation_bands(ta_obj)
    # N-858-11: ein Generierungs-Snapshot von 0 ist ein Betrag (Strategie auf 0
    # gerechnet); nur ein fehlender Snapshot (None, Altbestand) faellt zurueck.
    _snapshot = getattr(ta_obj, "advisory_wealth_at_generation_rappen", None)
    advisory_wealth = int(_snapshot) if _snapshot is not None else (
        int(getattr(ta_obj, "advisory_wealth_at_generation_rappen", 0) or 0)
        or current_advisory_wealth
        or None
    )
    prefs_raw = getattr(ta_obj, "preferences_json", None)
    if prefs_raw:
        parsed_prefs = json.loads(prefs_raw)
        if not isinstance(parsed_prefs, dict):
            raise ValueError(
                "Die gespeicherten Strategie-Präferenzen sind ungültig; "
                "bitte Strategie neu berechnen."
            )
        allocation_preferences = parsed_prefs

    # Exact immutable anchors only. In particular, do not call the runtime
    # reference-data seeder or use today's CMA as a replacement snapshot.
    from services.portfolio_engine import build_target_payload_from_allocation, tail_distribution_state

    engine_payload = build_target_payload_from_allocation(
        db=db,
        mandate=mandate,
        allocation=ta_obj,
        policy=policy,
        cma=snapshot_cma,
        assessment=assessment_obj,
        preferences=None,
    )

    # BAND-DEVIATION-REASON-REQUIRED-001: Abweichung vom Eignungsrahmen des
    # Risikoprofils aus dem persistierten Praeferenz-Snapshot -- dieselbe
    # Quelle wie das Freigabe-Gate. Fail-closed (ValueError -> 409).
    from services.portfolio_engine_house_matrix import (
        house_band_deviation_disclosure_for_allocation,
    )

    band_disclosure = house_band_deviation_disclosure_for_allocation(
        db, ta_obj, assessment_obj, policy,
    )

    # ---- CMA-Werte aus Engine-Payload (echtes √(w'Σw) via _portfolio_volatility_bps) ----
    if not isinstance(engine_payload, dict):
        raise ValueError(
            "Die Strategie-Engine lieferte kein gültiges Ergebnis; bitte "
            "Strategie neu berechnen."
        )
    cma_return = int(engine_payload.get("expected_return_bps", 0) or 0)
    cma_vol = int(engine_payload.get("expected_volatility_bps", 0) or 0)

    # Live-Test 2026-11 H2/H3: Betraege auf der Strategiebasis der Engine
    # (Gewichte beziehen sich auf Beratungsvermoegen minus externe Reserve),
    # Reserve separat, Subklassen aus der SAA-Sub-Allokation.
    # N-858-2: Basis und Reserve aus dem Generierungs-Snapshot, nicht aus dem
    # live gerechneten Payload (anderer Zeitpunkt).
    strategy_basis = _strategy_basis_from_allocation(
        ta_obj, engine_payload, current_advisory_wealth,
        currency=str(getattr(mandate, "base_currency", "CHF") or "CHF"),
        mandate_type=getattr(mandate, "mandate_type", None),
    )
    presentation_amounts = _strategy_presentation_amounts(
        strategy_basis["advisory_wealth_rappen"],
        strategy_basis["strategy_base_rappen"],
        target_alloc_bps,
        engine_payload.get("sub_allocations"),
    )
    bucket_amounts = presentation_amounts["bucket_amounts_rappen"]

    # ---- Risk-Assessment ----
    risk_score_x10 = None
    risk_label = None
    risk_is_overridden = False
    risk_override_reason = None
    investment_horizon = None
    knowledge_services: dict = {}
    knowledge_instruments: dict = {}
    # The TargetAllocation's immutable assessment anchor is the sole source
    # for every strategy risk field.  Re-querying "the latest current" row
    # here can combine engine analytics from assessment A with the profile,
    # knowledge or answers of assessment B when reference data is ambiguous.
    ra = assessment_obj
    risk_is_overridden = bool(getattr(ra, "is_overridden", 0))
    score_raw = (
        getattr(ra, "override_score_x10", None)
        if risk_is_overridden
        else getattr(ra, "final_score_x10", None)
    )
    if score_raw is None:
        score_raw = getattr(ra, "final_score_x10", None) or getattr(
            ra, "override_score_x10", None
        )
    risk_score_x10 = int(score_raw) if score_raw is not None else None
    risk_label = (
        (getattr(ra, "override_profile", None) if risk_is_overridden else None)
        or getattr(ra, "final_profile", None)
        or getattr(ra, "risk_capacity_profile", None)
    )
    risk_override_reason = (
        str(getattr(ra, "override_reason", "") or "").strip() or None
    )
    investment_horizon = (
        int(getattr(ra, "investment_horizon_years", 0) or 0) or None
    )
    for json_attr, target in [
        ("knowledge_services_json", knowledge_services),
        ("knowledge_instruments_json", knowledge_instruments),
    ]:
        target.update(
            _knowledge_map_from_json(getattr(ra, json_attr, None))
        )

    # ---- Produkte (Recommendation) ----
    products: list = []
    recommendation_status: str | None = None
    last_run = None  # H-316 F7: Vereinbarung des Laufs fuer die Paritaet
    try:
        from models.review import Product, RecommendationPosition
        from services.esg_data_provenance import product_esg_data_status
        # PDF-RUN-RESOLVER-001: dieselbe Regel wie _build_portfolio_data
        # (Final, sonst Draft, gebunden an die AKTUELLE TargetAllocation).
        # Kein passender Run -> keine Produkte + expliziter Marker, nie ein
        # Rueckfall auf den juengsten Run einer ueberholten Allokation.
        current_ta_for_run = _latest_target_allocation(mandate, db)
        last_run = resolve_current_recommendation_run(
            db, mandate.id, getattr(current_ta_for_run, "id", None)
        )
        if last_run is None:
            recommendation_status = NO_CURRENT_RECOMMENDATION_MARKER
        if last_run is not None:
            positions = (
                db.query(RecommendationPosition)
                .filter(RecommendationPosition.run_id == last_run.id)
                .all()
            )
            product_ids = [p.product_id for p in positions if p.product_id]
            products_map = {}
            if product_ids:
                product_rows = db.query(Product).filter(Product.id.in_(product_ids)).all()
                products_map = {p.id: p for p in product_rows}

            ter_terms = run_ter_lookup(db, last_run)
            for pos in positions:
                product_obj = products_map.get(pos.product_id)
                asset_class = _bucket_key(getattr(product_obj, "asset_class", None)) or "alternatives"
                sub_class = str(getattr(product_obj, "sub_asset_class", "") or "")
                target_amt = int(getattr(pos, "target_amount_rappen", 0) or 0)

                products.append({
                    "name": str(getattr(product_obj, "product_name", None) or "—"),
                    "isin": str(getattr(product_obj, "isin", "") or ""),
                    "asset_class": asset_class,
                    "sub_asset_class": sub_class,
                    "currency": str(getattr(product_obj, "currency", "CHF") or "CHF"),
                    "ter_bps": ter_terms(pos.product_id)[1],  # C-COMP-02: nur gebundene Evidenz
                    "provider": str(getattr(product_obj, "provider", "") or ""),
                    "target_weight_bps": int(getattr(pos, "target_weight_bps", 0) or 0),
                    "target_amount_rappen": target_amt,
                    # ESG-SEED-PROVENANCE-001: Kundendokument bestaetigt kein
                    # ESG-Kriterium auf unbelegten Seed-Werten.
                    "esg_data_status": product_esg_data_status(product_obj) if product_obj is not None else None,
                })

    except Exception as exc:
        logger.warning(
            "PDF data-load section failed for mandate %s: %s",
            getattr(mandate, "id", "?"), exc,
        )

    # ---- Other Wealth (NICHT-Beratungsvermoegen) ----
    other_wealth_positions: list = []
    try:
        other_wealth_positions = _other_wealth_positions(mandate, db)
    except Exception as exc:
        logger.warning(
            "PDF data-load other_wealth failed for mandate %s: %s",
            getattr(mandate, "id", "?"), exc,
        )

    # ---- Risk-Answers (Frage-Antwort fuer Eignungspruefung) ----
    risk_answers: list = []
    from models.profiling import RiskAssessmentAnswer

    ans_rows = (
        db.query(RiskAssessmentAnswer)
        .filter(RiskAssessmentAnswer.assessment_id == assessment_obj.id)
        .order_by(RiskAssessmentAnswer.question_number.asc())
        .all()
    )
    for a in ans_rows:
        risk_answers.append({
            "question_number": int(getattr(a, "question_number", 0) or 0),
            "question_section": str(getattr(a, "question_section", "") or ""),
            "answer_label": str(getattr(a, "answer_label", "") or ""),
            "answer_points": int(getattr(a, "answer_points", 0) or 0),
        })

    # ---- Cashflow-Events + Goals-List (Seite 12 der Vorlage) ----
    cashflow_events: list = []
    cashflow_outflows: list = []
    goals_list: list = []
    try:
        from models.wealth import Cashflow, WealthInflow, Goal
        client_id = getattr(mandate, "client_id", None)
        if client_id:
            # Einkommensseite Cashflows + WealthInflows
            cfs = (
                db.query(Cashflow)
                .filter(
                    Cashflow.client_id == client_id,
                    Cashflow.is_active == 1,
                    Cashflow.is_included == 1,
                    Cashflow.deleted_at.is_(None),
                )
                .all()
            )
            for cf in cfs:
                kind = str(getattr(cf, "cashflow_type", "") or "")
                # pk69e (A1182b P2-5): Ausgaben (Expense) stehen als Abfluesse daneben --
                # dieselben Zeilen wie die Projektion; vorher fehlten sie ganz.
                if kind.lower() in ("expense", "ausgabe", "abfluss"):
                    cashflow_outflows.append({
                        "name": str(getattr(cf, "label", "—") or "—"),
                        "household_member": "",
                        "recurrence": str(getattr(cf, "frequency", "") or "—"),
                        "start_label": str(getattr(cf, "valid_from", "") or "—"),
                        "amount_rappen": int(getattr(cf, "amount_rappen", 0) or 0),
                    })
                    continue
                if kind.lower() not in ("einkommen", "income", "zufluss"):
                    continue
                cashflow_events.append({
                    "name": str(getattr(cf, "label", "—") or "—"),
                    "household_member": "",
                    "recurrence": str(getattr(cf, "frequency", "") or "—"),
                    "start_label": str(getattr(cf, "valid_from", "") or "—"),
                    "amount_rappen": int(getattr(cf, "amount_rappen", 0) or 0),
                })
            inflows = (
                db.query(WealthInflow)
                .filter(
                    WealthInflow.client_id == client_id,
                    WealthInflow.is_active == 1,
                    WealthInflow.deleted_at.is_(None),
                )
                .all()
            )
            from services.wealth_inflow_certainty import is_uncertain

            for inf in inflows:
                # INFLOW-CERTAINTY-001: unsichere Zufluesse sichtbar, aber als
                # nicht eingerechnet gekennzeichnet.
                inf_name = str(getattr(inf, "label", "—") or "—")
                if is_uncertain(inf):
                    inf_name += " (unsicher, nicht eingerechnet)"
                cashflow_events.append({
                    "name": inf_name,
                    "household_member": "",
                    "recurrence": "Einmalig" if not getattr(inf, "is_recurring", 0) else
                                  str(getattr(inf, "frequency", "") or "Wiederkehrend"),
                    "start_label": str(getattr(inf, "expected_year", "") or "—"),
                    "amount_rappen": int(getattr(inf, "amount_rappen", 0) or 0),
                })

        # Goals fuer Mandate
        goals_q = (
            db.query(Goal)
            .filter(
                Goal.mandate_id == mandate.id,
                Goal.is_active == 1,
                Goal.is_included == 1,
                Goal.deleted_at.is_(None),
            )
            .order_by(Goal.rank.asc())
            .all()
        )
        for g in goals_q:
            target_amt = int(getattr(g, "target_amount_rappen", 0) or 0) or 0
            target_wealth = int(getattr(g, "target_wealth_rappen", 0) or 0) or 0
            target_pct = getattr(g, "target_return_bps", None)
            if target_pct is not None:
                target_pct = float(target_pct) / 100.0  # bps→%
            start = str(getattr(g, "start_date", "") or "—")
            target_date = str(getattr(g, "target_date", "") or "—")
            period = f"{start} – {target_date}" if start != "—" or target_date != "—" else "—"
            goals_list.append({
                "goal_id": str(getattr(g, "id", "") or ""),  # R-00d: Zuordnung zum Fehlbetrags-Snapshot
                "rank": int(getattr(g, "rank", 0) or 0),
                "name": str(getattr(g, "label", "—") or "—"),
                "category": str(getattr(g, "goal_family", "") or "—"),
                "recurrence": str(getattr(g, "frequency", "") or "Einmalig"),
                "period_label": period,
                "amount_rappen": target_amt or target_wealth,
                "target_pct": target_pct,
            })
    except Exception as exc:
        logger.warning(
            "PDF data-load cashflow/goals failed for mandate %s: %s",
            getattr(mandate, "id", "?"), exc,
        )

    # ---- Goal-Analysis: ohne Datenquelle, bewusst leer ----
    #
    # GOAL-ANALYSIS-PDF-DEAD-SOURCE-001: hier stand ein Lesezugriff auf
    # `ta_obj.goal_analysis_json`. Diese Spalte existiert auf
    # `TargetAllocation` NICHT (nur `goal_achievability_json`, siehe
    # models/allocation.py) -- der getattr lieferte also IMMER None, und weil
    # der ganze Block in einem defensiven except liegt, blieb der
    # Zielanalyse-Abschnitt des PDF stillschweigend leer.
    #
    # Die naheliegende Korrektur waere, stattdessen
    # `goal_achievability_json` zu lesen. Das ist NACHGEPRUEFT FALSCH: die
    # beiden Nutzlasten haben verschiedene Formen. Persistiert wird
    # {goal_id, label, target_kind, probability, tau, status, hardness,
    # lower_confidence_bound, effective_sample_size, validation_seed,
    # reliability_verdict}; dieser Leser erwartete {rank, label,
    # achievement_score, target_text, shortfall_rappen}. Nur `label`
    # ueberlappt, und `shortfall_rappen` kommt in der Quelle gar nicht vor.
    # Ein Umbenennen des Feldnamens wuerde eine Tabelle erzeugen, in der
    # Rang, Erreichungsgrad, Zieltext und Fehlbetrag durchgaengig 0 bzw. leer
    # sind -- also eine Falschaussage statt einer Luecke.
    #
    # Deshalb bleibt der Abschnitt leer, aber nicht mehr verdeckt durch
    # toten Code, der funktionsfaehig aussieht. Damit er echte Daten zeigt,
    # braucht es eine Produktentscheidung (was soll die Zielanalyse im PDF
    # ausweisen?) und moeglicherweise zusaetzlich persistierte Felder --
    # `shortfall_rappen` ist heute nirgends gespeichert.
    #
    # R-00d (H-307 Q4): der Fehlbetrag je Ziel ist jetzt im gebundenen
    # Snapshot der Soll-Allokation gespeichert (goal_shortfall_snapshot_json)
    # und wird unten als eigene Liste `goal_shortfall` gelesen -- gleiche
    # Quelle wie App und Beratungsbericht, keine Neuberechnung hier.
    goal_analysis: list = []

    # ---- Stress/MC-Werte (echte MC-Werte aus Engine-Payload) ----
    # Sprint U-P1 Fix C2: PDF las vorher `median_cagr_bps`/`var_95_bps`/
    # `max_drawdown_bps` aus stress_evaluations_json — diese Keys existierten
    # dort NICHT (Stress-JSON hat scenario-spezifische Felder wie
    # `end_wealth_rappen`, `min_year_wealth_rappen`). Resultat: PDF zeigte
    # immer 0/None fuer CAGR + VaR + Drawdown. Jetzt aus engine_payload.
    max_dd_bps = None
    var_95_bps = None
    median_cagr_bps = None
    # Roadmap #57/#58 (Standpunkt 2026-08-07): SOLL/IST-Vergleich + Risiko-
    # Kennzahlen ins PDF -- dieselbe engine_payload["monte_carlo"], die oben
    # schon fuer die SOLL-Metriken geladen wird, hat die current_*-Gegenstuecke
    # bereits fertig berechnet (siehe _run_allocation_monte_carlo Return).
    current_goal_analysis: list = []
    target_median_end_rappen = None
    target_p90_end_rappen = None
    target_p10_end_rappen = None
    current_median_end_rappen = None
    current_p90_end_rappen = None
    current_p10_end_rappen = None
    current_cagr_bps = None
    target_vol_1y_bps = None
    current_vol_1y_bps = None
    projection_end_year_label = None
    target_depletion_note = current_depletion_note = None
    risk_free_bps = risk_free_source = risk_free_missing_reason = None  # K-25a
    forecast_cost_note = forecast_cost_status = forecast_comparison_label = None  # R-00c / H-316
    forecast_fee_origin = None  # H-331 N11: Herkunft der abgezogenen Gebuehren
    tail_state = _tail_distribution_state(snapshot_cma, engine_payload, tail_distribution_state)  # H-311 WM-01
    if engine_payload is not None:
        mc = engine_payload.get("monte_carlo") or {}
        forecast_cost_note = forecast_cost_fields(mc.get("cost_basis")).get("cost_disclosure") or None
        forecast_cost_status = forecast_cost_fields(mc.get("cost_basis")).get("cost_basis_status") or None  # H-310c
        if isinstance(mc.get("cost_basis"), dict):
            forecast_fee_origin = mc["cost_basis"].get("fee_origin") or None
        forecast_comparison_label = with_fee_parity(  # H-316 (F7: Paritaet zur Vereinbarung des Laufs)
            forecast_cost_fields(mc.get("cost_basis")), mc.get("cost_basis"),
            getattr(last_run, "fee_assumptions_json", None)).get("comparison_label") or None
        if mc.get("risk_free_bps") is not None and not isinstance(mc.get("risk_free_bps"), bool):
            risk_free_bps = int(mc["risk_free_bps"])
            risk_free_source = mc.get("risk_free_source")
        else:
            risk_free_missing_reason = mc.get("risk_free_missing_reason")
        _mc_labels = mc.get("year_labels")
        if isinstance(_mc_labels, list) and _mc_labels:
            projection_end_year_label = str(_mc_labels[-1])
        try:
            # N-858-12: 0 bps ist ein gueltiger gerechneter Wert (z. B. reine
            # Liquiditaet: Drawdown 0, VaR 0) und darf nicht als "keine
            # Angabe" erscheinen. Nur ein fehlender Wert ist None.
            max_dd_bps = _optional_mc_bps(mc, "target_max_drawdown_p50_bps")
            var_95_bps = _optional_mc_bps(mc, "target_var_95_1y_bps")
            median_cagr_bps = _optional_mc_bps(mc, "target_annualized_return_p50_bps")
            current_cagr_bps = _optional_mc_bps(mc, "current_annualized_return_p50_bps")
            target_vol_1y_bps = _optional_mc_bps(mc, "target_volatility_1y_bps")
            current_vol_1y_bps = _optional_mc_bps(mc, "current_volatility_1y_bps")

            # Die SOLL-Endwerte netten die externe Reserve aus dem investierten
            # Kapital heraus (Optimizer-Konvention) -- fuer eine mit dem
            # Frontend konsistente Anzeige wieder dazu addieren (siehe
            # aaShowProjection() in ares.html). IST hat dieses Konzept
            # nicht (keine SOLL-Strategie-Reserve-Ausklammerung).
            # RESERVE-FUNDING-LEDGER-001: neue Payloads enthalten das
            # Reservekonto bereits im SOLL-Pfad -- dann NICHT erneut aufschlagen.
            reserve_rappen = (
                0 if mc.get("reserve_accounting_basis")
                else int(engine_payload.get("external_reserve_rappen", 0) or 0)
            )

            def _last(series_key: str, add_reserve: bool = False) -> int | None:
                series = mc.get(series_key)
                if not isinstance(series, list) or not series:
                    return None
                value = int(series[-1] or 0)
                if add_reserve and value:
                    value += reserve_rappen
                return value

            target_median_end_rappen = _last("target_p50_series_rappen", add_reserve=True)
            target_p90_end_rappen = _last("target_p90_series_rappen", add_reserve=True)
            target_p10_end_rappen = _last("target_p10_series_rappen", add_reserve=True)
            current_median_end_rappen = _last("current_p50_series_rappen")
            current_p90_end_rappen = _last("current_p90_series_rappen")
            current_p10_end_rappen = _last("current_p10_series_rappen")
            # E2E2-03: Verzehr im mittleren Verlauf -> Kennzahlen nicht aussagekraeftig.
            target_depletion_note = strategy_target_depletion_note(_mc_labels, mc.get("target_p50_series_rappen"), reserve_rappen)
            current_depletion_note = depletion_note(_mc_labels, mc.get("current_p50_series_rappen"))
        except (TypeError, ValueError) as exc:
            logger.warning(
                "PDF MC-metrics parse failed for mandate %s: %s",
                getattr(mandate, "id", "?"), exc,
            )
        raw_current_goal_analysis = engine_payload.get("current_goal_analysis")
        if isinstance(raw_current_goal_analysis, list):
            current_goal_analysis = [item for item in raw_current_goal_analysis if isinstance(item, dict)]

    horizon = int(getattr(mandate, "investment_horizon_years", 10) or 10)

    # Stage 7: Achievability + Limiting-Factor aus persistierter TA lesen.
    # `limiting_factor` wird in ALLEN Modi gesetzt (auch house_matrix-Default —
    # dort typisch "bandbreite" oder "risikoprofil"); `goal_achievability_json`
    # bleibt nur im stochastic-/shadow-Modus belegt.
    # Der Render-Helper `_make_strategy_reasoning_section` zeigt den Block,
    # sobald eines von beiden truthy ist — im Default-Pfad ergibt das eine
    # einzeilige Limiting-Factor-Hinweis-Zeile ohne Achievability-Tabelle.
    limiting_factor = getattr(ta_obj, "limiting_factor", None) if ta_obj else None
    goal_achievability: list = []
    goal_shortfall: list = []
    if ta_obj is not None:
        # GOAL-ANALYSIS-INTEGRITY-001: nur eine an den Context gebundene Analyse.
        from services.portfolio_engine_allocation_integrity import (
            bound_goal_achievability_json,
            bound_goal_shortfall_snapshot,
        )

        # R-00d (H-307 Q4): Fehlbetrag je Ziel aus dem gebundenen Snapshot.
        shortfall_entries = bound_goal_shortfall_snapshot(ta_obj, (engine_payload or {}).get("monte_carlo"))  # H-310c (7.3)

        raw_achievability = bound_goal_achievability_json(ta_obj)
        if raw_achievability:
            try:
                parsed = json.loads(raw_achievability)
                if isinstance(parsed, list):
                    # P5b / N-925-03: Anzeige aus dem kanonischen M-3-Payload.
                    goal_achievability = canonical_goal_rows(
                        [item for item in parsed if isinstance(item, dict)], ta_obj)
            except (TypeError, ValueError) as exc:
                logger.warning(
                    "Stored goal_achievability_json invalid for TA %s: %s",
                    getattr(ta_obj, "id", "?"), exc,
                )
        if shortfall_entries:
            m3_rows = {str(r.get("goal_id")): r for r in goal_achievability
                       if r.get("evaluation_scope") == "priority_funded"}
            goal_shortfall = [{
                "goal_id": item["goal_id"], "rank": item["rank"], "label": item["name"],
                **goal_status_fields(m3_rows.get(item["goal_id"], {})),
                "goal_shortfall": shortfall_entries.get(item["goal_id"]),
            } for item in goals_list if item.get("goal_id")]

    return AnlagestrategieData(
        target_allocation_bps=target_alloc_bps,
        cma_expected_return_bps=cma_return,
        cma_expected_vol_bps=cma_vol,
        horizon_years=horizon,
        monte_carlo_stats=None,
        optimizer_reasoning=None,
        risk_profile_label=risk_label,
        risk_is_overridden=risk_is_overridden,
        risk_override_reason=risk_override_reason,
        mandate_number=str(getattr(mandate, "mandate_number", "") or ""),
        advisory_wealth_rappen=advisory_wealth,
        risk_score_x10=risk_score_x10,
        investment_horizon_years=investment_horizon,
        mandate_type=str(getattr(mandate, "mandate_type", "") or ""),
        knowledge_services=knowledge_services,
        knowledge_instruments=knowledge_instruments,
        bucket_bands_bps=bucket_bands,
        bucket_amounts_rappen=bucket_amounts,
        strategy_base_rappen=presentation_amounts["strategy_base_rappen"],
        external_reserve_rappen=presentation_amounts["external_reserve_rappen"],
        sub_allocations=presentation_amounts["sub_allocations"],
        strategy_basis_note=strategy_basis["note"],
        products=products,
        recommendation_status=recommendation_status,
        goal_analysis=goal_analysis,
        max_drawdown_bps=max_dd_bps,
        var_95_bps=var_95_bps,
        median_cagr_bps=median_cagr_bps,
        risk_answers=risk_answers,
        advisory_positions=advisory_positions,
        other_wealth_positions=other_wealth_positions,
        cashflow_events=cashflow_events,
        cashflow_outflows=cashflow_outflows,
        goals_list=goals_list,
        current_allocation_bps=current_allocation_bps,
        allocation_preferences=allocation_preferences,
        limiting_factor=limiting_factor,
        goal_achievability=goal_achievability,
        goal_shortfall=goal_shortfall,
        current_goal_analysis=current_goal_analysis,
        target_median_end_rappen=target_median_end_rappen,
        target_p90_end_rappen=target_p90_end_rappen,
        target_p10_end_rappen=target_p10_end_rappen,
        current_median_end_rappen=current_median_end_rappen,
        current_p90_end_rappen=current_p90_end_rappen,
        current_p10_end_rappen=current_p10_end_rappen,
        current_annualized_return_p50_bps=current_cagr_bps,
        target_volatility_1y_bps=target_vol_1y_bps,
        current_volatility_1y_bps=current_vol_1y_bps,
        projection_end_year_label=projection_end_year_label,
        target_depletion_note=target_depletion_note,
        current_depletion_note=current_depletion_note,
        longevity=((engine_payload or {}).get("projection_horizon") or {}).get("longevity"),  # W4-4
        horizon_sentence=((engine_payload or {}).get("projection_horizon") or {}).get("sentence"),  # H-330 H2
        risk_free_bps=risk_free_bps,
        risk_free_source=risk_free_source,
        risk_free_missing_reason=risk_free_missing_reason,
        forecast_cost_note=forecast_cost_note, forecast_cost_status=forecast_cost_status,
        optimization_state=optimization_disclosure_state(getattr(ta_obj, "effective_constraints_json", None)),  # H-327 P1-1
        optimization_objective_mode=optimization_objective_mode(  # H-335 F1
            getattr(ta_obj, "effective_constraints_json", None)),
        optimization_objective_label=objective_customer_label(  # H-331 N5: Risikomass benennen
            optimization_objective_mode(getattr(ta_obj, "effective_constraints_json", None))),
        forecast_fee_origin=forecast_fee_origin,  # H-331 N11
        forecast_comparison_label=forecast_comparison_label,
        band_house_deviations=list(band_disclosure["deviations"]),
        band_house_profile=band_disclosure["profile"],
        band_deviation_reason=band_disclosure["reason"],
        tail_distribution_state=tail_state,  # H-311 WM-01
    )


def _tail_distribution_state(cma, engine_payload: dict | None, state_fn) -> str:
    """H-311 WM-01: Verteilungsform der Projektion fuer das Glossar -- aus der
    gebundenen CMA und dem Tail-Flag der Modellbasis des Laufs (``tail_model``).
    ``state_fn`` = services.return_moments.tail_distribution_state (ueber den
    bestehenden Engine-Import gereicht, keine neue Modulkante)."""
    mc = (engine_payload or {}).get("monte_carlo") or {}
    basis = mc.get("model_basis") if isinstance(mc.get("model_basis"), dict) else {}
    tail_model = str(basis.get("tail_model") or "")
    tail_applied = (
        True if tail_model.startswith("bounded_cornish_fisher")
        else False if tail_model.startswith("lognormal")
        else None
    )
    return state_fn(cma, tail_applied=tail_applied)


def _assert_client_pdf_fx_basis(db: Session, mandate: Mandate) -> None:
    """CCX-P3-FX (N-909-13): Kundendokumente mit eingefrorenen Betraegen
    pruefen beim Druck die heutige strikte FX-Basis, solange der Lauf nicht
    versiegelt ist (wie der gespeicherte Depot-Check, N-909-02)."""
    assert_print_fx_basis_current(db, mandate)


def _assert_client_pdf_signoff(db: Session, mandate: Mandate) -> None:
    """Kunden-PDF fail-closed sperren, wenn die Risikoprofil-Signatur nicht
    mehr zum gespeicherten Profil passt (zentrales Release-Gate, VOR jedem
    Render/Archiv). Der interne Advisory-Report ist bewusst nicht gesperrt."""
    from services.recommendation_release_gate import (
        CHANNEL_CLIENT_PDF,
        assert_risk_signoff_release_eligible,
    )

    assert_risk_signoff_release_eligible(db, mandate, channel=CHANNEL_CLIENT_PDF)


def _assert_client_pdf_kyc_review(db: Session, mandate: Mandate, current_user: User,
                                  request: Request | None) -> None:
    """C-890-01: kundenwirksame PDFs (Klassifikation: services/
    recommendation_release_gate.py::REPORT_ROUTE_CLASSIFICATION) nutzen
    dieselbe Wiedervorlage-Pruefung wie Finalisierung, Signatur und Handoff:
    liegt eine KYC-Bestaetigung vor, muss sie an die heute wirksame,
    freigegebene Policy gebunden und nicht faellig sein (VOR jedem Render/
    Archiv; Sperre tenantgebunden auditiert, ``client_pdf_blocked``)."""
    assert_kyc_review_release_eligible(
        db, mandate, channel=CHANNEL_CLIENT_PDF,
        on_block=release_block_audit(
            db, user=current_user,
            ip_address=_extract_client_ip(request) if request is not None else None,
            mandate_id=mandate.id, field_name="client_pdf_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )


def _archive_content_hash(data, ctx: PDFContext) -> str:
    """N-897-17: der Markierungszustand ist Teil des Archiv-Schluessels --
    eine Entwurfsfassung ("vorvertrag") hat nie denselben Hash wie die finale."""
    base = content_hash_for(data)
    mode = _ctx_mode(ctx)
    # CCX P5: der gebundene Entscheid ist Teil des Archiv-Schluessels -- gleiche
    # Fachdaten unter einem anderen Envelope ergeben eine neue Fassung (das
    # Dokument traegt dessen Pruefnummer), nie die alte wiederverwendet.
    decision = (getattr(ctx, "decision_ref", None) or {}).get("envelope_hash")
    if mode == "none" and not decision:
        return base
    return hashlib.sha256(f"{base}|{mode}|{decision or ''}".encode("utf-8")).hexdigest()


def _archive_or_409(db: Session, **kwargs):
    """pk69h (A1182e P3-4): EIN Archivpfad fuer alle unterschreibbaren Dokumente
    (``archive_generated_pdf``); unterschrieben und Inhalt geaendert -> 409, eine
    neue Fassung nur mit ``neue_fassung``; mehrdeutige Kette -> 409 (fail-closed)."""
    try:
        return archive_generated_pdf(db, **kwargs)
    except contract_chain.SignedDocumentChanged as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "DOCUMENT_SIGNED_CONTENT_CHANGED", "message": DOCUMENT_SIGNED_CONTENT_CHANGED_TEXT,
            "document_type": kwargs.get("document_type"), "signed_document_id": str(exc.head.id),
            "client_signed_at": exc.state.get("client_signed_at"),
        }) from exc
    except contract_chain.ContractChainError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "DOCUMENT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
        }) from exc


def _reusable_head_or_409(db: Session, **kwargs):
    try:
        return contract_chain.reusable_head(db, **kwargs)
    except contract_chain.ContractChainError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "DOCUMENT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
        }) from exc


def _verified_bytes_or_409(db: Session, doc, pdf_bytes: bytes | None = None) -> bytes:
    """Auszuliefernde Bytes einer archivierten Fassung (``delivered_bytes``;
    ohne ``pdf_bytes``: immer die geprueften Archivbytes)."""
    try:
        if pdf_bytes is None:
            return contract_chain.verified_archive_bytes(db, doc)
        return contract_chain.delivered_bytes(db, doc, pdf_bytes)
    except contract_chain.ContractChainError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "DOCUMENT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
        }) from exc


def _archive_final(ctx: PDFContext, db: Session, **kwargs):
    """N-897-17: nur FINALE Fassungen werden archiviert (und damit signierbar).
    Ein Entwurf vor Vertragsabschluss (ohne KYC-Bestaetigung) wird ausgeliefert,
    aber nie als Archivversion abgelegt; nach der KYC-Bestaetigung entsteht beim
    naechsten Erzeugen eine neue, finale Fassung."""
    if _ctx_mode(ctx) != "none":
        return None
    mandate = db.get(Mandate, kwargs["mandate_id"])
    # Codex H-297b F2: eine Fassung mit nicht (erneut) freigegebenen
    # Produktdaten wird nie als finale (signierbare) Archivversion abgelegt --
    # dasselbe Vorgate wie vor dem Rendern (Defense in Depth).
    _assert_client_pdf_product_data(db, mandate, kwargs["current_user"], ip_address=kwargs.get("ip_address"))
    # CCX-P2 (Dokumentarchiv) / N-908-01: ein Dokument zur Soll-Allokation eines
    # versiegelten, aber nicht FRESHen Beratungsentscheids wird nicht als finale
    # (signierbare) Fassung abgelegt. Geprueft wird nicht nur der gespeicherte
    # Status, sondern auch die Kanten gegen die aktuellen Objekte (Pull);
    # Reason-Code, Audit mit Tenant-Kontext nach Rollback, danach wird eine
    # gefundene Abweichung als Ereignis + STALE festgehalten. Kein Fallback.
    target_allocation_id = (kwargs.get("binding") or {}).get("target_allocation_id")
    blocked, envelope, drift = decision_freshness_for_allocation(
        db, mandate=mandate, target_allocation_id=target_allocation_id,
    )
    if blocked is not None:
        audit = gate_block_audit(
            db, user=kwargs["current_user"], mandate=mandate,
            ip_address=kwargs.get("ip_address"), table_name="advisory_decision_envelopes",
            field_name="ccx.envelope.rejected", set_tenant_context=set_tenant_context,
        )
        audit(json.dumps({
            "reason_code": str(blocked), "channel": "archive", "document_type": kwargs.get("document_type"),
            "target_allocation_id": target_allocation_id,
        }, sort_keys=True), {"decision_id": None})
        if drift and envelope is not None:
            persist_freshness_drift(db, db.get(type(envelope), envelope.id), drift, kwargs["current_user"])
        stale = blocked == ReasonCode.CCX_INPUT_STALE
        raise DomainError(
            ReasonCode.CCX_INPUT_STALE if stale else ReasonCode.CCX_FRESHNESS_UNKNOWN,
            "Der Beratungsentscheid zu dieser Strategie ist veraltet; das Dokument wird nicht als finale "
            "Fassung abgelegt. Bitte neu berechnen und finalisieren." if stale else
            "Die Aktualität des Beratungsentscheids zu dieser Strategie ist nicht belegt; das Dokument wird "
            "nicht als finale Fassung abgelegt.",
            http_status=409,
            extra={"channel": "archive", "target_allocation_id": target_allocation_id},
        )
    doc = _archive_or_409(db, **kwargs)
    # CCX P5: die finale Fassung eines Entscheid-Dokuments wird als PDF-Artefakt
    # genau dieses Envelopes festgehalten (Payload-/Render-Hash); nur so ist sie
    # spaeter signierbar.
    ref = getattr(ctx, "decision_ref", None) or {}
    if doc is not None and ref.get("envelope_hash") and target_allocation_id:
        decision = _channel_decision(db, mandate)
        if decision.ok and decision.envelope_hash == ref["envelope_hash"]:
            record_channel_publication(
                db, decision, mandate=mandate, channel=CHANNEL_PDF, artifact_id=str(doc.id),
                channel_payload_hash=str(doc.content_hash), render_hash=str(doc.checksum_sha256),
                user=kwargs["current_user"],
            )
    return doc


def _archive_final_unbound(ctx: PDFContext, db: Session, **kwargs):
    """H12 N-910-11: Archiv einer allokationsfreien finalen Fassung (Risikoprofil).
    Ohne Bindung an eine Soll-Allokation gibt es keinen Beratungsentscheid, dessen
    Frische zu pruefen waere (``_archive_final`` prueft sie nur mit
    ``binding.target_allocation_id``); dieser Pfad liest deshalb nichts aus der
    Allokation. Eine Bindung ist hier unzulaessig."""
    if kwargs.get("binding"):
        raise ValueError("_archive_final_unbound: Dokumente mit Allokationsbindung über _archive_final")
    if _ctx_mode(ctx) != "none":
        return None
    return _archive_or_409(db, **kwargs)


def _assert_client_pdf_sustainability_floor(db: Session, mandate: Mandate, current_user, request) -> None:
    """E2b / N-888-10: Kunden-PDFs mit Strategie/Produkten (Anlagestrategie,
    Anlagerezept, Kostenausweis) nur, wenn die aktuelle Soll-Allokation die
    Kundenausschluesse einhaelt -- mit Audit-Eintrag, VOR Render und Archiv."""
    allocation = _latest_target_allocation(mandate, db)
    audit = gate_block_audit(
        db, user=current_user, mandate=mandate,
        ip_address=_extract_client_ip(request) if request is not None else None,
        table_name="investment_preference_decisions", field_name="sustainability_floor_blocked",
        set_tenant_context=set_tenant_context,
    )
    _assert_floor(db, mandate, allocation=allocation, channel="client_pdf", audit=audit)
    # Nachtrag 1: Produkte im Kundendokument nur mit belegtem Ausschluss.
    _assert_run_evidence(db, mandate, _current_run_id(db, mandate, allocation), channel="client_pdf", audit=audit)


def _assert_client_pdf_cma_hold(db: Session, mandate: Mandate) -> None:
    """CMA-001 / ADR-12a-Release-Hold: Kunden-PDFs, die Strategie oder
    Positionen der aktuellen Soll-Allokation tragen, sind gesperrt, solange
    deren CMA eine ungeklaerte KGV-Bewertungsanpassung enthaelt (VOR jedem
    Render/Archiv). Risikoprofil- und Vertrags-PDFs haengen nicht an der
    CMA und bleiben unberuehrt."""
    from services.recommendation_release_gate import (
        CHANNEL_CLIENT_PDF,
        assert_current_allocation_without_adr12a_hold,
    )

    assert_current_allocation_without_adr12a_hold(
        db, mandate, channel=CHANNEL_CLIENT_PDF,
    )


def _assert_client_pdf_product_data(db: Session, mandate: Mandate, current_user: User, *,
                                    request: Request | None = None, ip_address: str | None = None) -> None:
    """Codex H-297b F1/F2 (zu H-291 3.1): wesentlich geaenderte, noch nicht
    erneut freigegebene Produktdaten (bzw. ein Lauf, der vor der Aenderung
    berechnet wurde) erscheinen in keinem Kundendokument und in keiner finalen
    Archivfassung -- das gemeinsame Vorgate
    (``assert_client_output_product_release``), VOR jedem Render/Archiv;
    die Sperre wird tenantgebunden auditiert. Die Client-IP wird erst beim
    Sperren aus ``request`` gelesen (nicht bei jeder Freigabe)."""
    def _audit(payload: str, result: dict) -> None:
        gate_block_audit(
            db, user=current_user, mandate=mandate,
            ip_address=_extract_client_ip(request) if request is not None else ip_address,
            table_name="product_eligibility_rules", field_name="product_data_reapproval_blocked",
            set_tenant_context=set_tenant_context,
        )(payload, result)

    assert_client_output_product_release(db, mandate, channel=CHANNEL_CLIENT_PDF, audit=_audit)


def _assert_client_pdf_output_unchanged(db: Session, mandate: Mandate, current_user: User, *,
                                        request: Request | None = None) -> None:
    """Codex H-297 C297-01 (c): Gate und alle ausgegebenen Werte gehoeren zu
    DERSELBEN freigegebenen Version der Produktdaten. Nach dem Lesen und Rendern
    (vor der Auslieferung) dieselbe Pruefung erneut: hat sich ein Produkt der
    Ausgabe seit dem Vorgate wesentlich geaendert, ist es entweder offen
    (PRODUCT_DATA_REAPPROVAL_REQUIRED) oder -- bereits wieder freigegeben --
    nach der Berechnung des Laufs geaendert (PRODUCT_DATA_CHANGED_AFTER_CALCULATION,
    ``product_data_changed_at``). Beides sperrt; ausgeliefert wird nur, was
    vollstaendig aus der freigegebenen Version stammt."""
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)


def strategy_target_depletion_note(year_labels, series, reserve_rappen: int) -> str | None:
    """H-330 R4: Verzehr der SOLL-Strategie wie ihre Endwerte (Altlauf: plus
    externe Reserve, ``reserve_rappen``; neue Laeufe tragen das Reservekonto
    im Pfad, dann 0 und gleich wie Faecher und App). Nennt die Reserve ein
    anderes Jahr als der Pfad ohne sie, steht «einschliesslich externer
    Reserve» dabei -- nie stillschweigend ein anderes Jahr als im Faecher."""
    note = depletion_note(year_labels, series, reserve_rappen)
    if note and reserve_rappen and note != depletion_note(year_labels, series):
        return note + DEPLETION_WITH_RESERVE_SUFFIX
    return note


@router.get(
    "/mandates/{mandate_id}/reports/anlagestrategie.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_anlagestrategie_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    expected_allocation_id: str | None = Query(default=None, max_length=64),
    neue_fassung: bool = False,
):
    """Generiert Anlagestrategie-PDF fuer das Mandat."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    _assert_client_pdf_signoff(db, mandate)
    _assert_client_pdf_cma_hold(db, mandate)
    _assert_client_pdf_sustainability_floor(db, mandate, current_user, request)
    _assert_report_allocation_context(mandate, db, expected_allocation_id)
    ctx = _build_pdf_context(mandate, current_user, db, document="Anlagestrategie")
    ctx = _attach_provisional_notice(ctx, db, mandate)
    ctx = _mark_unpublished(ctx, db, mandate)
    try:
        data = _build_anlagestrategie_data(mandate, db)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    pdf_bytes = ReportLabRenderer().render_anlagestrategie(ctx, data)
    doc = _archive_final(
        ctx, db, mandate_id=mandate.id, document_type="Anlagestrategie",
        title="Anlagestrategie / Vertrag", pdf_bytes=pdf_bytes,
        content_hash=_archive_content_hash(data, ctx),
        current_user=current_user, ip_address=_extract_client_ip(request),
        binding=_document_binding(db, mandate), new_version=neue_fassung,
    )
    pdf_bytes = _verified_bytes_or_409(db, doc, pdf_bytes)  # pk69h: Nachdruck = Archiv
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"anlagestrategie_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


@router.get(
    "/mandates/{mandate_id}/reports/assetallocation.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_assetallocation_pdf(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    expected_allocation_id: str | None = Query(default=None, max_length=64),
):
    """Reines Asset-Allocation-PDF fuer die Asset-Allocation-Maske."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, None)
    _assert_client_pdf_product_data(db, mandate, current_user, ip_address=None)  # H-297b F1
    _assert_report_allocation_context(mandate, db, expected_allocation_id)
    ctx = _build_pdf_context(mandate, current_user, db, document="Assetallocation")
    ctx = _attach_provisional_notice(ctx, db, mandate)
    ctx = _mark_unpublished(ctx, db, mandate)
    try:
        data = _build_anlagestrategie_data(mandate, db)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    pdf_bytes = ReportLabRenderer().render_asset_allocation(ctx, data)
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"assetallocation_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    _assert_client_pdf_output_unchanged(db, mandate, current_user)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


@router.get(
    "/mandates/{mandate_id}/reports/risikoprofil.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_risikoprofil_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    neue_fassung: bool = False,
):
    """Generiert Risikoprofil-PDF fuer das Mandat (FINMA W305-konform)."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_signoff(db, mandate)
    # H12 N-910-11 / N-909-20: allokationsfrei. Das Beratungsvermoegen kommt aus
    # der Vermoegenserfassung (strikte FX-Basis genau der gedruckten Positionen,
    # sperrt typisiert CCX_FX_BASIS_* vor dem Rendern); keine Soll-Allokation,
    # daher kein Publish-Gate (Aufrufgraph-Waechter ALLOCATION_FREE_PDF_ROUTES).
    advisory_wealth_rappen = _advisory_wealth_from_capture(mandate, db)
    ctx = _build_pdf_context(mandate, current_user, db, allocation_free=True, document="Risikoprofil")

    # Risikoprofil-Daten aus dem juengsten RiskAssessment laden (defensiv)
    risk_label = "Nicht definiert"
    risk_capacity = 0
    risk_tolerance = 0
    risk_score_x10 = None
    experience_years = 0
    investment_horizon_label = None
    suitability_note = ""
    suitability_note_from_answers = False
    is_overridden = False
    calculated_profile_label = None
    override_reason = None
    override_client_confirmed = None
    override_warning_delivered = None
    override_decision_id = None
    override_decision_hash = None
    override_decision_verified = None
    knowledge_services: dict[str, bool] = {}
    knowledge_instruments: dict[str, bool] = {}
    risk_answers: list = []
    ra = None
    try:
        from models.profiling import RiskAssessment, RiskAssessmentAnswer
        ra_query = (
            db.query(RiskAssessment)
            .filter(RiskAssessment.mandate_id == mandate.id)
        )
        ra = (
            ra_query
            .filter(RiskAssessment.is_current == 1)
            .order_by(RiskAssessment.created_at.desc())
            .first()
            or ra_query
            .order_by(RiskAssessment.created_at.desc())
            .first()
        )
        if ra is not None:
            is_overridden = bool(getattr(ra, "is_overridden", 0))
            risk_label = str(
                (getattr(ra, "override_profile", None) if is_overridden else None)
                or getattr(ra, "final_profile", None)
                or "Nicht definiert"
            )
            risk_score_x10 = int(
                (
                    getattr(ra, "override_score_x10", None)
                    if is_overridden
                    else getattr(ra, "final_score_x10", None)
                )
                or getattr(ra, "final_score_x10", 0)
                or 0
            )
            risk_capacity = int(getattr(ra, "risk_capacity_score_x10", 0) or 0)
            risk_tolerance = int(getattr(ra, "risk_willingness_score_x10", 0) or 0)
            experience_years = int(getattr(ra, "investment_horizon_years", 0) or 0)
            # H285-04: gespeichertes Label; den Wortlaut der Antwort bildet das Dokument.
            investment_horizon_label = getattr(ra, "investment_horizon_label", None)
            knowledge_services = _knowledge_map_from_json(getattr(ra, "knowledge_services_json", None))
            knowledge_instruments = _knowledge_map_from_json(getattr(ra, "knowledge_instruments_json", None))
            for a in (
                db.query(RiskAssessmentAnswer)
                .filter(RiskAssessmentAnswer.assessment_id == ra.id)
                .order_by(RiskAssessmentAnswer.question_number.asc())
                .all()
            ):
                risk_answers.append({
                    "question_number": int(getattr(a, "question_number", 0) or 0),
                    "question_section": str(getattr(a, "question_section", "") or ""),
                    "answer_label": str(getattr(a, "answer_label", "") or ""),
                    "answer_points": int(getattr(a, "answer_points", 0) or 0),
                })
            if is_overridden:
                # H285-07: das berechnete Profil bleibt gespeichert (final_profile)
                # und gehoert neben das uebersteuerte ins Dokument.
                calculated_profile_label = (
                    str(getattr(ra, "final_profile", "") or "").strip() or None
                )
                override_reason = str(getattr(ra, "override_reason", "") or "").strip() or None
                override_client_confirmed = bool(getattr(ra, "override_client_confirmed", 0))
                override_warning_delivered = bool(getattr(ra, "override_warning_delivered", 0))
                # RISK-OVERRIDE-WRITE-BOUNDARY-001: Decision-ID/-Hash + Pruefung.
                from services.risk_override_decision import resolve_assessment_decision
                (
                    override_decision_id,
                    override_decision_hash,
                    override_decision_verified,
                ) = resolve_assessment_decision(db, ra)
                suitability_note = "Berater-Override wurde dokumentiert."
                if override_reason:
                    suitability_note += f" Begründung: {override_reason}"
                # Kontrollrunde 2026-09-21 (Override-Begruendungs-Audit): diese
                # dedizierte FINMA-W305-Risikoprofil-PDF liest override_reason
                # bisher ohne jede Qualitaetspruefung -- ein Altbestand-Override
                # (vor Sprint U-28/U-29) oder eine leere/generische Begruendung
                # erschien unmarkiert wie eine gueltige. Nicht blockierend
                # (Modul-Prinzip dieses Endpunkts: defensiv/best-effort, siehe
                # umgebender try/except), aber sichtbar im PDF-Text.
                try:
                    from services.override_reason_quality import (
                        validate_override_reason_quality,
                    )
                    validate_override_reason_quality(override_reason)
                except Exception as quality_exc:
                    suitability_note += (
                        f" COMPLIANCE-HINWEIS: {quality_exc}"
                    )
            else:
                # H285-05: kein fester Satz mehr («… Kenntnisse und Erfahrungen
                # wurden dokumentiert»). Das Dokument leitet den Satz aus den
                # gedruckten Antworten ab (services/pdf/components/eignungspruefung).
                suitability_note_from_answers = True
    except Exception as exc:
        logger.warning(
            "PDF data-load section failed for mandate %s: %s",
            getattr(mandate, "id", "?"), exc,
        )
    # H9 (Owner-Vorgabe 2026-11-08): kein Plausibilitaets-/Widerspruchshinweis
    # zur Risikofaehigkeit im Risikoprofil-PDF -- Kundenangaben werden
    # respektiert, die Pruefung bleibt intern (Evidenz + Audit).
    capacity_plausibility_note = ""

    # RISK-PROFILE-SIGNOFF-001: Signoff-Zustand + Referenz (dieselbe Quelle
    # wie Beratungsprotokoll-PDF, API und Strategie-Meldung).
    signoff_view = _risk_signoff_view(db, ra)

    risk_data = RisikoprofilData(
        risk_profile_label=risk_label,
        risk_capacity_score=risk_capacity,
        risk_tolerance_score=risk_tolerance,
        risk_score_x10=risk_score_x10,
        mandate_number=getattr(mandate, "mandate_number", None),
        advisory_wealth_rappen=advisory_wealth_rappen,
        mandate_type=getattr(mandate, "mandate_type", None),
        knowledge_services=knowledge_services,
        knowledge_instruments=knowledge_instruments,
        risk_answers=risk_answers,
        experience_years=experience_years,
        investment_horizon_label=investment_horizon_label,
        suitability_note=suitability_note,
        suitability_note_from_answers=suitability_note_from_answers,
        is_overridden=is_overridden,
        calculated_profile_label=calculated_profile_label,
        override_reason=override_reason,
        override_client_confirmed=override_client_confirmed,
        override_warning_delivered=override_warning_delivered,
        override_decision_id=override_decision_id,
        override_decision_hash=override_decision_hash,
        override_decision_verified=override_decision_verified,
        signoff_state=signoff_view.get("state"),
        signoff_id=signoff_view.get("signoff_id"),
        signoff_hash=signoff_view.get("signoff_hash"),
        signoff_lines=signoff_view.get("lines", ()),
        capacity_plausibility_note=capacity_plausibility_note,
        w033_lines=_risk_profile_w033_lines(db, mandate),
    )

    pdf_bytes = ReportLabRenderer().render_risikoprofil(ctx, risk_data)
    doc = _archive_final_unbound(
        ctx, db, mandate_id=mandate.id, document_type="Risikoprofilierung",
        title="Risikoprofil", pdf_bytes=pdf_bytes,
        content_hash=_archive_content_hash(risk_data, ctx),
        current_user=current_user, ip_address=_extract_client_ip(request), new_version=neue_fassung,
    )
    pdf_bytes = _verified_bytes_or_409(db, doc, pdf_bytes)  # pk69h: Nachdruck = Archiv
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"risikoprofil_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


def _build_portfolio_data(mandate: Mandate, db: Session) -> PortfolioData:
    """Sprint 11 Phase 6: Portfolio-Daten aus DB.

    Lädt die juengste RecommendationRun + Positions + Product-Lookup.
    Plus aktuelle WealthPositions falls vorhanden (fuer IST-Werte).
    """
    advisory_wealth = None
    positions: list = []
    ta = None

    try:
        ta = _latest_target_allocation(mandate, db)
        if ta is not None:
            advisory_wealth = int(
                getattr(ta, "advisory_wealth_at_generation_rappen", 0) or 0
            ) or None
    except Exception as exc:
        logger.warning("Portfolio data: TA load failed: %s", exc)

    try:
        from models.review import (
            Product,
            RecommendationHolding,
            RecommendationPosition,
            RecommendationRun,
        )
        if ta is None:
            raise HTTPException(
                status_code=409,
                detail="Keine aktuelle Soll-Allokation gefunden. Bitte zuerst die Asset Allocation berechnen.",
            )
        last_run = resolve_current_recommendation_run(
            db, mandate.id, getattr(ta, "id", None)
        )
        if last_run is None:
            stale_run = (
                db.query(RecommendationRun)
                .filter(RecommendationRun.mandate_id == mandate.id)
                .order_by(RecommendationRun.created_at.desc())
                .first()
            )
            if stale_run is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Die gespeicherte Portfolio-Empfehlung passt nicht zur aktuellen "
                        "Asset Allocation. Bitte Portfolio/Empfehlung neu generieren."
                    ),
                )
            raise HTTPException(
                status_code=404,
                detail="Noch kein Portfolio für die aktuelle Asset Allocation generiert.",
            )
        if last_run is not None:
            ter_terms = run_ter_lookup(db, last_run)  # C-COMP-02
            pos_list = (
                db.query(RecommendationPosition)
                .filter(RecommendationPosition.run_id == last_run.id)
                .all()
            )
            # Batch-Load Products (vermeidet N+1)
            product_ids = [p.product_id for p in pos_list if p.product_id]
            products_map = {}
            if product_ids:
                product_rows = db.query(Product).filter(Product.id.in_(product_ids)).all()
                products_map = {p.id: p for p in product_rows}

            holding_rows = (
                db.query(RecommendationHolding)
                .filter(
                    RecommendationHolding.run_id == last_run.id,
                    RecommendationHolding.deleted_at.is_(None),
                )
                .all()
            )
            current_amount_by_position: dict[str, int] = {}
            for holding in holding_rows:
                pos_id = str(getattr(holding, "recommendation_position_id", "") or "")
                if not pos_id:
                    continue
                current_amount_by_position[pos_id] = (
                    current_amount_by_position.get(pos_id, 0)
                    + int(getattr(holding, "market_value_rappen", 0) or 0)
                )
            current_total = sum(current_amount_by_position.values())
            target_total = sum(int(getattr(pos, "target_amount_rappen", 0) or 0) for pos in pos_list)
            if advisory_wealth is None:
                advisory_wealth = current_total or target_total or None

            for pos in pos_list:
                prod = products_map.get(pos.product_id)
                target_bps = int(getattr(pos, "target_weight_bps", 0) or 0)
                current_amount = current_amount_by_position.get(str(getattr(pos, "id", "") or ""), 0)
                current_bps = (
                    int(round(current_amount / current_total * 10000))
                    if current_total > 0 and current_amount > 0
                    else 0
                )
                drift_bps = current_bps - target_bps if current_total > 0 else 0
                positions.append({
                    "name": str(getattr(prod, "product_name", None) or "—"),
                    "isin": str(getattr(prod, "isin", "") or ""),
                    "asset_class": (
                        _bucket_key(getattr(prod, "asset_class", None))
                        or str(getattr(prod, "asset_class", "") or "")
                        or _bucket_key(getattr(prod, "sub_asset_class", None))
                        or "Portfolio"
                    ),
                    "sub_asset_class": str(getattr(prod, "sub_asset_class", "") or ""),
                    "target_weight_bps": target_bps,
                    "current_weight_bps": current_bps,
                    "drift_bps": drift_bps,
                    "target_amount_rappen": (  # N-858-11: None bleibt None, 0 bleibt 0
                        None if getattr(pos, "target_amount_rappen", None) is None
                        else int(pos.target_amount_rappen)
                    ),
                    "current_amount_rappen": current_amount,
                    "currency": str(getattr(prod, "currency", "CHF") or "CHF"),
                    "ter_bps": ter_terms(pos.product_id)[1],  # C-COMP-02: nur gebundene Evidenz
                    "provider": str(getattr(prod, "provider", "") or ""),
                })
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Portfolio data: positions load failed: %s", exc)

    return PortfolioData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or ""),
        advisory_wealth_rappen=advisory_wealth,
        positions=positions,
    )


@router.get(
    "/mandates/{mandate_id}/reports/portfolio.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_portfolio_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    neue_fassung: bool = False,
):
    """Sprint 11 Phase 6: Portfolio-PDF mit Positionen + Soll-vs-IST + Drift."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    _assert_client_pdf_fx_basis(db, mandate)  # CCX-P3-FX N-909-13
    _assert_client_pdf_signoff(db, mandate)
    _assert_client_pdf_cma_hold(db, mandate)
    _assert_client_pdf_sustainability_floor(db, mandate, current_user, request)
    ctx = _build_pdf_context(mandate, current_user, db, document="Portfolio")
    ctx = _attach_provisional_notice(ctx, db, mandate)
    ctx = _mark_unpublished(ctx, db, mandate)
    data = _build_portfolio_data(mandate, db)
    pdf_bytes = ReportLabRenderer().render_portfolio(ctx, data)
    doc = _archive_final(
        ctx, db, mandate_id=mandate.id, document_type="Anlagerezept",
        title="Portfolio-/Umsetzungsplan", pdf_bytes=pdf_bytes,
        content_hash=_archive_content_hash(data, ctx),
        current_user=current_user, ip_address=_extract_client_ip(request),
        binding=_document_binding(db, mandate), new_version=neue_fassung,
    )
    pdf_bytes = _verified_bytes_or_409(db, doc, pdf_bytes)  # pk69h: Nachdruck = Archiv
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"portfolio_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


def _contract_form(mandate: Mandate, doc_id: str | None, db: Session):
    """pk69g (A1182d P1-1): Formularvertrag, aus dem das Vertrags-PDF entsteht.

    Quelle ist immer ein Formularvertrag (ohne archivierte Bytes), nie eine
    Archivfassung: eine ``document_id`` einer Archivfassung wird auf deren
    ``source_document_id`` aufgeloest. Ohne ``document_id`` der Formularvertrag
    der aktuellen Fassung (Nachdruck), sonst der juengste Formularvertrag;
    ``None`` = kein Vertrag erfasst (Vertrag des Mandatstyps als Entwurf).
    Fremder Dokumenttyp -> 409, unbekannt/geloescht -> 404."""
    from models.review import ContractDocument

    q = db.query(ContractDocument).filter(
        ContractDocument.mandate_id == mandate.id,
        ContractDocument.deleted_at.is_(None),
    )
    if doc_id:
        doc = q.filter(ContractDocument.id == doc_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail="Vertragsdokument nicht gefunden")
        if str(getattr(doc, "document_type", "") or "") != CONTRACT_DOCUMENT_TYPE:
            raise HTTPException(status_code=409, detail={
                "reason_code": "CONTRACT_DOCUMENT_TYPE_MISMATCH",
                "message": (f"Das Dokument ist kein {CONTRACT_DOCUMENT_TYPE} "
                            f"({getattr(doc, 'document_type', None) or 'ohne Typ'}); "
                            "das Vertrags-PDF rendert nur Verträge."),
            })
        if not contract_chain.is_archived(doc):
            return doc
        head = doc
    else:
        head = _current_contract_archive(db, mandate)
    source_id = contract_chain.archive_source_id(head) if head is not None else None
    if source_id:
        form = q.filter(ContractDocument.id == source_id).first()
        if (form is None or str(form.document_type or "") != CONTRACT_DOCUMENT_TYPE
                or contract_chain.is_archived(form)):
            raise HTTPException(status_code=409, detail={
                "reason_code": "CONTRACT_ARCHIVE_INTEGRITY",
                "message": ("Der Formularvertrag dieser Vertragsfassung fehlt oder ist kein Formular; "
                            "die Fassung ist über das Archiv abrufbar."),
                "document_id": str(head.id),
            })
        return form
    if doc_id:
        # Archivfassung ohne Formular (Altbestand): keine Quelle -> Vorlage.
        return None
    return (q.filter(ContractDocument.document_type == CONTRACT_DOCUMENT_TYPE,
                     ContractDocument.pdf_base64.is_(None))
            .order_by(ContractDocument.created_at.desc(), ContractDocument.id.desc()).first())


def _current_contract_archive(db: Session, mandate: Mandate):
    try:
        return contract_chain.current_contract_archive(db, str(mandate.id))
    except contract_chain.ContractChainError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "CONTRACT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
        }) from exc


def _build_vertrag_data(mandate: Mandate, doc_id: str | None, db: Session) -> VertragData:
    """Sprint 12: Vertrags-Daten aus dem Formularvertrag + Mandat.

    pk69f (A1182c P1-1): das Vertrags-PDF ist IMMER ein Beratungsvertrag
    (``CONTRACT_DOCUMENT_TYPE``). Ohne gespeicherten Vertrag sind Titel,
    Praeambel und Haftung die Vertragstexte des Mandatstyps
    (``customer_terms.contract_default_texts``, bei Vermoegensverwaltung ohne
    «eigenverantwortlich durch den Kunden»), nie Strategietext; ohne Ort ist
    sie ein Entwurf, «Nicht zur Unterzeichnung». Ein gespeicherter Vertrag
    ohne eigene Praeambel/Haftung erbt dieselben Vertragstexte.

    pk69g (A1182d): Quelle ist immer der Formularvertrag (``_contract_form``),
    nie eine Archivfassung. Der Titel kommt aus dem Mandatstyp (P2-2), nie
    ungeprueft aus ``doc.title``. Ohne Datum im Formular gilt dessen
    Erfassungstag (Europe/Zurich) -- nie die Wanduhr, sonst waere jeder Tag
    ein neuer Vertragsinhalt.
    """
    document_title, praeambel, haftungsklausel = contract_default_texts(
        getattr(mandate, "mandate_type", None))
    document_type = CONTRACT_DOCUMENT_TYPE
    sondervereinbarungen = None
    # H-179 V-1: kein Vorgabe-Ort (frueher «Zürich»); Pflichtfeld des Vertrags.
    ort = ""
    source_document_id = None
    datum = date.today().isoformat()

    doc = _contract_form(mandate, doc_id, db)
    if doc is not None:
        source_document_id = str(doc.id)
        datum = zurich_day(getattr(doc, "created_at", None)) or datum
        content_raw = getattr(doc, "content_json", None)
        if content_raw:
            try:
                parsed = json.loads(content_raw)
                if isinstance(parsed, dict):
                    praeambel = str(parsed.get("praeambel", praeambel) or praeambel)
                    haftungsklausel = str(parsed.get("haftungsklausel", haftungsklausel) or haftungsklausel)
                    sondervereinbarungen = parsed.get("sondervereinbarungen", None)
                    if sondervereinbarungen is not None:
                        sondervereinbarungen = str(sondervereinbarungen)
                    # H-179: die Vertragsmaske speichert den Ort als "place".
                    ort = str(
                        parsed.get("ort_unterzeichnung") or parsed.get("ort") or parsed.get("place") or ort
                    ).strip()
                    datum = str(parsed.get("vereinbarungs_datum", parsed.get("datum", datum)) or datum)
            except (json.JSONDecodeError, TypeError) as exc:
                logger.warning("Vertrag content_json parse failed: %s", exc)

    # H12 N-910-11: allgemeiner Vertrag ohne Strategie -- Beratungsvermoegen aus
    # der Vermoegenserfassung (strikt, nicht still abgefangen).
    advisory_wealth = _advisory_wealth_from_capture(mandate, db)

    return VertragData(
        document_title=document_title,
        document_type=document_type,
        praeambel=praeambel,
        haftungsklausel=haftungsklausel,
        sondervereinbarungen=sondervereinbarungen,
        ort_unterzeichnung=ort,
        vereinbarungs_datum=datum,
        mandate_number=str(getattr(mandate, "mandate_number", "") or ""),
        advisory_wealth_rappen=advisory_wealth,
        source_document_id=source_document_id,
    )


def _contract_data_with_template(mandate: Mandate, doc_id: str | None, db: Session):
    """VertragData mit den Klauseln der wirksamen Vertragsvorlage (EINE Stelle fuer
    Vertrags-PDF und Formularvergleich) und der Vorlagenzustand."""
    data = _build_vertrag_data(mandate, doc_id, db)
    # pk69f (A1182c P1-1): immer ein Beratungsvertrag (_build_vertrag_data) --
    # auch ohne gespeicherten Vertrag laeuft er durch Vorlage, Entwurf und Archiv.
    if data.document_type != CONTRACT_DOCUMENT_TYPE:  # pragma: no cover - Invariante
        raise RuntimeError("Vertrags-PDF ohne Beratungsvertrag")
    template = contract_template_state(db, mandate)
    data = dataclasses.replace(
        data,
        contract_clauses=tuple((c["label"], c["text"]) for c in template["clauses"]),
        contract_catalog_version=template["catalog_version"],
        contract_template_hash=template["template_hash"],
    )
    return data, template


@router.get("/mandates/{mandate_id}/contract-forms/state")
def get_contract_form_state(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """pk69h (A1182e P3-6): Stand der Vertragsformulare fuer die Dokumentliste.

    ``head_id``/``signed``: aktuelle Vertragsfassung und ob sie unterschrieben ist
    (jede Spur). ``equivalent_forms``: Formularvertraege, deren Vertragsinhalt
    (``contract_terms_hash``) gleich der aktuellen Fassung ist -- sie sind kein
    eigener Entwurf, «Vertrag erstellen» entfaellt. Mehrdeutige Kette ->
    ``ambiguous`` (kein Vergleich). Rein lesend."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    try:
        head = contract_chain.current_contract_archive(db, str(mandate.id))
    except contract_chain.ContractChainError:
        return {"head_id": None, "signed": False, "ambiguous": True, "equivalent_forms": []}
    if head is None:
        return {"head_id": None, "signed": False, "ambiguous": False, "equivalent_forms": []}
    head_terms = contract_chain.stored_terms_hash(head)
    source_id = contract_chain.archive_source_id(head)
    forms = (db.query(ContractDocument)
             .filter(ContractDocument.mandate_id == mandate.id,
                     ContractDocument.document_type == CONTRACT_DOCUMENT_TYPE,
                     ContractDocument.deleted_at.is_(None), ContractDocument.pdf_base64.is_(None))
             .order_by(ContractDocument.created_at, ContractDocument.id).all())
    equivalent = []
    for form in forms:
        if head_terms is None or str(form.id) == source_id:
            continue
        try:
            data, _template = _contract_data_with_template(mandate, str(form.id), db)
        except (HTTPException, DomainError):
            continue
        if contract_chain.contract_terms_hash(data, getattr(mandate, "mandate_type", None)) == head_terms:
            equivalent.append(str(form.id))
    return {"head_id": str(head.id), "signed": bool(contract_chain.signature_state(db, str(mandate.id), head)["signed"]),
            "ambiguous": False, "equivalent_forms": equivalent}


@router.post("/mandates/{mandate_id}/documents/chain-resolution")
def post_document_chain_resolution(
    mandate_id: str,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """pk69h (A1182e P2-1): Admin loest eine mehrdeutige Fassungskette eines
    Altbestands auf (``document_archive.resolve_ambiguous_chain``: eine Fassung
    bleibt, die anderen werden mit Audit-Eintrag zurueckgezogen). Ohne Aufloesung
    bleibt jeder Nachweis und jede Archivierung gesperrt (fail-closed).
    Body: ``{"document_type", "keep_id", "reason"}``."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    try:
        return contract_chain.resolve_ambiguous_chain(
            db, mandate_id=str(mandate.id), document_type=str(payload.get("document_type") or ""),
            keep_id=str(payload.get("keep_id") or ""), reason=str(payload.get("reason") or ""),
            current_user=current_user, ip_address=_extract_client_ip(request))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _contract_archive_response(db: Session, doc, ctx_name: str, headers: dict[str, str], *,
                               expected_mark: str | None) -> Response:
    """Archivbytes einer Vertragsfassung (beim Lesen geprueft:
    ``document_archive.verified_archive_bytes``)."""
    try:
        pdf_bytes = contract_chain.verified_archive_bytes(db, doc, expected_mark=expected_mark)
    except contract_chain.ContractChainError as exc:
        raise HTTPException(status_code=409, detail={
            "reason_code": "CONTRACT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
        }) from exc
    archived_on = str(doc.pdf_generated_at or doc.created_at or "")[:10] or "unbekannt"
    filename = f"vertrag_{ctx_name[:40]}_{archived_on}_v{doc.version}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline"),
                 "X-Ares-Contract-Document-Id": str(doc.id), "X-Ares-Archive-Copy": "true", **headers},
    )


@router.get(
    "/mandates/{mandate_id}/reports/vertrag.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_vertrag_pdf(
    mandate_id: str,
    document_id: str | None = None,
    neue_fassung: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint 12: Vertrags-PDF aus dem Formularvertrag. Optional ?document_id=...

    pk69g (A1182d P1-1), CTO: ein unterschriebenes Dokument ist unveraenderlich.
    * Aktuelle Fassung unterschrieben (jede Spur, Berater oder Kunde) und gleicher
      Vertragsinhalt -> exakt deren Archivbytes; kein Rendern, keine neue Fassung.
    * Unterschrieben, Inhalt geaendert -> 409 ``CONTRACT_SIGNED_CONTENT_CHANGED``
      («Vertragsinhalt geändert – neue Unterzeichnung nötig»); erst mit
      ``neue_fassung=true`` entsteht die neue Fassung (ein neuer Vertrag, der neu
      unterschrieben werden muss). Die alte Unterschrift bleibt im Archiv sichtbar.
    * Nicht unterschrieben, gleicher Inhalt -> die bestehende Archivfassung
      (idempotent, ihre Bytes).
    """
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, None)
    # H12 N-910-11 / N-909-20: allokationsfrei; die FX-Pruefung steckt in der
    # Vermoegensangabe (_advisory_wealth_from_capture), vor dem Rendern.
    data, template = _contract_data_with_template(mandate, document_id, db)
    ctx = _build_pdf_context(mandate, current_user, db, allocation_free=True, document="Vertrag")
    # H-179 V-1: der Beratungsvertrag traegt die Klauseln der freigegebenen
    # Vertragsvorlage des Mandatstyps und deren Pruefwert. Ohne Freigabe, ohne
    # Ort oder mit offenen L2/L3-Punkten ist er ein Entwurf (Wasserzeichen,
    # nie archiviert, nicht signierbar); final wird er mit der Vorlagen-
    # Bindung archiviert (Grundlage der Signatur und der P5-Bindung).
    extra_headers: dict[str, str] = {}
    doc = None
    mandate_type = getattr(mandate, "mandate_type", None)
    terms_hash = contract_chain.contract_terms_hash(data, mandate_type)
    # pk69h (A1182e P2-2): Archiv-Hash ueber ALLE gerenderten Eingaben (Vertrag,
    # Kunde, Berater, Firma); der Vertragsinhalt (terms_hash) entscheidet ueber die
    # Sperre einer unterschriebenen Fassung.
    archive_hash = contract_chain.contract_archive_hash(
        data, mandate_type, ctx, footer_disclaimer=ReportLabRenderer.footer_disclaimer(ctx))  # pk69i P3-14
    parties_hash = contract_chain.contract_parties_hash(ctx)
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    head = _current_contract_archive(db, mandate)
    signed = (contract_chain.signature_state(db, str(mandate.id), head)
              if head is not None else {"signed": False})
    view_only = _ctx_mode(ctx) == READONLY_VIEW_MODE
    legacy_unverifiable = False
    if head is not None and contract_chain.stored_terms_hash(head) is None and not view_only:
        # P3-3: Fassung vor dem Vertragsinhalts-Hash -> einmal nachgerechnet.
        legacy_unverifiable = not contract_chain.migrate_legacy_terms_hash(
            db, head, data=data, terms_hash=terms_hash, current_user=current_user)
    stored_parties = contract_chain.stored_parties_hash(head) if head is not None else None
    parties_changed = stored_parties is not None and stored_parties != parties_hash
    if (signed["signed"] and not view_only and contract_chain.stored_terms_hash(head) == terms_hash
            and not (neue_fassung and parties_changed)):
        # Nachdruck des unterschriebenen Vertrags: exakt die Archivbytes. Geaenderte
        # Parteiangaben aendern sie nicht (historische Wahrheit), die App zeigt den Hinweis.
        # pk69i (A1182f P3-11): auf ausdruecklichen Wunsch (neue_fassung) fuehrt auch
        # eine reine Parteiaenderung (Namenskorrektur) zu einer neuen Fassung v2, die
        # neu unterschrieben werden muss.
        headers = {"X-Ares-Contract-Signed": "true"}
        if parties_changed:
            headers["X-Ares-Contract-Parties-Changed"] = "true"
            headers["X-Ares-Contract-Notice"] = quote(CONTRACT_PARTIES_CHANGED_TEXT)
        return _contract_archive_response(db, head, safe_name, headers, expected_mark=terms_hash)
    if parties_changed:
        extra_headers["X-Ares-Contract-Parties-Changed"] = "true"
    # pk69g (A1182d P2-2): contract_layer_findings mit dem Formularvertrag --
    # ein Vertrag eines anderen Mandatstyps ist ein Entwurf mit Grund.
    form = _contract_form(mandate, document_id, db) if data.source_document_id else None
    findings = contract_layer_findings(db, mandate, channel=CHANNEL_SIGNATURE, document=form)
    if not data.ort_unterzeichnung.strip() and not any(
            f.get("reason_code") == "CONTRACT_PLACE_MISSING" for f in findings):
        findings.append({"reason_code": "CONTRACT_PLACE_MISSING"})
    if findings or not template["template_hash"]:
        # Vorrang hat ein bereits gesetzter Entwurfsgrund (z.B. "vorvertrag"
        # ohne KYC-Bestaetigung); auch dann bleibt der Vertrag Entwurf.
        ctx = _with_draft_reason(ctx, "vertragsvorlage")
        extra_headers["X-Ares-Draft"] = "vertragsvorlage"
        extra_headers["X-Ares-Draft-Reasons"] = ",".join(sorted({f["reason_code"] for f in findings}))
    if template["template_hash"]:
        extra_headers["X-Ares-Contract-Template-Hash"] = template["template_hash"]
    if signed["signed"]:
        extra_headers["X-Ares-Contract-Content-Changed"] = "true"
        extra_headers["X-Ares-Contract-Signed-Document-Id"] = str(head.id)
        if _ctx_mode(ctx) == "none" and not neue_fassung:
            # Kein GET entwertet still einen Nachweis: die neue Fassung ersetzt
            # die unterschriebene erst auf ausdruecklichen Wunsch.
            reason = "CONTRACT_LEGACY_UNVERIFIABLE" if legacy_unverifiable else "CONTRACT_SIGNED_CONTENT_CHANGED"
            raise HTTPException(status_code=409, detail={
                "reason_code": reason,
                "message": CONTRACT_LEGACY_UNVERIFIABLE_TEXT if legacy_unverifiable
                else CONTRACT_SIGNED_CONTENT_CHANGED_TEXT,
                "signed_document_id": str(head.id),
                "client_signed_at": signed.get("client_signed_at"),
            })
    final = _ctx_mode(ctx) == "none"
    if final:
        # P3-1: die finale Fassung traegt die Inhaltskennung aus den Quelldaten.
        ctx = dataclasses.replace(ctx, archive_mark=terms_hash)
    pdf_bytes = ReportLabRenderer().render_vertrag(ctx, data)
    # Unterschriftsfelder traegt nur die finale Fassung -- und genau sie wird
    # archiviert (H-193/N-939-01: keine unterschreibbare Fassung ohne Archiv).
    if final:
        binding = contract_template_binding(db, mandate)
        try:
            doc = archive_generated_pdf(
                db, mandate_id=mandate.id, document_type=CONTRACT_DOCUMENT_TYPE,
                title=data.document_title, pdf_bytes=pdf_bytes,
                content_hash=archive_hash, current_user=current_user, head=head,
                new_version=bool(neue_fassung),
                # pk69g (A1182d P1-1): alle Vertragstexte ins Archiv (Sondervereinbarung,
                # Praeambel, Haftung, Titel, Mandatstyp) und der Inhalts-Hash; pk69h:
                # Parteien-Hash und Inhaltskennung der Bytes.
                content_json=json.dumps({
                    "source_document_id": data.source_document_id,
                    "mandate_type": contract_chain.contract_terms(data, mandate_type)["mandate_type"],
                    "document_title": data.document_title,
                    "praeambel": data.praeambel,
                    "haftungsklausel": data.haftungsklausel,
                    "sondervereinbarungen": data.sondervereinbarungen,
                    "ort_unterzeichnung": data.ort_unterzeichnung,
                    "vereinbarungs_datum": data.vereinbarungs_datum,
                    "contract_template": binding,
                    "contract_terms_hash": terms_hash,
                    "contract_parties_hash": parties_hash,
                    "archive_mark": terms_hash,
                }, sort_keys=True, ensure_ascii=False),
            )
        except contract_chain.ContractChainError as exc:
            raise HTTPException(status_code=409, detail={
                "reason_code": "CONTRACT_ARCHIVE_INTEGRITY", "message": str(exc), **exc.extra,
            }) from exc
        except contract_chain.SignedDocumentChanged as exc:  # gleichzeitig unterschrieben
            raise HTTPException(status_code=409, detail={
                "reason_code": "CONTRACT_SIGNED_CONTENT_CHANGED", "message": CONTRACT_SIGNED_CONTENT_CHANGED_TEXT,
                "signed_document_id": str(exc.head.id), "client_signed_at": exc.state.get("client_signed_at"),
            }) from exc
        extra_headers["X-Ares-Contract-Document-Id"] = str(doc.id)
        if signed["signed"] and (head is None or str(doc.id) != str(head.id)):
            extra_headers["X-Ares-Contract-New-Version"] = "true"
            extra_headers["X-Ares-Contract-Notice"] = quote(CONTRACT_NEW_VERSION_TEXT)
        # Immer die Archivbytes: eine neue Fassung (= die eben gerenderten Bytes),
        # dieselbe unsignierte Fassung (idempotent) oder der Kopf eines
        # gleichzeitigen Abrufs (P2-1) -- nie Bytes ohne Archiv.
        return _contract_archive_response(db, doc, safe_name, extra_headers,
                                          expected_mark=contract_chain.stored_terms_hash(doc))
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    filename = f"vertrag_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline"), **extra_headers},
    )


def _build_contract_signoff_data(
    mandate: Mandate,
    db: Session,
) -> ContractSignoffData:
    strategy = _build_anlagestrategie_data(mandate, db)
    # COST-RUN-RESOLVER-001: der Beratungsentscheid ist das Dokument, das der
    # Kunde UNTERSCHREIBT. Ohne Empfehlungslauf der aktuellen Allokation
    # haette er eine leere Produkttabelle (und keinen Kostenbezug) zur
    # Unterschrift vorgelegt -- blockieren (409 via get_contract_signoff_pdf),
    # statt ein unvollstaendiges Dokument zu rendern.
    if strategy.recommendation_status == NO_CURRENT_RECOMMENDATION_MARKER:
        raise ValueError(
            "Beratungsentscheid kann nicht erstellt werden: zur aktuellen "
            f"Soll-Allokation liegt {NO_CURRENT_RECOMMENDATION_MARKER} vor. "
            "Bitte zuerst die Produktempfehlung (Portfolio) für die aktuelle "
            "Allokation generieren."
        )
    # KN9a: der Beratungsentscheid zeigt Protokolleintraege (Tabelle
    # «Beratungsinhalt») -- dieselbe Integritaetsregel wie im Protokoll.
    protocol = _build_protokoll_data(mandate, db, document="Beratungsentscheid")
    ta = _latest_target_allocation(mandate, db)
    method = str(getattr(ta, "optimization_method", "") or "").strip() or None
    orientation = strategy.optimizer_reasoning or _format_portfolio_orientation(
        strategy.allocation_preferences, getattr(mandate, "mandate_type", None),
    )
    # KN7 (H-181, CTO-Nachtrag Punkt 1): Pruefgrundlage aus demselben Audit wie
    # Sektion 19 des Advisory-Reports (fail-closed Wrapper: Fehler -> degraded).
    suitability = suitability_compliance_for_mandate(db, mandate)
    return ContractSignoffData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or "") or None,
        advisory_wealth_rappen=strategy.advisory_wealth_rappen,
        risk_profile_label=strategy.risk_profile_label,
        risk_is_overridden=bool(strategy.risk_is_overridden),
        risk_override_reason=strategy.risk_override_reason,
        strategy_name=(
            f"Zielstrategie {strategy.risk_profile_label}"
            if strategy.risk_profile_label
            else "Strategische Zielallokation"
        ),
        strategy_method=method,
        limiting_factor=strategy.limiting_factor,
        target_allocation_bps=dict(strategy.target_allocation_bps or {}),
        bucket_bands_bps=dict(strategy.bucket_bands_bps or {}),
        # pk69f (A1182c P2-5): Subklassen auf den Klassenbetrag der Strategie-
        # basis apportioniert -- S. 4 summiert je Klasse auf S. 3.
        sub_allocations=_signoff_sub_allocations(
            list(strategy.products or []), dict(strategy.bucket_amounts_rappen or {}),
        ),
        bucket_amounts_rappen=dict(strategy.bucket_amounts_rappen or {}),
        strategy_base_rappen=strategy.strategy_base_rappen,
        external_reserve_rappen=int(strategy.external_reserve_rappen or 0),
        portfolio_orientation=orientation,
        consultation_summary=list(protocol.entries or []),
        final_recommendation=protocol.latest_recommendation_summary,
        band_house_deviations=list(strategy.band_house_deviations or []),
        band_house_profile=strategy.band_house_profile,
        band_deviation_reason=strategy.band_deviation_reason,
        suitability_basis=suitability.get("suitability_basis"),
        suitability_is_compliant=suitability.get("is_compliant"),
        suitability_audit_degraded=bool(suitability.get("audit_degraded")),
    )


def _customer_esg_orientation_label(policy) -> str | None:
    from services.portfolio_engine_payload import esg_policy_customer_label

    if policy == "negative_screening":
        return "ESG-Vorgabe: Themenprodukte der kontroversen Themen ausgeschlossen"
    label = esg_policy_customer_label(policy)
    return f"ESG-Vorgabe: {label}" if label else None


def _format_portfolio_orientation(preferences, mandate_type=None) -> str:
    # pk69i (A1182f P2-A): Gespraechsbegriff je Mandatstyp (customer_terms).
    default = ("Die Portfolioausrichtung folgt der dokumentierten Zielallokation "
               f"und den im {mandate_role_texts(mandate_type)['conversation_label']} festgehaltenen Präferenzen.")
    if not isinstance(preferences, dict) or not preferences:
        return default
    values: list[str] = []
    for section in ("policy", "assetClasses", "product", "geo"):
        block = preferences.get(section)
        if not isinstance(block, dict):
            continue
        for key, value in block.items():
            if value in (None, "", False):
                continue
            if section == "policy" and key == "esg":
                # ESG-CLAIM-NEUTRAL-001 (Nachtrag): Rohwerte wie "impact"/"net_zero"
                # sind Claim-Namen; Kundentext nur das gepruefte Kriterium.
                label = _customer_esg_orientation_label(value)
                if label:
                    values.append(label)
                continue
            # KN4-B / E2E4-03: nur Kundentexte aus der Label-Liste; ein
            # unbekannter Schluessel oder Wert wird weggelassen, nie roh gedruckt.
            label = preference_label(section, key, value)
            if label and label not in values:
                values.append(label)
    if not values:
        return default
    return "Dokumentierte Präferenzen: " + "; ".join(values[:12]) + "."


@router.get(
    "/mandates/{mandate_id}/reports/contract-signoff.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_contract_signoff_pdf(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Final customer sign-off for the documented advisory decision."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, None)
    _assert_client_pdf_product_data(db, mandate, current_user, ip_address=None)  # H-297b F1
    _assert_client_pdf_signoff(db, mandate)
    ctx = _build_pdf_context(mandate, current_user, db, document="Vertragsabschluss")
    # N-910-01 (CTO-Entscheid): der Beratungsentscheid traegt Zielallokation und
    # Baender. Ohne gueltige Publikation: Entwurf mit Wasserzeichen und statt des
    # Unterschriftsblocks "Nicht zur Unterzeichnung"; erst nach gueltiger
    # Publikation gibt es den Unterschriftsblock.
    ctx = _mark_unpublished(ctx, db, mandate)
    try:
        data = _build_contract_signoff_data(mandate, db)
    except AdvisoryLogIntegrityFailed as exc:
        raise _advisory_log_integrity_409(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    pdf_bytes = ReportLabRenderer().render_contract_signoff(ctx, data)
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = (
        f"beratungsentscheid_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    )
    _assert_client_pdf_output_unchanged(db, mandate, current_user)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


_SIGNOFF_LOAD_FAILED = ((
    "Signatur-Status", "Signatur-Nachweis konnte nicht geladen werden – bitte prüfen",
),)


def _risk_signoff_view(db: Session, ra) -> dict:
    """RISK-PROFILE-SIGNOFF-001: Signoff-Ansicht fuer beide PDFs; nur fuer das
    aktuelle Assessment (ein historisches traegt keine gueltige Signatur).
    Best-effort wie der restliche PDF-Datenpfad, Fehler werden sichtbar."""
    from services.risk_profile_signoff import build_signoff_view, signoff_view_lines

    if ra is not None and int(getattr(ra, "is_current", 0) or 0) != 1:
        return {"state": None, "lines": ((
            "Signatur-Status",
            "Kein aktuelles Risikoprofil – Signatur nicht ausweisbar",
        ),)}
    try:
        view = build_signoff_view(db, ra)
        view["lines"] = tuple(signoff_view_lines(view))
    except Exception as exc:  # noqa: BLE001 -- PDF darf nicht crashen
        logger.warning("PDF signoff view failed: %s", exc)
        return {"state": None, "lines": _SIGNOFF_LOAD_FAILED}
    return view


_REPRESENTATION_LABELS = {
    "vollmacht": "Vollmacht",
    "vorsorgeauftrag": "Vorsorgeauftrag (ZGB 360 ff.)",
    "beistandschaft": "Beistandschaft (ZGB 390 ff.)",
    "gemeinschaftsdepot": "Gemeinschaftsdepot",
}


def _protocol_representation_lines(db: Session, mandate: Mandate) -> tuple:
    rows = db.query(ClientRepresentation).filter(
        ClientRepresentation.client_id == mandate.client_id,
        ClientRepresentation.revoked_at.is_(None),
        or_(ClientRepresentation.mandate_id.is_(None), ClientRepresentation.mandate_id == mandate.id),
    ).order_by(ClientRepresentation.recorded_at).all()
    lines: list[str] = []
    for row in rows:
        kind = _REPRESENTATION_LABELS.get(row.representation_type, row.representation_type)
        period = ""
        if row.effective_from or row.effective_until:
            period = f"; wirksam {row.effective_from or 'offen'} bis {row.effective_until or 'unbefristet'}"
        disposal = f"; Verfügung {row.disposal_rule}" if row.disposal_rule else ""
        lines.append(
            f"{kind}: {row.representative_name} -- Umfang: {row.scope}; "
            f"Beleg: {row.evidence_reference}{period}{disposal}."
        )
    return tuple(lines)


# E2a (Dok. 106, Codex-Vertrag E2): Abschnitt "Nachhaltigkeitspraeferenzen"
# im Beratungsprotokoll. Zustand aus services/recommendation_release_gate.py::preference_state
# (dieselbe Quelle wie UI, API, Gates und Archiv, Negativfall 10); Texte
# ausschliesslich aus core/sustainability_preference.py (Claim-Waechter zur
# Laufzeit). Fehlt die Erfassung, steht das ausdruecklich im Protokoll; ein
# Ladefehler wird sichtbar ausgewiesen (fail-closed, nie stilles Weglassen).
_SUSTAINABILITY_LOAD_FAILED = {
    "state": "unreadable",
    "lines": (("Nachhaltigkeitspräferenz", "Konnte nicht geladen werden – bitte prüfen"),),
    "notes": (),
}
_RELEVANCE_LABELS = {"yes": "Ja", "not_relevant": "Nicht relevant"}


def _protocol_floor(db: Session, mandate: Mandate, row: dict) -> dict:
    """E2b / N-888-01/-09: Produktwirkung nur behaupten, wenn die aktuelle
    Soll-Allokation die Ausschluesse einhaelt UND die letzte finalisierte
    Empfehlung nicht gelockert ist."""
    decision = {"id": row.get("id"), "exclusions_json": row.get("exclusions_json")}
    ta = _latest_target_allocation(mandate, db)
    floor = sustainability.evaluate_floor(
        decision, getattr(ta, "preferences_json", None), has_strategy=ta is not None,
    )
    # Nachtrag 1: "eingehalten" nur mit belegter Produktauswahl des juengsten Laufs.
    # N-901-02: gezeigter Lauf, heute neu bewertet (kein Snapshot).
    floor["evidence"] = run_exclusion_evidence_status(db, mandate, _current_run_id(db, mandate, ta))
    final_prefs = db.execute(sql_text(
        "SELECT ta.preferences_json, rr.updated_at FROM recommendation_runs rr "
        "JOIN target_allocations ta ON ta.id = rr.target_allocation_id "
        "WHERE rr.mandate_id = :mid AND rr.result_status = 'Final' "
        "ORDER BY rr.updated_at DESC LIMIT 1"
    ), {"mid": mandate.id}).first()
    if final_prefs is not None and floor["status"] != sustainability.FLOOR_NONE:
        final_floor = sustainability.evaluate_floor(decision, final_prefs[0])
        if sustainability.floor_blocks(final_floor) and floor["status"] in (
            sustainability.FLOOR_OK, sustainability.FLOOR_NO_STRATEGY,
        ):
            return {**final_floor, "status": sustainability.FLOOR_VIOLATED, "final_violated": True}
    return floor


def _sustainability_protocol_view(db: Session, mandate: Mandate) -> dict:
    info = _preference_state(db, mandate)
    row = info["decision"]
    if row is None:
        return {
            "state": info["state"],
            "lines": (
                ("Zustand", info["label"]),
                ("Nachhaltigkeitspräferenz", sustainability.NOT_CAPTURED_TEXT),
            ),
            "notes": (sustainability.NO_RISK_EFFECT_TEXT,),
        }
    exclusions = list(json.loads(row.get("exclusions_json") or "[]"))
    question1 = _RELEVANCE_LABELS.get(row.get("esg_relevance")) or "Keine Angabe"
    question2 = "entfällt"
    if row.get("esg_characteristic"):
        options = {o["value"]: o["label"] for o in sustainability.QUESTIONS[1]["options"]}
        question2 = options.get(row["esg_characteristic"], row["esg_characteristic"])
    lines = [
        ("Zustand", info["label"]),
        ("Erhebung", (
            f"Fragebogen {row.get('questionnaire_version')} · Version {int(row.get('sequence_no') or 0)} · "
            f"erfasst am {sustainability.format_date_ch(row.get('captured_at'))} · "
            f"{sustainability.CAPTURE_CHANNELS.get(row.get('capture_channel'), row.get('capture_channel'))}"
        )),
        ("Frage 1 · Relevanz", question1),
    ]
    floor = _protocol_floor(db, mandate, row) if exclusions else None
    if row.get("esg_relevance") == "yes":
        lines += [
            ("Frage 2 · Merkmal", question2),
            ("Ausschlusswünsche", ", ".join(sustainability.exclusion_labels(exclusions)) or "keine"),
            ("Verzicht", (
                "dokumentierter Verzicht in der Anlageberatung (Begründung im Nachweis)"
                if row.get("preference_waived") else "kein Verzicht"
            )),
            ("Information", "abgegeben und zur Kenntnis genommen"
             if row.get("information_acknowledged") else "nicht dokumentiert"),
        ]
    if floor is not None:
        evidence = floor.get("evidence")
        ok_text = {
            sustainability.RUN_EVIDENCE_OK: (
                "Ausschlusswünsche eingehalten; alle Produkte der Empfehlung ausser Liquidität mit belegtem Nachweis"
            ),
            sustainability.RUN_EVIDENCE_MISSING: (
                "Nicht eingehalten – Produktauswahl nicht belegt; Empfehlung neu erstellen"
            ),
        }.get(evidence, "Strategie hält die Ausschlüsse ein; noch keine belegte Produktauswahl")
        lines.append(("Umsetzung in der Anlagestrategie", {
            sustainability.FLOOR_OK: ok_text,
            sustainability.FLOOR_VIOLATED: (
                "Nicht eingehalten – die finalisierte Empfehlung enthält gelockerte Ausschlüsse; "
                "Empfehlung neu erstellen und finalisieren"
                if floor.get("final_violated") else "Nicht eingehalten – Anlagestrategie neu berechnen"
            ),
            sustainability.FLOOR_NO_STRATEGY: "Noch keine Anlagestrategie berechnet",
        }.get(floor["status"], "Nicht prüfbar – bitte prüfen")))
    lines += [
        ("Ergebnis", sustainability.PROFILE_TEXTS.get(row.get("profile_code"), row.get("profile_code"))),
        ("Kundenbestätigung", "bestätigt" if row.get("client_confirmed") else "ausstehend"),
        ("Überprüfung", (
            sustainability.review_policy_label(int(row.get("review_policy_months") or 0))
            + f" Nächste Überprüfung bis {sustainability.format_date_ch(row.get('review_due_on'))}."
        )),
        ("Nachweis", f"Definition {row.get('definition_hash')} · Erfassung {row.get('decision_hash')}"),
    ]
    notes = list(sustainability.limit_texts(row.get("profile_code")))
    if floor is not None:
        notes += sustainability.exclusion_limit_texts(exclusions, floor["status"], floor.get("evidence"))
    if info.get("notice"):
        notes.insert(0, info["notice"])
    notes.append(sustainability.NO_RISK_EFFECT_TEXT)
    return {"state": info["state"], "lines": tuple(lines), "notes": tuple(notes)}


def _assert_sustainability_texts_claim_free(view: dict) -> None:
    """N-888-06: Werbe-Waechter zur Laufzeit (fail-closed). Kein Kunden-
    dokument mit einer Produkt-/Portfolio-Bezeichnung wie "nachhaltig" oder
    "verantwortungsbewusst" (FINMA-AM 05/2021); erlaubt sind nur die
    Praeferenz-Begriffe (NEUTRAL_PREFERENCE_PHRASES)."""
    texts = [str(part) for pair in view.get("lines", ()) for part in pair]
    texts += [str(note) for note in view.get("notes", ())]
    hits = sustainability.customer_text_claim_hits(" ".join(texts), ESG_CUSTOMER_CLAIM_LABELS)
    if hits:
        raise DomainError(
            ReasonCode.SUSTAINABILITY_CLAIM_TEXT_BLOCKED,
            "Beratungsprotokoll gesperrt: der Abschnitt Nachhaltigkeitspräferenzen "
            f"enthält eine unzulässige Bezeichnung ({', '.join(hits)}).",
            http_status=409,
        )


# H-179 P-1: Klartext der Abgabekanaele (recommendation_release_gate.CLIENT_INFORMATION_DELIVERY_CHANNELS).
_KI_CHANNEL_LABELS = {
    "persoenlich_papier": "persönlich, auf Papier",
    "post": "per Post",
    "email": "per E-Mail",
    "kundenportal": "über das Kundenportal",
}


def _depot_bank_inducement_missing(mandate: Mandate, state: dict) -> bool:
    """H-179 R-1 / N-927-06: keine gueltige, freigegebene Angabe, obwohl eine
    Depotbank erfasst ist (oder bei der Vermoegensverwaltung keine erfasst ist)."""
    return state["status"] in ("missing", "expired", "not_yet_valid") or (
        state["status"] == "no_bank"
        and str(getattr(mandate, "mandate_type", "") or "") in DEPOT_BANK_REQUIRED_MANDATE_TYPES
    )


def _depot_bank_inducement_lines(state: dict) -> tuple:
    """H-179 R-1: sachliche Wiedergabe der strukturierten, freigegebenen und
    gueltigen Angabe der Firma (kein Rechtstext); sonst keine Zeile."""
    value = state.get("value") if state.get("status") == "ok" else None
    if not isinstance(value, dict):
        return ()
    status = value.get("status")
    if status == "keine":
        core = "keine Zuwendungen der Depotbank an den Finanzdienstleister"
    elif status == "satz":
        core = (f"Zuwendung der Depotbank an den Finanzdienstleister: "
                f"{format_bps_as_pct(value.get('rate_bps'), decimals=2)} auf {value.get('basis')}")
    else:
        core = ("Zuwendungen der Depotbank: Verzicht des Kunden, Bandbreite "
                f"{format_bps_as_pct(value.get('range_min_bps'), decimals=2)} bis "
                f"{format_bps_as_pct(value.get('range_max_bps'), decimals=2)}")
    # pk69c: Daten im Schweizer Format (TT.MM.JJJJ).
    validity = f"gültig ab {swiss_date_text(value.get('valid_from'))}"
    if value.get("valid_until"):
        validity += f" bis {swiss_date_text(value.get('valid_until'))}"
    return (f"Depotbank {value.get('depot_bank')}: {core} ({validity}; Beleg {value.get('evidence_reference')}).",)


def _risk_profile_w033_lines(db: Session, mandate: Mandate) -> tuple:
    """H-179 E-1: freigegebene W033-Texte der Firma fuer das Risikoprofil-PDF
    (nie ein Ares-Text). Abraten nur, wenn der Horizont unter dem
    freigegebenen Mindesthorizont liegt."""
    state = w033_state(db, mandate)
    lines: list[tuple[str, str]] = []
    if state["advice_required"] and state["advice_text"]:
        lines.append((
            f"Hinweis zum Anlagehorizont (unter {state['min_horizon_years']} Jahren)", state["advice_text"],
        ))
    if state["distribution_text"]:
        lines.append(("Ausschüttungen", state["distribution_text"]))
    if state["declaration_text"]:
        lines.append(("Erklärung des Kunden", state["declaration_text"]))
    return tuple(lines)


class AdviceRationaleIntegrityFailed(AdvisoryLogIntegrityFailed):
    """L2b: Siegel der Gruende der Empfehlung passt nicht zum Inhalt."""

    def __init__(self, entry_id: str | None = None, *, document: str = "Beratungsprotokoll") -> None:
        super().__init__(entry_id, document=document, entry_kind="advice_rationale", message=(
            f"{document} kann nicht als Kunden-PDF erzeugt werden: Die Prüfsumme der "
            "erfassten Kundenbedürfnisse und Gründe der Empfehlung passt nicht zu ihrem "
            "Inhalt. Sie wurden nach dem Speichern verändert oder sind beschädigt. Bitte "
            "Bedürfnisse und Gründe der Empfehlung neu erfassen."
        ))


def _protocol_advice_sections(db: Session, mandate: Mandate, ta, document: str = "Beratungsprotokoll") -> dict:
    """H-179 P-1: Beduerfnisse/Gruende (vom Berater erfasst), abgegebene
    Warnhinweise (Eignungspruefung, Abweichung vom Risikoprofil) und
    abgegebene Informationen (Kundeninformation, Kostenausweis). Ares
    formuliert keine Gruende; fehlt die Erfassung, steht das offen da."""
    required = str(getattr(mandate, "mandate_type", "") or "") in RATIONALE_MANDATE_TYPES
    result = {"required": required, "client_needs": None, "recommendation_reasons": None,
              "recorded_at": None, "warnings": (), "information": ()}
    run = resolve_current_recommendation_run(db, mandate.id, getattr(ta, "id", None))
    rationale = latest_advice_rationale(db, str(mandate.id), getattr(run, "id", None))
    if rationale and rationale["state"] == ADVICE_RATIONALE_TAMPERED:
        # L2b: dieselbe Regel wie KN9a -- ein verändertes Siegel sperrt das
        # Kunden-PDF (409 vor der Archivierung), nie still gedruckt.
        raise AdviceRationaleIntegrityFailed(str(rationale.get("id") or "") or None, document=document)
    if rationale and rationale["state"] == ADVICE_RATIONALE_ERASED:
        # L2b (DSG): erfasst, Freitext nach DSG geloescht (Schluessel vernichtet).
        result.update(client_needs=ADVICE_RATIONALE_ERASED_TEXT, recommendation_reasons=ADVICE_RATIONALE_ERASED_TEXT,
                      recorded_at=str(rationale["recorded_at"])[:10])
    elif rationale:
        result.update(client_needs=rationale["client_needs"],
                      recommendation_reasons=rationale["recommendation_reasons"],
                      recorded_at=str(rationale["recorded_at"])[:10])
    warnings: list[str] = []
    checks = db.execute(sql_text(
        "SELECT result, warning_delivered, warning_delivered_at, client_proceeding_despite "
        "FROM suitability_checks WHERE mandate_id = :mid ORDER BY checked_at DESC LIMIT 1"
    ), {"mid": str(mandate.id)}).mappings().first()
    if checks is not None and int(checks["warning_delivered"] or 0):
        warnings.append(protocol_suitability_warning_line(  # pk69e (A1182b P2-2)
            checks["warning_delivered_at"], bool(int(checks["client_proceeding_despite"] or 0))))
    risk = db.execute(sql_text(
        "SELECT is_overridden, override_warning_delivered FROM risk_assessments "
        "WHERE mandate_id = :mid AND is_current = 1 AND deleted_at IS NULL"
    ), {"mid": str(mandate.id)}).mappings().first()
    if risk is not None and int(risk["is_overridden"] or 0):
        warnings.append(
            "Abweichung vom ermittelten Risikoprofil: Warnhinweis "
            + ("abgegeben." if int(risk["override_warning_delivered"] or 0) else "nicht als abgegeben erfasst.")
        )
    information: list[str] = []
    for delivery in db.execute(sql_text(
        "SELECT template_version, delivered_at, delivery_channel FROM client_information_deliveries "
        "WHERE mandate_id = :mid ORDER BY delivered_at"
    ), {"mid": str(mandate.id)}).mappings().all():
        information.append(
            f"Kundeninformation ({delivery['template_version']}) übergeben am "
            f"{swiss_date_text(delivery['delivered_at'])} "  # pk69c: TT.MM.JJJJ
            f"({_KI_CHANNEL_LABELS.get(str(delivery['delivery_channel']), 'Kanal nicht erfasst')})."
        )
    cost = db.execute(sql_text(
        "SELECT checksum_sha256, pdf_generated_at FROM contract_documents WHERE mandate_id = :mid "
        "AND document_type = 'Kostenausweis' AND deleted_at IS NULL ORDER BY version DESC LIMIT 1"
    ), {"mid": str(mandate.id)}).mappings().first()
    if cost is not None:
        information.append(protocol_cost_disclosure_line(cost["pdf_generated_at"]))  # pk69e (A1182b P2-2)
    information.append("Abgabe der Risikobroschüre: in Ares nicht erfasst.")
    # N-927-06: BIB-Hinweis nur als freigegebener Owner-Text (sonst keine Zeile).
    bib = approved_text(resolve_owner_content(db, mandate_tenant_id(db, mandate), PROTOCOL_BIB_KEY))
    if bib:
        information.append(bib)
    result["warnings"] = tuple(warnings)
    result["information"] = tuple(information)
    return result


# KN5 / N-917R4-01: Die Engine speichert im Lauf eine interne Zielbeschreibung
# (``objective_summary``, z. B. «TBI V1 - strategische Soll-Allokation mit
# produktiver Titelselektion»). Sie bleibt im Lauf und im Audit unveraendert;
# im Kunden-PDF steht ein Kundentext. Unbekannte Texte verlieren nur ein
# internes Versionspraefix («XYZ V1 - »).
_CUSTOMER_RECOMMENDATION_SUMMARIES = {
    "TBI V1 - strategische Soll-Allokation mit produktiver Titelselektion":
        "Strategische Soll-Allokation mit Titelauswahl aus dem Produktuniversum",
}
_INTERNAL_SUMMARY_PREFIX = re.compile(r"^[A-Z]{2,}\s+V\d+\s*[-–—]\s*")


def _customer_recommendation_summary(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text in _CUSTOMER_RECOMMENDATION_SUMMARIES:
        return _CUSTOMER_RECOMMENDATION_SUMMARIES[text]
    stripped = _INTERNAL_SUMMARY_PREFIX.sub("", text).strip()
    return (stripped[:1].upper() + stripped[1:]) if stripped else ""


def _advisory_log_integrity_409(exc: AdvisoryLogIntegrityFailed) -> HTTPException:
    """KN9 / KN9a: gleiche 409-Form fuer alle Kunden-PDFs mit Protokollinhalt
    (Advisory-Report, Beratungsprotokoll, Beratungsentscheid)."""
    # N-936-06: neutral ``entry_id`` + ``entry_kind``; ``advisory_log_id``
    # nur, wenn es wirklich ein Protokolleintrag ist (nicht bei den Gruenden
    # der Empfehlung, Berichtsnotizen oder Interessenkonflikten).
    kind = getattr(exc, "entry_kind", "advisory_log")
    detail = {"reason_code": "ADVISORY_LOG_INTEGRITY_FAILED", "message": str(exc),
              "entry_id": exc.entry_id, "entry_kind": kind}
    if kind == "advisory_log":
        detail["advisory_log_id"] = exc.entry_id
    return HTTPException(status_code=409, detail=detail)


def _build_protokoll_data(
    mandate: Mandate, db: Session, *, document: str = "Beratungsprotokoll",
) -> ProtokollData:
    """Beratungsprotokoll-Daten aus AdvisoryLog + letzter Empfehlung.

    KN9a / N-934-01: jeder Eintrag, der ins Kunden-PDF geht, wird gegen seine
    Pruefsumme geprueft (eine Regel mit dem Advisory-Report). Passt einer
    nicht -> ``AdvisoryLogIntegrityFailed`` (Route: 409 vor der Archivierung).
    """
    advisory_wealth = None
    ta = None
    try:
        ta = _latest_target_allocation(mandate, db)
        if ta is not None:
            advisory_wealth = int(
                getattr(ta, "advisory_wealth_at_generation_rappen", 0) or 0
            ) or None
    except Exception as exc:
        logger.warning("Protokoll data: TA load failed: %s", exc)

    entries: list[dict] = []
    latest_recommendation_summary = None
    try:
        from models.review import AdvisoryLog

        log_rows = (
            db.query(AdvisoryLog)
            .filter(AdvisoryLog.mandate_id == mandate.id)
            .order_by(AdvisoryLog.entry_date.desc(), AdvisoryLog.created_at.desc())
            .limit(40)
            .all()
        )
        assert_shown_entries_intact(log_rows, document=document)
        # KN9a: Kundenform (Systemeintrag der Portal-Signatur in Kundensprache).
        reader = ProtocolReader(db)
        entries.extend(customer_protocol_entry(row, reader) for row in log_rows)

        # PDF-RUN-RESOLVER-001: "finale Empfehlung" im Protokoll/Beratungs-
        # entscheid nur aus dem Run der aktuellen Allokation.
        latest_run = resolve_current_recommendation_run(
            db, mandate.id, getattr(ta, "id", None)
        )
        # SIGN-CLAIM-001: als "finale Empfehlung" gilt nur ein Final-Run --
        # ein Draft (oder sein roher Status-String) wird nie als finale
        # Empfehlung in Protokoll/Kunden-Signoff ausgewiesen.
        if latest_run is not None and getattr(latest_run, "result_status", None) == "Final":
            latest_recommendation_summary = _customer_recommendation_summary(
                getattr(latest_run, "objective_summary", None)
            ) or (
                "Finalisierte Empfehlung vom "
                f"{_generation_date_label(getattr(latest_run, 'updated_at', None))}"
            ).strip()
    except AdvisoryLogIntegrityFailed:
        raise
    except Exception as exc:
        logger.warning("Protokoll data: AdvisoryLog load failed: %s", exc)

    # Stage 7: Konflikt-Messages aus optimizer_reasoning_json["messages"] der
    # aktuellen TargetAllocation auslesen. Werden im Protokoll als Pflicht-
    # hinweis fuer FINMA-Audit angehaengt (Spec UX & Messages §5.2).
    conflict_messages: list = []
    try:
        ta_obj = _latest_target_allocation(mandate, db)
        if ta_obj is not None:
            raw_reasoning = getattr(ta_obj, "optimizer_reasoning_json", None)
            if raw_reasoning:
                parsed = json.loads(raw_reasoning)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict):
                            raw_messages = item.get("messages")
                            if isinstance(raw_messages, list):
                                conflict_messages.extend(
                                    msg for msg in raw_messages
                                    if isinstance(msg, dict)
                                    and str(msg.get("severity", "")).lower() == "conflict"
                                )
    except (TypeError, ValueError) as exc:
        logger.warning("Protokoll data: conflict messages parse failed: %s", exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Protokoll data: conflict messages load failed: %s", exc)

    # Bug-#13b (2026-06-08): Bausteine-Selektion fuer dieses Mandat laden
    # (PR #244 Backend + PR #245 Frontend-Modal). Stille Tolerierung wenn die
    # Tabelle leer/nicht da ist (kein Crash im PDF-Pfad).
    selected_bausteine: list = []
    try:
        from models.protocol_bausteine import (
            MandateBausteinSelection,
            ProtocolBaustein,
        )

        baustein_rows = (
            db.query(MandateBausteinSelection, ProtocolBaustein)
            .join(
                ProtocolBaustein,
                ProtocolBaustein.id == MandateBausteinSelection.baustein_id,
            )
            .filter(
                MandateBausteinSelection.mandate_id == mandate.id,
                # Kontrollrunde 2026-09-24: identischer Fund/Fix wie
                # routers/protocol_bausteine.py::list_mandate_selections --
                # ein bereits ausgewaehlter, danach soft-geloeschter Baustein
                # wurde sonst weiterhin unveraendert ins PDF gerendert.
                ProtocolBaustein.deleted_at.is_(None),
            )
            .order_by(MandateBausteinSelection.sort_order, ProtocolBaustein.title)
            .all()
        )
        for sel, baustein in baustein_rows:
            selected_bausteine.append({
                "title": str(getattr(baustein, "title", "") or ""),
                "content_md": str(
                    getattr(sel, "custom_override_md", None)
                    or getattr(baustein, "content_md", "")
                    or ""
                ),
                "category": getattr(baustein, "category", None),
                "sort_order": int(getattr(sel, "sort_order", 0) or 0),
                "custom_override_md": getattr(sel, "custom_override_md", None),
            })
    except Exception as exc:  # noqa: BLE001 — PDF darf nicht crashen
        logger.warning("Protokoll data: bausteine load failed: %s", exc)

    # RISK-PROFILE-SIGNOFF-001: dieselbe Signoff-/Decision-Referenz wie im
    # Risikoprofil-PDF.
    try:
        from services.portfolio_engine import _current_risk_assessment_or_none

        risk_signoff_view = _risk_signoff_view(
            db, _current_risk_assessment_or_none(db, mandate.id),
        )
    except Exception as exc:  # noqa: BLE001 — PDF darf nicht crashen
        logger.warning("Protokoll data: risk signoff load failed: %s", exc)
        risk_signoff_view = {"state": None, "lines": _SIGNOFF_LOAD_FAILED}

    # KNOWLEDGE-GAP-ASSET-CLASS-001: SAA-Klassen ohne dokumentierte Kenntnis.
    knowledge_gap_hints: list[str] = []
    try:
        from services.knowledge_asset_class_gap import protocol_hints_for_mandate

        knowledge_gap_hints = protocol_hints_for_mandate(db, mandate, ta)
    except Exception as exc:  # noqa: BLE001 — PDF darf nicht crashen
        logger.warning("Protokoll data: knowledge gap check failed: %s", exc)

    # H8 Luecke 10 (ZGB): erfasste Vertretungen/Verfuegungsberechtigungen
    # (nicht widerrufen) als dokumentarischer Hinweis im Protokoll.
    representation_lines = _protocol_representation_lines(db, mandate)

    # E2a (Dok. 106): Nachhaltigkeitspraeferenzen (Ladefehler sichtbar).
    try:
        sustainability_view = _sustainability_protocol_view(db, mandate)
    except Exception as exc:  # noqa: BLE001 — PDF darf nicht crashen
        logger.warning("Protokoll data: sustainability preference load failed: %s", exc)
        sustainability_view = _SUSTAINABILITY_LOAD_FAILED
    _assert_sustainability_texts_claim_free(sustainability_view)

    # H-179 P-1 (Art. 15 FIDLEG): strukturierte Abschnitte der Anlageberatung.
    advice = _protocol_advice_sections(db, mandate, ta, document)

    return ProtokollData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or ""),
        advisory_wealth_rappen=advisory_wealth,
        entries=entries,
        latest_recommendation_summary=latest_recommendation_summary,
        conflict_messages=conflict_messages,
        selected_bausteine=selected_bausteine,
        risk_signoff_state=risk_signoff_view.get("state"),
        risk_signoff_id=risk_signoff_view.get("signoff_id"),
        risk_signoff_hash=risk_signoff_view.get("signoff_hash"),
        risk_signoff_lines=risk_signoff_view.get("lines", ()),
        knowledge_gap_hints=knowledge_gap_hints,
        representation_lines=representation_lines,
        sustainability_state=sustainability_view["state"],
        sustainability_lines=sustainability_view["lines"],
        advice_sections_required=advice["required"],
        client_needs=advice["client_needs"],
        recommendation_reasons=advice["recommendation_reasons"],
        rationale_recorded_at=advice["recorded_at"],
        warnings_given=advice["warnings"],
        information_given=advice["information"],
        sustainability_notes=sustainability_view["notes"],
    )


@router.get(
    "/mandates/{mandate_id}/reports/protokoll.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_protokoll_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    neue_fassung: bool = False,
):
    """Beratungsprotokoll-PDF mit AdvisoryLog und Unterschrift."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    _assert_client_pdf_fx_basis(db, mandate)  # CCX-P3-FX N-909-13
    _assert_client_pdf_signoff(db, mandate)
    _assert_client_pdf_cma_hold(db, mandate)
    ctx = _mark_unpublished(_build_pdf_context(mandate, current_user, db, document="Beratungsprotokoll"), db, mandate)
    try:
        data = _build_protokoll_data(mandate, db)
    except AdvisoryLogIntegrityFailed as exc:
        # KN9a / N-934-01: veraenderter Eintrag -> kein Kunden-PDF, nichts archiviert.
        raise _advisory_log_integrity_409(exc) from exc
    pdf_bytes = ReportLabRenderer().render_protokoll(ctx, data)
    doc = _archive_final(
        ctx, db, mandate_id=mandate.id, document_type="Beratungsprotokoll",
        title="Beratungsprotokoll", pdf_bytes=pdf_bytes,
        content_hash=_archive_content_hash(data, ctx),
        current_user=current_user, ip_address=_extract_client_ip(request),
        binding=_document_binding(db, mandate, "Beratungsprotokoll"), new_version=neue_fassung,
    )
    pdf_bytes = _verified_bytes_or_409(db, doc, pdf_bytes)  # pk69h: Nachdruck = Archiv
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"protokoll_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


# ============================================================================
# Sprint U-P16 (2026-05-21): Depot-Check-PDF
# ============================================================================


def _depotcheck_gate(mandate: Mandate, db: Session):
    """Gates des Depot-Check-PDFs auf dem aktuellen Stand (Strategie gueltig,
    Soll nicht veraltet). Returns ``(live_depot_check, projection_gate)``."""
    from services.depot_check import compute_depot_check

    from services.report_projection_gate import (
        STATUS_STALE,
        resolve_current_allocation_projection_gate,
    )

    dc = compute_depot_check(db, mandate) or {}
    # MC-CONTEXT-001: derselbe Gate-Entscheid wie Advisory-Report/Backtest.
    # ``blocked`` (kein eindeutig aktuelles Risikoprofil, Policy nicht
    # aktuell, Gate-Fehler) mit eigenem Hinweis statt "veraltet"; ``stale``
    # behaelt die bestehende Begruendung unten.
    projection_gate = resolve_current_allocation_projection_gate(
        db, mandate, depot_check=dc,
    )
    if projection_gate.is_hidden and projection_gate.status != STATUS_STALE:
        raise ValueError(
            "Depot-Check kann nicht erstellt werden: "
            + str(projection_gate.advisor_message)
        )
    if projection_gate.is_hidden or dc.get("soll_ausgeblendet"):
        # STALE-ALLOCATION-HIDE-TARGETS-001: ein Depot-Check-PDF ist ein
        # Soll/Ist-Vergleich. Bei veralteter Soll-Allokation gibt es keine
        # gueltigen Zielzahlen -- blockieren (409) statt alte Ziele zu drucken.
        if dc.get("target_allocation_inputs_stale"):
            cause = dc.get("target_allocation_inputs_stale_cause")
            grund = (cause.get("text") if isinstance(cause, dict) else None) or (  # H-310: Tafelgrund
                "Vermögen, Cashflows oder Ziele haben sich seit der "
                "Berechnung geändert"
            )
        else:
            grund = (
                "sie basiert auf einem früheren, nicht mehr aktuellen "
                "Risikoprofil"
            )
        raise ValueError(
            f"Depot-Check kann nicht erstellt werden: die Soll-Allokation ist "
            f"veraltet ({grund}). Bitte Strategie neu berechnen."
        )
    return dc, projection_gate


def _build_depotcheck_data(
    mandate: Mandate,
    db: Session,
    *,
    analysis: dict | None = None,
    without_holdings: bool = False,
    gate: tuple | None = None,
    stored: bool = False,
) -> DepotCheckData:
    """Build the client-facing analysis of the recommended target portfolio.

    DEPOT-E2E-SNAPSHOT-001: mit ``analysis`` (verifizierter, gespeicherter
    Depot-Check, services/depot_check_snapshot.py) stammen alle
    bestandsabhaengigen Teile aus genau diesem Snapshot -- demselben, den der
    JSON-Endpunkt liefert. Ohne ihn erzeugt der Endpunkt nur fuer Mandate
    ohne erfassten Depotbestand ein PDF (``without_holdings``: reine
    SOLL-Analyse, sichtbar gekennzeichnet). ``gate``: bereits berechnetes
    Ergebnis von ``_depotcheck_gate``.

    Teil (c): Kostenausweis, Benchmark-Referenz und Stress-Szenarien stammen
    aus den im Depot-Check gebundenen ``inputs``; weicht der Live-Stand ab,
    traegt das PDF den Hinweis "Stand vom <Datum>" (nie still gemischt).
    """
    from services.depot_check_snapshot import (
        analysis_fx_rates_x1e8,
        analysis_ist_stress,
        assert_analysis_matches_current_allocation,
        bound_cost_comparison,
        bound_inputs_note,
        capture_depot_check_inputs,
        cma_binding_of,
        holdings_changed_note,
        holdings_changed_since_analysis,
        stored_display_fields,
    )

    dc, projection_gate = gate or _depotcheck_gate(mandate, db)
    live_cma_binding = cma_binding_of(dc)  # H-314 W4-5: CMA der Live-Bewertung
    if analysis is not None:
        assert_analysis_matches_current_allocation(db, mandate, analysis)
        dc = analysis["result"]
    identity = analysis or {}
    # H-306 AUD-DC-05: dieselbe Umschlagsbasis wie die gebundene Analyse (der
    # Abgleich prueft Kosten-, Benchmark- und Stress-Daten; Bestandsaenderungen
    # bindet der Depot-Snapshot), ohne Analyse die der Live-Bewertung.
    live_inputs = capture_depot_check_inputs(
        db, mandate, gate=projection_gate, turnover_basis=(dc or {}).get("umschlagsbasis"),
        cma_binding=live_cma_binding)
    inputs = identity.get("inputs") or live_inputs
    inputs_note = bound_inputs_note(analysis, live_inputs) if analysis is not None else None
    sr = inputs["stress"]
    fc = dc.get("fund_characteristics") or {}
    strategy = _build_anlagestrategie_data(mandate, db)
    try:
        portfolio = _build_portfolio_data(mandate, db)
        positions = sorted(
            list(portfolio.positions or []),
            key=lambda item: -int(item.get("target_weight_bps", 0) or 0),
        )
    except HTTPException as exc:
        # PDF-RUN-RESOLVER-001 / DEPOT-E2E-SOURCE-001: ein veralteter Run
        # (409) ist ein Domaenenkonflikt und wird wie im Portfolio-PDF
        # blockiert -- nie durch Produkte eines anderen Runs ersetzt. Gibt es
        # schlicht noch keinen Run (404), bleibt die Positionsliste leer
        # (strategy.products nutzt denselben Resolver und ist dann leer).
        if exc.status_code == 409:
            raise
        positions = list(strategy.products or [])
    costs = inputs["cost_disclosure"]
    # H-294: historische Simulation, Vergleichsindex und Stress erst nach
    # Kundenfreigabe; sonst ausgelassen mit Hinweis, Rest unveraendert.
    historical_released = backtest_customer_release()
    performance = _build_depotcheck_performance(
        mandate, db, projection_gate, benchmark=inputs["benchmark"],
    ) if historical_released else backtest_withheld()
    # H-306 AUD-DC-02: IST-Stress des gebundenen Snapshots, nur mit Freigabe.
    ist_stress = (
        analysis_ist_stress(db, mandate, analysis)
        if analysis is not None and historical_released else None
    )
    soll_country = dc.get("soll_country_exposure_bps") or {}
    soll_sector = dc.get("soll_sector_exposure_bps") or {}
    soll_currency = dc.get("soll_currency_exposure_bps") or {}
    soll_hhi = {
        "country": _hhi_from_bps(soll_country.values()),
        "sector": _hhi_from_bps(soll_sector.values()),
        "currency": _hhi_from_bps(soll_currency.values()),
        "top_positions": _hhi_from_bps(
            int(item.get("target_weight_bps", 0) or 0) for item in positions
        ),
    }
    risk_metrics = {
        "expected_return_bps": int(strategy.cma_expected_return_bps or 0),
        "expected_vol_bps": int(strategy.cma_expected_vol_bps or 0),
        "max_drawdown_bps": strategy.max_drawdown_bps,
        "var_95_bps": strategy.var_95_bps,
        "horizon_years": int(strategy.horizon_years or 0),
        # KN3-B / N-917R2-02: E2E2-03-Regel auch im Depotcheck (Verzehr).
        "median_cagr_bps": getattr(strategy, "median_cagr_bps", None),
        "depletion_note": getattr(strategy, "target_depletion_note", None),
    }
    # H-310b (Pruefer B 5.2): Bewertungsdatum je Fremdtitel gegen PORTFOLIO-DATA-001.
    external_rows, stale_value_notes = mark_stale_external_values(
        list(dc.get("fremdbestand") or []), identity.get("as_of") or date.today().isoformat())
    shown = stored_display_fields(dc, identity.get("currency")) if analysis is not None else None
    basis_note = ((shown["depot_basis"] if shown is not None else dc.get("depot_basis")) or {}).get("hinweis")
    return DepotCheckData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or "") or None,
        total_advisory_wealth_rappen=int(
            strategy.advisory_wealth_rappen
            or dc.get("total_advisory_wealth_rappen", 0)
            or 0
        ),
        target_allocation_bps=dict(strategy.target_allocation_bps or {}),
        bucket_bands_bps=dict(strategy.bucket_bands_bps or {}),
        sub_allocations=_aggregate_depotcheck_sub_allocations(positions),
        risk_profile_label=str(strategy.risk_profile_label or "") or None,
        risk_metrics=risk_metrics,
        buckets=dc.get("buckets") or {},  # H-318b: die Tabelle wendet depot_check_view selbst an
        country_exposure_bps=dc.get("country_exposure_bps") or {},
        sector_exposure_bps=dc.get("sector_exposure_bps") or {},
        currency_exposure_bps=dc.get("currency_exposure_bps") or {},
        soll_country_exposure_bps=soll_country,
        soll_sector_exposure_bps=soll_sector,
        soll_currency_exposure_bps=soll_currency,
        concentration_hhi=dc.get("concentration_hhi") or {},
        concentration_hhi_assigned=dc.get("concentration_hhi_zugeordnet") or {},
        concentration_hhi_coverage_bps=dc.get("concentration_hhi_abdeckung_bps") or {},
        soll_concentration_hhi=soll_hhi,
        top_positions=[
            {
                "product_name": item.get("name") or item.get("product_name") or "-",
                "isin": item.get("isin") or "",
                "asset_class": item.get("asset_class") or "",
                "sub_asset_class": item.get("sub_asset_class") or "",
                "currency": item.get("currency") or "CHF",
                "amount_rappen": int(item.get("target_amount_rappen", 0) or 0),
                "weight_bps": int(item.get("target_weight_bps", 0) or 0),
                "ter_bps": item.get("ter_bps"),
            }
            for item in positions
        ],
        # C-COMP-02: nur der belegte Kostenausweis, kein Rueckfall auf Stammdaten.
        weighted_ter_bps=_cost_item_rate(costs, "product_ter") or 0,
        weighted_duration_years_x10=int(fc.get("weighted_duration_years_x10", 0) or 0),
        weighted_esg_score_x10=int(fc.get("weighted_esg_score_x10", 0) or 0),
        covered_share_bps=int(fc.get("covered_share_bps", 0) or 0),
        liquidity_profile_bps=dc.get("liquidity_profile") or {},
        stress_scenarios=list(sr.get("scenarios") or []) if historical_released else [],
        stress_note=(sr.get("warning") or None) if historical_released else BACKTEST_WITHHELD_NOTE,
        stress_currency_note=sr.get("currency_note") or None,
        # DEPOT-E2E-WARNING-001 (docs/audits/2026-10-05-depotcheck-end-to-end-
        # product-identity-and-publication-integrity-audit.md): compute_depot_check()'s
        # own structured warnings (band-limit violations, country/sector/
        # currency drift, concentration, missing-advisory-wealth, illiquid-
        # position share, ...) must reach the PDF too, not just the cost/
        # performance data-quality warnings -- the PDF must never show
        # "clean" while the live Depot-Check view shows real warnings for
        # the exact same depot.
        warnings=list(dict.fromkeys(
            [str(item) for item in dc.get("warnings") or [] if str(item).strip()]
            + _depotcheck_data_quality_warnings(costs, performance)
        )),
        # H-306 AUD-DC-13: mit dem im Snapshot belegten Kurs je Titel.
        external_holdings=_with_fx_rates(
            external_rows,
            analysis_fx_rates_x1e8(db, mandate, analysis) if analysis is not None else {},
        ),
        recommendation_zero_titles=list(dc.get("empfehlung_ohne_bestand") or []),
        cost_disclosure=costs,
        cost_comparison=bound_cost_comparison(inputs),  # H-316
        performance=performance,
        qualitative_assessment=_build_depotcheck_qualitative_assessment(
            strategy=strategy,
            positions=positions,
            soll_hhi=soll_hhi,
            with_holdings=analysis is not None,
            mandate_type=getattr(mandate, "mandate_type", None),
        ),
        depot_value_rappen=(
            dc.get("total_advisory_wealth_rappen") if analysis is not None else None
        ),
        ist_top_positions=list(dc.get("top_positions") or []),
        ist_weighted_ter_bps=fc.get("weighted_ter_bps"),
        ist_currency_source_bps=dict(dc.get("currency_exposure_source_bps") or {}),
        ist_stress_scenarios=list((ist_stress or {}).get("scenarios") or []),
        ist_stress_currency_note=(ist_stress or {}).get("currency_note") or None,
        ist_stress_note=(
            BACKTEST_WITHHELD_NOTE if not historical_released
            else (ist_stress or {}).get("warning")
        ),
        # [INT] 3c (#1148 x #1149 AUD-DC-09): auch unvollstaendig bewertet -> kein IST.
        ist_unavailable=bool(dc.get("ist_basiert_auf_soll") or dc.get("ist_teilweise_abgeleitet")
                             or dc.get("ist_bewertung_status") == "unvollstaendig"),
        target_basis_rappen=(dc.get("vermoegensbasis") or {}).get("investierbares_vermoegen_rappen"),
        wealth_basis_lines=list(dc.get("vermoegensbasis_ueberleitung") or []),
        wealth_basis_breakdown_lines=wealth_basis_breakdown(db, mandate, dc),  # H-310b A2
        soll_hidden=bool(dc.get("soll_ausgeblendet")),
        depot_warnings=[str(item) for item in dc.get("warnings") or [] if str(item).strip()]
        + stale_value_notes,
        analysis_snapshot_id=identity.get("analysis_snapshot_id"),
        snapshot_id=identity.get("snapshot_id"),
        snapshot_hash=identity.get("snapshot_hash"),
        as_of=identity.get("as_of"),
        holdings_as_of=identity.get("holdings_as_of"),
        holdings_age_note=holdings_age_note(identity.get("holdings_as_of"), identity.get("as_of")),
        result_hash=identity.get("result_hash"),
        without_holdings=bool(without_holdings and analysis is None),
        depot_position_recorded=bool(without_holdings and analysis is None) and _depot_position_recorded(db, mandate),
        inputs_note=inputs_note,
        # H-314 W4-5/W4-6: gespeicherte Bloecke (aeltere Versionen: None ->
        # «für diesen Depotcheck nicht berechnet»).
        tracking_error_exante=dc.get("tracking_error_exante"),
        bond_credit_quality=dc.get("bond_credit_quality"),
        # H-318b P1-5: ein gespeicherter (nicht soeben erzeugter) Depot-Check
        # zum geaenderten Bestand traegt den Stand der Analyse sichtbar.
        holdings_changed_note=(
            holdings_changed_note(analysis) if analysis is not None and stored
            and holdings_changed_since_analysis(db, mandate, analysis, as_of=date.fromisoformat(validity_day()))
            else None),
        # H-318b P2-2/P2-3: die Anzeige der Analyse (wie App/API); aeltere
        # gespeicherte Analysen ohne ``ist_anzeige`` rechnen sie gleich nach.
        # Integration 4a: eine gespeicherte Analyse zeigt ihre gespeicherten
        # Anzeigefelder; aeltere ohne #1167-Felder dieselbe Ableitung wie die
        # API (services.depot_check_snapshot.stored_display_fields).
        ist_display=(shown["ist_anzeige"] if shown is not None else None),
        band_notes=([note for note in shown["band_hinweise"] if note != basis_note] if shown is not None else
                    [note for note in [(dc.get("depot_basis") or {}).get("erlaeuterung")] if note]
                    + fixed_reserve_notes(dc.get("buckets") or {}, getattr(mandate, "base_currency", None)))
        if not dc.get("soll_ausgeblendet") else [],
        # H-318b (A318b2 P2-2): Basis bzw. typisierter Grund, direkt unter der Tabelle.
        depot_basis_note=basis_note,
        # H-294: Stresszahlen im Kundendokument erst nach Kundenfreigabe --
        # auch die hypothetischen Schocks (selber Abschnitt, Hinweis steht dort).
        hypothetical_stress=dc.get("hypothetical_stress") if historical_released else None,
        chf_events_soll=sr.get("chf_events") if historical_released else None,
        chf_events_ist=(ist_stress or {}).get("chf_events") if historical_released else None,
        chf_events_note=None if historical_released else BACKTEST_WITHHELD_NOTE,
    )


def _with_fx_rates(items: list[dict], rates_x1e8: dict[str, int]) -> list[dict]:
    return [{**item, "fx_rate_x1e8": rates_x1e8.get(str(item.get("currency") or ""))} for item in items]


def _depot_position_recorded(db: Session, mandate: Mandate) -> bool:
    """KN4-B / E2E4-04: aktive Depot-Vermoegensposition (Beratungsvermoegen) mit
    Wert > 0 vorhanden -- dann ist ein Depot erfasst, nur nicht je Titel."""
    return db.execute(sql_text(
        "SELECT 1 FROM wealth_positions WHERE client_id = :cid AND position_type = 'Depot' "
        "AND is_active = 1 AND deleted_at IS NULL AND current_value_rappen > 0 LIMIT 1"
    ), {"cid": str(getattr(mandate, "client_id", "") or "")}).first() is not None


def _aggregate_depotcheck_sub_allocations(positions: list[dict]) -> list[dict]:
    grouped: dict[tuple[str, str], dict[str, object]] = {}
    for item in positions:
        bucket = str(item.get("asset_class") or "").strip()
        sub = str(item.get("sub_asset_class") or "").strip() or "Nicht spezifiziert"
        if not bucket:
            continue
        key = (bucket, sub)
        row = grouped.setdefault(
            key,
            {
                "asset_class": bucket,
                "sub_asset_class": sub,
                "weight_bps": 0,
                "amount_rappen": 0,
                "products": 0,
            },
        )
        row["weight_bps"] = int(row["weight_bps"]) + int(
            item.get("target_weight_bps", 0) or 0
        )
        row["amount_rappen"] = int(row["amount_rappen"]) + int(
            item.get("target_amount_rappen", 0) or 0
        )
        row["products"] = int(row["products"]) + 1
    return sorted(
        grouped.values(),
        key=lambda row: (-int(row["weight_bps"]), str(row["sub_asset_class"])),
    )


def _signoff_sub_allocations(products: list[dict], bucket_amounts_rappen: dict) -> list[dict]:
    """pk69f (A1182c P2-5): Subanlageklassen des Beratungsentscheids. Die
    Betraege je Klasse summieren exakt auf den Zielbetrag der Klasse
    (Strategiebasis, ganze Franken, Largest Remainder nach Gewicht) -- vorher
    die Summe der Produktbetraege, die vom Klassenbetrag abweichen konnte."""
    rows = _aggregate_depotcheck_sub_allocations(products)
    by_bucket: dict[str, list[dict]] = {}
    for row in rows:
        by_bucket.setdefault(_bucket_key(row["asset_class"]) or "", []).append(row)
    for bucket, members in by_bucket.items():
        if bucket not in bucket_amounts_rappen:
            # pk69g (A1182d P3-3): eine unbekannte Klasse bzw. eine Klasse ohne
            # Zielbetrag faellt nicht still auf die Produktbetraege zurueck
            # (S. 4 summierte sonst nicht auf S. 3) -- fail-closed (409).
            raise ValueError(
                "Beratungsentscheid kann nicht erstellt werden: die Subanlageklassen "
                f"{', '.join(sorted(str(m['sub_asset_class']) for m in members))} gehören zu keiner "
                "Anlageklasse der Zielallokation.")
        split = _largest_remainder_split(
            int(bucket_amounts_rappen[bucket] or 0) // 100,
            [int(m["weight_bps"]) for m in members], [str(m["sub_asset_class"]) for m in members],
        )
        for member, chf in zip(members, split):
            member["amount_rappen"] = chf * 100
    return rows


def _hhi_from_bps(values) -> int:
    clean = [max(0, int(value or 0)) for value in values]
    total = sum(clean)
    if total <= 0:
        return 0
    return int(round(sum((value / total) ** 2 for value in clean) * 10000))


def _cost_item_rate(costs: dict, key: str) -> int:
    for item in costs.get("cost_items") or []:
        if str(item.get("key") or "") == key:
            return int(item.get("rate_bps", 0) or 0)
    return 0


def _depotcheck_dated_reference(db: Session, mandate: Mandate, status: dict) -> dict:
    """H-294 (D3): datierte Hausmatrix-Referenz, wenn sie dieselbe Zeile wie der
    gebundene Depotcheck-Benchmark ist; sonst ohne Version (-> nicht verbindlich)."""
    reference = resolve_house_matrix_reference(db, mandate)[1]
    if reference and (reference.get("score_bucket"), reference.get("profile_name")) == (
        status.get("score_bucket"), status.get("profile_name"),
    ):
        return reference
    return {"source": "house_matrix", "score_bucket": status.get("score_bucket"),
            "profile_name": status.get("profile_name")}


def _build_depotcheck_performance(
    mandate: Mandate, db: Session, projection_gate=None, *, benchmark: dict | None = None,
) -> dict:
    """``benchmark``: gebundene Referenz ``{"weights_bps", "status"}`` aus dem
    Depot-Check (Teil c); ohne sie wird die Referenz live aufgeloest."""
    if projection_gate is None:
        from services.report_projection_gate import (
            resolve_current_allocation_projection_gate,
        )

        projection_gate = resolve_current_allocation_projection_gate(db, mandate)
    # SUITABILITY-DETECTOR-AVAILABILITY-001: die HouseMatrix-Referenz hat
    # einen ausgewiesenen Status. Fehlt sie, wird der Vergleich NICHT still
    # ohne Referenz gezeigt, sondern mit Hinweis (warnings + Status-Block).
    if benchmark is not None:
        benchmark, benchmark_status = dict(benchmark["weights_bps"]), dict(benchmark["status"])
    else:
        benchmark, benchmark_status = _depotcheck_house_matrix_benchmark_with_status(
            mandate, db,
        )
    benchmark_warnings = (
        [benchmark_status["note"]]
        if benchmark_status.get("status") != "available" and benchmark_status.get("note")
        else []
    )
    # H-310a (f): kein Pauschal-«except Exception» mehr. Eine typisierte
    # Ablehnung des Backtests (DomainError bzw. ``blocked``) erscheint mit ihrem
    # Grund; ein unerwarteter Fehler bleibt ein Fehler (fail-closed) und wird
    # nicht als «noch nicht verfügbar» verdeckt.
    try:
        data = _build_backtest_data(
            mandate,
            db,
            start_year=None,
            end_year=None,
            benchmark_weights_bps=benchmark or None,
            resolution="annual",
            projection_gate=projection_gate,
            # H-292 BT-09: der Depotcheck-Benchmark IST die Hausmatrix-Referenz;
            # H-294 (D3): verbindlich nur mit datierter Version derselben Zeile.
            benchmark_reference=(
                _depotcheck_dated_reference(db, mandate, benchmark_status) if benchmark else None
            ),
        )
    except DomainError as exc:
        return _depotcheck_performance_unavailable(exc.as_detail(), benchmark_status, benchmark_warnings)
    if projection_gate.is_hidden:
        return {
            "data_pending": True,
            "note": str(projection_gate.advisor_message),
            "house_matrix_benchmark": benchmark_status,
            "warnings": benchmark_warnings,
        }
    if data.blocked:
        return _depotcheck_performance_unavailable(dict(data.blocked), benchmark_status, benchmark_warnings)
    return {
        "data_pending": False,
        "start_year": data.start_year,
        "end_year": data.end_year,
        "wealth_path_rappen": list(data.soll_wealth_path_rappen or []),
        "benchmark_wealth_path_rappen": list(
            data.benchmark_wealth_path_rappen or []
        ),
        "metrics": dict(data.soll_metrics or {}),
        "benchmark_metrics": dict(data.benchmark_metrics or {}),
        "benchmark_weights_bps": dict(data.benchmark_weights_bps or {}),
        "house_matrix_benchmark": benchmark_status,
        "warnings": list(data.warnings or []) + benchmark_warnings,
        # H-306 (AUD-BT-08/-10/-03): Grundlagen fuer dieselbe Wertbasis,
        # Kostenbasis und Pflichthinweise wie im Backtest-PDF.
        "value_basis": data.value_basis,
        "strategy_fee_bps": int(data.strategy_fee_bps or 0),
        "benchmark_fee_bps": int(data.benchmark_fee_bps or 0),
        "fee_basis": data.fee_basis,
        "fee_components": [dict(c) for c in data.fee_components or ()],
        "fee_source": data.fee_source,
        "fee_origin": dict(data.fee_origin or {}) or None,  # C305-01
        "fee_deduction": dict(data.fee_deduction or {}) or None,  # C305-01 (MWST)
        "benchmark_side_fee": data.benchmark_side_fee,  # H-316
        "comparison_equivalence": data.comparison_equivalence,  # H-316
        "resolution_used": data.resolution_used,
        "return_currency": data.return_currency,
        "converted_currencies": list(data.converted_currencies or ()),
        "return_basis_series": (
            [list(x) for x in data.return_basis_series]
            if data.return_basis_series is not None else None
        ),
        "data_source_series": (
            [list(x) for x in data.data_source_series]
            if data.data_source_series is not None else None
        ),
        # H-328: nur im Tagesmodus (Jahresmodus unveraendert).
        **({"daily_price_provenance": [list(x) for x in data.daily_price_provenance]}
           if data.daily_price_provenance is not None else {}),
    }


def _depotcheck_performance_unavailable(
    status: dict, benchmark_status: dict, benchmark_warnings: list,
) -> dict:
    """H-310a (f): Performancevergleich nicht verfuegbar, mit typisiertem Grund
    (``unavailable`` traegt reason_code und message der Ablehnung)."""
    message = str(status.get("message") or "").strip()
    return {
        "data_pending": True,
        "unavailable": dict(status),
        "note": "Historischer Vergleich nicht verfügbar: " + message if message
        else "Historischer Vergleich nicht verfügbar.",
        "house_matrix_benchmark": benchmark_status,
        "warnings": benchmark_warnings,
    }


def _depotcheck_benchmark_resolution(mandate: Mandate, db: Session):
    from services.house_matrix_benchmark import resolve_depotcheck_benchmark

    ta = _latest_target_allocation(mandate, db)
    return resolve_depotcheck_benchmark(
        db, mandate, target_allocation=ta, use_current_target_allocation=False,
    )


def _depotcheck_house_matrix_benchmark_with_status(
    mandate: Mandate, db: Session,
) -> tuple[dict, dict]:
    """(Gewichte oder ``{}``, Status-Block) aus EINER Aufloesung."""
    try:
        resolution = _depotcheck_benchmark_resolution(mandate, db)
        weights = dict(resolution.weights_bps) if resolution.available else {}
        return weights, resolution.public()
    except Exception as exc:  # noqa: BLE001 - PDF must fail soft, aber sichtbar
        from services.depot_check_snapshot import BENCHMARK_FAILED_STATUS

        logger.warning("Depotcheck house-matrix benchmark unresolved: %s", exc)
        return {}, dict(BENCHMARK_FAILED_STATUS)


def _depotcheck_data_quality_warnings(costs: dict, performance: dict) -> list[str]:
    warnings = [str(item) for item in costs.get("warnings") or [] if str(item).strip()]
    warnings.extend(
        str(item) for item in performance.get("warnings") or [] if str(item).strip()
    )
    if performance.get("data_pending"):
        warnings.append(str(performance.get("note") or "Performancevergleich ausstehend."))
    return list(dict.fromkeys(warnings))


def _build_depotcheck_qualitative_assessment(
    *,
    strategy: AnlagestrategieData,
    positions: list[dict],
    soll_hhi: dict[str, int],
    with_holdings: bool = False,
    mandate_type: str | None = None,
) -> str:
    roles = mandate_role_texts(mandate_type)  # pk69i P2-A
    profile = str(strategy.risk_profile_label or "dokumentierten Risikoprofil")
    active_buckets = sum(
        1 for value in strategy.target_allocation_bps.values() if int(value or 0) > 0
    )
    active_products = sum(
        1 for item in positions if int(item.get("target_weight_bps", 0) or 0) > 0
    )
    highest_hhi = max(soll_hhi.values(), default=0)
    concentration = (
        "Die Zielstruktur weist eine erhöhte Konzentration auf, die im "
        f"{roles['conversation_label']} bewusst zu bestätigen ist."
        if highest_hhi >= 3000
        else "Die Zielstruktur ist über die dokumentierten Dimensionen breit gestreut."
    )
    return (
        f"Das empfohlene Zielportfolio ist auf das Risikoprofil {profile} "
        f"ausgerichtet und verteilt das Anlagevermögen auf {active_buckets} "
        f"Hauptanlageklassen sowie {active_products} konkrete Zielpositionen. "
        f"{concentration} "
        + (
            # H-306 AUD-DC-02: der Abgleich mit dem erfassten Bestand steht im PDF.
            "Der Vergleich mit dem heutigen Depot steht in den Teilen «Ihr "
            "heutiges Depot» und «Befund»; der Vorschlag ist eine Beratungsgrundlage, "
            "der Entscheid liegt beim Kunden."
            if with_holdings else
            "Die Analyse ist eine Beratungsgrundlage; der Abgleich "
            f"mit Bank- oder Drittdepotunterlagen erfolgt durch den {roles['advisor_label']}."
        )
    )


@router.get(
    "/mandates/{mandate_id}/reports/depotcheck.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_depotcheck_pdf(
    mandate_id: str,
    request: Request,
    analysis_snapshot_id: str | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Depotcheck-PDF: reine Analyse des empfohlenen Zielportfolios.

    DEPOT-E2E-SNAPSHOT-001 (CIO-Entscheid): das PDF liest einen gespeicherten,
    an einen Depot-Snapshot gebundenen Depot-Check -- ``analysis_snapshot_id``
    oder, in einem Klick, den des aktuellen Bestands (Berater: Depot-Snapshot
    und Depot-Check werden idempotent gespeichert). Unvollstaendige Bewertung
    -> 409 mit Grund. Nur ohne erfassten Depotbestand: reine SOLL-Analyse,
    gekennzeichnet, ohne Snapshot-Bindung.
    """
    from services.depot_check_snapshot import (
        NO_ANALYSIS_MESSAGE,
        ensure_current_depot_check_analysis,
        load_depot_check_analysis,
        mandate_has_recorded_holdings,
    )

    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    ctx = _mark_unpublished(_build_pdf_context(mandate, current_user, db, document="Depotcheck"), db, mandate)
    try:
        if analysis_snapshot_id is not None:
            analysis = load_depot_check_analysis(db, mandate, analysis_snapshot_id)
            data = _build_depotcheck_data(mandate, db, analysis=analysis, stored=True)
        else:
            # Strategie-Gates zuerst (ihre Meldung hat Vorrang, nichts wird gespeichert).
            gate = _depotcheck_gate(mandate, db)
            if not mandate_has_recorded_holdings(db, mandate):
                data = _build_depotcheck_data(mandate, db, without_holdings=True, gate=gate)
            else:
                if current_user.role in ("admin", "advisor"):
                    analysis, new_rows = ensure_current_depot_check_analysis(
                        db, mandate, as_of=date.fromisoformat(validity_day()),  # L2d: Stichtag KN7
                        created_by=current_user.id, created_at=_now_iso(), gate=gate[1],
                    )
                    _log_depot_check_rows(db, request, mandate, current_user, new_rows)
                    stored = False
                else:
                    analysis = load_depot_check_analysis(db, mandate)
                    if analysis is None:
                        raise ValueError(NO_ANALYSIS_MESSAGE)
                    stored = True
                data = _build_depotcheck_data(mandate, db, analysis=analysis, gate=gate, stored=stored)
                db.commit()
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:  # Gates, Bewertungsluecken, Integritaetsfehler
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # N-935-03: Kostentabelle ohne Gebuehrenvereinbarung -> Entwurf mit Hinweis.
    if fee_agreement_missing(data.cost_disclosure):
        ctx = _mark_fee_draft(ctx)
        data = dataclasses.replace(data, warnings=[FEE_NOT_AGREED_NOTE, *list(data.warnings or [])])
    pdf_bytes = ReportLabRenderer().render_depotcheck(ctx, data)
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"depotcheck_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline"),
                 **_draft_headers(ctx)},
    )


# N-935-03: gleicher Hinweis in Depotcheck und Kundeninformation (kein Satz erfunden).
FEE_NOT_AGREED_NOTE = (
    "Dienstleistungsgebühr: nicht vereinbart. Die Kostenangaben enthalten keine "
    "Dienstleistungsgebühr; das Dokument ist ein Entwurf."
)


def _draft_header_value(mode: str | None) -> str:
    """N-935-04 / ROL-b: Wert von ``X-Ares-Draft`` -- ``gebuehren``, ``ansicht``
    (Abruf durch "Lesend") oder sonst ``vorvertrag``."""
    return mode if mode in ("gebuehren", READONLY_VIEW_MODE) else "vorvertrag"


def _draft_headers(ctx: PDFContext) -> dict[str, str]:
    """N-935-04: Entwurfskennung im Header wie beim Kostenausweis."""
    mode = _ctx_mode(ctx)
    if mode == "none":
        return {}
    return {"X-Ares-Draft": _draft_header_value(mode)}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _log_depot_check_rows(db: Session, request: Request, mandate: Mandate, user: User, rows) -> None:
    from services.audit import log

    for table_name, record_id, content_hash in rows:
        log(db, user_id=user.id, user_name=user.full_name, table_name=table_name,
            record_id=record_id, action="CREATE", new_value=content_hash,
            mandate_id=mandate.id, client_id=getattr(mandate, "client_id", None),
            ip_address=_extract_client_ip(request))


# ============================================================================
# Sprint U-P17c (2026-05-22): Strategie-Backtest-PDF
# ============================================================================

# H-292 BT-16: Archiv-Ablage der finalen Backtest-Fassung. Ein eigener
# Dokumenttyp braeuchte eine Schema-Migration (CHECK contract_documents.
# document_type); bis dahin der zulaessige Typ «Sonstiges», erkennbar am Titel.
BACKTEST_DOCUMENT_TYPE = "Sonstiges"
BACKTEST_DOCUMENT_TITLE = "Strategie-Backtest"


def _build_backtest_data(
    mandate: Mandate,
    db: Session,
    *,
    start_year: int | None,
    end_year: int | None,
    benchmark_weights_bps: dict | None,
    resolution: str = "annual",
    strategy_fee_bps: int | None = None,
    benchmark_fee_bps: int | None = None,
    projection_gate=None,
    benchmark_sub_weights_bps: dict | None = None,
    benchmark_sub_assets: str | None = None,
    benchmark_default: bool = False,
    benchmark_reference: dict | None = None,
    benchmark_side_fee: dict | None = None,
) -> BacktestData:
    """Wendet run_strategy_backtest an und mappt das Resultat auf BacktestData.

    Bewusste Reduktion: PDF zeigt nur den Rebalanced-Pfad. Der Buy-and-Hold-
    Pfad bleibt nur im interaktiven Modal sichtbar.

    Bug-#8b (2026-06-08): Bei fee>0 werden zusaetzlich die Brutto-Pfade
    (soll.gross / benchmark.gross) auf BacktestData gemappt, damit das PDF
    einen ehrlichen Brutto-vs-Netto-Vergleich rendern kann.
    """
    from services.backtest_strategy import (
        benchmark_context_from_result,
        parse_sub_asset_benchmark_query,
        run_strategy_backtest,
    )

    if benchmark_sub_weights_bps is None and benchmark_sub_assets:
        benchmark_sub_weights_bps = parse_sub_asset_benchmark_query(benchmark_sub_assets)
    benchmark_note = binding_reference = None
    if benchmark_default and not benchmark_weights_bps and not benchmark_sub_weights_bps:
        # H-292 BT-09 / D3: Referenzzeile der Hausmatrix als Standard.
        benchmark_weights_bps, benchmark_reference, benchmark_note = (
            resolve_house_matrix_reference(db, mandate)
        )
    elif benchmark_default and benchmark_reference is None:
        # H-294 (D3): freie Wahl ist explorativ; die verbindliche Referenz bleibt.
        binding_reference = resolve_house_matrix_reference(db, mandate)[1]
    result = run_strategy_backtest(
        db, mandate,
        start_year=start_year,
        end_year=end_year,
        benchmark_weights_bps=benchmark_weights_bps,
        resolution=resolution,
        strategy_fee_bps=strategy_fee_bps,
        benchmark_fee_bps=benchmark_fee_bps,
        benchmark_sub_weights_bps=benchmark_sub_weights_bps,
        projection_gate=projection_gate,
        production_mode=annual_returns_release_required(),
        benchmark_reference=benchmark_reference,
        benchmark_note=benchmark_note,
        binding_reference=binding_reference,
        benchmark_side_fee=benchmark_side_fee,
    )
    # H-292 BT-04: derselbe Benchmark-Kontext wie JSON/App bestimmt, welcher
    # Benchmark-Pfad ins PDF geht (Sub-Asset-Mix hat Vorrang, wie in der App).
    bm_context = result.get("benchmark_context") or benchmark_context_from_result(result).to_payload()
    soll = result.get("soll") or {}
    rebal = (soll.get("rebalanced") if isinstance(soll, dict) else None) or {}
    soll_gross_view = (soll.get("gross") or {}) if isinstance(soll, dict) else {}
    soll_gross = soll_gross_view.get("rebalanced") if isinstance(soll_gross_view, dict) else None
    bm_key = bm_context.get("result_key")
    bm = (result.get(bm_key) if bm_key else None) or None
    bm_rebal = (bm.get("rebalanced") if isinstance(bm, dict) else None) or {}
    bm_gross_view = (bm.get("gross") or {}) if isinstance(bm, dict) else {}
    bm_gross = bm_gross_view.get("rebalanced") if isinstance(bm_gross_view, dict) else None
    bm_weights = (
        (bm.get("weights_bps") or bm_context.get("sub_weights_bps")) if isinstance(bm, dict) else None
    )
    return BacktestData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or "") or None,
        initial_value_rappen=int(result.get("initial_value_rappen", 0) or 0),
        value_basis=str(result.get("value_basis") or "amount"),
        soll_weights_bps=result.get("soll_weights_bps") or {},
        start_year=result.get("start_year"),
        end_year=result.get("end_year"),
        available_years=tuple(result.get("available_years") or []),
        soll_wealth_path_rappen=tuple(rebal.get("wealth_path_rappen") or []),
        soll_drawdown_path_bps=tuple(rebal.get("drawdown_path_bps") or []),
        soll_metrics=rebal.get("metrics") or {},
        benchmark_weights_bps=bm_weights,
        benchmark_wealth_path_rappen=tuple(bm_rebal.get("wealth_path_rappen") or []),
        benchmark_drawdown_path_bps=tuple(bm_rebal.get("drawdown_path_bps") or []),
        benchmark_metrics=bm_rebal.get("metrics") if bm_rebal else None,
        warnings=tuple(result.get("warnings") or []),
        # Bug-#8b: Fee-Felder + Brutto-Pfade durchreichen
        strategy_fee_bps=int(result.get("strategy_fee_bps") or 0),
        benchmark_fee_bps=int(result.get("benchmark_fee_bps") or 0),
        soll_gross_wealth_path_rappen=tuple((soll_gross or {}).get("wealth_path_rappen") or []),
        soll_gross_metrics=(soll_gross or {}).get("metrics") if soll_gross else None,
        benchmark_gross_wealth_path_rappen=tuple((bm_gross or {}).get("wealth_path_rappen") or []),
        benchmark_gross_metrics=(bm_gross or {}).get("metrics") if bm_gross else None,
        # MC-CONTEXT-001: Gate-Hinweis, wenn der Soll-Backtest ausgeblendet ist.
        projection_hidden_hint=(
            projection_gate.advisor_message
            if projection_gate is not None and projection_gate.is_hidden
            else None
        ),
        benchmark_context=bm_context,
        resolution_used=str(result.get("resolution_used") or "annual"),
        # H-292 BT-07: Grundlage der Pflichthinweise (Waehrung, Kostenbasis).
        return_currency=result.get("return_currency"),
        converted_currencies=tuple(
            (result.get("fx_conversion") or {}).get("converted_currencies") or ()
        ),
        fee_basis=result.get("fee_basis"),
        fee_components=tuple(result.get("fee_components") or ()),
        fee_source=result.get("fee_source"),
        fee_origin=dict(result.get("fee_origin") or {}) or None,  # C305-01
        fee_deduction=dict(result.get("fee_deduction") or {}) or None,  # C305-01 (MWST)
        benchmark_side_fee=result.get("benchmark_side_fee"),  # H-316
        comparison_equivalence=result.get("comparison_equivalence"),  # H-316
        return_basis_series=result.get("return_basis_series"),
        data_source_series=result.get("data_source_series"),
        daily_price_provenance=result.get("daily_price_provenance"),
        period_dates=dict(result.get("period_dates") or {}) or None,  # H-318a F-3
        metrics_reason=(result.get("metrics_status") or {}).get("message"),

        # H-292 BT-16: Fingerabdruck der Eingaben (Teil des Archiv-Hashes).
        input_evidence_hash=result.get("input_evidence_hash"),
        input_parameters_hash=result.get("input_parameters_hash"),
        method_version=(result.get("input_evidence") or {}).get("method_version"),
        blocked=dict(result["blocked"]) if isinstance(result.get("blocked"), dict) else None,
        annual_table=result.get("annual_table"),  # H-314 W4-2
        windows=result.get("windows"),
        relative_metrics=result.get("relative_metrics"),
        relative_comparison=result.get("comparison"),  # H-324 P1-2
        fee_schedule=result.get("fee_schedule"),  # H-324 P1-1 (b)
        fee_schedule_not_applied=result.get("fee_schedule_not_applied"),  # H-336 d
    )


@router.get(
    "/mandates/{mandate_id}/reports/backtest.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_backtest_pdf(
    mandate_id: str,
    start_year: int | None = None,
    end_year: int | None = None,
    benchmark_equities_bps: int | None = None,
    benchmark_bonds_bps: int | None = None,
    benchmark_real_estate_bps: int | None = None,
    benchmark_alternatives_bps: int | None = None,
    benchmark_liquidity_bps: int | None = None,
    resolution: str = "annual",
    # Bug-#8b (2026-06-08): Fee-Inputs (TER+Berater) in bps p.a.
    # Bei strategy_fee_bps>0 oder benchmark_fee_bps>0 rendert das PDF einen
    # 'Brutto vs. Netto'-Vergleichsblock fuer ehrlichen Strategie-vs-Index-
    # Vergleich (Index ist ohne Fees nicht investierbar).
    strategy_fee_bps: Annotated[int | None, Query(ge=0, le=500)] = None,  # H-316 N5
    benchmark_fee_bps: Annotated[int | None, Query(ge=0, le=500)] = None,
    benchmark_fee_vat_status: Literal["plus_vat", "incl_vat", "no_vat"] | None = None,  # H-316
    benchmark_fee_vat_rate_bps: Annotated[int | None, Query(ge=1, le=3000)] = None,
    benchmark_product_costs_bps: Annotated[int | None, Query(ge=0, le=500)] = None,
    # H-292 BT-04: Sub-Asset-Benchmark wie GET /backtest/strategy (App sendet
    # ihn; vorher still verworfen -> PDF ohne Benchmark).
    benchmark_sub_assets: str | None = None,

    request: Request = None,  # FastAPI injiziert ihn; Direktaufruf ohne Request = keine IP
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Strategie-Backtest-PDF: Wealth-Index + Drawdown + Kennzahlen.

    Optional Benchmark-Mix (Summe wird auf 10000 bps normalisiert).
    Bewusst nur Rebalanced-Pfad im PDF (Buy-and-Hold via Modal verfügbar).
    resolution=daily nutzt die tägliche EOD-Serie (mit Annual-Fallback).

    Bug-#8b: optionale strategy_fee_bps/benchmark_fee_bps zeigen einen
    Brutto-vs-Netto-Vergleich im PDF.
    """
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    require_backtest_customer_release()  # H-294: 409 BACKTEST_NOT_RELEASED
    _assert_client_pdf_kyc_review(db, mandate, current_user, None)
    _assert_client_pdf_fx_basis(db, mandate)  # CCX-P3-FX N-909-13
    ctx = _build_pdf_context(mandate, current_user, db, document="Backtest")
    ctx = _attach_provisional_notice(ctx, db, mandate)
    ctx = _mark_unpublished(ctx, db, mandate)
    bm_inputs = {
        "equities": benchmark_equities_bps,
        "bonds": benchmark_bonds_bps,
        "real_estate": benchmark_real_estate_bps,
        "alternatives": benchmark_alternatives_bps,
        "liquidity": benchmark_liquidity_bps,
    }
    benchmark = (
        {k: int(v) for k, v in bm_inputs.items() if v is not None}
        if any(v is not None for v in bm_inputs.values())
        else None
    )
    # MC-CONTEXT-001: derselbe fail-closed Gate-Entscheid wie Advisory-Report
    # und Backtest-API -- bei stale/blocked kein Soll-Backtest, nur Hinweis
    # plus (falls gewaehlt) die von der Soll-Allokation unabhaengige
    # Benchmark-Historie.
    from services.report_projection_gate import (
        resolve_current_allocation_projection_gate,
    )

    # H-314 W4-2: das Kunden-PDF rechnet immer im festen Standardfenster; ein
    # davon abweichendes freies Fenster wird unten mit 422 abgelehnt.
    data = _build_backtest_data(
        mandate, db,
        start_year=None, end_year=None,
        benchmark_weights_bps=benchmark,
        resolution=resolution,
        strategy_fee_bps=strategy_fee_bps,
        benchmark_fee_bps=benchmark_fee_bps,
        projection_gate=resolve_current_allocation_projection_gate(db, mandate),
        benchmark_sub_assets=benchmark_sub_assets,
        # H-292 BT-09 / D3: ohne Wahl die Hausmatrix-Referenz (wie App/JSON).
        benchmark_default=True,
        benchmark_side_fee=_benchmark_side_fee_query(
            benchmark_fee_bps, benchmark_fee_vat_status, benchmark_fee_vat_rate_bps, benchmark_product_costs_bps),
    )
    _assert_standard_backtest_window(data, start_year, end_year)
    # H-294 (D10): gleiche Fassung -> archivierte PDF-Bytes unveraendert
    # ausliefern (kein Neu-Rendern). Gleiche Parameter mit anderen Daten ->
    # Neuberechnung, gesondert gekennzeichnet; die alte Fassung bleibt.
    binding = None if data.projection_hidden_hint else _document_binding(db, mandate)
    previous = _latest_backtest_archive(db, mandate.id)
    replay = _backtest_replay_bytes(db, mandate, previous, _archive_content_hash(data, ctx), binding, ctx)
    if replay is not None:
        return _backtest_pdf_response(ctx, replay)
    data = _mark_backtest_recalculation(data, previous)
    pdf_bytes = ReportLabRenderer().render_backtest(ctx, data)
    # H-292 BT-16 / D10: das Backtest-PDF ist ein Kundendokument mit
    # Vergangenheitswerten -- finale Fassung wie die uebrigen Kunden-PDFs
    # archivieren (PDF-Bytes + Pruefsumme; Inhalts-Hash bindet den
    # Eingangs-Fingerabdruck). Mit sichtbarer Soll-Allokation an diese
    # gebunden (inkl. Frische-Pruefung des Beratungsentscheids); ist sie
    # ausgeblendet, zeigt das PDF nur den Hinweis bzw. die Benchmark-Historie
    # und wird ohne Allokationsbindung abgelegt.
    archive = _archive_final_unbound if data.projection_hidden_hint else _archive_final
    archive_kwargs = dict(
        mandate_id=mandate.id, document_type=BACKTEST_DOCUMENT_TYPE,
        title=BACKTEST_DOCUMENT_TITLE, pdf_bytes=pdf_bytes,
        content_hash=_archive_content_hash(data, ctx),
        current_user=current_user,
        ip_address=_extract_client_ip(request) if request is not None else None,
        content_json=_backtest_archive_manifest(data, previous),
    )
    if binding is not None:
        archive_kwargs["binding"] = binding
    archive(ctx, db, **archive_kwargs)
    return _backtest_pdf_response(ctx, pdf_bytes)


def _assert_standard_backtest_window(data, start_year: int | None, end_year: int | None) -> None:
    """H-314 W4-2 (Fenstersperre): ein vom Standardfenster abweichendes
    ``start_year``/``end_year`` ist im Kunden-PDF nicht zulaessig (422)."""
    if start_year is None and end_year is None:
        return
    win = (getattr(data, "windows", None) or {}).get("standard") or {}
    standard = (win["start_year"], win["end_year"]) if win.get("start_year") is not None else None
    window = "keine vollen Kalenderjahre"
    if standard:
        y0, y1 = int(standard[0]), int(standard[1])
        if (start_year is None or int(start_year) == y0) and (end_year is None or int(end_year) == y1):
            return
        window = f"{y0}–{y1}"
    raise DomainError(
        ReasonCode.BACKTEST_WINDOW_NOT_ALLOWED_CLIENT_PDF.value,
        BACKTEST_WINDOW_NOT_ALLOWED_TEXT.format(window=window),
        http_status=422,
        extra={"standard_window": list(standard) if standard else None},
    )


def _backtest_pdf_response(ctx: PDFContext, pdf_bytes: bytes) -> Response:
    # ROHER Name, bewusst: die Umschrift auf ASCII passiert an EINER
    # Stelle, in content_disposition(). Wuerde hier vorsanitisiert,
    # waere der filename*-Parameter wirkungslos und der exakte Name
    # fuer den Berater verloren (RFC 6266).
    safe_name = str(ctx.mandate_name or "mandat")[:40]
    filename = f"backtest_{safe_name}_{ctx.report_date.isoformat()}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": content_disposition(filename, disposition="inline")},
    )


BACKTEST_ARCHIVE_MANIFEST_KIND = "ares.backtest.archive.v1"


def _latest_backtest_archive(db: Session, mandate_id: str):
    """Juengste archivierte Backtest-Fassung (Typ + Titel), sonst None."""
    return (
        db.query(ContractDocument)
        .filter(
            ContractDocument.mandate_id == mandate_id,
            ContractDocument.document_type == BACKTEST_DOCUMENT_TYPE,
            ContractDocument.title == BACKTEST_DOCUMENT_TITLE,
            ContractDocument.deleted_at.is_(None),
        )
        .order_by(ContractDocument.version.desc())
        .first()
    )


def _manifest(doc) -> dict:
    try:
        manifest = json.loads(getattr(doc, "content_json", None) or "{}")
    except (TypeError, ValueError):
        return {}
    return manifest if isinstance(manifest, dict) and manifest.get("kind") == BACKTEST_ARCHIVE_MANIFEST_KIND else {}


def _backtest_replay_bytes(
    db: Session, mandate: Mandate, previous, content_hash: str, binding: dict | None, ctx: PDFContext,
) -> bytes | None:
    """H-294 (D10): archivierte Bytes derselben finalen Fassung (gleicher
    Inhalts-Hash, gleiche Allokationsbindung, Entscheid weiterhin aktuell),
    sonst None -- dann rendert und archiviert die Route wie bisher (inkl. Sperre)."""
    if previous is None or _ctx_mode(ctx) != "none" or not previous.pdf_base64:
        return None
    if previous.content_hash != content_hash:
        return None
    if getattr(previous, "bound_target_allocation_id", None) != (binding or {}).get("target_allocation_id"):
        return None
    target_allocation_id = (binding or {}).get("target_allocation_id")
    if target_allocation_id and decision_freshness_for_allocation(
        db, mandate=mandate, target_allocation_id=target_allocation_id,
    )[0] is not None:
        return None
    pdf_bytes = base64.b64decode(previous.pdf_base64)
    if hashlib.sha256(pdf_bytes).hexdigest() != previous.checksum_sha256:
        return None
    return pdf_bytes


def _mark_backtest_recalculation(data: BacktestData, previous) -> BacktestData:
    """Gleiche Parameter, andere Eingangsdaten -> Neuberechnung kennzeichnen."""
    manifest = _manifest(previous) if previous is not None else {}
    if (
        manifest
        and manifest.get("input_parameters_hash") == data.input_parameters_hash
        and manifest.get("input_evidence_hash") not in (None, data.input_evidence_hash)
    ):
        created = str(getattr(previous, "pdf_generated_at", "") or "")[:10]
        note = (
            f"Neuberechnung: Eingangsdaten gegenüber Fassung {previous.version}"
            f"{f' vom {created}' if created else ''} geändert. Die frühere Fassung "
            "bleibt unverändert archiviert."
        )
        return dataclasses.replace(data, recalculation_note=note)
    return data


def _backtest_archive_manifest(data: BacktestData, previous) -> str:
    """H-294 (D10): unveraenderliche Bindung der Fassung (Eingangsdaten inkl.
    FX, Gewichte, Kosten ueber den Eingangs-Hash; Methoden-/Vorlagenversion)."""
    return json.dumps({
        "kind": BACKTEST_ARCHIVE_MANIFEST_KIND,
        "input_evidence_hash": data.input_evidence_hash,
        "input_parameters_hash": data.input_parameters_hash,
        "method_version": data.method_version,
        "template_version": data.template_version,
        "soll_weights_bps": dict(data.soll_weights_bps or {}),
        "benchmark_weights_bps": dict(data.benchmark_weights_bps or {}) or None,
        "strategy_fee_bps": data.strategy_fee_bps,
        "benchmark_fee_bps": data.benchmark_fee_bps,
        # C305-01: Herkunft je Seite wie API, PDF und Fingerabdruck (v4).
        "fee_origin": dict(data.fee_origin or {}) or None,
        "fee_deduction": dict(data.fee_deduction or {}) or None,
        "recalculation_of": previous.id if data.recalculation_note and previous is not None else None,
    }, sort_keys=True)


@router.get(
    "/mandates/{mandate_id}/reports/advisory-report.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_advisory_report_pdf(
    mandate_id: str,
    request: Request = None,  # FastAPI injiziert ihn; Direktaufruf ohne Request = keine IP
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sprint U-P26 PR A: institutioneller Advisory-Report als A4-PDF.

    Konsumiert denselben Aggregator wie die React-Sub-App
    (`services.advisory_report.compute_advisory_report`), spiegelt also
    1:1 dieselben Daten. PR A liefert Cover + Disclaimer + Inhalts-
    verzeichnis + Page-Chrome; Sektionen 4-15 folgen in U-P26 PR B-F.
    """
    from services.recommendation_release_gate import (
        CHANNEL_ADVISORY_PDF,
        assert_recommendation_release_eligible,
    )

    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, None)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    # RISK-BUDGET-RELEASE-GATE (2026-10-21): kein client-ready PDF einer
    # Strategie, deren Risikobudget-Treue verletzt oder nicht belegt ist --
    # zentrales Gate, VOR dem Rendern.
    assert_recommendation_release_eligible(
        db, mandate, channel=CHANNEL_ADVISORY_PDF,
        audit=gate_block_audit(
            db, user=current_user, mandate=mandate,
            ip_address=_extract_client_ip(request) if request is not None else None,
            table_name="investment_preference_decisions", field_name="sustainability_floor_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # PORTFOLIO-DATA-001: Depot-Frische/Abgleich; wirkt nur mit aktiver Policy.
    from services.portfolio_data_release_gate import assert_portfolio_data_release_eligible

    assert_portfolio_data_release_eligible(db, mandate, action="pdf")
    _enforce_cma_currency_release(db, mandate)  # CMA-CURRENCY-GUARD-001
    unpublished = customer_document_watermark(db, mandate)
    decision = evaluate_channel_envelope(db, mandate)
    decision_ref = decision.footer_ref()
    if unpublished is None:
        # CCX P5: wie die uebrigen Entscheid-Dokumente (FX jetzt, Bindungen).
        if decision.applicable and not decision.ok:
            require_channel_envelope(db, mandate, channel=CHANNEL_PDF, user=current_user, decision=decision)
    # CCX-P4: nicht publizierte Strategie -> Entwurf (Vorrang vor "vorvertrag").
    watermark_mode = unpublished or ("vorvertrag" if kyc_release_is_draft(db, mandate) else "none")
    view_reason = None
    if _readonly_pdf_view(db, mandate, current_user, "Advisory-Report"):
        # ROL-b: Abruf durch "Lesend" -> Ansicht, ohne Pruefnummer (Vorrang);
        # N-939-05: der eigentliche Entwurfsgrund bleibt sichtbar.
        view_reason = watermark_mode if watermark_mode != "none" else None
        watermark_mode = READONLY_VIEW_MODE
    # N-925-05: jeder Entwurf nur mit IC-Vermerk, ohne Pruefnummer.
    decision_ref = _view_decision_ref(decision_ref, watermark_mode != "none")
    render_meta: dict = {}
    try:
        pdf_bytes = render_advisory_report_pdf(
            db, mandate, current_user,
            watermark_mode=watermark_mode,
            decision_ref=decision_ref,
            meta=render_meta,
            view_reason=view_reason,
        )
    except AdvisoryLogIntegrityFailed as exc:
        # KN9 / N-931-01: Protokolleintrag mit nicht passender Pruefsumme ->
        # kein Kunden-PDF (fail-closed); die Berater-Ansicht warnt beim Eintrag.
        raise _advisory_log_integrity_409(exc) from exc
    if pdf_bytes is None:
        # CERT-COST-PUBLICATION-001 (COST-PUBLICATION-GATE-001): degraded
        # cost-disclosure evidence blocks a client-ready export -- stable
        # reason code instead of a yellow PDF indistinguishable from a
        # certified one (spec Section 5.2).
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "COST_DISCLOSURE_DEGRADED",
                "message": (
                    "Advisory-Report kann nicht als client-ready PDF "
                    "exportiert werden: der Kostenausweis konnte nicht "
                    "vollständig berechnet werden (degraded evidence)."
                ),
            },
        )
    safe_mandate = str(mandate.mandate_number or "mandate")[:40]
    filename = f"beratungsbericht-{safe_mandate}.pdf"  # R-00d (CIO 24.12.): deutscher Dateiname
    mode = normalize_mode(render_meta.get("watermark_mode"))
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(filename, disposition="attachment"),
            # N-935-04: Entwurfskennung wie beim Kostenausweis.
            **({"X-Ares-Draft": _draft_header_value(mode)} if mode != "none" else {}),
        },
    )


@router.get(
    "/mandates/{mandate_id}/reports/cost-disclosure.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_cost_disclosure_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    neue_fassung: bool = False,
):
    """FIDLEG Art. 8/9 Ex-ante Kostenausweis als Standalone-PDF.

    Verwendet denselben Service wie der JSON-Endpoint
    /mandates/{id}/cost-disclosure/ex-ante (PR 1, Single-Source-of-Truth).
    Der DepotCheck-PDF enthaelt den Kostenausweis als Subsection — dieses
    PDF ist das eigenstaendige Dokument, das dem Kunden vor Auftrags-
    ausfuehrung ausgehaendigt werden kann.

    CERT-COST-PUBLICATION-001 (2026-10-09):
    - COST-PUBLICATION-GATE-001: ein pending Kostenausweis (keine Empfehlung
      vorhanden) war bisher trotzdem als normales HTTP-200-Kunden-PDF
      exportierbar, ununterscheidbar von einem zertifizierten Dokument.
      Dieser Alias liefert jetzt 409 mit stabilem Reason-Code, solange keine
      belastbare Kostenbasis existiert (spec Section 5.2).
    - COST-ARTIFACT-EVIDENCE-001: render-once/archive-once ueber das bereits
      bestehende services.document_archive (gleiches Muster wie
      Anlagestrategie/Risikoprofil/Portfolio/Protokoll weiter oben in dieser
      Datei) -- identische Fachdaten liefern dieselben archivierten Bytes
      statt bei jedem GET frisch zu rendern; Response-Header tragen die
      Dokument-/Snapshot-/Byte-Hash-Identitaet.
    """
    import base64

    from models.review import ContractDocument
    from services.cost_disclosure import build_cost_disclosure, fee_agreement_missing

    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    _assert_client_pdf_kyc_review(db, mandate, current_user, request)
    _assert_client_pdf_product_data(db, mandate, current_user, request=request)  # H-297b F1
    _assert_client_pdf_fx_basis(db, mandate)  # CCX-P3-FX N-909-13
    _assert_client_pdf_signoff(db, mandate)
    _assert_client_pdf_cma_hold(db, mandate)
    _assert_client_pdf_sustainability_floor(db, mandate, current_user, request)
    payload = build_cost_disclosure(db, mandate)
    if payload.get("evidence_status") == "blocked":
        # COST-SNAPSHOT-BINDING-001: ein vorhandener, aber ungueltiger
        # Kostennachweis (fremder Lauf, unbekannte Version, Hash-Bruch) ist
        # ein eigener, ausgewiesener Fehler -- nicht "noch keine Empfehlung"
        # und schon gar kein live neu gerechnetes Dokument.
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "COST_EVIDENCE_INVALID",
                "evidence_error": payload.get("evidence_error"),
                "source_run_id": payload.get("source_run_id"),
                "message": (
                    "Der eingefrorene Kostennachweis des freigegebenen "
                    "Empfehlungslaufs ist ungültig "
                    f"({payload.get('evidence_error')}). Der Kostenausweis "
                    "wird nicht erstellt -- Strategie neu berechnen und "
                    "finalisieren."
                ),
            },
        )
    if payload.get("data_pending"):
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "COST_DISCLOSURE_PENDING",
                "message": (
                    "Kostenausweis ist noch nicht client-ready: es liegt "
                    "noch keine Portfolioempfehlung mit belastbarer "
                    "Kostenbasis vor."
                ),
            },
        )
    ctx = _build_pdf_context(mandate, current_user, db, document="Kostenausweis")
    ctx = _attach_provisional_notice(ctx, db, mandate)
    ctx = _mark_unpublished(ctx, db, mandate)
    inducement = depot_bank_inducement_state(db, mandate)
    # N-927-06 (CTO-Entscheid 6): ohne gueltige Angabe zu Zuwendungen der
    # Depotbank ist der Kostenausweis ein Entwurf (Wasserzeichen, nie archiviert).
    if _depot_bank_inducement_missing(mandate, inducement):
        ctx = _with_draft_reason(ctx, "depotbank")
    # EXE-P (H-187): ohne Gebuehrenvereinbarung Entwurf (Wasserzeichen, nie archiviert).
    if fee_agreement_missing(payload):
        ctx = _mark_fee_draft(ctx)
    data = CostDisclosurePDFData(
        mandate_number=str(getattr(mandate, "mandate_number", "") or "") or None,
        advisory_wealth_rappen=int(payload.get("advisory_wealth_rappen") or 0),
        payload=payload,
        # H-179 R-1: nur eine gueltige, freigegebene Angabe wird gedruckt; ohne
        # sie sperren Finalisierung und Signatur (services/recommendation_release_gate.py).
        depot_bank_inducement_lines=_depot_bank_inducement_lines(inducement),
    )
    content_hash = _archive_content_hash(data, ctx)
    is_draft = _ctx_mode(ctx) != "none"
    # E2a (Negativfall 7): nur wiederverwenden, wenn das archivierte Dokument
    # an die AKTUELLE Nachhaltigkeitspraeferenz gebunden ist -- sonst bliebe
    # nach einer neuen Erfassung nur ein nicht mehr signierbares Dokument.
    # pk69h: dieselbe Regel und derselbe Kettenkopf wie archive_generated_pdf.
    binding = _document_binding(db, mandate) or {}
    existing = None if is_draft else _reusable_head_or_409(
        db, mandate_id=mandate.id, document_type="Kostenausweis", content_hash=content_hash, binding=binding)
    if existing is not None:
        # Render-once: identischer Fachinhalt -> dieselben archivierten
        # Bytes ausliefern statt erneut zu rendern (ReportLab bettet pro
        # Rendering einen wechselnden Font-Subset-Tag ein, siehe
        # services/document_archive.py-Docstring -- ein frischer Re-Render
        # wuerde trotz identischem Inhalt einen anderen Byte-Hash ergeben).
        doc = existing
        pdf_bytes = _verified_bytes_or_409(db, doc)
    else:
        # N-897-17: Render-once nie mit Entwurfs-Bytes (Entwuerfe werden nicht archiviert).
        pdf_bytes = ReportLabRenderer().render_cost_disclosure(ctx, data)
        doc = _archive_final(
            ctx, db, mandate_id=mandate.id, document_type="Kostenausweis",
            title="Kostenausweis ex-ante", pdf_bytes=pdf_bytes,
            content_hash=content_hash, current_user=current_user,
            ip_address=_extract_client_ip(request),
            binding=binding or None, new_version=neue_fassung,
        )
        if doc is not None:
            pdf_bytes = _verified_bytes_or_409(db, doc)  # Render-once: immer die Archivbytes
    safe_mandate = str(mandate.mandate_number or "mandate")[:40]
    filename = f"kostenausweis-{safe_mandate}.pdf"
    if doc is None:
        _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": content_disposition(filename),
                "X-Ares-Draft": _draft_header_value(ctx.watermark_mode),
            },
        )
    _assert_client_pdf_output_unchanged(db, mandate, current_user, request=request)  # H-297 (c)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(filename),
            # COST-ARTIFACT-EVIDENCE-001: nachweisbare Artefakt-Identitaet
            # -- welches konkrete Dokument (Version + Byte-Hash) der Kunde
            # tatsaechlich sah.
            "X-Cost-Disclosure-Document-Id": doc.id,
            "X-Cost-Disclosure-Document-Version": str(doc.version),
            "X-Cost-Disclosure-Byte-Sha256": doc.checksum_sha256 or "",
            "X-Cost-Disclosure-Content-Hash": doc.content_hash or "",
            "X-Cost-Disclosure-Snapshot-Id": str(payload.get("source_run_id") or ""),
        },
    )


# ============================================================================
# H8 C-2 (Compliance-Audit 2026-11-07): Kundeninformation nach Art. 8/9 FIDLEG
# ============================================================================

_KI_COUNTRY_NAMES = {"CH": "Schweiz", "LI": "Liechtenstein", "DE": "Deutschland", "AT": "Österreich"}


def _ki_money(rappen: int | None, currency: str) -> str:
    # RC-CH-1 Teil 2b (G7): gemeinsamer Formatter (Half-up, ganze Einheiten,
    # Apostroph); fehlender Betrag -> "—" statt 0.
    return format_amount_minor(rappen, currency)


def _ki_shown(display: dict | None, rappen: int | None, currency: str) -> str:
    if display and display.get("decimals") and rappen is not None:
        return format_amount_minor(rappen, currency, decimals=2)
    return _ki_money(rappen, currency)


def _ki_bps(bps: int | None) -> str:
    # RC-CH-1 Teil 2b (G7): wie Kostenausweis (format_bps_as_pct, 2 Stellen).
    return format_bps_as_pct(bps, decimals=2)


def _kundeninformation_provider_lines(profile: dict) -> tuple:
    def clean(name: str) -> str:
        return str(profile.get(name) or "").strip()

    country = clean("address_country").upper()
    lines: list[tuple[str, str]] = [
        ("Firma", clean("legal_name")),
        ("Adresse", ", ".join(part for part in (
            clean("address_street"),
            " ".join(p for p in (clean("address_postal_code"), clean("address_city")) if p),
            _KI_COUNTRY_NAMES.get(country, country),
        ) if part)),
    ]
    for name, label in (("contact_phone", "Telefon"), ("contact_email", "E-Mail"),
                        ("contact_website", "Website")):
        if clean(name):
            lines.append((label, clean(name)))
    lines.append(("Tätigkeitsfeld", clean("business_activity")))
    supervision = clean("supervision_type")
    lines.append(("Aufsichtsstatus", SUPERVISION_LABELS.get(supervision, supervision)))
    for name, label in (("supervisory_authority", "Aufsichtsbehörde"),
                        ("supervisory_organisation", "Aufsichtsorganisation"),
                        ("license_reference", "Bewilligung / Register")):
        if clean(name):
            lines.append((label, clean(name)))
    return tuple(lines)


def _kundeninformation_cost_parts(db: Session, mandate: Mandate, profile: dict) -> tuple[tuple, str, tuple, bool]:
    # G7-Grundregel: Mandatswaehrung (mandates.base_currency NOT NULL), kein fester CHF-Ersatz.
    currency = str(mandate.base_currency).upper()
    cost_lines: list[tuple[str, str]] = []
    note = (
        "Die Kosten der Dienstleistung und der Finanzinstrumente werden Ihnen vor "
        "Erbringung der Dienstleistung im Ex-ante-Kostenausweis ausgewiesen."
    )
    try:
        payload = build_cost_disclosure(db, mandate)
    except Exception as exc:  # noqa: BLE001 -- Kundeninformation darf nicht crashen
        logger.warning("Kundeninformation: Kostenausweis nicht verfuegbar: %s", exc)
        payload = {"data_pending": True}
    # H-318b: Zeilen und Total aus der gemeinsamen Anzeigeverteilung (Summe geht auf).
    display = cost_display_amounts(payload)
    if not payload.get("data_pending") and payload.get("evidence_status") != "blocked":
        for index, item in enumerate(payload.get("cost_items") or []):
            if not item.get("included_in_total", True):
                continue
            cost_lines.append((
                f"{item.get('label') or 'Kosten'} ({item.get('frequency') or ''})".strip(),
                f"{_ki_bps(item.get('rate_bps'))} · "
                f"{_ki_shown(display, display['items'][index] if display else item.get('amount_rappen'), currency)}",
            ))
    fee_missing = fee_agreement_missing(payload) and payload.get("evidence_status") != "blocked"
    if fee_missing:
        # N-935-03: ohne Gebuehrenvereinbarung kein Total (es waere zu tief);
        # das Dokument ist ein Entwurf (Router: Wasserzeichen, nie archiviert).
        cost_lines.append(("Dienstleistungsgebühr", "nicht vereinbart"))
        note = FEE_NOT_AGREED_NOTE + " Massgebend ist der Kostenausweis."
    elif not payload.get("data_pending") and payload.get("evidence_status") != "blocked":
        totals = payload.get("totals") or {}
        cost_lines.append((
            "Total erstes Jahr",
            f"{_ki_bps(totals.get('first_year_bps'))} · "
            f"{_ki_shown(display, display['first_year_rappen'] if display else totals.get('first_year_rappen'),
                         currency)}",
        ))
        note = (
            "Stand des aktuellen Ex-ante-Kostenausweises "
            f"({swiss_date_text(str(payload.get('as_of') or '')[:10]) or 'ohne Datum'}"
            + ("; vorläufig, Empfehlung noch nicht freigegeben" if payload.get("source_run_status") != "Final" else "")
            + "). Massgebend ist der Kostenausweis."
        )
        if display and display.get("hinweis"):
            note += " " + display["hinweis"]  # H-318b P2-7: Verteilung auf ganze Einheiten erklaert
    retro: list[str] = []
    # N-890-04: Grundsatz der Firma (tenants.default_retrocession_reimbursement).
    if int(profile.get("tenant_default_retrocession_reimbursement") or 0):
        retro.append(
            "Entschädigungen Dritter (z. B. Retrozessionen): Grundsatz der Firma ist "
            "die Weitergabe an Sie (Art. 26 FIDLEG)."
        )
    else:
        retro.append(
            "Entschädigungen Dritter (z. B. Retrozessionen) werden an Sie weitergegeben, "
            "ausser Sie verzichten nach Information über Art und Umfang ausdrücklich "
            "darauf (Art. 26 FIDLEG)."
        )
    summary = payload.get("product_retrocessions") if isinstance(payload, dict) else None
    if isinstance(summary, dict):
        present = int(summary.get("present_count") or 0)
        unknown = int(summary.get("unknown_count") or 0)
        retro.append(
            f"Empfohlene Produkte mit Retrozession: {present}; ohne erfassten Satz: {unknown}. "
            "Sätze und Beträge je Produkt stehen im Kostenausweis."
        )
    return tuple(cost_lines), note, tuple(retro), fee_missing


# N-890-11: Klartext fuer Mandate.investment_universe [Compliance gegenlesen].
_KI_UNIVERSE_LABELS = {
    "Standard": "Standardauswahl des Finanzdienstleisters",
    "Alternativ": "breitere Auswahl aus dem Marktdurchschnitt",
}


def _kundeninformation_ties_and_offer(db: Session, mandate: Mandate, tenant_id: str | None) -> tuple[tuple, tuple]:
    ties: list[str] = []
    conflicts = db.query(ConflictOfInterestDisclosure).filter(
        ConflictOfInterestDisclosure.mandate_id == mandate.id,
        ConflictOfInterestDisclosure.deleted_at.is_(None),
    ).order_by(ConflictOfInterestDisclosure.created_at).all()
    for row in conflicts:
        provider = f" ({row.inducement_provider})" if row.inducement_provider else ""
        # L2c (H-192): versiegelte Beschreibung geoeffnet; veraendert sperrt
        # das Kunden-PDF (409 vor der Archivierung).
        texts = conflict_text_view(db, row, client_id=getattr(mandate, "client_id", None))
        if texts["text_state"] == PROTOCOL_TEXT_TAMPERED:
            raise AdvisoryLogIntegrityFailed(
                str(row.id), document="Kundeninformation", entry_kind="conflict_disclosure",
                message=(
                    "Kundeninformation kann nicht als Kunden-PDF erzeugt werden: Die Prüfsumme "
                    "der Beschreibung eines Interessenkonflikts passt nicht zu ihrem Inhalt. Der "
                    "Eintrag wurde nach dem Speichern verändert oder ist beschädigt. Bitte die "
                    "Datenbank prüfen lassen (Sicherung) und den Eintrag neu erfassen."
                ),
            )
        ties.append(f"{row.conflict_type}{provider}: {texts['description']}")
    products = db.query(Product).filter(
        Product.deleted_at.is_(None), Product.is_active == 1,
        or_(Product.tenant_id.is_(None), Product.tenant_id == tenant_id),
    ).all()
    house = [p for p in products if int(p.is_house_product or 0) == 1]
    house_unknown = sum(1 for p in products if p.is_house_product is None)
    if house:
        ties.append(
            f"Das Produktuniversum enthält {len(house)} eigene Produkte des "
            "Finanzdienstleisters bzw. ihm nahestehender Gesellschaften."
        )
    if not ties:
        ties.append("Für dieses Mandat sind keine wirtschaftlichen Bindungen an Dritte erfasst.")
    # N-890-11: keine "0 Produkte"-Aussage und kein interner Rohwert.
    if products:
        offer = [
            "Berücksichtigt werden Finanzinstrumente aus dem Produktuniversum des "
            f"Finanzdienstleisters ({len(products)} Produkte, davon {len(house)} eigene"
            + (f", {house_unknown} ohne Angabe zur Herkunft" if house_unknown else "")
            + ")."
        ]
    else:
        offer = [
            "Berücksichtigt werden Finanzinstrumente aus dem Produktuniversum, das der "
            "Finanzdienstleister für seine Empfehlungen festlegt."
        ]
    universe_label = _KI_UNIVERSE_LABELS.get(str(getattr(mandate, "investment_universe", "") or ""))
    if universe_label:
        offer.append(f"Für dieses Mandat gilt die {universe_label}.")
    return tuple(ties), tuple(offer)


def _build_kundeninformation_data(db: Session, mandate: Mandate, profile: dict) -> KundeninformationData:
    tenant_id = mandate_tenant_id(db, mandate)
    cost_lines, cost_note, retro_lines, fee_missing = _kundeninformation_cost_parts(db, mandate, profile)
    ties, offer = _kundeninformation_ties_and_offer(db, mandate, tenant_id)
    return KundeninformationData(
        template_version=CLIENT_INFORMATION_TEMPLATE_VERSION,
        legal_profile_revision=int(profile.get("revision") or 0),
        legal_profile_hash=legal_profile_hash(profile),
        provider_lines=_kundeninformation_provider_lines(profile),
        ombudsman_name=str(profile.get("ombudsman_name") or "").strip(),
        ombudsman_address=str(profile.get("ombudsman_address") or "").strip(),
        mandate_number=str(getattr(mandate, "mandate_number", "") or "") or None,
        mandate_type=str(getattr(mandate, "mandate_type", "") or ""),
        cost_lines=cost_lines,
        cost_note=cost_note,
        retrocession_lines=retro_lines,
        economic_ties=ties,
        market_offer_lines=offer,
        depot_bank=getattr(mandate, "depot_bank", None),
        fee_agreement_missing=fee_missing,
    )


@router.get(
    "/mandates/{mandate_id}/reports/kundeninformation.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def get_kundeninformation_pdf(
    mandate_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    neue_fassung: bool = False,
):
    """Kundeninformation nach Art. 8/9 FIDLEG als PDF (vor Vertragsabschluss
    zu uebergeben). Fail-closed: ohne vollstaendige rechtliche Angaben der
    Firma (Firma, Adresse, Aufsichtsstatus, Ombudsstelle, Kontakt) wird kein
    Dokument erstellt (409 mit Liste der fehlenden Angaben). Render-once/
    archive-once; die archivierte Fassung traegt Vorlagenversion und Revision/
    Hash der rechtlichen Angaben (Grundlage des Abgabenachweises)."""
    mandate = get_mandate_for_user_or_404(mandate_id, db, current_user)
    tenant_id = mandate_tenant_id(db, mandate)
    profile = load_tenant_legal_profile(db, tenant_id)
    missing = legal_profile_missing_fields(profile)
    if missing:
        raise HTTPException(status_code=409, detail={
            "reason_code": CLIENT_INFORMATION_TENANT_DATA_MISSING,
            "message": (
                "Die Kundeninformation kann nicht erstellt werden: Pflichtangaben der "
                "Firma fehlen. Ein Firmen-Admin ergänzt sie unter Administration > "
                "Rechtliche Angaben."
            ),
            "missing_fields": missing,
        })
    if str(profile.get("address_country") or "").strip().upper() not in CLIENT_INFORMATION_SEAT_REGIMES:
        raise HTTPException(status_code=409, detail={
            "reason_code": CLIENT_INFORMATION_REGIME_UNSUPPORTED,
            "message": "Für den Sitz der Firma bildet Ares keine Kundeninformation ab (nur Schweiz/FIDLEG).",
        })
    # H-179 D-1/R-1: Abschnitt Datenbearbeitung (Art. 19 DSG) und Zuwendungen
    # der Depotbank nur aus freigegebenen Angaben der Firma -- sonst kein
    # Dokument (409, typisiert), nie ein erfundener Text.
    privacy = privacy_section_state(db, tenant_id)
    if privacy["missing"]:
        raise HTTPException(status_code=409, detail={
            "reason_code": "CLIENT_INFORMATION_PRIVACY_MISSING",
            "message": (
                "Die Kundeninformation kann nicht erstellt werden: der Abschnitt "
                "Datenbearbeitung (Art. 19 DSG) ist nicht vollständig freigegeben. Ein "
                "Firmen-Admin erfasst ihn unter Administration > Compliance > "
                "Vertragsschicht; eine zweite Person gibt ihn frei."
            ),
            "missing_sections": privacy["missing"],
        })
    inducement = depot_bank_inducement_state(db, mandate)
    if _depot_bank_inducement_missing(mandate, inducement):
        raise HTTPException(status_code=409, detail={
            "reason_code": (
                "DEPOT_BANK_INDUCEMENT_EXPIRED" if inducement["status"] in ("expired", "not_yet_valid")
                else "DEPOT_BANK_INDUCEMENT_MISSING"
            ),
            "message": (
                "Die Kundeninformation kann nicht erstellt werden: zu Zuwendungen der "
                "Depotbank liegt keine gültige, freigegebene Angabe der Firma vor"
                + ("" if inducement["depot_bank"] else " (im Mandat ist keine Depotbank erfasst)")
                + "."
            ),
            "depot_bank": inducement["depot_bank"],
        })
    # CCX-P3-FX (N-909-13): die Kundeninformation druckt die Kostenzeilen des
    # Ex-ante-Kostenausweises (Betraege des Laufs) -> dieselbe Druckpruefung.
    _assert_client_pdf_fx_basis(db, mandate)
    # N-890-07: eigene Fusszeile der Kundeninformation (H7-Footer je
    # Dokument-/Mandatstyp), nicht "Dokumentation der Anlageberatung".
    ctx = dataclasses.replace(
        _build_pdf_context(mandate, current_user, db, draft_check=False, allocation_free=True, document="Kundeninformation"),
        mandate_type=CLIENT_INFORMATION_DOCUMENT_TYPE,
    )
    try:
        base_data = _build_kundeninformation_data(db, mandate, profile)
    except AdvisoryLogIntegrityFailed as exc:
        raise _advisory_log_integrity_409(exc) from exc
    data = dataclasses.replace(
        base_data,
        privacy_lines=privacy["lines"],
        depot_bank_inducement_lines=_depot_bank_inducement_lines(inducement),
    )
    if data.fee_agreement_missing:
        # N-935-03: ohne Gebuehrenvereinbarung Entwurf -- Wasserzeichen, nie archiviert.
        ctx = _mark_fee_draft(ctx)
    if _ctx_mode(ctx) != "none":
        # ROL-b: auch eine Ansicht ("Lesend") wird frisch gerendert und nie
        # archiviert -- keine Wiedergabe der Archivfassung ohne Kennzeichnung.
        safe_mandate = str(mandate.mandate_number or "mandat")[:40]
        return Response(
            content=ReportLabRenderer().render_vertrag(ctx, data),
            media_type="application/pdf",
            headers={"Content-Disposition": content_disposition(f"kundeninformation-{safe_mandate}.pdf"),
                     **_draft_headers(ctx)},
        )
    # N-925R-02: Fussformat ist Teil des Archivschluessels -- Fassungen mit dem
    # frueheren Entscheid-Fuss (alte Pruefnummer) werden nicht wiedergegeben.
    content_hash = hashlib.sha256(
        f"{content_hash_for(data)}|footer:allocation_free/1".encode("utf-8")).hexdigest()
    # pk69h: dieselbe Regel und derselbe Kettenkopf wie archive_generated_pdf.
    existing = _reusable_head_or_409(
        db, mandate_id=mandate.id, document_type=CLIENT_INFORMATION_DOCUMENT_TYPE, content_hash=content_hash)
    if existing is not None:
        doc = existing
        pdf_bytes = _verified_bytes_or_409(db, doc)
    else:
        pdf_bytes = ReportLabRenderer().render_vertrag(ctx, data)
        doc = _archive_or_409(
            db, mandate_id=mandate.id, document_type=CLIENT_INFORMATION_DOCUMENT_TYPE, new_version=neue_fassung,
            title="Kundeninformation (Art. 8/9 FIDLEG)", pdf_bytes=pdf_bytes,
            content_hash=content_hash, current_user=current_user,
            ip_address=_extract_client_ip(request),
            content_json=json.dumps({
                "template_version": data.template_version,
                "legal_profile_revision": data.legal_profile_revision,
                "legal_profile_hash": data.legal_profile_hash,
                "tenant_id": tenant_id,
                "retrocession_policy": profile.get("tenant_default_retrocession_reimbursement"),
                "privacy_section_hash": privacy["hash"],
                "depot_bank_inducement": inducement["binding"],
            }, sort_keys=True),
        )
        pdf_bytes = _verified_bytes_or_409(db, doc)  # Render-once: immer die Archivbytes
    safe_mandate = str(mandate.mandate_number or "mandat")[:40]
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(f"kundeninformation-{safe_mandate}.pdf"),
            "X-Client-Information-Document-Id": doc.id,
            "X-Client-Information-Document-Version": str(doc.version),
            "X-Client-Information-Byte-Sha256": doc.checksum_sha256 or "",
            "X-Client-Information-Template-Version": data.template_version,
            "X-Client-Information-Legal-Profile-Revision": str(data.legal_profile_revision),
        },
    )
