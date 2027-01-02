"""A1210-01..04 (Pruefer H-380), H-389 (A1210b-01..05): Freigabe der
Stress-Modellreihe als DB-Datensatz mit Vier-Augen-Prinzip.

Entscheid (begruendet im PR #1210): Eine Freigabe ist ein Datensatz der
Installation (``stress_model_release_decisions``), nicht ein Eintrag in einer
Datei des Builds. Die Datei ``config/stress_model_releases.json`` ist nur der
Vorschlag (Modellfassung, Pruefzeitraum); der Pruefzeitraum eines Antrags ist
an sie gebunden (A1210b-11).

Eine Quelle je Regel (CTO-Entscheid H-389):

* Vier-Augen, Konto- und Kompromittierungspruefung = die IC-Freigabe der
  Referenzpakete (``services/optimizer_policy_lifecycle.py``:
  ``decision_actor``, ``same_person_as_earlier_actors``, ``identity_select``;
  Personenregel ``core/person_identity.py``). Beim Lesen prueft eine einzige
  Abfrage Register und beide Konten (auch einer anderen Firma, RLS-Fenster);
  ein nicht lesbares Konto sperrt (fail-closed), ein kompromittiert gemeldetes
  Konto wirkt wie ein Widerruf.
* Siegel = ``core/install_seal.py`` ueber den ganzen Datensatz SAMT Status;
  jeder Statuswechsel siegelt neu und schreibt einen Audit-Eintrag. Ein
  Roh-SQL-Ruecksetzen (z. B. Widerruf -> freigegeben) bricht das Siegel.
  Nach einer KEK-Rotation bleiben alte Siegel pruefbar, solange ihr Schluessel
  im Schluesselring steht (``tenant_master_kek_retired``).

Fail-closed beim Lesen (``stress_model_release_status``): ein ungueltiger
Datensatz (Siegel, Schluessel, Status, Inhalt, Konto) macht den ganzen Bestand
ungueltig; Datum, strukturierte Punkte und das Out-of-sample-Urteil werden bei
JEDEM Lesen neu geprueft. Ein Widerruf sperrt die Modellfassung endgueltig
(eine neue Freigabe braucht eine neue Paketfassung).

H-396 (A1210c-01): Ein frueherer Stand samt Siegel (z. B. «freigegeben» vor
dem Widerruf) ist kein gueltiger Stand mehr. Das Siegel bindet zusaetzlich die
Kennung des Audit-Eintrags, der genau diesen Stand protokolliert (Eintrag der
verketteten Audit-Kette, ``services/audit.py``). Beim Lesen holt DIESELBE
Abfrage den juengsten Status-Eintrag des Datensatzes; gueltig ist der Stand nur,
wenn das Siegel mit dessen Kennung stimmt UND dessen Status gleich dem Status
der Zeile ist. Ein per Roh-SQL nachgezogener Audit-Eintrag hat eine Kennung,
die kein Siegel bindet (ohne Schluessel nicht siegelbar). Das Siegel selbst
verlaesst das Register nicht (weder API noch gespeicherte Bindung).

Restrisiko (im PR genannt): Wer Eigentuemerrechte an der Datenbank hat, kann
einen frueheren Stand nur wiederherstellen, wenn er zusaetzlich die spaeteren
Audit-Eintraege loescht oder umordnet; das bricht die verkettete Audit-Kette
(Sequenz und Vorgaenger-Hash, Pruefung und Anker-Export), nicht das Siegel.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Mapping, Optional

from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import person_identity
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, canonical_json
from core.export_row_notes import register_row_note
from core.install_seal import STRESS_MODEL_RELEASE_DOMAIN, SealInvalid, SealKeyUnavailable
from core.install_seal import seal as install_seal
from core.install_seal import verify as verify_install_seal
from core.customer_terms import DSG_STRESS_MODEL_WITHHELD_TEXT  # H-389 (A1210b-06)
from core.customer_terms import STRESS_REFERENCE_MODEL_SUFFIX, STRESS_STORED_MODEL_WITHHELD_TEXT  # A1210-05
from core.reason_codes import DomainError, ReasonCode
from core.stress_model_release_schema import STATUSES, TABLE
from models.stress_model_release import StressModelReleaseDecision
from models.users import User
from services.audit import log as audit_log
from services.auth import is_installation_operator
from services.install_seal_keys import install_keyring
from services.optimizer_policy_lifecycle import decision_actor, identity_select, same_person_as_earlier_actors
from services.market_data import stress_bond_model as sbm
from services.market_data.stress_bond_model import (
    RELEASE_STATUS_PENDING, RELEASE_STATUS_REJECTED, RELEASE_STATUS_RELEASED, RELEASE_STATUS_REVOKED,
    STRESS_MODEL_PACKAGE, StressModelReleaseInvalid, check_decided_on, check_decision_reference,
    check_release_terms, load_release_proposal, out_of_sample_years, package_release_terms, rounding_band,
    strict_json_loads, validation_verdict,
)

RELEASE_SCHEMA = "ares/stress-model-release/4"  # H-396: + Audit-Eintrag des Stands
MAX_TEXT = 200
OPERATOR_ONLY = "Nur der Betrieb der Installation darf Stress-Modellfreigaben erfassen"
NOT_RELEASABLE_NO_DATA = ("Prüfzeitraum ohne Daten: das Modellpaket enthält kein Jahr ausserhalb der "
                          "Kalibrierung mit Modellfenster und veröffentlichtem Indexwert")
_CACHE_KEY = "ares.stress_model_release.ledger"
_HOOK_FLAG = "ares.stress_model_release.hooks"
_TERMS_DOMAIN = b"Ares\x00ares/stress-model-release/terms/1\x00"


def canonical_terms(terms: Mapping) -> str:
    return canonical_json(terms, scheme=SCHEME_V1)


def terms_sha256(text: str) -> str:
    return hashlib.sha256(_TERMS_DOMAIN + text.encode("utf-8")).hexdigest()


def _seal_text(row: Any, audit_event_id: Optional[str]) -> str:
    """Kanonischer Inhalt des Siegels: der GANZE Datensatz samt Status und
    Widerruf (A1210b-02) und die Kennung des Audit-Eintrags, der diesen Stand
    protokolliert (H-396, A1210c-01)."""
    record = {"audit_event_id": audit_event_id,
        "schema": RELEASE_SCHEMA, "id": row.id, "package": row.package, "model_version": row.model_version,
        "model_sha256": row.model_sha256, "terms_sha256": row.terms_sha256, "committee": row.committee,
        "decided_on": row.decided_on, "decision_reference": row.decision_reference, "status": row.status,
        "created_by": row.created_by, "created_by_role": row.created_by_role, "created_at": row.created_at,
        "decided_by": row.decided_by, "decided_by_role": row.decided_by_role, "decided_at": row.decided_at,
        "revoked_by": row.revoked_by, "revoked_at": row.revoked_at, "revocation_reason": row.revocation_reason,
    }
    return canonical_json(record, scheme=SCHEME_V1)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _text(value: Any, field: str) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text or len(text) > MAX_TEXT:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, f"{field} fehlt oder ist zu lang", http_status=422)
    return text


def _invalid(exc: Exception) -> DomainError:
    return DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=422)


def _release_conflict(message: str) -> DomainError:
    return DomainError(ReasonCode.STRESS_MODEL_RELEASE_CONFLICT, message, http_status=409)


def _model_or_error() -> tuple[dict, dict]:
    model = sbm.current_stress_bond_model()
    if not model:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID,
                          sbm.STRESS_BOND_MODEL_ERROR or "Modellreihe ungültig")
    return model, model["package_data"]


def proposal_terms(model: Mapping) -> dict:
    """Die acht Punkte des Vorschlags fuer diese Modellfassung (A1210b-11:
    Pruefzeitraum = ``validation_years`` der Vorschlagsdatei)."""
    proposal = load_release_proposal()
    if (proposal["model_version"], proposal["model_sha256"]) != (model["version"], model["sha256"]):
        raise StressModelReleaseInvalid("Die Vorschlagsdatei nennt eine andere Modellfassung")
    return package_release_terms(model["package_data"], model["sha256"], proposal["validation_years"])


def not_releasable_reason(model: Mapping) -> Optional[str]:
    """A1210b-04: Grund, warum diese Modellfassung nicht freigebbar ist (oder
    ``None``) -- dieselbe Regel fuer Antrag, Entscheid und Administration."""
    if not out_of_sample_years(model["package_data"], model["sha256"]):
        return NOT_RELEASABLE_NO_DATA
    try:
        terms = proposal_terms(model)
    except StressModelReleaseInvalid as exc:
        return str(exc)
    verdict = validation_verdict(model["package_data"], terms)
    return None if verdict["passes"] else verdict["reason"]


def _check_terms_of(terms: Any, model: Mapping) -> None:
    """Punkte = Paket UND Pruefzeitraum = Vorschlag (A1210-03, A1210b-11)."""
    check_release_terms(terms, model["package_data"], model["sha256"])
    if terms["validation_period"]["years"] != proposal_terms(model)["validation_period"]["years"]:
        raise StressModelReleaseInvalid("Prüfzeitraum weicht vom Vorschlag ab (config/stress_model_releases.json)")


# ---------------------------------------------------------------------------
# Register lesen: EINE Abfrage fuer Register und Konten, Cache je Transaktion
# ---------------------------------------------------------------------------
_LEDGER_SQL = (
    "SELECT r.id, r.package, r.model_version, r.model_sha256, r.terms_json, r.terms_sha256, r.committee, "
    "r.decided_on, r.decision_reference, r.status, r.created_by, r.created_by_role, r.created_at, "
    "r.decided_by, r.decided_by_role, r.decided_at, r.revoked_by, r.revoked_at, r.revocation_reason, "
    "r.seal_key_id, r.seal_sha256, "
    "a.id AS audit_event_id, a.new_value AS audit_status, "
    "uc.id AS creator_id, uc.email AS creator_email, uc.compromised_since AS creator_compromised_since, "
    "uc.full_name AS creator_name, ud.full_name AS decider_name, "
    "ud.id AS decider_id, ud.email AS decider_email, ud.compromised_since AS decider_compromised_since "
    f"FROM {TABLE} r LEFT JOIN users uc ON uc.id = r.created_by LEFT JOIN users ud ON ud.id = r.decided_by "
    # H-396 (A1210c-01): juengster Status-Eintrag des Datensatzes in der Audit-Kette -- im selben JOIN.
    "LEFT JOIN audit_log a ON a.id = (SELECT a2.id FROM audit_log a2 WHERE a2.table_name = :table "
    "AND a2.record_id = r.id AND a2.field_name = 'status' ORDER BY a2.sequence DESC, a2.id DESC LIMIT 1) "
    "WHERE r.package = :package ORDER BY r.created_at, r.id"
)


def _drop_cache(session: Session, *_args: Any) -> None:
    info = getattr(session, "info", None)
    if info is not None:
        info.pop(_CACHE_KEY, None)


def _install_hooks(db: Session) -> None:
    """Der Cache gilt hoechstens bis zum Ende der Transaktion (Commit,
    Rollback): ein Widerruf wirkt ab der naechsten Anfrage."""
    info = db.info
    if info.get(_HOOK_FLAG):
        return
    info[_HOOK_FLAG] = True
    for name in ("after_commit", "after_rollback", "after_soft_rollback"):
        event.listen(db, name, _drop_cache)

    def _outer_end(session, transaction):
        if getattr(transaction, "parent", None) is None:
            _drop_cache(session)

    event.listen(db, "after_transaction_end", _outer_end)


def _ledger(db: Session) -> list:
    """Register samt beiden Konten -- eine Abfrage je Transaktion (A1210b-03)."""
    info = getattr(db, "info", None)
    if isinstance(info, dict) and _CACHE_KEY in info:
        return info[_CACHE_KEY]
    rows = [SimpleNamespace(**dict(r._mapping))
            for r in identity_select(db, _LEDGER_SQL, {"package": STRESS_MODEL_PACKAGE, "table": TABLE})]
    if isinstance(info, dict):
        _install_hooks(db)
        info[_CACHE_KEY] = rows
    return rows


def _compromised(row: Any) -> bool:
    """Beteiligtes Konto fuer einen Zeitpunkt vor seiner Handlung als
    kompromittiert gemeldet (Regel der IC-Freigabe, ``RELEASE_COMPROMISE_SQL``)."""
    return (person_identity.is_compromised_at(row.creator_compromised_since, row.created_at)
            or (row.decided_by is not None
                and person_identity.is_compromised_at(row.decider_compromised_since, row.decided_at)))


def _check_row(row: Any, ring: Any) -> None:
    if row.status not in STATUSES:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Status ungültig")
    try:
        terms = strict_json_loads(row.terms_json)
    except ValueError as exc:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Punkte nicht lesbar ({exc})") from exc
    if canonical_terms(terms) != row.terms_json or terms_sha256(row.terms_json) != row.terms_sha256:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Prüfwert der Punkte passt nicht")
    # A1210-01: jedes Entscheiddatum streng JJJJ-MM-TT und nicht nach heute (Zuerich).
    if not isinstance(row.decided_on, str) or not sbm._ISO_DAY.match(row.decided_on):
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum ungültig")
    try:
        day = date.fromisoformat(row.decided_on)
    except ValueError as exc:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum ungültig") from exc
    if day > sbm.zurich_today():
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Entscheiddatum liegt in der Zukunft")
    try:
        verify_install_seal(ring, STRESS_MODEL_RELEASE_DOMAIN, _seal_text(row, row.audit_event_id),
                            row.seal_key_id, row.seal_sha256)
    except SealKeyUnavailable as exc:
        raise StressModelReleaseInvalid(
            f"Datensatz {row.id}: {exc} (nach einer Schlüsselrotation den früheren Schlüssel in "
            "TENANT_MASTER_KEK_RETIRED führen)") from exc
    except SealInvalid as exc:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Siegel passt nicht zum Datensatz") from exc
    if row.audit_event_id is None or row.audit_status != row.status:
        # H-396 (A1210c-01): der Stand muss der juengste protokollierte sein.
        raise StressModelReleaseInvalid(
            f"Datensatz {row.id}: Status passt nicht zum letzten Audit-Eintrag (fail-closed)")
    if row.creator_id is None:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Konto des Antrags nicht lesbar (fail-closed)")
    if row.status == RELEASE_STATUS_PENDING:
        return
    if row.decider_id is None:
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Konto des Entscheids nicht lesbar (fail-closed)")
    if person_identity.same_natural_person(row.created_by, row.creator_email, row.decided_by, row.decider_email):
        raise StressModelReleaseInvalid(f"Datensatz {row.id}: Antrag und Entscheid von derselben Person")


ACCOUNT_UNREADABLE = "Konto nicht lesbar"


def _account_label(account_id: Any, name: Any, email: Any) -> Optional[str]:
    """H-396 (A1210c-17): Anzeigename und E-Mail aus DEMSELBEN Register-JOIN;
    ein nicht lesbares Konto heisst so (nie eine erfundene Angabe)."""
    if account_id is None:
        return ACCOUNT_UNREADABLE
    return f"{' '.join(str(name or '').split()) or '—'} ({email or '—'})"


def _public(row: Any) -> dict:
    return {"id": row.id, "status": row.status, "model_version": row.model_version,
            "created_by_label": _account_label(row.creator_id, row.creator_name, row.creator_email),
            "decided_by_label": (None if row.decided_by is None
                                 else _account_label(row.decider_id, row.decider_name, row.decider_email)),
            "model_sha256": row.model_sha256, "committee": row.committee, "decided_on": row.decided_on,
            "decision_reference": row.decision_reference, "created_by": row.created_by,
            "created_by_role": row.created_by_role, "decided_by": row.decided_by,
            "decided_by_role": row.decided_by_role, "decided_at": row.decided_at,
            "terms": json.loads(row.terms_json)}  # H-396: ohne Siegel (verlaesst das Register nicht)


def stress_model_release_status(db: Optional[Session], *, model: Optional[Mapping] = None,
                                customer: bool = False) -> dict:
    """Freigabestand der Modellreihe. ``released`` nur mit genau einem
    gueltigen Datensatz ``released`` fuer Version und Hash des Pakets, ohne
    Widerruf, ohne kompromittiertes Konto, mit gueltigem Datum, Punkten gleich
    dem Paket und bestandenem Out-of-sample-Urteil im Pruefzeitraum. ``model``
    (bei ``released``) ist die freigegebene Reihe -- die einzige Quelle der
    Kundenwerte."""
    model = sbm.current_stress_bond_model() if model is None else model
    out = {"released": False, "release": None, "model": None, "validation": None,
           "model_version": (model or {}).get("version"), "model_sha256": (model or {}).get("sha256")}
    if not model:
        return {**out, "status": "model_invalid", "reason": sbm.STRESS_BOND_MODEL_ERROR or "Modellreihe ungültig"}
    if customer and not out_of_sample_years(model["package_data"], model["sha256"]):
        # Kundenrechnung: ohne unbenutztes Jahr mit Daten kann kein Datensatz
        # freigeben -- das Register wird dann nicht gelesen (Budget).
        return {**out, "status": "validation_failed", "reason": NOT_RELEASABLE_NO_DATA}
    if db is None:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    rows = _ledger(db)
    if not rows:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    try:
        ring = install_keyring()
    except SealKeyUnavailable as exc:
        return {**out, "status": "key_unavailable", "reason": str(exc)}
    try:
        for row in rows:
            _check_row(row, ring)
    except StressModelReleaseInvalid as exc:
        return {**out, "status": "ledger_invalid", "reason": str(exc)}
    match = [r for r in rows if (r.model_version, r.model_sha256) == (model["version"], model["sha256"])]
    out["pending"] = [_public(r) for r in match if r.status == RELEASE_STATUS_PENDING]
    if any(r.status == RELEASE_STATUS_REVOKED for r in match):
        return {**out, "status": "revoked", "reason": "Freigabe widerrufen"}
    released = [r for r in match if r.status == RELEASE_STATUS_RELEASED]
    if not released:
        return {**out, "status": "not_released", "reason": "kein Freigabedatensatz für Version und Hash des Pakets"}
    if len(released) > 1:
        return {**out, "status": "ledger_invalid", "reason": "mehrere Freigaben für dieselbe Modellfassung"}
    row = released[0]
    if _compromised(row):
        return {**out, "status": "compromised", "release": _public(row),
                "reason": "Ein beteiligtes Konto ist als kompromittiert gemeldet (wirkt wie ein Widerruf)"}
    data = model["package_data"]
    try:
        terms = strict_json_loads(row.terms_json)
        _check_terms_of(terms, model)
        check_decided_on(row.decided_on, data)
    except (StressModelReleaseInvalid, ValueError) as exc:
        return {**out, "status": "ledger_invalid", "reason": str(exc), "release": _public(row)}
    verdict = validation_verdict(data, terms)
    if not verdict["passes"]:
        return {**out, "status": "validation_failed", "reason": verdict["reason"], "release": _public(row),
                "validation": _verdict_view(verdict)}
    return {**out, "released": True, "status": "released", "reason": None, "release": _public(row),
            "model": model, "validation": _verdict_view(verdict)}


# ---------------------------------------------------------------------------
# Schreiben (nur Installationsbetrieb; Router-Sperre ``require_installation_operator``,
# hier zusaetzlich der IC-Baustein: aktives, nicht kompromittiertes Konto, Rolle aus der DB)
# ---------------------------------------------------------------------------
def _actor(db: Session, user: Any) -> User:
    return decision_actor(db, user, role_allowed=is_installation_operator, role_denied=OPERATOR_ONLY,
                          account_model=User)


def _reseal(row: StressModelReleaseDecision) -> str:
    """Siegelt den neuen Stand und gibt die Kennung des Audit-Eintrags zurueck,
    den das Siegel bindet (H-396: ``_audit`` schreibt genau diesen Eintrag)."""
    audit_event_id = str(uuid.uuid4())
    try:
        row.seal_key_id, row.seal_sha256 = install_seal(install_keyring(), STRESS_MODEL_RELEASE_DOMAIN,
                                                        _seal_text(row, audit_event_id))
    except SealKeyUnavailable as exc:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=409) from exc
    return audit_event_id


def _audit(db: Session, actor: User, row: Any, action: str, old: Optional[str], audit_event_id: str) -> None:
    """Jeder Statuswechsel in die verkettete Audit-Kette (A1210b-02) -- unter
    der Kennung, die das Siegel des Stands bindet (H-396, A1210c-01)."""
    audit_log(db, user_id=actor.id, user_name=str(actor.full_name or actor.username or actor.id),
              table_name=TABLE, record_id=row.id, action=action, field_name="status",
              old_value=old, new_value=row.status, tenant_id=getattr(actor, "tenant_id", None),
              entry_id=audit_event_id)


def _checked_row(db: Session, release_id: str) -> Any:
    """Der Datensatz aus dem Register, Siegel geprueft (fail-closed)."""
    found = [r for r in _ledger(db) if r.id == str(release_id)]
    if not found:
        raise _release_conflict("Kein solcher Datensatz")
    try:
        _check_row(found[0], install_keyring())
    except SealKeyUnavailable as exc:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=409) from exc
    except StressModelReleaseInvalid as exc:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, str(exc), http_status=409) from exc
    return found[0]


def propose_stress_model_release(db: Session, user: Any, *, committee: Any, decided_on: Any,
                                 decision_reference: Any, terms: Any) -> StressModelReleaseDecision:
    """Antrag: strukturierte Punkte (A1210-03), Pruefzeitraum = Vorschlag
    (A1210b-11), Datum (A1210-01); ein nicht freigebbares Paket sperrt schon
    hier mit Grund (A1210b-04). Der Antrag gibt nie frei."""
    author = _actor(db, user)
    model, data = _model_or_error()
    try:
        _check_terms_of(terms, model)
        check_decided_on(decided_on, data)
        reference = check_decision_reference(decision_reference)
    except StressModelReleaseInvalid as exc:
        raise _invalid(exc) from exc
    reason = not_releasable_reason(model)
    if reason:
        raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID, f"Modellfassung nicht freigebbar: {reason}",
                          http_status=422)
    same = [r for r in _ledger(db) if (r.model_version, r.model_sha256) == (model["version"], model["sha256"])]
    if any(r.status == RELEASE_STATUS_REVOKED for r in same):
        raise _release_conflict("Diese Modellfassung wurde widerrufen; eine neue Freigabe braucht eine neue Paketfassung")
    if any(r.status in (RELEASE_STATUS_PENDING, RELEASE_STATUS_RELEASED) for r in same):
        raise _release_conflict("Für diese Modellfassung besteht bereits ein offener oder freigegebener Datensatz")
    text = canonical_terms(terms)
    row = StressModelReleaseDecision(
        id=str(uuid.uuid4()), package=STRESS_MODEL_PACKAGE, model_version=model["version"],
        model_sha256=model["sha256"], terms_json=text, terms_sha256=terms_sha256(text),
        committee=_text(committee, "Gremium"), decided_on=decided_on, decision_reference=reference,
        status=RELEASE_STATUS_PENDING, created_by=author.id, created_by_role=str(author.role),
        created_at=_now_iso(),
    )
    event_id = _reseal(row)
    try:
        with db.begin_nested():  # A1182e: lesen, dann einfuegen -- der Teilindex faengt den Gleichzeitigen
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        _drop_cache(db)  # erneut lesen: der Konflikt ist jetzt sichtbar
        raise_if_check_violation(exc)  # CHECK-Verstoss ist kein Konflikt (zentraler 422)
        raise _release_conflict("Für diese Modellfassung besteht bereits ein offener oder freigegebener Datensatz") from exc
    _audit(db, author, row, "CREATE", None, event_id)
    _drop_cache(db)
    return row


def decide_stress_model_release(db: Session, user: Any, release_id: str, *, approve: bool
                                ) -> StressModelReleaseDecision:
    """Freigabe oder Ablehnung durch eine ZWEITE Person (IC-Baustein, auch
    gegen ein Zweitkonto; keine Selbstablehnung, A1210b-10)."""
    approver = _actor(db, user)
    checked = _checked_row(db, release_id)
    if checked.status != RELEASE_STATUS_PENDING:
        raise _release_conflict("Kein offener Antrag")
    if same_person_as_earlier_actors(db, approver, (checked.created_by,)):
        raise DomainError(ReasonCode.IC_FOUR_EYES_REQUIRED,
                          "Antrag und Entscheid von derselben Person (Vier-Augen-Prinzip)", http_status=409)
    if person_identity.is_compromised_at(checked.creator_compromised_since, checked.created_at):
        raise DomainError(ReasonCode.IC_FOUR_EYES_REQUIRED,
                          "Das Konto des Antrags ist als kompromittiert gemeldet; der Antrag muss neu erfasst werden",
                          http_status=409)
    if approve:
        model, data = _model_or_error()
        try:
            if (checked.model_version, checked.model_sha256) != (model["version"], model["sha256"]):
                raise StressModelReleaseInvalid("Antrag betrifft eine andere Modellfassung")
            _check_terms_of(strict_json_loads(checked.terms_json), model)
            check_decided_on(checked.decided_on, data)
        except (StressModelReleaseInvalid, ValueError) as exc:
            raise _invalid(exc) from exc
        reason = not_releasable_reason(model)
        if reason:
            raise DomainError(ReasonCode.STRESS_MODEL_RELEASE_INVALID,
                              f"Modellfassung nicht freigebbar: {reason}", http_status=422)
    row = db.get(StressModelReleaseDecision, checked.id)
    row.decided_by, row.decided_by_role, row.decided_at = approver.id, str(approver.role), _now_iso()
    row.status = RELEASE_STATUS_RELEASED if approve else RELEASE_STATUS_REJECTED
    event_id = _reseal(row)
    db.flush()
    _audit(db, approver, row, "APPROVE" if approve else "UPDATE", RELEASE_STATUS_PENDING, event_id)
    _drop_cache(db)
    return row


def revoke_stress_model_release(db: Session, user: Any, release_id: str, *, reason: Any
                                ) -> StressModelReleaseDecision:
    """Widerruf (jede berechtigte Person; die sichere Richtung). Sperrt die
    Modellfassung endgueltig; der Datensatz wird mit Status «widerrufen» neu
    gesiegelt (A1210b-02)."""
    actor = _actor(db, user)
    checked = _checked_row(db, release_id)
    if checked.status != RELEASE_STATUS_RELEASED:
        raise _release_conflict("Keine gültige Freigabe")
    text = _text(reason, "Begründung")
    row = db.get(StressModelReleaseDecision, checked.id)
    row.revoked_by, row.revoked_at, row.revocation_reason = actor.id, _now_iso(), text
    row.status = RELEASE_STATUS_REVOKED
    event_id = _reseal(row)
    db.flush()
    _audit(db, actor, row, "UPDATE", RELEASE_STATUS_RELEASED, event_id)
    _drop_cache(db)
    return row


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
    Freigebbarkeit (A1210b-04), offene Antraege, Vorschlag, Kalibrierung mit
    Bias, MAE und der Rundungsunsicherheit der Referenz (A1210-10, +-5 bp) und
    die Modellwerte je Fenster -- immer mit «nicht freigegeben», solange keine
    Freigabe gilt."""
    release = stress_model_release_status(db)
    model = sbm.current_stress_bond_model()
    blocked = not_releasable_reason(model) if model else None
    view = {
        "series_key": model["series_key"] if model else None,
        "model_version": release["model_version"], "model_sha256": release["model_sha256"],
        "released": release["released"], "status": release["status"], "reason": release["reason"],
        "releasable": model is not None and blocked is None,
        "not_releasable_reason": blocked,
        "release": release["release"], "pending": release.get("pending") or [],
        "validation": release.get("validation"),
        "label": ("freigegeben" if release["released"] else
                  "nicht freigebbar" if blocked else "nicht freigegeben"),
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


# ---------------------------------------------------------------------------
# Gespeicherte Solver-Stresswerte: EIN Gate beim Lesen (A1210-05, A1210b-06)
# ---------------------------------------------------------------------------
def _model_binding_valid(tag: Mapping, release: Mapping | None) -> bool:
    """Bindung = Fassung, Hash und Freigabe-ID (H-396: ohne Siegel). Eine ID
    ist hoechstens einmal «freigegeben» (Trigger: nur Antrag -> freigegeben,
    freigegeben -> widerrufen); ob sie es HEUTE ist, entscheidet das Register."""
    rel = (release or {}).get("release") or {}
    return bool(release and release.get("released") is True and tag.get("release_id")
                and (tag.get("model_version"), tag.get("model_sha256"), tag.get("release_id"))
                == (release.get("model_version"), release.get("model_sha256"), rel.get("id")))


def stored_stress_model_withheld(parsed: Mapping | None) -> bool:
    """Braucht die gespeicherte Auswertung den Freigabestand? (nur dann lesen)"""
    return isinstance(parsed, Mapping) and any(
        isinstance(e, Mapping) and e.get("available") is True
        and (isinstance(e.get("stress_model"), Mapping) or _legacy_model_entry(e))
        for e in parsed.values())


def _legacy_model_entry(entry: Mapping) -> bool:
    """Altbestand (vor A1210-05, ohne Bindungsschluessel) mit Modellquelle."""
    return "stress_model" not in entry and STRESS_REFERENCE_MODEL_SUFFIX in str(entry.get("source_note") or "")


def gate_stored_stress_model(parsed: Mapping, release: Mapping | None) -> tuple[dict, set[str]]:
    """A1210-05 (H-380): gespeicherte Solver-Auswertungen unterliegen beim
    LESEN demselben Gate und Widerruf wie die Live-Rechnung. Ein Szenario mit
    Modellwerten (``stress_model``: Fassung und Freigabe zur Zeit der
    Rechnung) bleibt nur, wenn heute genau diese Freigabe gilt; Altbestand
    ohne Bindung (Modellquelle im Hinweis) wird zurueckgehalten. Rueckgabe:
    (Auswertung, zurueckgehaltene Szenario-Ids); gespeichert bleibt alles."""
    out: dict = {}
    withheld: set[str] = set()
    for name, entry in parsed.items():
        entry = dict(entry) if isinstance(entry, Mapping) else {}
        tag = entry.get("stress_model")
        legacy = _legacy_model_entry(entry)
        if entry.get("available") is True and (legacy or (isinstance(tag, Mapping)
                                                           and not _model_binding_valid(tag, release))):
            withheld.add(str(name))
            entry = {"scenario_name": name, "available": False, "reason_code": ReasonCode.STRESS_MODEL_NOT_RELEASED,
                     "message": STRESS_STORED_MODEL_WITHHELD_TEXT, "label": entry.get("label"),
                     "period": entry.get("period"), "reference_currency": entry.get("reference_currency"),
                     "currency_converted": False}
        out[name] = entry
    return out, withheld


def is_stress_line_of(line: Any, scenario_ids: set[str]) -> bool:
    """Begruendungszeile eines zurueckgehaltenen Szenarios (A1210-05)."""
    return isinstance(line, str) and any(line.startswith(f"Stress '{sid}'") for sid in scenario_ids)


def gate_stored_solver_stress(db: Optional[Session], evaluations: Any, reasoning: Any = None
                              ) -> Optional[tuple[dict, Any]]:
    """``None``, wenn nichts zurueckzuhalten ist (ohne Modellwerte wird der
    Freigabestand nicht gelesen); sonst (Auswertung, Begruendungszeilen ohne die
    zurueckgehaltenen Szenarien). Gate und Widerruf wie die Live-Rechnung.
    Leser: ``build_target_payload_from_allocation`` (Payload aller Kanaele),
    ``gate_stored_solver_stress_json`` (gespeicherte Zeilen) und die
    DSG-Auskunft (``stored_solver_stress_withheld``)."""
    if not stored_stress_model_withheld(evaluations):
        return None
    gated, withheld = gate_stored_stress_model(evaluations, stress_model_release_status(db, customer=True))
    if not withheld:
        return None  # heute gueltig freigegeben: unveraendert
    if isinstance(reasoning, list):
        reasoning = [line for line in reasoning if not is_stress_line_of(line, withheld)]
    return gated, reasoning


def _json_or_none(raw: Any) -> Any:
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


def gate_stored_solver_stress_json(db: Optional[Session], stress_json: Any, reasoning_json: Any
                                   ) -> Optional[tuple[str, Optional[str]]]:
    """Dasselbe Gate fuer gespeicherte JSON-Spalten (Soll-Allokation,
    Optimiererlauf): ``None`` = unveraendert; sonst (Stress-JSON,
    Begruendungs-JSON oder ``None``)."""
    parsed = _json_or_none(stress_json)
    if not isinstance(parsed, Mapping):
        return None
    lines = _json_or_none(reasoning_json)
    gated = gate_stored_solver_stress(db, parsed, lines)
    if gated is None:
        return None
    return (json.dumps(gated[0], ensure_ascii=False, sort_keys=True),
            json.dumps(gated[1], ensure_ascii=False) if isinstance(gated[1], list) else None)


# H-297 A4: Begruendungszeilen des Solvers mit Stresskennzahlen (historisches
# Etikett). H-396 (A1210c-02): die EINE Regel fuer jede Ausgabe gespeicherter
# Solver-Begruendungen (Strategie-Antworten, Methodologie des Berichts).
SOLVER_STRESS_LINE_PREFIXES = ("Stress '", "Stress-Auswertung")


def without_solver_stress_lines(value: Any) -> Any:
    """Begruendung ohne Solver-Stresszeilen (Listen und verschachtelte Dicts)."""
    if isinstance(value, list):
        return [without_solver_stress_lines(v) for v in value
                if not (isinstance(v, str) and v.startswith(SOLVER_STRESS_LINE_PREFIXES))]
    if isinstance(value, dict):
        return {k: without_solver_stress_lines(v) for k, v in value.items()}
    return value


def stored_solver_reasoning(db: Optional[Session], stress_json: Any, reasoning_json: Any, *,
                            customer_release: bool) -> list:
    """Gespeicherte Solver-Begruendung fuer eine Ausgabe (H-396, A1210c-02):
    ohne Kundenfreigabe der Stresszahlen (``config.backtest_customer_release``,
    vom Aufrufer) ohne Stresszeilen; mit Freigabe ueber das Modell-Gate
    (``gate_stored_solver_stress_json``, Widerruf wirkt)."""
    lines = _json_or_none(reasoning_json)
    if not isinstance(lines, list):
        return []
    if customer_release is not True:
        return without_solver_stress_lines(lines)
    gated = gate_stored_solver_stress_json(db, stress_json, reasoning_json)
    if gated is None:
        return lines
    return _json_or_none(gated[1]) or []


def stored_solver_stress_withheld(db: Optional[Session], stress_json: Any) -> list[str]:
    """DSG-Auskunft: Szenarien, deren gespeicherte Modellwerte heute ohne
    gueltige Freigabe sind (der Rohwert bleibt im Export)."""
    parsed = _json_or_none(stress_json)
    if not isinstance(parsed, Mapping):
        return []
    if not stored_stress_model_withheld(parsed):
        return []
    return sorted(gate_stored_stress_model(parsed, stress_model_release_status(db, customer=True))[1])


def _dsg_export_note(db: Optional[Session], row: Mapping) -> Optional[dict]:
    """DSG-Auskunft (A1210b-06): gespeicherte Modellwerte ohne heute gueltige
    Freigabe als «zurückgehalten, Grund …»; der Rohwert bleibt im Export."""
    withheld = stored_solver_stress_withheld(db, row.get("stress_evaluations_json"))
    if not withheld:
        return None
    return {"stress_evaluations_withheld": {sid: DSG_STRESS_MODEL_WITHHELD_TEXT for sid in withheld}}


register_row_note("target_allocations", _dsg_export_note)
