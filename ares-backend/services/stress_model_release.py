"""A1210-01..04 (Pruefer H-380): Freigabe der Stress-Modellreihe als
DB-Datensatz mit Vier-Augen-Prinzip per Benutzer-ID.

Entscheid (begruendet im PR #1210): Eine Freigabe ist ein Datensatz der
Installation (``stress_model_release_decisions``), nicht mehr ein Eintrag in
einer Datei des Builds. Gruende:

* Vier-Augen an Benutzer-IDs mit der Rolle aus der DB statt an Freitextnamen
  («Jörg Müller» / «Joerg Mueller» waren zwei Personen). DB-CHECK
  ``decided_by <> created_by`` plus ``services.auth.same_person`` (gleiche
  normalisierte E-Mail eines Zweitkontos) beim Entscheid und bei jedem Lesen.
* Pruefwert unfaelschbar: ``decision_sha256`` = HMAC-SHA256 mit einem aus der
  Master-KEK der Installation abgeleiteten Schluessel (eigene Domaene). Wer
  die Zeile ohne den Schluessel aendert, kann den Pruefwert nicht nachrechnen.
  Ein Build-Eintrag koennte keinen Installationsschluessel tragen.
* Die Datei ``config/stress_model_releases.json`` ist nur noch der Vorschlag
  (Modellfassung, vorgeschlagener Pruefzeitraum).

Fail-closed beim Lesen (``stress_model_release_status``): jeder ungueltige
Datensatz (Pruefwert, Schluessel, Status, Inhalt) macht den ganzen Bestand
ungueltig; Datum (A1210-01), strukturierte Punkte (A1210-03) und das
Out-of-sample-Urteil im Pruefzeitraum werden bei JEDEM Lesen neu geprueft.

Restrisiko (im PR genannt): Wer Eigentuemerrechte an der Datenbank hat, kann
Trigger umgehen und einen Widerruf loeschen; eine Freigabe faelschen kann er
ohne den Installationsschluessel nicht.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Any, Mapping, Optional

from sqlalchemy.orm import Session

from core.evidence import SCHEME_V1, canonical_json
from core.reason_codes import DomainError, ReasonCode
from core.stress_model_release_schema import STATUSES
from models.stress_model_release import StressModelReleaseDecision
from models.users import User
from services.auth import is_installation_operator, same_person
from services.optimizer.stress_scenarios import (  # A1210-05: Gate gespeicherter Solver-Stresswerte
    gate_stored_stress_model, is_stress_line_of, stored_stress_model_withheld,
)
from services.tenant_crypto import TenantCryptoError, _configured_master_kek, _resolve_master_kek
from services.market_data import stress_bond_model as sbm
from services.market_data.stress_bond_model import (
    RELEASE_STATUS_PENDING, RELEASE_STATUS_REJECTED, RELEASE_STATUS_RELEASED, RELEASE_STATUS_REVOKED,
    STRESS_MODEL_PACKAGE, StressModelReleaseInvalid, check_decided_on, check_decision_reference,
    check_release_terms, load_release_proposal, package_release_terms, rounding_band, strict_json_loads,
    validation_verdict,
)

RELEASE_SCHEMA = "ares/stress-model-release/2"
_KEY_LABEL = b"Ares\x00ares/stress-model-release/decision-key/1\x00"
_DECISION_DOMAIN = b"Ares\x00ares/stress-model-release/decision/1\x00"
_TERMS_DOMAIN = b"Ares\x00ares/stress-model-release/terms/1\x00"
MAX_TEXT = 200


class ReleaseKeyUnavailable(RuntimeError):
    """Kein Installationsschluessel (fail-closed: keine Freigabe)."""


@lru_cache(maxsize=4)
def _derived_key(raw: str) -> bytes:
    try:
        kek = _resolve_master_kek(raw)
    except (TenantCryptoError, RuntimeError, ValueError) as exc:
        raise ReleaseKeyUnavailable(str(exc)) from exc
    return hmac.new(kek, _KEY_LABEL, hashlib.sha256).digest()


def _release_key() -> tuple[bytes, str]:
    """(Schluessel, Kennung) aus der Master-KEK der Installation."""
    raw = _configured_master_kek()
    if not raw:
        raise ReleaseKeyUnavailable("Kein Installationsschlüssel (Master-KEK) konfiguriert")
    key = _derived_key(raw)
    return key, hashlib.sha256(b"key-id\x00" + key).hexdigest()[:16]


def canonical_terms(terms: Mapping) -> str:
    return canonical_json(terms, scheme=SCHEME_V1)


def terms_sha256(text: str) -> str:
    return hashlib.sha256(_TERMS_DOMAIN + text.encode("utf-8")).hexdigest()


def _decision_record(row: Any, status: str) -> dict:
    return {
        "schema": RELEASE_SCHEMA, "id": row.id, "package": row.package, "model_version": row.model_version,
        "model_sha256": row.model_sha256, "terms_sha256": row.terms_sha256, "committee": row.committee,
        "decided_on": row.decided_on, "decision_reference": row.decision_reference, "status": status,
        "created_by": row.created_by, "created_by_role": row.created_by_role, "created_at": row.created_at,
        "decided_by": row.decided_by, "decided_by_role": row.decided_by_role, "decided_at": row.decided_at,
        "decision_key_id": row.decision_key_id,
    }


def decision_hmac(key: bytes, record: Mapping) -> str:
    return hmac.new(key, _DECISION_DOMAIN + canonical_json(record, scheme=SCHEME_V1).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _text(value: Any, field: str) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text or len(text) > MAX_TEXT:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, f"{field} fehlt oder ist zu lang", http_status=422)
    return text


def _invalid(exc: Exception) -> DomainError:
    return DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=422)


def _model_or_error() -> tuple[dict, dict]:
    model = sbm.current_stress_bond_model()
    if not model:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID,
                          sbm.STRESS_BOND_MODEL_ERROR or "Modellreihe ungültig")
    return model, model["package_data"]


# ---------------------------------------------------------------------------
# Schreiben (nur Installationsbetrieb; die Router-Sperre ist
# ``require_installation_operator``, hier zusaetzlich mit der Rolle aus der DB)
# ---------------------------------------------------------------------------
def _operator_row(db: Session, user: Any) -> User:
    row = db.get(User, str(getattr(user, "id", "") or ""))
    if row is None or row.deleted_at is not None or not row.is_active or not is_installation_operator(row):
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID,
                          "Nur der Betrieb der Installation darf Stress-Modellfreigaben erfassen", http_status=403)
    return row


def propose_stress_model_release(db: Session, user: Any, *, committee: Any, decided_on: Any,
                                 decision_reference: Any, terms: Any) -> StressModelReleaseDecision:
    """Antrag: strukturierte Punkte (A1210-03) und Datum (A1210-01) geprueft;
    der Antrag gibt nie frei."""
    author = _operator_row(db, user)
    model, data = _model_or_error()
    try:
        check_release_terms(terms, data, model["sha256"])
        check_decided_on(decided_on, data)
        reference = check_decision_reference(decision_reference)
    except StressModelReleaseInvalid as exc:
        raise _invalid(exc) from exc
    text = canonical_terms(terms)
    row = StressModelReleaseDecision(
        id=str(uuid.uuid4()), package=STRESS_MODEL_PACKAGE, model_version=model["version"],
        model_sha256=model["sha256"], terms_json=text, terms_sha256=terms_sha256(text),
        committee=_text(committee, "Gremium"), decided_on=decided_on, decision_reference=reference,
        status=RELEASE_STATUS_PENDING, created_by=author.id, created_by_role=str(author.role),
        created_at=_now_iso(),
    )
    db.add(row)
    db.flush()
    return row


def decide_stress_model_release(db: Session, user: Any, release_id: str, *, approve: bool
                                ) -> StressModelReleaseDecision:
    """Freigabe/Ablehnung durch eine ZWEITE Person (Benutzer-ID, normalisierte
    E-Mail eines Zweitkontos); Pruefwert HMAC mit dem Installationsschluessel."""
    approver = _operator_row(db, user)
    row = db.get(StressModelReleaseDecision, str(release_id))
    if row is None or row.status != RELEASE_STATUS_PENDING:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, "Kein offener Antrag", http_status=409)
    if approve and same_person(db, approver.id, row.created_by):
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID,
                          "Antrag und Freigabe von derselben Person (Vier-Augen-Prinzip)", http_status=409)
    if approve:
        model, data = _model_or_error()
        try:
            if (row.model_version, row.model_sha256) != (model["version"], model["sha256"]):
                raise StressModelReleaseInvalid("Antrag betrifft eine andere Modellfassung")
            check_release_terms(strict_json_loads(row.terms_json), data, model["sha256"])
            check_decided_on(row.decided_on, data)
        except (StressModelReleaseInvalid, ValueError) as exc:
            raise _invalid(exc) from exc
    try:
        key, key_id = _release_key()
    except ReleaseKeyUnavailable as exc:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=409) from exc
    status = RELEASE_STATUS_RELEASED if approve else RELEASE_STATUS_REJECTED
    row.decided_by, row.decided_by_role, row.decided_at = approver.id, str(approver.role), _now_iso()
    row.decision_key_id = key_id
    row.decision_sha256 = decision_hmac(key, _decision_record(row, status))
    row.status = status
    db.flush()
    return row


def revoke_stress_model_release(db: Session, user: Any, release_id: str, *, reason: Any
                                ) -> StressModelReleaseDecision:
    """Widerruf (jede berechtigte Person; die sichere Richtung)."""
    actor = _operator_row(db, user)
    row = db.get(StressModelReleaseDecision, str(release_id))
    if row is None or row.status != RELEASE_STATUS_RELEASED:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, "Keine gültige Freigabe", http_status=409)
    row.revoked_by, row.revoked_at = actor.id, _now_iso()
    row.revocation_reason = _text(reason, "Begründung")
    row.status = RELEASE_STATUS_REVOKED
    db.flush()
    return row


# ---------------------------------------------------------------------------
# Lesen (bei jedem Aufruf; die EINE Lesestelle fuer alle Kanaele)
# ---------------------------------------------------------------------------
def _public(row: Any) -> dict:
    return {"id": row.id, "status": row.status, "model_version": row.model_version,
            "model_sha256": row.model_sha256, "committee": row.committee, "decided_on": row.decided_on,
            "decision_reference": row.decision_reference, "created_by": row.created_by,
            "created_by_role": row.created_by_role, "decided_by": row.decided_by,
            "decided_by_role": row.decided_by_role, "decided_at": row.decided_at,
            "decision_sha256": row.decision_sha256, "terms": json.loads(row.terms_json)}


def _check_row(db: Session, row: Any, key: Optional[bytes], key_id: Optional[str]) -> None:
    if row.status not in STATUSES:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Status ungültig")
    try:
        terms = strict_json_loads(row.terms_json)
    except ValueError as exc:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Punkte nicht lesbar ({exc})") from exc
    if canonical_terms(terms) != row.terms_json or terms_sha256(row.terms_json) != row.terms_sha256:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Prüfwert der Punkte passt nicht")
    # A1210-01: jedes Entscheiddatum streng JJJJ-MM-TT und nicht nach heute
    # (Zuerich) -- ein einziger ungueltiger Datensatz sperrt das ganze
    # Verzeichnis; die Grenzen Abruf/Referenzpaket prueft die Freigabe selbst.
    if not isinstance(row.decided_on, str) or not sbm._ISO_DAY.match(row.decided_on):
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum ungültig")
    try:
        day = date.fromisoformat(row.decided_on)
    except ValueError as exc:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum ungültig") from exc
    if day > sbm.zurich_today():
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum liegt in der Zukunft")
    if row.status == RELEASE_STATUS_PENDING:
        return
    if key is None:
        raise ReleaseKeyUnavailable("Kein Installationsschlüssel: Freigaben nicht prüfbar")
    if row.decision_key_id != key_id:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: mit einem anderen Schlüssel entschieden")
    signed = RELEASE_STATUS_RELEASED if row.status == RELEASE_STATUS_REVOKED else row.status
    if not hmac.compare_digest(str(row.decision_sha256 or ""), decision_hmac(key, _decision_record(row, signed))):
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Prüfwert passt nicht zum Entscheid")
    if signed == RELEASE_STATUS_RELEASED and (
            row.decided_by == row.created_by or same_person(db, row.decided_by, row.created_by)):
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Antrag und Freigabe von derselben Person")


def stress_model_release_status(db: Optional[Session], *, model: Optional[Mapping] = None,
                                customer: bool = False) -> dict:
    """Freigabestand der Modellreihe. ``released`` nur mit genau einem
    gueltigen Datensatz ``released`` fuer Version und Hash des Pakets, ohne
    Widerruf, mit gueltigem Datum, Punkten gleich dem Paket und bestandenem
    Out-of-sample-Urteil im Pruefzeitraum. ``model`` (bei ``released``) ist
    die freigegebene Reihe -- die einzige Quelle der Kundenwerte."""
    model = sbm.current_stress_bond_model() if model is None else model
    out = {"released": False, "release": None, "model": None, "validation": None,
           "model_version": (model or {}).get("version"), "model_sha256": (model or {}).get("sha256")}
    if not model:
        return {**out, "status": "model_invalid", "reason": sbm.STRESS_BOND_MODEL_ERROR or "Modellreihe ungültig"}
    if customer and not sbm.out_of_sample_years(model["package_data"], model["sha256"]):
        # Kundenrechnung: ohne unbenutztes Jahr mit Daten kann kein Datensatz
        # freigeben (Pruefzeitraum ohne Daten) -- das Register wird dann nicht
        # gelesen. Die Administration liest es immer (customer=False).
        return {**out, "status": "validation_failed",
                "reason": "Prüfzeitraum ohne Daten: das Modellpaket enthält kein Jahr ausserhalb der "
                          "Kalibrierung mit Modellfenster und veröffentlichtem Indexwert"}
    if db is None:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    rows = (db.query(StressModelReleaseDecision)
            .filter(StressModelReleaseDecision.package == STRESS_MODEL_PACKAGE)
            .order_by(StressModelReleaseDecision.created_at, StressModelReleaseDecision.id).all())
    if not rows:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    key = key_id = None
    if any(r.status != RELEASE_STATUS_PENDING for r in rows):
        try:
            key, key_id = _release_key()
        except ReleaseKeyUnavailable as exc:
            return {**out, "status": "key_unavailable", "reason": str(exc)}
    try:
        for row in rows:
            _check_row(db, row, key, key_id)
    except (StressModelReleaseInvalid, ReleaseKeyUnavailable) as exc:
        return {**out, "status": "ledger_invalid", "reason": str(exc)}
    match = [r for r in rows if (r.model_version, r.model_sha256) == (model["version"], model["sha256"])]
    pending = [_public(r) for r in match if r.status == RELEASE_STATUS_PENDING]
    out["pending"] = pending
    if any(r.status == RELEASE_STATUS_REVOKED for r in match):
        return {**out, "status": "revoked", "reason": "Freigabe widerrufen"}
    released = [r for r in match if r.status == RELEASE_STATUS_RELEASED]
    if not released:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    if len(released) > 1:
        return {**out, "status": "ledger_invalid", "reason": "mehrere Freigaben für dieselbe Modellfassung"}
    row = released[0]
    data = model["package_data"]
    try:
        terms = strict_json_loads(row.terms_json)
        check_release_terms(terms, data, model["sha256"])
        check_decided_on(row.decided_on, data)
    except (StressModelReleaseInvalid, ValueError) as exc:
        return {**out, "status": "ledger_invalid", "reason": str(exc), "release": _public(row)}
    verdict = validation_verdict(data, terms)
    if not verdict["passes"]:
        return {**out, "status": "validation_failed", "reason": verdict["reason"], "release": _public(row),
                "validation": _verdict_view(verdict)}
    return {**out, "released": True, "status": "released", "reason": None, "release": _public(row),
            "model": model, "validation": _verdict_view(verdict)}


def released_model(release: Optional[Mapping]) -> Optional[dict]:
    """Die freigegebene Reihe aus einem Freigabestand (sonst ``None``)."""
    if isinstance(release, Mapping) and release.get("released") is True and release.get("model"):
        return release["model"]
    return None


def _bp(value) -> str:
    return f"{float(value):.2f}"


def _verdict_view(verdict: Mapping) -> dict:
    v = verdict.get("verdict")
    view = {"years": verdict["years"], "passes": verdict["passes"], "missing": verdict.get("missing") or [],
            "reason": verdict.get("reason")}
    if v:
        view.update(max_abs_deviation_bps=_bp(v["max_abs_deviation_bps"]),
                    mean_abs_deviation_bps=_bp(v["mean_abs_deviation_bps"]), bias_bps=_bp(v["bias_bps"]))
    return view


def stress_model_admin_view(db: Session) -> dict:
    """Nur lesende Sicht fuer die Administration (Diagnose): Freigabestand,
    offene Antraege, Vorschlag, Kalibrierung mit Bias, MAE und der
    Rundungsunsicherheit der Referenz (A1210-10, +-5 bp) und die Modellwerte
    je Fenster -- immer mit «nicht freigegeben», solange keine Freigabe gilt."""
    release = stress_model_release_status(db)
    model = sbm.current_stress_bond_model()
    view = {
        "series_key": model["series_key"] if model else None,
        "model_version": release["model_version"], "model_sha256": release["model_sha256"],
        "released": release["released"], "status": release["status"], "reason": release["reason"],
        "release": release["release"], "pending": release.get("pending") or [],
        "validation": release.get("validation"),
        "label": "freigegeben" if release["released"] else "nicht freigegeben",
        "model_error": sbm.STRESS_BOND_MODEL_ERROR,
    }
    try:
        proposal = load_release_proposal()
        view["proposal"] = {"model_version": proposal["model_version"], "model_sha256": proposal["model_sha256"],
                            "matches_model": bool(model) and (proposal["model_version"], proposal["model_sha256"])
                            == (model["version"], model["sha256"]),
                            "terms": (package_release_terms(model["package_data"], model["sha256"],
                                                            proposal["validation_years"]) if model else None)}
    except StressModelReleaseInvalid as exc:
        view["proposal"] = {"error": str(exc)}
    if model:
        v = model["verdict"]
        band = rounding_band(v, model["calibration"])
        view["calibration"] = {
            "years": v["years"], "year_limit_bps": v["year_limit_bps"], "mae_limit_bps": v["mae_limit_bps"],
            "max_abs_deviation_bps": _bp(v["max_abs_deviation_bps"]),
            "max_abs_deviation_year": v["max_abs_deviation_year"],
            "mean_abs_deviation_bps": _bp(v["mean_abs_deviation_bps"]),
            "bias_bps": _bp(v["bias_bps"]),
            # A1210-10: Referenz auf 0.1 % gerundet -> je Jahr [d - 5, d + 5] bp.
            "reference_rounding_bps": band["rounding_bps"],
            "max_abs_deviation_interval_bps": [_bp(x) for x in band["max_abs_deviation_bps"]],
            "mean_abs_deviation_interval_bps": [_bp(x) for x in band["mean_abs_deviation_bps"]],
            "passes_worst_case": band["passes_year_limit_worst_case"] and band["passes_mae_limit_worst_case"],
            "rows": [{"year": r["year"], "model_bps": r["model_bps"], "index_bps": r["index_bps"],
                      "deviation_bps": _bp(r["deviation_exact_bps"]),
                      "deviation_interval_bps": [_bp(r["deviation_exact_bps"] - sbm.REFERENCE_ROUNDING_BPS),
                                                 _bp(r["deviation_exact_bps"] + sbm.REFERENCE_ROUNDING_BPS)]}
                     for r in model["calibration"]],
        }
        view["windows"] = [{"start": s, "end": e, "model_bps": bps} for (s, e), bps in sorted(model["windows"].items())]
    return view


def gate_stored_solver_stress(db: Optional[Session], evaluations: Any, reasoning: Any = None
                              ) -> Optional[tuple[dict, Any]]:
    """A1210-05 (H-380): gespeicherte Solver-Stresswerte beim LESEN -- ``None``,
    wenn kein Eintrag Modellwerte traegt (Freigabestand wird dann nicht
    gelesen); sonst (Auswertung, Begruendungszeilen ohne die zurueckgehaltenen
    Szenarien). Gate und Widerruf wie die Live-Rechnung."""
    if not stored_stress_model_withheld(evaluations):
        return None
    gated, withheld = gate_stored_stress_model(evaluations, stress_model_release_status(db, customer=True))
    if isinstance(reasoning, list):
        reasoning = [line for line in reasoning if not is_stress_line_of(line, withheld)]
    return gated, reasoning
