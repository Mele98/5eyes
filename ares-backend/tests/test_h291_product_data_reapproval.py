"""Codex H-291 3.1 (#1072 x #1073): wesentlich geaenderte Produktdaten wirken
in keinem Kundenpfad vor ihrer erneuten Vier-Augen-Freigabe.

Vorher: Import (Teilimport, Alias-Ziel) legte bei einer wesentlichen Aenderung
zwar einen Entwurf an, die alte Freigabe galt aber sofort fuer die NEUEN Daten;
``PUT /products/{id}`` und die Referenzdaten-Uebernahme legten nicht einmal
einen Entwurf an.

Jetzt (Variante b, fail-closed): die freigegebene Regel ist ab der Aenderung
ausgesetzt (Status ``approved``, ``valid_to`` = Aenderungszeitpunkt). Bis eine
andere Person den Entwurf der aendernden Person freigibt, sperren Empfehlung,
Finalisierung, PDF, Signatur, Handoff und Publikation typisiert mit
``PRODUCT_DATA_REAPPROVAL_REQUIRED``. Nicht wesentliche Aenderungen sperren nie.

Abnahme (Codex): 1. Sperre vor Freigabe, 2. unveraendertes Kontrollprodukt
nutzbar, 3. keine verschraenkte Freigabe/Aenderung, 4. Archiv-Replay gleicher
Hash, 5. nach der Freigabe gilt die neue Fassung. Alle Namen/Werte sind
fiktive Testwerte.
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
for _path in (BACKEND, BACKEND / "tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from core.reason_codes import DomainError, ReasonCode  # noqa: E402
from models.product_eligibility import ProductEligibilityRule  # noqa: E402
from models.review import Product  # noqa: E402
from models.users import User  # noqa: E402
from tests.test_rol_b_role_followups import (  # noqa: E402,F401 -- Fixtures
    _approve,
    _clone_user,
    _h,
    _seen,
    _token,
    elig,
)
from tests.test_ccx_p4_allocation_publish import (  # noqa: E402,F401 -- Fixtures
    _finalizable_run,
    _finalize,
    _finalized,
    _mandate,
    _overview,
    _publish,
    _second_approver,
    session_factory,
)

CODE = ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value
STALE = ReasonCode.PRODUCT_DATA_CHANGED_AFTER_CALCULATION.value
MISMATCH = ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_MISMATCH.value


# ------------------------------------------------------------------ Helfer
def _fund(api, name: str, isin: str) -> str:
    created = api.post("/products", headers=_h("admin"), json={
        "product_name": name, "product_type": "Fonds", "asset_class": "Aktien", "currency": "CHF",
        "isin": isin, "ter_bps": 20, "suitability_profile_from": 2, "suitability_profile_to": 7,
    })
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _approved_fund(api, name: str, isin: str) -> str:
    pid = _fund(api, name, isin)
    resp = _approve(api, "reviewer", pid, _seen(api, pid))
    assert resp.status_code == 200, resp.text
    return pid


def _decision(factory, pid):
    from services.product_eligibility import evaluate_product_eligibility

    with factory() as db:
        return evaluate_product_eligibility(
            db, product=db.get(Product, pid), service_mode="investment_advice", score_bucket=5,
            aggregated_weight_bps=1000, source_sub_allocations=[], jurisdiction="CH", tenant_id="f-a",
        )


def _eligible_candidate(factory, pid) -> bool:
    from services.product_eligibility import is_eligible_candidate

    with factory() as db:
        return is_eligible_candidate(db, db.get(Product, pid), service_mode="investment_advice", score_bucket=5,
                                     jurisdiction="CH", tenant_id="f-a")


def _rules(factory, pid):
    with factory() as db:
        return db.query(ProductEligibilityRule).filter_by(product_id=pid).order_by(
            ProductEligibilityRule.created_at, ProductEligibilityRule.id).all()


def _replay(factory, pid, as_of):
    """Point-in-Time (Archiv-Replay): welche Regel galt zum Stichtag?"""
    from services.product_eligibility import resolve_active_rules_for_product

    with factory() as db:
        return [(r.id, r.rule_hash) for r in resolve_active_rules_for_product(
            db, db.get(Product, pid), jurisdiction="CH", tenant_id="f-a", as_of=as_of)]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------- Zerlegung der Felder
def test_material_field_partition_is_closed_over_the_product_columns():
    from services.product_eligibility import (
        PRODUCT_DATA_ADMINISTRATIVE_FIELDS,
        PRODUCT_DATA_MATERIAL_FIELDS,
        PRODUCT_DATA_NON_MATERIAL_FIELDS,
    )

    columns = {column.name for column in Product.__table__.columns}
    material = set(PRODUCT_DATA_MATERIAL_FIELDS)
    assert PRODUCT_DATA_NON_MATERIAL_FIELDS <= columns and PRODUCT_DATA_ADMINISTRATIVE_FIELDS <= columns
    assert not (PRODUCT_DATA_NON_MATERIAL_FIELDS & PRODUCT_DATA_ADMINISTRATIVE_FIELDS)
    assert material | PRODUCT_DATA_NON_MATERIAL_FIELDS | PRODUCT_DATA_ADMINISTRATIVE_FIELDS == columns
    # Kosten, Waehrung, Anlageklasse, Absicherung, Retrozession und Kennungen sind wesentlich.
    assert {"ter_bps", "currency", "asset_class", "sub_asset_class", "is_hedged", "retrocession_bps", "isin",
            "symbol", "liquidity_tier", "jurisdiction"} <= material


# ------------------------------------------ 1, 2, 4, 5 ueber PUT (vorher Luecke)
def test_put_material_change_blocks_every_rule_path_until_a_second_person_approves(elig):
    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Fiktiv", "ZZ0000H29112")
    control = _approved_fund(api, "Kontrollfonds H291 Fiktiv", "ZZ0000H29120")
    (approved,) = _rules(factory, pid)
    before = _decision(factory, pid)
    assert before.decision == "eligible" and before.matched_rule_id == approved.id, before
    approved_at = approved.approved_at

    resp = api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 35})
    assert resp.status_code == 200, resp.text

    # 1. Sperre: keine Regel gilt, typisierter Grund; Generate waehlt das Produkt nicht.
    blocked = _decision(factory, pid)
    assert (blocked.decision, blocked.reason_codes, blocked.matched_rule_id) == ("indeterminate", ["NO_GOVERNED_RULE", CODE], None)
    assert _eligible_candidate(factory, pid) is False
    rules = {rule.status: rule for rule in _rules(factory, pid)}
    assert rules["approved"].id == approved.id and rules["approved"].valid_to is not None
    assert rules["draft"].created_by == "rolb-adm" and rules["draft"].supersedes_id == approved.id
    # 2. Kontrollprodukt unveraendert nutzbar.
    assert _decision(factory, control).decision == "eligible" and _eligible_candidate(factory, control)

    # Vier Augen: die aendernde Person gibt die Wirkung ihrer Aenderung nicht frei.
    own = _approve(api, "admin", pid)
    assert own.status_code == 409 and "Vier-Augen" in own.text, own.text
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]

    # 4. Archiv-Replay: vor der Aenderung galt exakt die alte Regel mit gleichem Hash.
    assert _replay(factory, pid, approved_at) == [(approved.id, approved.rule_hash)]
    assert _replay(factory, pid, _now()) == []

    # 5. Nach der Freigabe durch eine zweite Person gilt die neue Fassung.
    resp = _approve(api, "reviewer", pid, _seen(api, pid))
    assert resp.status_code == 200, resp.text
    after = _decision(factory, pid)
    assert after.decision == "eligible" and after.matched_rule_id == rules["draft"].id, after
    with factory() as db:
        assert db.get(Product, pid).ter_bps == 35
        old = db.get(ProductEligibilityRule, approved.id)
        assert (old.status, old.valid_to) == ("retired", rules["approved"].valid_to)  # Ende = Aenderung
    assert _replay(factory, pid, approved_at) == [(approved.id, approved.rule_hash)]  # Replay unveraendert


def test_non_material_put_keeps_the_approval_and_creates_no_draft(elig):
    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Name Fiktiv", "ZZ0000H29138")
    resp = api.put(f"/products/{pid}", headers=_h("admin"),
                   json={"product_name": "Hausfonds H291 Neuer Name", "ter_source": "Factsheet Test"})
    assert resp.status_code == 200, resp.text
    assert [(r.status, r.valid_to) for r in _rules(factory, pid)] == [("approved", None)]
    assert _decision(factory, pid).decision == "eligible"


def test_second_material_change_before_approval_replaces_the_draft_and_keeps_the_first_end(elig):
    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Zweimal Fiktiv", "ZZ0000H29146")
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 30}).status_code == 200
    first_end = next(r for r in _rules(factory, pid) if r.status == "approved").valid_to
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 40}).status_code == 200
    approved = [r for r in _rules(factory, pid) if r.status == "approved"]
    assert [r.valid_to for r in approved] == [first_end]  # Sperre ab der ersten Aenderung
    assert [r.status for r in _rules(factory, pid)].count("retired") == 1  # erster Entwurf ersetzt
    assert len([r for r in _rules(factory, pid) if r.status == "draft"]) == 1
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]


def test_material_change_by_another_person_replaces_their_open_draft(elig):
    """Ein offener Entwurf einer anderen Person darf die Aenderung nicht
    mitnehmen: sonst gaebe die aendernde Person (als zweite Person zum
    Entwurf) die Wirkung ihrer eigenen Aenderung frei."""
    factory, api = elig
    pid = _fund(api, "Hausfonds H291 Entwurf Fiktiv", "ZZ0000H29153")  # Entwurf von rolb-adm
    other_admin = _clone_user(factory, "rolb-adm", "admin")
    resp = api.put(f"/products/{pid}", headers=_token(factory, other_admin), json={"currency": "EUR"})
    assert resp.status_code == 200, resp.text
    drafts = [r for r in _rules(factory, pid) if r.status == "draft"]
    assert [d.created_by for d in drafts] == [other_admin]
    own = api.post(f"/products/{pid}/eligibility-rule/approve", headers=_token(factory, other_admin), json={})
    assert own.status_code == 409 and "Vier-Augen" in own.text, own.text


# ------------------------------------------------- 3. Nebenlaeufigkeit
def _concurrent_material_change(factory, pid, user_id, **values):
    """Andere Sitzung: dieselbe Wirkung wie PUT (Aenderung + Sperre + Entwurf), committet."""
    import routers.review as review
    from services.product_eligibility import material_product_view

    with factory() as other:
        product = other.get(Product, pid)
        before = material_product_view(product)
        for field, value in values.items():
            setattr(product, field, value)
        user = other.get(User, user_id)
        assert review._require_product_reapproval(other, product, before, user, _now())
        other.commit()


def test_material_change_between_reviewer_read_and_claim_is_refused(elig, monkeypatch):
    import routers.review as review

    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Rennen A Fiktiv", "ZZ0000H29161")
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 30}).status_code == 200
    seen = _seen(api, pid)  # der Pruefer sieht den Entwurf zur Fassung ter_bps=30
    monkeypatch.setattr(review, "assert_compliance_reviewer_ready",
                        lambda _u: _concurrent_material_change(factory, pid, "rolb-adm", ter_bps=90))
    resp = _approve(api, "reviewer", pid, seen)
    assert resp.status_code == 409 and MISMATCH in resp.text, resp.text
    # Die ungesehene Fassung ist nicht freigegeben: weiter gesperrt, neuer Entwurf offen.
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]
    with factory() as db:
        assert db.get(Product, pid).ter_bps == 90
    assert [r.status for r in _rules(factory, pid)].count("draft") == 1


def test_material_change_between_admin_read_and_approval_is_refused(elig, monkeypatch):
    """Ohne mitgesendete Fassung (Admin): die offene Menge wird unter der
    Produktsperre frisch gelesen. Vorher gab die Freigabe den bereits
    ersetzten Entwurf frei -- die ungesehene Fassung ter_bps=90 wirkte."""
    import routers.review as review

    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Rennen B Fiktiv", "ZZ0000H29179")
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 30}).status_code == 200
    approver = _clone_user(factory, "rolb-adm", "admin")
    original = review.same_person
    fired = []

    def change_once(db, a, b):
        if not fired:
            fired.append(True)
            _concurrent_material_change(factory, pid, "rolb-adm", ter_bps=90)
        return original(db, a, b)

    monkeypatch.setattr(review, "same_person", change_once)
    resp = api.post(f"/products/{pid}/eligibility-rule/approve", headers=_token(factory, approver), json={})
    assert fired and resp.status_code == 409 and MISMATCH in resp.text, resp.text
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]
    assert "approved" not in {r.status for r in _rules(factory, pid) if r.valid_to is None}


def test_product_data_is_locked_while_the_approval_runs(elig, monkeypatch):
    """Zwischen Freigabe-Pruefung und Commit kann keine andere Verbindung die
    Produktdaten schreiben; danach wirkt eine Aenderung erst wieder nach
    erneuter Freigabe."""
    import services.product_eligibility_governance as gov

    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 Sperre Fiktiv", "ZZ0000H29187")
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 30}).status_code == 200
    approver = _clone_user(factory, "rolb-adm", "admin")
    with factory() as db:
        path = db.get_bind().url.database
    outcome = []
    original = gov.approve_rule

    def probing(db, **kw):
        other = sqlite3.connect(path, timeout=0.2)
        try:
            other.execute("UPDATE products SET ter_bps = 90 WHERE id = ?", (pid,))
            other.commit()
            outcome.append("geschrieben")
        except sqlite3.OperationalError as exc:
            outcome.append(str(exc))
        finally:
            other.close()
        return original(db, **kw)

    monkeypatch.setattr(gov, "approve_rule", probing)
    resp = api.post(f"/products/{pid}/eligibility-rule/approve", headers=_token(factory, approver), json={})
    assert resp.status_code == 200, resp.text
    assert outcome and all("locked" in o for o in outcome), outcome
    with factory() as db:
        assert db.get(Product, pid).ter_bps == 30
    assert _decision(factory, pid).decision == "eligible"
    # Danach: eine erneute wesentliche Aenderung sperrt wieder (kein Durchrutschen).
    assert api.put(f"/products/{pid}", headers=_h("admin"), json={"ter_bps": 90}).status_code == 200
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]


# --------------------------------- Finalisierung, PDF, Signatur, Handoff, Publikation
def _change_product_of_run(session_factory, run_id, user_id, **values):
    import routers.review as review
    from models.review import RecommendationPosition
    from services.product_eligibility import material_product_view

    with session_factory() as db:
        pid = db.query(RecommendationPosition.product_id).filter_by(run_id=run_id).first()[0]
        product = db.get(Product, pid)
        before = material_product_view(product)
        for field, value in values.items():
            setattr(product, field, value)
        changes = review._require_product_reapproval(db, product, before, db.get(User, user_id), _now())
        db.commit()
        return pid, changes


def _gate(session_factory, mid, channel, run_id=None):
    from models.review import RecommendationRun
    from services.recommendation_release_gate import assert_recommendation_release_eligible

    with session_factory() as db:
        run = db.get(RecommendationRun, run_id) if run_id else None
        assert_recommendation_release_eligible(db, _mandate(db, mid), channel=channel, run=run)


CHANNELS = (("advisory_pdf", False), ("signature", False), ("handoff", True))


def _recalculated(session_factory, advisor_id, mid, aid, pid):
    """Neuberechnung nach der Freigabe: neuer Lauf derselben Allokation mit dem
    geaenderten Produkt, finalisiert (der alte finale Lauf wird abgeloest)."""
    from models.review import RecommendationPosition

    _adv, _mid, _aid, new_run = _finalizable_run(session_factory, "h291-recalc", mandate=(advisor_id, mid, aid))
    with session_factory() as db:
        db.query(RecommendationPosition).filter_by(run_id=new_run).update({"product_id": pid})
        db.commit()
    _finalize(session_factory, advisor_id, mid, new_run)
    return new_run


def test_finalization_is_blocked_with_the_typed_reason(session_factory):
    advisor_id, mid, _aid, run_id = _finalizable_run(session_factory, "h291-final")
    _pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, ter_bps=55)
    assert changes == ["ter_bps"]
    with pytest.raises(HTTPException) as exc:
        _finalize(session_factory, advisor_id, mid, run_id)
    assert CODE in str(exc.value.detail), exc.value.detail


def test_release_channels_block_until_reapproval_and_control_stays_usable(session_factory):
    from services.product_eligibility_governance import approve_rule

    advisor_id, mid, aid, run_id = _finalized(session_factory, "h291-gate")
    for channel, with_run in CHANNELS:  # Kontrolle: unveraendert freigebbar
        _gate(session_factory, mid, channel, run_id if with_run else None)
    # Nicht wesentlich: Bezeichnung -> weiter freigebbar.
    _pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, product_name="Test ETF neu")
    assert changes == []
    for channel, with_run in CHANNELS:
        _gate(session_factory, mid, channel, run_id if with_run else None)

    pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
    assert changes == ["currency"]
    for channel, with_run in CHANNELS:
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == CODE, (channel, exc.value.as_detail())
        assert exc.value.extra["product_ids"] == [pid]
    overview = _overview(session_factory, mid)
    assert overview["can_publish"] is False and CODE in overview["blocker_codes"], overview

    # Freigabe durch eine zweite Person -> die neue Fassung ist wirksam.
    approver = _second_approver(session_factory, advisor_id)
    with session_factory() as db:
        (draft,) = db.query(ProductEligibilityRule).filter_by(product_id=pid, status="draft").all()
        assert draft.created_by == advisor_id
        approve_rule(db, rule_id=draft.id, approver_id=approver, tenant_id="main")
        db.commit()
    # Codex H-297b F3: der VOR der Aenderung berechnete (CHF) und finalisierte
    # Lauf geht danach NICHT mit den neuen Daten (EUR) an den Kunden -- er ist
    # veraltet und muss neu berechnet werden (vorher: alle Kanaele frei).
    for channel, with_run in CHANNELS:
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == STALE, (channel, exc.value.as_detail())
        assert (exc.value.extra["run_ids"], exc.value.extra["product_ids"]) == ([run_id], [pid])
    # Neu berechnet (Lauf nach der Freigabe, dasselbe Produkt) und finalisiert:
    # die neue, freigegebene Fassung ist in jedem Kanal freigebbar.
    new_run = _recalculated(session_factory, advisor_id, mid, aid, pid)
    for channel, with_run in CHANNELS:
        _gate(session_factory, mid, channel, new_run if with_run else None)


def test_archive_replay_of_the_finalized_decision_keeps_its_hash(session_factory):
    from models.review import RecommendationPosition, RecommendationRun
    from models.snapshots import AdvisoryDecisionEnvelope
    from services.product_eligibility import resolve_active_rules_for_product

    advisor_id, mid, _aid, run_id = _finalized(session_factory, "h291-replay")
    # Codex H-297b F4: der Replay bindet an den GESPEICHERTEN Entscheidzeitpunkt
    # (sealed_at des Beratungsentscheids), nicht an eine Testuhr nach der
    # Finalisierung -- die lag im selben Uhr-Tick wie die Aenderung und fiel
    # dann aus dem halboffenen Fenster (1 von 3 Laeufen rot).
    decided_at = _decision_instant(session_factory, run_id)

    def _state():
        with session_factory() as db:
            pid = db.query(RecommendationPosition.product_id).filter_by(run_id=run_id).first()[0]
            envelope = db.query(AdvisoryDecisionEnvelope).filter_by(mandate_id=mid).one()
            replay = [(r.id, r.rule_hash) for r in resolve_active_rules_for_product(
                db, db.get(Product, pid), jurisdiction="CH", tenant_id="main", as_of=decided_at)]
            return envelope.envelope_hash, db.get(RecommendationRun, run_id).product_evidence_hash, replay

    before = _state()
    assert before[2], before
    _change_product_of_run(session_factory, run_id, advisor_id, ter_bps=77)
    assert _state() == before


def _decision_instant(session_factory, run_id):
    """Gespeicherter Entscheidzeitpunkt des finalisierten Laufs: ``sealed_at``
    des versiegelten Beratungsentscheids, der genau diesen Lauf bindet."""
    from models.snapshots import AdvisoryDecisionEnvelope, AdvisoryEnvelopeBinding

    with session_factory() as db:
        (sealed_at,) = {row[0] for row in db.query(AdvisoryDecisionEnvelope.sealed_at).join(
            AdvisoryEnvelopeBinding, AdvisoryEnvelopeBinding.envelope_id == AdvisoryDecisionEnvelope.id,
        ).filter(AdvisoryEnvelopeBinding.binding_kind == "recommendation_run",
                 AdvisoryEnvelopeBinding.object_id == run_id).all()}
        assert sealed_at
        return sealed_at


def test_change_in_the_same_tick_as_the_decision_keeps_the_replay(session_factory, monkeypatch):
    """Codex H-297b F4, deterministisch: die Aenderung faellt exakt auf den
    gespeicherten Entscheidzeitpunkt. Das Ende der ausgesetzten Regel liegt
    trotzdem strikt danach -- der Replay des Entscheids findet seine Regel."""
    from models.review import RecommendationPosition
    from services.product_eligibility import resolve_active_rules_for_product

    advisor_id, _mid, _aid, run_id = _finalized(session_factory, "h291-tick")
    decided_at = _decision_instant(session_factory, run_id)
    with session_factory() as db:
        pid = db.query(RecommendationPosition.product_id).filter_by(run_id=run_id).first()[0]
        (rule,) = db.query(ProductEligibilityRule).filter_by(product_id=pid, status="approved").all()
        rule_ref = (rule.id, rule.rule_hash)
    monkeypatch.setattr(sys.modules[__name__], "_now", lambda: decided_at)
    _change_product_of_run(session_factory, run_id, advisor_id, ter_bps=78)
    with session_factory() as db:
        ended = db.get(ProductEligibilityRule, rule_ref[0]).valid_to
        replay = [(r.id, r.rule_hash) for r in resolve_active_rules_for_product(
            db, db.get(Product, pid), jurisdiction="CH", tenant_id="main", as_of=decided_at)]
    assert ended != decided_at and replay == [rule_ref], (ended, decided_at, replay)


# ---------------------------------------------- #1073: Portfolio Management
def test_portfolio_management_change_needs_another_persons_approval(elig):
    """#1073 erlaubt dem Portfolio Management die Produktpflege, nicht die
    Freigabe. Integriert: seine wesentliche Aenderung sperrt das Produkt, der
    Entwurf traegt seine Kennung, freigeben kann nur eine andere Person."""
    from services import auth

    if not hasattr(auth, "require_product_data_manager"):
        pytest.skip("Portfolio Management pflegt Produkte erst mit H285-11 (#1073); am Integrationsstand aktiv")
    factory, api = elig
    pid = _approved_fund(api, "Hausfonds H291 PM Fiktiv", "ZZ0000H29195")
    pm = _clone_user(factory, "rolb-adm", "portfolio_management")
    resp = api.put(f"/products/{pid}", headers=_token(factory, pm), json={"ter_bps": 45})
    assert resp.status_code == 200, resp.text
    assert _decision(factory, pid).reason_codes == ["NO_GOVERNED_RULE", CODE]
    (draft,) = [r for r in _rules(factory, pid) if r.status == "draft"]
    assert draft.created_by == pm
    assert api.post(f"/products/{pid}/eligibility-rule/approve", headers=_token(factory, pm),
                    json={}).status_code == 403
    assert _approve(api, "reviewer", pid, _seen(api, pid)).status_code == 200
    assert _decision(factory, pid).decision == "eligible"
