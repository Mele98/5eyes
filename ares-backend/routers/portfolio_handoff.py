"""Weiterleitung ans Asset Management (User-Direktive, 2026-08-08).

Ares berechnet nur die Zielallokation/Handelsliste -- die tatsaechliche
Ausfuehrung (Kauf/Verkauf in den echten Kundendepots) liegt bei der
Depotbank/dem internen Asset Management. Diese Router-Datei liefert den
formalen, auditierbaren Nachweis der Uebergabe: ein unveraenderlicher
Snapshot der zum Erstellungszeitpunkt serverseitig berechneten Trades (siehe
services/portfolio_handoff.py) plus Status-Lebenszyklus (Vorbereitet ->
Ausgefuehrt/Storniert; ohne Transportadapter wird kein Versand behauptet). Siehe models/portfolio_handoff.py fuer die
Rechenschaftsablegungs-Begruendung (Auftragsrecht, Art. 400 OR).
"""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from core.db_integrity import raise_if_check_violation
from sqlalchemy.orm import Session

from database import get_db, new_uuid
from models.mandates import Mandate
from models.portfolio_handoff import (
    HANDOFF_OPEN_STATUSES,
    HANDOFF_STATUS_CANCELLED,
    HANDOFF_STATUS_EXECUTED,
    HANDOFF_STATUS_PREPARED,
    EXECUTION_EVIDENCE_MANUAL_ATTESTATION,
    PortfolioHandoff,
)
from models.review import RecommendationRun
from models.users import User
# CCX-P4: direkt aus services.auth (derselbe Helfer, den routers.auth nur
# weiterreicht) -- Router importieren keine Router.
from services.auth import extract_client_ip as _extract_client_ip
# CCX-P4: nur eine publizierte, frische Soll-Allokation geht in den Handoff.
from services.allocation_publication_gate import require_published_allocation
from services.data_classification import enforce_data_classification
from schemas.portfolio_handoff import (
    PortfolioHandoffCancel,
    PortfolioHandoffCreate,
    PortfolioHandoffMarkExecuted,
    PortfolioHandoffPreviewResponse,
    PortfolioHandoffResponse,
)
from services.audit import gate_block_audit, log, release_block_audit
from core.reason_codes import ReasonCode
from services.allocation_publication_gate import (
    CHANNEL_HANDOFF as P5_CHANNEL_HANDOFF,
    record_channel_publication,
    require_channel_envelope,
)
from services.auth import get_current_user, get_mandate_for_user_or_404, require_advisor, set_tenant_context
from services.portfolio_handoff import (
    HandoffReserveBasisError,
    HoldingsValuationIncompleteError,
    NoTradeListAvailableError,
    handoff_business_key_hash,
    snapshot_handoff,
    snapshot_json_and_sha256,
)
from services.recommendation_release_gate import (
    CHANNEL_HANDOFF,
    assert_client_onboarding_release_eligible,
    assert_contract_layer_release_eligible,
    assert_preference_release_ready,
    assert_recommendation_release_eligible,
    assert_retrocession_release_eligible,
    assert_risk_signoff_release_eligible,
)

router = APIRouter(tags=["Weiterleitung Asset Management"])
logger = logging.getLogger(__name__)

# Nur ein offener Handoff ("Vorbereitet", Altbestand "Gesendet") darf in
# einen Endzustand wechseln -- weder ein bereits ausgefuehrter noch ein
# stornierter Handoff ist danach nochmals aenderbar (Audit-Integritaet: der
# Endzustand ist final). HANDOFF-DELIVERY-001: ein lokaler Insert behauptet
# keinen Versand (kein Transportadapter, keine Empfangsquittung).


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _get_mandate_or_404(mandate_id: str, db: Session, current_user: User) -> Mandate:
    return get_mandate_for_user_or_404(mandate_id, db, current_user)


def _get_recommendation_run_or_404(mandate_id: str, run_id: str, db: Session, current_user: User) -> RecommendationRun:
    _get_mandate_or_404(mandate_id, db, current_user)
    run = db.query(RecommendationRun).filter(
        RecommendationRun.id == run_id,
        RecommendationRun.mandate_id == mandate_id,
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Empfehlung nicht gefunden")
    return run


def _get_handoff_or_404(mandate_id: str, handoff_id: str, db: Session, current_user: User) -> PortfolioHandoff:
    _get_mandate_or_404(mandate_id, db, current_user)
    handoff = db.query(PortfolioHandoff).filter(
        PortfolioHandoff.id == handoff_id,
        PortfolioHandoff.mandate_id == mandate_id,
    ).first()
    if not handoff:
        raise HTTPException(status_code=404, detail="Weiterleitung nicht gefunden")
    return handoff


def _assert_run_is_published(db: Session, mandate: Mandate, run: RecommendationRun, user: User,
                             ip_address: str | None):
    """CCX-P4: Handoff nur fuer die gueltig publizierte Soll-Allokation und
    einen Lauf genau dieser Allokation (sonst CCX_ALLOCATION_NOT_PUBLISHABLE)."""
    state = require_published_allocation(
        db, mandate, channel=CHANNEL_HANDOFF, user=user, ip_address=ip_address,
    )
    if str(getattr(run, "target_allocation_id", "") or "") != str(state.target_allocation_id or ""):
        raise HTTPException(status_code=409, detail={
            "reason_code": "CCX_ALLOCATION_NOT_PUBLISHABLE",
            "message": "Diese Empfehlung gehört nicht zur publizierten Soll-Allokation.",
            "channel": CHANNEL_HANDOFF,
        })
    # CCX P5 (Vertrag §8): Handoff nur aus dem auslieferbaren Envelope -- FX
    # jetzt frisch, Parametersatz und Zielkennzahl gebunden; sonst 409
    # (CCX_HANDOFF_ENVELOPE_OUTDATED bzw. FX-Code) mit Ursache.
    return require_channel_envelope(
        db, mandate, channel=P5_CHANNEL_HANDOFF, user=user, ip_address=ip_address,
        outdated_code=ReasonCode.CCX_HANDOFF_ENVELOPE_OUTDATED,
    )


def _atomically_close_handoff_or_409(
    db: Session, handoff_id: str, mandate_id: str, *, updates: dict,
) -> None:
    """REC-005 (Codex-Audit 2026-08-25): mark-executed/cancel lasen den
    Endzustand bisher per Plain-SELECT und pruefen ihn erst danach in
    Python -- zwei nahezu gleichzeitige Aufrufe (Doppelklick, zwei Tabs)
    konnten beide denselben OFFENEN Zustand lesen, bevor eine der beiden
    Transaktionen committet, und beide Endzustaende schreiben ("Last write
    wins" statt der erwarteten 409-Ablehnung).

    with_for_update() haette hier NICHT geholfen: SQLite (der aktuelle
    Produktivpfad, Electron-Desktop) ignoriert FOR UPDATE stillschweigend
    (SQLAlchemy-Dialekt unterstuetzt die Klausel gar nicht). Stattdessen ein
    atomares bedingtes UPDATE (WHERE id=... AND status=OPEN_STATUS) -- die
    Bedingung wird von der DB selbst als Teil EINES Statements ausgewertet,
    unabhaengig vom Backend. Matcht die WHERE-Klausel 0 Zeilen, hat eine
    andere Transaktion den Zustand bereits geaendert -> 409, konsistent mit
    dem vorherigen Verhalten bei explizit falschem Vorzustand.
    """
    result = db.query(PortfolioHandoff).filter(
        PortfolioHandoff.id == handoff_id,
        PortfolioHandoff.mandate_id == mandate_id,
        PortfolioHandoff.status.in_(HANDOFF_OPEN_STATUSES),
    # synchronize_session='fetch' (statt False): identifiziert die
    # betroffene(n) Zeile(n) und aktualisiert bereits in dieser Session
    # geladene ORM-Objekte -- sonst haette ein vorheriges _get_handoff_or_404()
    # (siehe Aufrufer) weiterhin den veralteten Status im Speicher, auch nach
    # dem Bulk-UPDATE.
    ).update(updates, synchronize_session="fetch")
    if result == 0:
        # Mandats-/Existenz-Pruefung ist bereits durch den Aufrufer erfolgt
        # (dieser wird nach einer erfolgreichen _get_handoff_or_404() weiter
        # oben aufgerufen) -- hier nur noch der aktuelle Status fuer die
        # Fehlermeldung, kein current_user noetig.
        current_status = db.query(PortfolioHandoff.status).filter(
            PortfolioHandoff.id == handoff_id,
        ).scalar()
        raise HTTPException(
            status_code=409,
            detail=f"Weiterleitung ist bereits im Endzustand '{current_status}'.",
        )


@router.get(
    "/mandates/{mandate_id}/portfolio-handoffs",
    response_model=list[PortfolioHandoffResponse],
)
def list_portfolio_handoffs(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _get_mandate_or_404(mandate_id, db, current_user)
    return db.query(PortfolioHandoff).filter(
        PortfolioHandoff.mandate_id == mandate_id,
    ).order_by(PortfolioHandoff.created_at.desc()).all()


@router.get(
    "/mandates/{mandate_id}/recommendations/{run_id}/portfolio-handoff-preview",
    response_model=PortfolioHandoffPreviewResponse,
)
def preview_portfolio_handoff(
    mandate_id: str,
    run_id: str,
    confirm_no_existing_holdings: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """HANDOFF-PREVIEW-PARITY-001: Handelsliste read-only aus derselben
    Funktion wie die Weiterleitung (kein Persistieren, kein Audit-Eintrag).
    Ablehnungen kommen als 409 mit ``reason_code``, damit die Anzeige den
    Grund (z.B. fehlende Neugeld-Bestaetigung) ausweisen kann."""
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    # CCX-P4: auch die Vorschau zeigt nur die Handelsliste einer publizierten,
    # frischen Soll-Allokation (Reason-Code statt Entwurfsliste).
    _assert_run_is_published(db, mandate, run, current_user, None)
    saldo: dict = {}
    try:
        trades, total_value_rappen, holdings_basis = snapshot_handoff(
            db, mandate, run, current_user.id,
            confirm_no_existing_holdings=confirm_no_existing_holdings, saldo_out=saldo,
        )
    except NoTradeListAvailableError as exc:
        raise HTTPException(status_code=409, detail={"reason_code": "NO_TRADES", "message": str(exc)}) from exc
    except HoldingsValuationIncompleteError as exc:
        raise HTTPException(status_code=409, detail={"reason_code": exc.reason_code, "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"reason_code": "RECOMMENDATION_UNAVAILABLE", "message": str(exc)}) from exc
    _snapshot_json, snapshot_sha256 = snapshot_json_and_sha256(trades)
    return PortfolioHandoffPreviewResponse(
        saldo=saldo or None,
        recommendation_run_id=run.id,
        holdings_basis=holdings_basis,
        confirm_no_existing_holdings=confirm_no_existing_holdings,
        live_total_value_rappen=total_value_rappen,
        position_count=len(trades),
        snapshot_sha256=snapshot_sha256,
        trades=trades,
    )


@router.post(
    "/mandates/{mandate_id}/recommendations/{run_id}/portfolio-handoffs",
    response_model=PortfolioHandoffResponse,
    status_code=201,
)
def create_portfolio_handoff(
    mandate_id: str,
    run_id: str,
    body: PortfolioHandoffCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    enforce_data_classification(body.data_classification)
    mandate = _get_mandate_or_404(mandate_id, db, current_user)
    # mandate_type ist die Compliance-Untergrenze (identisches Prinzip wie
    # ares.html::_reviewIsDiscretionaryMandate() und
    # services/advisory_report.py::_erkenntnisse_is_discretionary_mandate) --
    # nur Vermoegensverwaltung hat Ausfuehrungsbefugnis gegenueber der
    # Depotstelle. Reine Anlageberatung darf keine Weiterleitung erzeugen,
    # auch nicht per direktem API-Aufruf ausserhalb der UI (die den Button
    # bereits versteckt, aber Server-Enforcement ist die eigentliche Grenze).
    if mandate.mandate_type != "Vermögensverwaltung":
        raise HTTPException(
            status_code=403,
            detail=(
                "Weiterleitung an die Ausführungsstelle ist nur für "
                "Vermögensverwaltungsmandate vorgesehen (keine Ausführungs-"
                "befugnis bei Anlageberatung/Finanzplanung/Reporting only)."
            ),
        )
    run = _get_recommendation_run_or_404(mandate_id, run_id, db, current_user)
    # SIGN-ELIGIBILITY-001: nur eine finalisierte Empfehlung darf zur
    # Ausfuehrung weitergeleitet werden (Draft/Superseded/Rejected nie).
    if run.result_status != "Final":
        raise HTTPException(
            status_code=409,
            detail=(
                "Die Handelsliste kann nicht weitergeleitet werden: die Empfehlung "
                f"ist nicht finalisiert (Status '{run.result_status}'). Bitte zuerst "
                "die Empfehlung finalisieren."
            ),
        )
    # CIO-Entscheid 2026-10-24: keine Weiterleitung, solange die
    # Risikoprofil-Signatur nicht mehr zum gespeicherten Profil passt.
    assert_risk_signoff_release_eligible(db, mandate, channel=CHANNEL_HANDOFF)
    # RISK-BUDGET-RELEASE-GATE (2026-10-21): keine Weiterleitung zur
    # Ausfuehrung, wenn die verankerte Allokation des Runs ihr Risikobudget
    # verletzt oder der Nachweis fehlt -- zentrales Gate, VOR Snapshot und
    # Persistierung.
    assert_recommendation_release_eligible(
        db, mandate, channel=CHANNEL_HANDOFF, run=run,
        audit=gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=_extract_client_ip(request),
            table_name="investment_preference_decisions", field_name="sustainability_floor_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # E2a (Negativfall 4/6): veraltete/nicht lesbare Nachhaltigkeitspraeferenz
    # sperrt die Weiterleitung (mit Audit-Eintrag).
    assert_preference_release_ready(
        db, mandate, channel=CHANNEL_HANDOFF,
        audit=gate_block_audit(
            db, user=current_user, mandate=mandate, ip_address=_extract_client_ip(request),
            table_name="investment_preference_decisions", field_name="sustainability_preference_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # H7 N-884-04: auch ein bereits finaler Lauf ohne geklaerte Retrozession
    # wird nicht weitergeleitet (fail-closed, Sperre im Audit-Log).
    assert_retrocession_release_eligible(
        db, mandate, channel=CHANNEL_HANDOFF, run=run,
        on_block=release_block_audit(
                db, user=current_user, ip_address=_extract_client_ip(request),
                mandate_id=mandate.id, field_name="handoff_blocked",
                set_tenant_context=set_tenant_context,
            ),
    )
    # H8 N-890-12: auch Laeufe, die VOR dem Kundeninformations-/KYC-Gate final
    # wurden, gehen erst nach erfuellter Pruefung an das Asset Management.
    assert_client_onboarding_release_eligible(
        db, mandate, channel=CHANNEL_HANDOFF,
        on_block=release_block_audit(
            db, user=current_user, ip_address=_extract_client_ip(request),
            mandate_id=mandate.id, field_name="handoff_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # H-179 N-927-03: auch vor H-179 finale Laeufe gehen erst mit freigegebener
    # Vertragsschicht (Vertragsvorlage, DSG-Abschnitt, Depotbank-Angabe, W033)
    # an das Asset Management -- wie Finalisierung und Signatur (ohne P-1, das
    # nur bei der Finalisierung greift).
    assert_contract_layer_release_eligible(
        db, mandate, channel=CHANNEL_HANDOFF,
        on_block=release_block_audit(
            db, user=current_user, ip_address=_extract_client_ip(request),
            mandate_id=mandate.id, field_name="handoff_blocked",
            set_tenant_context=set_tenant_context,
        ),
    )
    # CCX-P4: nur die publizierte, frische Soll-Allokation (Approval-Binding,
    # Envelope SEALED+FRESH) und genau ihr Lauf werden weitergeleitet.
    p5_decision = _assert_run_is_published(db, mandate, run, current_user, _extract_client_ip(request))
    # PORTFOLIO-DATA-001: Depot-Frische/Abgleich; wirkt nur mit aktiver Policy.
    from services.portfolio_data_release_gate import assert_portfolio_data_release_eligible

    assert_portfolio_data_release_eligible(db, mandate, action="handoff")
    try:
        # HANDOFF-NEW-PRODUCT-001: nicht gehaltene SOLL-Produkte nur bei
        # vollstaendig belegtem Depot oder bestaetigtem Neugeld als IST = 0.
        trades, total_value_rappen, holdings_basis = snapshot_handoff(
            db, mandate, run, current_user.id,
            confirm_no_existing_holdings=body.confirm_no_existing_holdings,
        )
    except NoTradeListAvailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HandoffReserveBasisError as exc:
        # C-H283-K02-01: typisiert wie in der Vorschau.
        raise HTTPException(status_code=409, detail={"reason_code": exc.reason_code, "message": str(exc)}) from exc
    except ValueError as exc:
        # z.B. fehlendes Risikoprofil/Soll-Allokation -- dieselbe Fehlerklasse
        # wie routers/review.py::get_recommendation_payload.
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    business_key = handoff_business_key_hash(
        mandate_id=mandate_id, run_id=run.id, trades=trades,
        total_value_rappen=total_value_rappen, recipient_name=body.recipient_name,
    )
    existing = _open_handoff_with_business_key(db, mandate_id, business_key)
    if existing is not None:
        return _idempotent_replay_or_409(existing, body)

    now = _now()
    snapshot_json, snapshot_sha256 = snapshot_json_and_sha256(trades)
    handoff = PortfolioHandoff(
        id=new_uuid(),
        mandate_id=mandate_id,
        recommendation_run_id=run.id,
        trade_list_snapshot_json=snapshot_json,
        # HANDOFF-INTEGRITY-001: Hash ueber exakt die gespeicherten Bytes.
        snapshot_sha256=snapshot_sha256,
        live_total_value_rappen=total_value_rappen,
        position_count=len(trades),
        recipient_name=body.recipient_name,
        recipient_channel=body.recipient_channel,
        note=body.note,
        status=HANDOFF_STATUS_PREPARED,
        business_key_hash=business_key,
        holdings_basis=holdings_basis,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(handoff)
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="portfolio_handoffs",
        record_id=handoff.id,
        action="CREATE",
        new_value=(
            f"{len(trades)} Positionen fuer '{body.recipient_name}' zur manuellen "
            f"Uebermittlung vorbereitet (Bestandsbasis: {holdings_basis})"
        ),
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request),
    )
    try:
        db.flush()
        # CCX P5: Kanalzeile HANDOFF (Payload = Hash der gespeicherten Handelsliste).
        record_channel_publication(
            db, p5_decision, mandate=mandate, channel=P5_CHANNEL_HANDOFF, artifact_id=str(handoff.id),
            channel_payload_hash=str(snapshot_sha256), render_hash=None, user=current_user,
        )
        db.commit()
    except IntegrityError as exc:
        # Paralleler identischer Request hat zwischen Pruefung und Commit
        # gewonnen (partieller Unique-Index) -> dessen Ergebnis liefern.
        db.rollback()
        # RC-CH-1-F1: CHECK-Verstoss -> zentraler Handler (422), kein Konflikt.
        raise_if_check_violation(exc)
        existing = _open_handoff_with_business_key(db, mandate_id, business_key)
        if existing is None:
            raise
        return _idempotent_replay_or_409(existing, body)
    db.refresh(handoff)
    return handoff


def _open_handoff_with_business_key(db: Session, mandate_id: str, business_key: str):
    return db.query(PortfolioHandoff).filter(
        PortfolioHandoff.mandate_id == mandate_id,
        PortfolioHandoff.business_key_hash == business_key,
        PortfolioHandoff.status.in_(HANDOFF_OPEN_STATUSES),
    ).first()


def _idempotent_replay_or_409(existing: PortfolioHandoff, body: PortfolioHandoffCreate) -> PortfolioHandoff:
    """HANDOFF-IDEMPOTENCY-001: identischer Request -> dasselbe Ergebnis;
    gleiche fachliche Identitaet mit anderem Inhalt -> 409 statt einer
    zweiten offenen Weiterleitung."""
    same_request = (
        existing.recipient_name == body.recipient_name
        and (existing.recipient_channel or None) == (body.recipient_channel or None)
        and (existing.note or None) == (body.note or None)
    )
    if same_request:
        return existing
    raise HTTPException(
        status_code=409,
        detail={
            "reason_code": "HANDOFF_ALREADY_OPEN",
            "message": (
                "Für diese Handelsliste und diesen Empfänger besteht bereits eine "
                "offene Weiterleitung. Bitte diese abschliessen oder stornieren."
            ),
            "handoff_id": existing.id,
        },
    )


@router.post(
    "/mandates/{mandate_id}/portfolio-handoffs/{handoff_id}/mark-executed",
    response_model=PortfolioHandoffResponse,
)
def mark_portfolio_handoff_executed(
    mandate_id: str,
    handoff_id: str,
    body: PortfolioHandoffMarkExecuted,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    handoff = _get_handoff_or_404(mandate_id, handoff_id, db, current_user)
    previous_status = handoff.status
    # HANDOFF-EXECUTION-001: eine Ausfuehrung vor dem Anlegen der
    # Weiterleitung ist kein Nachweis fuer genau diese Handelsliste.
    if body.executed_on.isoformat() < str(handoff.created_at or "")[:10]:
        raise HTTPException(
            status_code=422,
            detail="Das Ausführungsdatum liegt vor dem Anlegen der Weiterleitung.",
        )
    now = _now()
    _atomically_close_handoff_or_409(db, handoff_id, mandate_id, updates={
        "status": HANDOFF_STATUS_EXECUTED,
        "executed_at": now,
        "executed_by": current_user.id,
        "executed_note": body.executed_note,
        "execution_evidence_kind": EXECUTION_EVIDENCE_MANUAL_ATTESTATION,
        "execution_external_reference": body.external_order_reference,
        "execution_confirmed_on": body.executed_on.isoformat(),
        "updated_at": now,
    })
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="portfolio_handoffs",
        record_id=handoff_id,
        action="UPDATE",
        field_name="status",
        old_value=previous_status,
        new_value=HANDOFF_STATUS_EXECUTED,
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return db.query(PortfolioHandoff).filter(PortfolioHandoff.id == handoff_id).first()


@router.post(
    "/mandates/{mandate_id}/portfolio-handoffs/{handoff_id}/cancel",
    response_model=PortfolioHandoffResponse,
)
def cancel_portfolio_handoff(
    mandate_id: str,
    handoff_id: str,
    body: PortfolioHandoffCancel,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_advisor),
):
    previous_status = _get_handoff_or_404(mandate_id, handoff_id, db, current_user).status
    now = _now()
    _atomically_close_handoff_or_409(db, handoff_id, mandate_id, updates={
        "status": HANDOFF_STATUS_CANCELLED,
        "cancelled_at": now,
        "cancelled_by": current_user.id,
        "cancelled_reason": body.cancelled_reason,
        "updated_at": now,
    })
    log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="portfolio_handoffs",
        record_id=handoff_id,
        action="UPDATE",
        field_name="status",
        old_value=previous_status,
        new_value=HANDOFF_STATUS_CANCELLED,
        mandate_id=mandate_id,
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return db.query(PortfolioHandoff).filter(PortfolioHandoff.id == handoff_id).first()
