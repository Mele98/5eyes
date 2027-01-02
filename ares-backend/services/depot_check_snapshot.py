"""DepotCheckAnalysisSnapshot (DEPOT-E2E-SNAPSHOT-001, CIO-Entscheid).

Das Depot-Check-Ergebnis wird an genau einen DepotSnapshotV1
(services/depot_snapshot.py) gebunden -- ``snapshot_id`` + ``snapshot_hash`` --
und mit Analyse-Version und Ergebnis-Hash append-only gespeichert. Der
JSON-Endpunkt (``GET /depot-check?analysis_snapshot_id=``) und das
Depot-Check-PDF lesen denselben gespeicherten Snapshot; ein neuer Stand
erzeugt einen neuen Snapshot, nie eine stille Nachberechnung.

IST: ``compute_depot_check(..., holdings_snapshot=...)`` -- genau der Bestand
des Depot-Snapshots. SOLL-Vergleich: Zielbetraege des gueltigen Laufs und die
aktuelle TargetAllocation; beide IDs werden im Snapshot festgehalten.

``result_hash`` = SHA-256 ueber das Ergebnis, ``analysis_hash`` = SHA-256 ueber
den gesamten Inhalt, ``analysis_snapshot_id`` leitet sich daraus ab (gleicher
Inhalt = gleiche ID). Der Verifier prueft nur aus dem gespeicherten Inhalt.

Version 2 (DEPOT-E2E-SNAPSHOT-001 Teil c) bindet zusaetzlich die verwendeten
Inputs (``inputs``): Kostenausweis (Inhalt, Hash, Nachweis-Hash), HouseMatrix-
Benchmark-Referenz (Gewichte + Status) und ``stress_catalog_hash()`` samt den
damit gerechneten Stress-Szenarien. JSON und PDF lesen diese gespeicherten
Werte; weicht der Live-Stand ab, weist das PDF den gespeicherten Stand mit
"Stand vom <Datum>" aus. Version 1 (ohne ``inputs``) bleibt lesbar.

Version 3 (H-314 W4-5/W4-6, gemeinsam mit W4-1) traegt im Ergebnis die
Bonitaet der Obligationen (``bond_credit_quality``) und den Tracking Error ex
ante (``tracking_error_exante``) und bindet in ``inputs`` die verwendeten
Kapitalmarktannahmen (``cma_hash`` ueber den Inhalt der CMA-Zeile samt
Korrelation, ``correlation_matrix_digest``). Versionen 1 und 2 bleiben lesbar;
ihre Antwort zeigt beide Kennzahlen als «für diesen Depotcheck nicht berechnet».

H-314 W4-1 (ebenfalls Version 3): das Ergebnis traegt ``hypothetical_stress``
(Faktorschocks H1-H6, Titelstress) und ``fund_characteristics.duration_coverage_bps``;
``inputs`` binden ``hypothetical_stress_catalog_hash`` (Katalog) und
``chf_event_windows_hash`` (Fenster E1/E2), der Stress-Input die damit
gerechneten CHF-Ereignisse (``chf_events``). Versionen 1 und 2 zeigen den
Block als «für diesen Stand nicht berechnet».
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from typing import Mapping

from sqlalchemy.orm import Session

from models.allocation import TargetAllocation
from models.mandates import Mandate
from models.snapshots import DepotCheckAnalysisSnapshot, DepotSnapshot
from core import customer_terms as _terms
from core.customer_terms import sector_labels
from core.fee_agreement import SIDE_BENCHMARK, SideFeeInvalid, depot_cost_comparison, parse_side_fee_json  # H-316
from core.reason_codes import DomainError
from services.depot_check import _select_latest_run, compute_depot_check, has_external_holdings, provider_fee_depots_valued
from services.depot_check import IST_STATUS_COMPLETE, depot_check_view, fixed_reserve_notes, ist_bucket_display
from services.depot_check import hypothetical_stress_catalog_hash, soll_event_basis  # H-314 W4-1
from services.holdings_valuation import (
    ValuationError,
    ValuationProjection,
    assert_fx_evidence_current,
    mandate_has_recorded_depot_holdings,
    primary_reason,
    project_holdings_valuation,
    quality_reason,
)
from services.depot_snapshot import (
    DepotSnapshotIntegrityError,
    StressFx,
    _canonical,
    _sha256,
    compute_ist_stress,
    ist_chf_events,
    verify_depot_snapshot,
    verify_persisted_depot_snapshot,
)

logger = logging.getLogger(__name__)

# H-316 (V3): Inputs binden zusaetzlich die Gebuehren je Vergleichsseite
# (IST-Anbietergebuehr je Depot mit Wert, Benchmark-Gebuehr); V1/V2 bleiben lesbar.
# H-314 W4-5 (V3): zusaetzlich die CMA des Tracking Errors (Integration 3e:
# beide PRs fuehren V3 ein, V3 bindet beides).
DEPOT_CHECK_ANALYSIS_VERSION = "DepotCheckAnalysisV3"
DEPOT_CHECK_ANALYSIS_VERSION_V2 = "DepotCheckAnalysisV2"
DEPOT_CHECK_ANALYSIS_VERSION_V1 = "DepotCheckAnalysisV1"

_BODY_KEYS_V1 = (
    "analysis_version", "mandate_id", "snapshot_id", "snapshot_hash", "as_of",
    "holdings_as_of", "currency", "target_allocation_id", "recommendation_run_id",
    "result", "result_hash",
)
_BODY_KEYS = _BODY_KEYS_V1 + ("inputs",)
_BODY_KEYS_BY_VERSION = {
    DEPOT_CHECK_ANALYSIS_VERSION_V1: _BODY_KEYS_V1,
    DEPOT_CHECK_ANALYSIS_VERSION_V2: _BODY_KEYS,
    DEPOT_CHECK_ANALYSIS_VERSION: _BODY_KEYS,
}
_INPUT_KEYS_V2 = (
    "captured_on", "cost_disclosure", "cost_disclosure_hash", "cost_evidence_content_hash",
    "benchmark", "benchmark_hash", "stress_catalog_hash", "stress", "stress_hash",
)
# H-316: Gebuehren je Vergleichsseite.
_SIDE_FEE_INPUT_KEYS = ("side_fees", "side_fees_hash")
# H-314 W4-5: CMA des Tracking Errors (None, wenn kein TE gerechnet wurde).
_CMA_INPUT_KEYS = ("cma_hash", "correlation_matrix_digest")
# H-314 W4-1: Katalog der Faktorschocks (Ergebnisblock ``hypothetical_stress``)
# und Fenster der CHF-Ereignisse (E1/E2 im gebundenen ``stress``).
_HYPO_INPUT_KEYS = ("hypothetical_stress_catalog_hash", "chf_event_windows_hash")
_INPUT_KEYS = _INPUT_KEYS_V2 + _SIDE_FEE_INPUT_KEYS + _CMA_INPUT_KEYS + _HYPO_INPUT_KEYS
_INPUT_KEYS_BY_VERSION = {
    DEPOT_CHECK_ANALYSIS_VERSION_V2: _INPUT_KEYS_V2,
    DEPOT_CHECK_ANALYSIS_VERSION: _INPUT_KEYS,
}
#: Integration 4a: V3 bindet alle integrierten Pakete -- Inputs V2 +
#: Seitengebuehren (#1165) + CMA des Tracking Errors (#1166); Ergebnis V2 +
#: Tracking Error/Bonitaet (#1166) + Depotbasis und Anzeige (#1167, H-318b:
#: ``depot_basis``, ``buckets[*].depot_basis``, ``ist_anzeige``,
#: ``band_hinweise``; ``display_amounts.hinweis`` folgt aus dem gebundenen
#: Kostenausweis). Anzeigefelder, die aeltere gespeicherte Analysen (V1/V2, V3
#: vor #1167) nicht haben, leitet ``stored_display_fields`` NUR aus dem
#: gespeicherten Ergebnis ab -- eine Funktion fuer API/App und PDF.
V3_DISPLAY_FIELDS = ("depot_basis", "ist_anzeige", "band_hinweise")
#: H-314: Kennzahlen, die erst ab Version 3 im Ergebnis stehen.
_V3_RESULT_BLOCKS = (
    ("bond_credit_quality", _terms.CREDIT_QUALITY_TITLE, None),
    ("tracking_error_exante", _terms.TE_EXANTE_TITLE, None),
    ("hypothetical_stress", _terms.HYPO_STRESS_TITLE, _terms.HYPO_STRESS_NOT_COMPUTED_REASON),
)
# Text wie bisher im PDF-Fallback (routers/pdf_reports.py).
COST_PENDING_NOTE = "Kostenausweis ist fuer diese Empfehlung noch nicht verfuegbar."
BENCHMARK_FAILED_STATUS = {
    "status": "unavailable",
    "reason_code": "BENCHMARK_RESOLUTION_FAILED",
    "note": (
        "Vergleich mit der Hausmatrix nicht möglich – Policy/Profil "
        "fehlt (BENCHMARK_RESOLUTION_FAILED)."
    ),
    "score_bucket": None,
    "profile_name": None,
}
_INPUT_LABELS = (
    ("cost_disclosure_hash", "Kostenausweis"),
    ("benchmark_hash", "Benchmark-Referenz"),
    ("stress_catalog_hash", "Stresskatalog"),
    ("side_fees_hash", "Gebühren je Vergleichsseite"),
)
_INPUT_LABELS_V3 = _INPUT_LABELS + (
    ("cma_hash", "Kapitalmarktannahmen"),
    ("hypothetical_stress_catalog_hash", "Katalog der hypothetischen Szenarien"),
    ("chf_event_windows_hash", "Fenster der Franken-Ereignisse"),
)
_IDENTITY_KEYS = (
    "analysis_snapshot_id", "analysis_version", "snapshot_id", "snapshot_hash",
    "as_of", "result_hash", "target_allocation_id", "recommendation_run_id",
)

NO_ANALYSIS_MESSAGE = (
    "Depot-Check-PDF nicht moeglich: zum erfassten Depotbestand gibt es keinen "
    "gespeicherten Depot-Check (Depot-Snapshot). Ein Berater muss den Depot-Check "
    "einmal erzeugen."
)


class DepotCheckAnalysisIntegrityError(DepotSnapshotIntegrityError):
    """Gespeicherter Depot-Check-Snapshot ist unvollstaendig, manipuliert oder
    nicht an seinen Depot-Snapshot gebunden."""


def _current_target_allocation_id(db: Session, mandate: Mandate) -> str | None:
    # Dieselbe Auswahl wie compute_depot_check (Bucket-Drift gegen Soll).
    ta = (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )
    return str(ta.id) if ta is not None else None


def _cost_disclosure_or_pending(db: Session, mandate: Mandate, turnover_basis=None) -> dict:
    from services.cost_disclosure import build_cost_disclosure

    try:
        return build_cost_disclosure(db, mandate, turnover_basis=turnover_basis)
    except Exception as exc:  # noqa: BLE001 - Depot-Check bleibt verfuegbar, ausgewiesen
        logger.warning("Depotcheck costs unavailable: %s", exc)
        return {"data_pending": True, "note": COST_PENDING_NOTE, "warnings": []}


def _benchmark_reference(db: Session, mandate: Mandate) -> dict:
    """HouseMatrix-Referenz: Gewichte (nur wenn verfuegbar) + Status-Block."""
    from services.house_matrix_benchmark import resolve_depotcheck_benchmark

    try:
        resolution = resolve_depotcheck_benchmark(db, mandate)
    except Exception as exc:  # noqa: BLE001 - sichtbar statt still
        logger.warning("Depotcheck house-matrix benchmark unresolved: %s", exc)
        return {"weights_bps": {}, "status": dict(BENCHMARK_FAILED_STATUS)}
    weights = dict(resolution.weights_bps) if resolution.available else {}
    return {"weights_bps": weights, "status": resolution.public()}


def cma_binding_of(result) -> dict:
    """H-314 W4-5: CMA-Bindung (``cma_hash``, ``correlation_matrix_digest``)
    aus dem Tracking-Error-Block eines Depot-Check-Ergebnisses."""
    block = (result or {}).get("tracking_error_exante") or {}
    return {key: block.get(key) for key in _CMA_INPUT_KEYS}


def capture_depot_check_inputs(
    db: Session, mandate: Mandate, *, gate=None, turnover_basis=None, cma_binding=None,
) -> dict:
    """Kosten-, Benchmark- und Stress-Inputs des Depot-Checks (kanonisch).

    Dieselbe Funktion liefert die gebundenen Inputs beim Speichern und den
    Live-Stand beim PDF-Abgleich -- die Hashes sind damit direkt vergleichbar.
    Keine eigenen Fachwerte: Kostenausweis, Benchmark-Aufloesung und
    Stress-Replay kommen unveraendert aus ihren Services.

    H-306 AUD-DC-05: ``turnover_basis`` ist die Umschlagsbasis der Bewertung,
    zu der diese Inputs gehoeren (``result["umschlagsbasis"]``); ohne sie
    schaetzt der Kostenausweis auf den Zielbetraegen und sagt das.

    H-314 W4-5: ``cma_binding`` (``cma_binding_of(result)``) bindet die CMA des
    Tracking Errors derselben Bewertung (Version 3).
    """
    from services import backtest_stress

    stress_full = backtest_stress.gated_stress_replays(
        db, mandate, gate, event_basis=soll_event_basis(db, mandate)) or {}  # H-314 W4-1
    stress = {
        "scenarios": list(stress_full.get("scenarios") or []),
        "warning": stress_full.get("warning"),
        # H-306 Rest 1: Waehrungsbasis, nicht umrechenbare Szenarien und
        # verwendete Kurse gehoeren zum gebundenen Stress-Input (PDF liest sie
        # von hier, nicht neu).
        "reference_currency": stress_full.get("reference_currency"),
        "currency_note": stress_full.get("currency_note"),
        "unavailable_scenarios": list(stress_full.get("unavailable_scenarios") or []),
        "fx_basis": list(stress_full.get("fx_basis") or []),
        # H-314 W4-1: CHF-Ereignisse E1/E2 der SOLL-Gewichtung (mit Grund, wenn nicht ausweisbar).
        "chf_events": stress_full.get("chf_events"),
    }
    cost = _cost_disclosure_or_pending(db, mandate, turnover_basis)
    benchmark = _benchmark_reference(db, mandate)
    inputs = json.loads(_canonical({
        "captured_on": datetime.now(timezone.utc).date().isoformat(),
        "cost_disclosure": cost,
        "benchmark": benchmark,
        "stress": stress,
    }))
    inputs["cost_disclosure_hash"] = _sha256(inputs["cost_disclosure"])
    inputs["cost_evidence_content_hash"] = inputs["cost_disclosure"].get("content_hash")
    inputs["benchmark_hash"] = _sha256(inputs["benchmark"])
    inputs["stress_catalog_hash"] = backtest_stress.stress_catalog_hash()
    inputs["stress_hash"] = _sha256(inputs["stress"])
    inputs["side_fees"] = json.loads(_canonical(_side_fees_input(db, mandate)))
    inputs["side_fees_hash"] = _sha256(inputs["side_fees"])
    inputs.update(cma_binding_of({"tracking_error_exante": cma_binding or {}}))
    inputs["hypothetical_stress_catalog_hash"] = hypothetical_stress_catalog_hash()
    inputs["chf_event_windows_hash"] = backtest_stress.chf_event_windows_hash()
    return inputs


def _side_fees_input(db: Session, mandate: Mandate) -> dict:
    """H-316: IST-Anbietergebuehr je Beratungsdepot (mit Wert in der
    Mandatswaehrung) und Benchmark-Gebuehr des Mandats (unlesbar -> None)."""
    try:
        benchmark_fee = parse_side_fee_json(getattr(mandate, "benchmark_fee_json", None), side=SIDE_BENCHMARK)
    except SideFeeInvalid:
        benchmark_fee = None
    return {"provider_depots": provider_fee_depots_valued(db, mandate), "benchmark_fee": benchmark_fee}


def bound_cost_comparison(inputs: Mapping | None) -> dict | None:
    """H-316 §5.1: Kostenvergleich aus den gebundenen Inputs (V3); aeltere
    Analysen binden keine Seitengebuehren -> None (PDF: «nicht gebunden»)."""
    if not isinstance(inputs, Mapping) or "side_fees" not in inputs:
        return None
    return depot_cost_comparison(list(inputs["side_fees"].get("provider_depots") or []), inputs.get("cost_disclosure"))


def _verify_inputs(inputs, *, version: str = DEPOT_CHECK_ANALYSIS_VERSION, result=None) -> None:
    keys = _INPUT_KEYS_BY_VERSION.get(version, _INPUT_KEYS)
    if not isinstance(inputs, dict) or set(inputs) != set(keys):
        raise DepotCheckAnalysisIntegrityError("Gebundene Depot-Check-Inputs sind unvollstaendig.")
    if version == DEPOT_CHECK_ANALYSIS_VERSION and {
        key: inputs[key] for key in _CMA_INPUT_KEYS
    } != cma_binding_of(result):
        raise DepotCheckAnalysisIntegrityError(
            "Gebundene Kapitalmarktannahmen widersprechen dem Tracking Error des Ergebnisses."
        )
    if version == DEPOT_CHECK_ANALYSIS_VERSION:
        _verify_hypothetical_binding(inputs, result)
    if not isinstance(inputs["cost_disclosure"], dict):
        raise DepotCheckAnalysisIntegrityError("Gebundener Kostenausweis fehlt.")
    for part, digest in (
        ("cost_disclosure", "cost_disclosure_hash"),
        ("benchmark", "benchmark_hash"),
        ("stress", "stress_hash"),
        *((("side_fees", "side_fees_hash"),) if "side_fees" in inputs else ()),
    ):
        if inputs[digest] != _sha256(inputs[part]):
            raise DepotCheckAnalysisIntegrityError(
                "Gebundene Depot-Check-Inputs stimmen nicht mit ihrem Hash ueberein."
            )
    if inputs["cost_evidence_content_hash"] != inputs["cost_disclosure"].get("content_hash"):
        raise DepotCheckAnalysisIntegrityError("Kostenausweis-Nachweis-Hash widerspricht dem Inhalt.")
    try:
        date.fromisoformat(str(inputs["captured_on"]))
    except ValueError as exc:
        raise DepotCheckAnalysisIntegrityError("Stand der Depot-Check-Inputs ist ungueltig.") from exc


def _verify_hypothetical_binding(inputs: Mapping, result) -> None:
    """H-314 W4-1: Katalog-Hash des Ergebnisblocks und Fenster der gebundenen
    CHF-Ereignisse muessen zu den gebundenen Hashes passen."""
    block = (result or {}).get("hypothetical_stress") or {}
    if block.get("katalog_hash") != inputs["hypothetical_stress_catalog_hash"]:
        raise DepotCheckAnalysisIntegrityError(
            "Gebundener Katalog der hypothetischen Szenarien widerspricht dem Ergebnis.")
    for events in ((inputs.get("stress") or {}).get("chf_events"), block.get("ist_chf_events")):
        if events is not None and events.get("windows_hash") != inputs["chf_event_windows_hash"]:
            raise DepotCheckAnalysisIntegrityError(
                "Gebundene Fenster der Franken-Ereignisse widersprechen dem Stress-Input.")


def bound_inputs_note(analysis: dict, live_inputs: dict) -> str | None:
    """PDF-Hinweis, wenn der gespeicherte Stand vom Live-Stand abweicht
    (oder, Version 1, keine Inputs gebunden sind). ``None`` = deckungsgleich."""
    stored = analysis.get("inputs")
    if stored is None:
        return (
            "Kosten, Benchmark-Referenz und Stresskatalog: aktueller Stand -- dieser "
            "gespeicherte Depot-Check (Version 1) bindet sie nicht. Fuer einen "
            "vollstaendig gebundenen Stand den Depot-Check neu speichern."
        )
    labels = _INPUT_LABELS_V3 if analysis.get("analysis_version") == DEPOT_CHECK_ANALYSIS_VERSION else _INPUT_LABELS
    changed = [label for key, label in labels if key in stored and stored[key] != live_inputs.get(key)]
    if not changed:
        return None
    stand = date.fromisoformat(stored["captured_on"]).strftime("%d.%m.%Y")
    return (
        f"Stand vom {stand}: {', '.join(changed)} seit dem gespeicherten Depot-Check "
        "geaendert. Dieses Dokument zeigt durchgehend den gespeicherten Stand; fuer "
        "den aktuellen Stand den Depot-Check neu speichern."
    )


def build_depot_check_analysis(
    db: Session, mandate: Mandate, snapshot: dict, *, gate=None, fund_series_binding=None,
) -> dict:
    """Depot-Check auf dem Bestand eines verifizierten Depot-Snapshots (nicht persistiert).

    A1201 P2-4: ``fund_series_binding`` (``services.backtest_data.
    fund_series_binding``, vom Aufrufer bestimmt) bindet die Fassungen der
    NAV-Reihen eigener Fonds ins Ergebnis -- eine neue Fassung ergibt einen
    neuen Depot-Check (der Nachdruck rechnet mit dem Wissensstand seiner
    Erstellung). Ohne eigene Fonds bleibt das Ergebnis bitgleich."""
    from services.house_matrix_benchmark import resolve_depotcheck_benchmark

    verify_depot_snapshot(snapshot)
    if snapshot["mandate_id"] != str(getattr(mandate, "id", "") or ""):
        raise DepotCheckAnalysisIntegrityError("Depot-Snapshot gehoert nicht zu diesem Mandat.")
    result = compute_depot_check(db, mandate, holdings_snapshot=snapshot)
    # Wie GET /depot-check: Status der HouseMatrix-Referenz gehoert zum Ergebnis.
    result["house_matrix_benchmark"] = resolve_depotcheck_benchmark(db, mandate).public()
    _bind_ist_chf_events(db, snapshot, result)
    if fund_series_binding:
        result["fund_series_binding"] = [list(row) for row in fund_series_binding]
    result = json.loads(_canonical(result))
    run = _select_latest_run(db, mandate)
    body = {
        "analysis_version": DEPOT_CHECK_ANALYSIS_VERSION,
        "mandate_id": snapshot["mandate_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_hash": snapshot["snapshot_hash"],
        "as_of": snapshot["as_of"],
        "holdings_as_of": snapshot["holdings_as_of"],
        "currency": snapshot["currency"],
        "target_allocation_id": _current_target_allocation_id(db, mandate),
        "recommendation_run_id": str(run.id) if run is not None else None,
        "result": result,
        "result_hash": _sha256(result),
        "inputs": capture_depot_check_inputs(
            db, mandate, gate=gate, turnover_basis=result.get("umschlagsbasis"),
            cma_binding=cma_binding_of(result)),
    }
    analysis_hash = _sha256(body)
    return {**body, "analysis_hash": analysis_hash, "analysis_snapshot_id": f"dca-{analysis_hash[:24]}"}


def _bind_ist_chf_events(db: Session, snapshot: dict, result: dict) -> None:
    """H-332: IST-E1/E2 mit den Stichtagskursen (samt Quelle) dieser Speicherung
    binden -- ein gespeichertes PDF rechnet sie nie mit spaeteren Kursen nach.
    Beta: das gebundene IST-Beta des Faktorschock-Blocks (H-322 P1-3)."""
    block = result.get("hypothetical_stress")
    if not isinstance(block, dict):
        return
    coverage = ((block.get("ist") or {}).get("coverage") or {})
    block["ist_chf_events"] = ist_chf_events(db, snapshot, coverage.get("equity_beta_x10000"))


def verify_depot_check_analysis(analysis) -> dict:
    """Prueft Version, Vollstaendigkeit, Ergebnis-Hash, Inhalts-Hash und ID."""
    if not isinstance(analysis, dict):
        raise DepotCheckAnalysisIntegrityError("Depot-Check-Snapshot muss ein Objekt sein.")
    body_keys = _BODY_KEYS_BY_VERSION.get(analysis.get("analysis_version"))
    if body_keys is None:
        raise DepotCheckAnalysisIntegrityError("Depot-Check-Snapshot hat eine unbekannte Version.")
    if set(analysis) != set(body_keys) | {"analysis_hash", "analysis_snapshot_id"}:
        raise DepotCheckAnalysisIntegrityError("Depot-Check-Snapshot hat unerwartete oder fehlende Felder.")
    if analysis["result_hash"] != _sha256(analysis["result"]):
        raise DepotCheckAnalysisIntegrityError("Depot-Check-Ergebnis stimmt nicht mit seinem Hash ueberein.")
    if "inputs" in body_keys:
        _verify_inputs(analysis["inputs"], version=analysis["analysis_version"], result=analysis["result"])
    expected = _sha256({key: analysis[key] for key in body_keys})
    if analysis["analysis_hash"] != expected or analysis["analysis_snapshot_id"] != f"dca-{expected[:24]}":
        raise DepotCheckAnalysisIntegrityError("Depot-Check-Snapshot-Hash stimmt nicht mit dem Inhalt ueberein.")
    return analysis


def public_depot_check_payload(analysis: dict) -> dict:
    """JSON-Antwort: gespeichertes Ergebnis plus Snapshot-Identitaet und
    (ab Version 2) die gebundenen Kosten-/Benchmark-/Stress-Inputs."""
    payload = {**analysis["result"], **{key: analysis[key] for key in _IDENTITY_KEYS}}
    # H-306 rest2: deutsche Anzeigenamen der Sektorschluessel (nur Antwort,
    # nicht im gebundenen Ergebnis; unbekannte Schluessel «nicht zugeordnet: …»).
    payload["sector_labels"] = sector_labels(
        payload.get("sector_exposure_bps"), payload.get("soll_sector_exposure_bps"))
    if "inputs" in analysis:
        payload["inputs"] = analysis["inputs"]
        payload["cost_comparison"] = bound_cost_comparison(analysis["inputs"])  # H-316
    # H-314: aeltere Versionen haben die Kennzahlen nicht -- ausdruecklich
    # «nicht berechnet», nie nachgerechnet (nur Antwort, Ergebnis unveraendert).
    for key, title, reason in _V3_RESULT_BLOCKS:
        if key not in payload:
            payload[key] = not_computed_block(title, reason)
    # Integration 4a: Anzeigefelder von #1167 fuer aeltere Analysen aus dem
    # gespeicherten Ergebnis (wie das PDF), nur in der Antwort.
    for key, value in stored_display_fields(analysis["result"], analysis.get("currency")).items():
        payload.setdefault(key, value)
    return payload


def stored_display_fields(result: Mapping, currency=None) -> dict:
    """Anzeigefelder eines gespeicherten Depot-Checks (Integration 4a).

    Traegt das Ergebnis die Felder (V3 ab #1167), gelten sie unveraendert.
    Sonst (V1/V2, V3 vor #1167): keine Depotbasis (die Strategiequoten gelten),
    IST-Anzeige und Punktband-Hinweise aus den GESPEICHERTEN Anlageklassen und
    der Waehrung der Analyse -- nie live nachgerechnet, damit API/App und PDF
    dasselbe zeigen und ein spaeteres Rendern bitgleich ist."""
    if all(key in result for key in V3_DISPLAY_FIELDS):
        return {key: result[key] for key in V3_DISPLAY_FIELDS}
    buckets = result.get("buckets") or {}
    complete = result.get("ist_bewertung_status") == IST_STATUS_COMPLETE
    return {
        "depot_basis": None,
        "ist_anzeige": (ist_bucket_display(depot_check_view(buckets), result.get("total_advisory_wealth_rappen"))
                        if complete else None),
        "band_hinweise": [] if result.get("soll_ausgeblendet") else fixed_reserve_notes(buckets, currency),
    }


def not_computed_block(title: str, reason: str | None = None) -> dict:
    """Kennzahl eines Depot-Checks vor Version 3: «für diesen Depotcheck nicht berechnet»."""
    return {"status": "nicht_berechnet", "reason_code": None, "texte": [_terms.not_computed_line(title, reason)]}


# --- Persistenz (append-only Tabelle depot_check_analysis_snapshots) --------

def persist_depot_check_analysis(db: Session, analysis: dict, *, mandate: Mandate, created_by: str, created_at: str):
    """Speichert den Snapshot (idempotent: gleicher Inhalt = gleiche ID)."""
    from models.snapshots import DepotCheckAnalysisSnapshot

    verify_depot_check_analysis(analysis)
    existing = (
        db.query(DepotCheckAnalysisSnapshot)
        .filter(DepotCheckAnalysisSnapshot.id == analysis["analysis_snapshot_id"])
        .first()
    )
    if existing is not None:
        _verify_row(existing, mandate_id=analysis["mandate_id"])
        return existing, False
    row = DepotCheckAnalysisSnapshot(
        id=analysis["analysis_snapshot_id"],
        schema_version=analysis["analysis_version"],
        # PG-002: Mandant direkt (RLS); die DB leitet ihn aus dem Mandat nach
        # und lehnt Abweichungen ab. Nicht Teil der Hashes.
        tenant_id=getattr(mandate, "tenant_id", None),
        mandate_id=analysis["mandate_id"],
        client_id=str(getattr(mandate, "client_id", "") or ""),
        depot_snapshot_id=analysis["snapshot_id"],
        depot_snapshot_hash=analysis["snapshot_hash"],
        as_of_date=analysis["as_of"],
        analysis_json=_canonical(analysis),
        analysis_hash=analysis["analysis_hash"],
        result_hash=analysis["result_hash"],
        created_by=created_by,
        created_at=created_at,
    )
    db.add(row)
    return row, True


def analysis_created_at(db: Session, analysis: dict | None) -> str | None:
    """A1201 P2-4: Erstellungszeitpunkt eines gespeicherten Depot-Checks (die
    Zeile ist append-only, gleicher Inhalt = gleiche Zeile). Er ist der
    Wissensstand der NAV-Reihen eigener Fonds beim Nachdruck. Auch eine eben
    angelegte, noch nicht geschriebene Zeile zaehlt; ohne Zeile ``None``."""
    analysis_id = (analysis or {}).get("analysis_snapshot_id")
    if not analysis_id:
        return None
    for pending in getattr(db, "new", ()):
        if isinstance(pending, DepotCheckAnalysisSnapshot) and pending.id == analysis_id:
            return str(pending.created_at)
    row = db.query(DepotCheckAnalysisSnapshot.created_at).filter(DepotCheckAnalysisSnapshot.id == analysis_id).first()
    if row is None or not row[0]:
        return None
    text = str(row[0])
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DepotCheckAnalysisIntegrityError("Erstellungszeitpunkt des Depot-Checks ist unlesbar.") from exc
    # Ares speichert Zeitpunkte in UTC; ein Altbestand ohne Zone ist UTC.
    return text if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc).isoformat()


def _verify_row(row, *, mandate_id: str) -> dict:
    try:
        analysis = json.loads(getattr(row, "analysis_json", None) or "")
    except (TypeError, ValueError) as exc:
        raise DepotCheckAnalysisIntegrityError("Gespeicherter Depot-Check ist kein gueltiges JSON.") from exc
    verify_depot_check_analysis(analysis)
    header = (
        row.id, row.analysis_hash, row.result_hash, row.mandate_id, row.depot_snapshot_id,
        row.depot_snapshot_hash, row.as_of_date, row.schema_version,
    )
    content = (
        analysis["analysis_snapshot_id"], analysis["analysis_hash"], analysis["result_hash"],
        analysis["mandate_id"], analysis["snapshot_id"], analysis["snapshot_hash"],
        analysis["as_of"], analysis["analysis_version"],
    )
    if header != content or analysis["mandate_id"] != mandate_id:
        raise DepotCheckAnalysisIntegrityError(
            "Gespeicherter Depot-Check widerspricht seinen Kopfdaten oder dem Mandat."
        )
    return analysis


def load_depot_check_analysis(db: Session, mandate: Mandate, analysis_id: str | None = None) -> dict | None:
    """Laedt und verifiziert einen gespeicherten Depot-Check samt Bindung an
    seinen Depot-Snapshot. Ohne ``analysis_id`` der juengste des Mandats
    (``None``, wenn keiner existiert); unbekannte ID -> ``LookupError``."""
    from models.snapshots import DepotCheckAnalysisSnapshot, DepotSnapshot

    query = db.query(DepotCheckAnalysisSnapshot).filter(
        DepotCheckAnalysisSnapshot.mandate_id == mandate.id,
    )
    if analysis_id is not None:
        row = query.filter(DepotCheckAnalysisSnapshot.id == analysis_id).first()
        if row is None:
            raise LookupError("Depot-Check-Snapshot nicht gefunden.")
    else:
        row = query.order_by(
            DepotCheckAnalysisSnapshot.created_at.desc(), DepotCheckAnalysisSnapshot.id.desc(),
        ).first()
        if row is None:
            return None
    analysis = _verify_row(row, mandate_id=mandate.id)
    depot_row = (
        db.query(DepotSnapshot)
        .filter(DepotSnapshot.id == analysis["snapshot_id"], DepotSnapshot.mandate_id == mandate.id)
        .first()
    )
    if depot_row is None:
        raise DepotCheckAnalysisIntegrityError("Der gebundene Depot-Snapshot fehlt.")
    snapshot = verify_persisted_depot_snapshot(depot_row, mandate_id=mandate.id)
    if snapshot["snapshot_hash"] != analysis["snapshot_hash"]:
        raise DepotCheckAnalysisIntegrityError("Depot-Check ist nicht an diesen Depot-Snapshot gebunden.")
    return analysis


def assert_analysis_matches_current_allocation(db: Session, mandate: Mandate, analysis: dict) -> None:
    """Das PDF kombiniert den gespeicherten Depot-Check mit der aktuellen
    Strategie: nur zulaessig, wenn beide auf derselben Soll-Allokation beruhen.

    CCX-P3: kein Depot-Claim ohne COMPLETE -- jede Depotposition des
    Bewertungs-Snapshots (``services.holdings_valuation``) muss mit belegtem
    Preis, Stichtag und frischem Kurs bewertet sein (``coverage_status`` der
    Depotzeilen COMPLETE, ``source_observed_at`` belegt); sonst typisiert
    ``CCX_VALUATION_INCOMPLETE`` / ``CCX_VALUATION_STALE`` / ``CCX_FX_BASIS_*``."""
    if analysis.get("target_allocation_id") != _current_target_allocation_id(db, mandate):
        raise ValueError(
            "Depot-Check kann nicht erstellt werden: die Soll-Allokation hat sich seit "
            "dem gespeicherten Depot-Check geaendert. Bitte den Depot-Check zum "
            "Depot-Snapshot neu speichern."
        )
    assert_depot_rows_complete(project_holdings_valuation(db, mandate))
    # N-909-02: die Kursevidenz des GESPEICHERTEN Depot-Snapshots muss heute
    # belegt sein (kein Alt-/Ersatzkurs im gedruckten Depot-Check).
    stored = _stored_snapshot_fx_evidence(db, mandate, analysis)
    if stored is not None:
        assert_fx_evidence_current(db, mandate, stored)


def _stored_snapshot_fx_evidence(db: Session, mandate: Mandate, analysis: dict):
    snapshot = stored_snapshot_for_analysis(db, mandate, analysis)
    return snapshot.get("fx_evidence") if snapshot is not None else None


def stored_snapshot_for_analysis(db: Session, mandate: Mandate, analysis: dict) -> dict | None:
    """Der verifizierte Depot-Snapshot, an den ein gespeicherter Depot-Check gebunden ist."""
    snapshot_id = (analysis or {}).get("snapshot_id")
    if not snapshot_id:
        return None
    row = db.query(DepotSnapshot).filter(
        DepotSnapshot.id == str(snapshot_id), DepotSnapshot.mandate_id == str(mandate.id),
    ).first()
    if row is None:
        return None
    return verify_persisted_depot_snapshot(row, mandate_id=str(mandate.id))


def analysis_fx_rates_x1e8(db: Session, mandate: Mandate, analysis: dict) -> dict[str, int]:
    """H-306 AUD-DC-13: die im gebundenen Snapshot belegten Wechselkurse
    (Waehrung -> Kurs x 1e8 in die Mandatswaehrung)."""
    snapshot = stored_snapshot_for_analysis(db, mandate, analysis)
    rates = ((snapshot or {}).get("fx_evidence") or {}).get("effective_rates_x1e8") or []
    return {str(ccy): int(rate) for ccy, rate in rates}


def analysis_ist_stress(db: Session, mandate: Mandate, analysis: dict) -> dict | None:
    """H-306 AUD-DC-02: IST-Stress (bestehender Katalog, IST-Gewichte) des
    Snapshots, an den der gespeicherte Depot-Check gebunden ist -- dieselbe
    Rechnung wie POST /depot-snapshots und GET .../ist-stress. Aufrufer zeigen
    das Ergebnis nur mit Kundenfreigabe (H-294). Stresszahlen in der
    Referenzwaehrung des Snapshots (H-306 Rest 1, wie POST /depot-snapshots)."""
    snapshot = stored_snapshot_for_analysis(db, mandate, analysis)
    if snapshot is None:
        return None
    # H-322 P1-3: das IST-Beta von E1/E2 ist in der Analyse gebunden (Faktorschock-
    # Block, Version 3) und wird nie live aus den Produkten nachgerechnet. Aeltere
    # Versionen kennen E1/E2 nicht: ohne db keine Ereignisse (unveraendert).
    block = (analysis.get("result") or {}).get("hypothetical_stress")
    if block is None:
        return compute_ist_stress(snapshot, StressFx(db, snapshot["currency"]))
    if "ist_chf_events" in block:  # H-332: E1/E2 samt Stichtagskursen gebunden
        out = compute_ist_stress(snapshot, StressFx(db, snapshot["currency"]))
        if block["ist_chf_events"] is not None:
            out["chf_events"] = block["ist_chf_events"]
            out["chf_events_hash"] = _sha256(out["chf_events"])
        return out
    ist_coverage = (block.get("ist") or {}).get("coverage") or {}
    return compute_ist_stress(snapshot, StressFx(db, snapshot["currency"]), db=db,
                              chf_event_beta_x10000=ist_coverage.get("equity_beta_x10000"))


def assert_depot_rows_complete(projection: ValuationProjection) -> None:
    """Nur die Depotzeilen zaehlen fuer den Depot-Claim; unbekannt blockiert."""
    depot_rows = [row for row in projection.rows if row.source_kind == "depot_holding"]
    codes = sorted({str(quality_reason(row.data_quality)) for row in depot_rows if row.data_quality != "OK"})
    if not codes:
        return
    raise ValuationError(
        primary_reason(codes),
        "Depot-Check kann nicht erstellt werden: nicht jede Depotposition ist mit belegtem "
        "Preis, Stichtag und Kurs bewertet (CCX_VALUATION_INCOMPLETE). Bitte Bestand und "
        "Marktdaten ergaenzen.",
        extra={"coverage_status": "UNKNOWN", "blocker_codes": codes,
               "snapshot_hash": projection.snapshot_hash},
    )


def _depot_snapshot_api():
    """Bau und Persistenz des Depot-Snapshots (Laufzeit-Lookup wie bisher, eine Stelle)."""
    import services.depot_snapshot as depot_snapshot

    return depot_snapshot


def _recorded_holdings_fingerprint(snapshot: dict | None) -> list:
    """H-318b P1-5: der ERFASSTE Bestand eines Depot-Snapshots ohne Kurse:
    Titel, Stueckzahl (nur wenn erfasst, nicht aus dem Kurs abgeleitet),
    Bestandsstichtag und Betrag in Originalwaehrung der Fremdtitel. Eine reine
    Kursbewegung ist keine Bestandsaenderung."""
    rows = []
    for item in (snapshot or {}).get("positions") or []:
        units = item.get("units_milli") if item.get("valuation_basis") == "actual_holding_units" else None
        rows.append([str(item.get("position_id") or ""), str(item.get("product_id") or ""),
                     str(item.get("isin") or ""), units, str(item.get("holding_as_of_date") or "")[:10],
                     item.get("original_amount_minor"), str(item.get("product_currency") or "")])
    return sorted(rows, key=lambda row: [str(value) for value in row])


def holdings_changed_since_analysis(db: Session, mandate: Mandate, analysis: dict, *, as_of: date) -> bool:
    """H-318b P1-5: weicht der heute erfasste Bestand vom Bestand des
    gespeicherten Depot-Checks ab? Nicht vollstaendig bewertbar (z. B. ein neuer
    Titel ohne Marktwert) zaehlt als geaendert -- nie still der alte Stand."""
    stored = stored_snapshot_for_analysis(db, mandate, analysis)
    try:
        current = _depot_snapshot_api().build_depot_snapshot(db, mandate, as_of=as_of)
    except (ValueError, LookupError, DomainError):
        return True
    return _recorded_holdings_fingerprint(current) != _recorded_holdings_fingerprint(stored)


def holdings_changed_note(analysis: dict) -> str:
    """Kundenhinweis (alle Rollen): Stand der Analyse statt «heute»."""
    try:
        stand = date.fromisoformat(str(analysis.get("as_of") or "")[:10]).strftime("%d.%m.%Y")
    except ValueError:
        stand = "unbekannt"
    return (f"Stand der Analyse vom {stand}; der Bestand hat sich seither geändert. Die Zahlen "
            "zum Depot zeigen den Bestand dieses Stands, nicht den heutigen.")


def mandate_has_recorded_holdings(db: Session, mandate: Mandate) -> bool:
    """True, sobald fuer das Mandat ein Depotbestand erfasst ist (neueste
    Holding je Produkt mit Stueckzahl oder Marktwert > 0) -- derselbe Filter
    wie die Bestandsbewertung des Depot-Snapshots. Nur bei ``False`` ist ein
    Depot-Check-PDF ohne Snapshot-Bindung (reine SOLL-Analyse) zulaessig."""
    if mandate_has_recorded_depot_holdings(db, mandate.id):
        return True
    # K3 / N-915-06: auch erfasster Fremdbestand ist ein Depotbestand.
    return has_external_holdings(db, mandate)


def ensure_current_depot_check_analysis(
    db: Session, mandate: Mandate, *, as_of, created_by: str, created_at: str, fx_source=None,
    gate=None, fund_series_binding=None,
) -> tuple[dict, list[tuple[str, str, str]]]:
    """Ein-Klick-PDF: Depot-Snapshot des aktuellen Bestands und Depot-Check dazu
    speichern (beides idempotent: gleicher Inhalt = bestehende Zeile).

    Unvollstaendige Bewertung -> ``ValueError`` mit Grund (kein Snapshot).
    Returns ``(analysis, created)`` mit ``(tabelle, id, hash)`` je neuer Zeile.
    """
    api = _depot_snapshot_api()
    snapshot = api.build_depot_snapshot(db, mandate, as_of=as_of, fx_source=fx_source)
    snapshot_row, snapshot_created = api.persist_depot_snapshot(
        db, snapshot, mandate=mandate, created_by=created_by, created_at=created_at,
    )
    analysis = build_depot_check_analysis(db, mandate, snapshot, gate=gate, fund_series_binding=fund_series_binding)
    row, created = persist_depot_check_analysis(
        db, analysis, mandate=mandate, created_by=created_by, created_at=created_at,
    )
    new_rows = []
    if snapshot_created:
        new_rows.append(("depot_snapshots", snapshot_row.id, snapshot["snapshot_hash"]))
    if created:
        new_rows.append(("depot_check_analysis_snapshots", row.id, analysis["analysis_hash"]))
    return analysis, new_rows
