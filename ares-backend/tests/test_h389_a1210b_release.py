"""H-389 (Pruefer A1210b zu #1210, CTO-Entscheide): Freigabe der Stress-Modellreihe.

Befund -> Fix (Kurzfassung; Einzelheiten im PR-Kommentar):

* 01 Vier-Augen = IC-Freigabe (decision_actor, same_person_as_earlier_actors,
  Identitaetsfenster): kompromittierte Konten sperren, ein nicht lesbares
  Konto ist fail-closed.
* 02 Siegel der Installation ueber den ganzen Datensatz samt Status; jeder
  Statuswechsel schreibt einen Audit-Eintrag; Roh-SQL-Ruecksetzen bricht das
  Siegel.
* 03 Register und Konten in EINER Abfrage, Cache je Transaktion; Budget 50
  mit freigebbarem Paket und gueltiger Freigabe.
* 04 nicht freigebbar -> schon der Antrag sperrt mit Grund; doppelter Antrag
  -> typisierter 409.
* 05 KEK-Rotation: alte Siegel mit Schluessel im Ring pruefbar, neue Freigabe
  moeglich.
* 06 Gate an der Quelle (Payload) und in der DSG-Auskunft (Rohwert + Vermerk).
* 09 Mutanten A2/A4/A5, 10 keine Selbstablehnung, 11 Pruefzeitraum = Vorschlag.

Datum eingefroren (2027-01-02, Zuerich). Eigene SQLite-Datei je Test, echte
Datensaetze; keine Pruefung ist gepatcht.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, text

from tests.test_optimizer_phase6 import session_factory  # noqa: F401 - Fixture (Builder-Test)
from tests.stress_fx_helpers import (
    install_stress_model_release,
    install_validation_package,
    install_validation_proposal,
    make_operator,
    record_stress_model_release,
    release_db,
    release_terms,
)


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


@pytest.fixture
def db(tmp_path):
    engine, factory = release_db(tmp_path)
    session = factory()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def model(monkeypatch, tmp_path):
    return install_validation_package(monkeypatch, tmp_path)


def _status(db):
    from services.stress_model_release import stress_model_release_status
    db.expire_all()
    return stress_model_release_status(db)


def _propose(db, model, user=None, **kw):
    from services.stress_model_release import propose_stress_model_release
    args = {"committee": "Anlagekomitee (Test)", "decided_on": "2027-01-02",
            "decision_reference": "ic-protokoll:IC-2027-001", "terms": release_terms(model)}
    args.update(kw)
    row = propose_stress_model_release(db, user or make_operator(db, "a@example.ch"), **args)
    db.commit()
    return row


def _domain_error(fn, *args, **kw):
    from core.reason_codes import DomainError
    with pytest.raises(DomainError) as exc:
        fn(*args, **kw)
    return exc.value


def _drop_update_trigger(db):
    db.execute(text("DROP TRIGGER IF EXISTS trg_stress_model_release_decisions_update"))


# ---------------------------------------------------------------------------
# 01 Vier-Augen = IC-Freigabe
# ---------------------------------------------------------------------------

def test_a_compromised_approver_cannot_decide(db, model):
    from services.stress_model_release import decide_stress_model_release
    row = _propose(db, model)
    approver = make_operator(db, "b@example.ch")
    approver.compromised_since = "2027-01-01T00:00:00.000Z"
    db.commit()
    err = _domain_error(decide_stress_model_release, db, approver, row.id, approve=True)
    assert err.http_status == 403 and "kompromittiert" in str(err)


def test_a_compromised_proposer_blocks_the_decision(db, model):
    from services.stress_model_release import decide_stress_model_release
    author = make_operator(db, "a@example.ch")
    row = _propose(db, model, user=author)
    author.compromised_since = "2027-01-01T00:00:00.000Z"  # vor dem Antrag gemeldet
    db.commit()
    err = _domain_error(decide_stress_model_release, db, make_operator(db, "b@example.ch"), row.id, approve=True)
    assert err.http_status == 409 and "kompromittiert" in str(err)


@pytest.mark.parametrize("since, released", [
    ("2027-01-02T08:59:59.999Z", False),  # vor dem Entscheid gemeldet: wirkt wie ein Widerruf
    ("2099-01-01T00:00:00.000Z", True),   # nach dem Entscheid: Handlung davor bleibt gueltig
])
def test_a_later_compromise_report_acts_like_a_revocation(db, model, since, released):
    row, _author, approver = record_stress_model_release(db, model)
    approver.compromised_since = since
    db.commit()
    got = _status(db)
    assert got["released"] is released
    assert got["status"] == ("released" if released else "compromised")


def test_an_unreadable_account_closes_the_ledger(db, model):
    """Konto des Antrags nicht lesbar (RLS/andere Firma; hier geloescht): fail-closed."""
    row, author, _approver = record_stress_model_release(db, model)
    db.execute(text("DELETE FROM users WHERE id = :i"), {"i": author.id})
    db.commit()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "nicht lesbar" in got["reason"]


def test_the_ic_person_check_is_fail_closed_for_an_unknown_account(db):
    from services.optimizer_policy_lifecycle import same_person_as_earlier_actors
    approver = make_operator(db, "x@example.ch")
    assert same_person_as_earlier_actors(db, approver, ["no-such-user"]) is True
    assert same_person_as_earlier_actors(db, approver, [make_operator(db, "y@example.ch").id]) is False


def test_decider_email_changed_to_the_proposers_closes_the_ledger(db, model):
    """Mutant A2: Personenpruefung beim LESEN (zweites Konto nachtraeglich gleich)."""
    row, author, approver = record_stress_model_release(db, model)
    local, _, domain = author.email.partition("@")
    approver.email = f"{local}+zweitkonto@{domain}".upper()  # dieselbe Person (normalisiert)
    db.commit()
    got = _status(db)
    assert got["status"] == "ledger_invalid" and "derselben Person" in got["reason"]


def test_no_self_rejection(db, model):
    """A1210b-10: auch eine Ablehnung braucht eine zweite Person (Service und DB-CHECK)."""
    from sqlalchemy.exc import DatabaseError

    from services.stress_model_release import decide_stress_model_release
    author = make_operator(db, "a@example.ch")
    row = _propose(db, model, user=author)
    err = _domain_error(decide_stress_model_release, db, author, row.id, approve=False)
    assert err.http_status == 409
    _drop_update_trigger(db)
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE stress_model_release_decisions SET status='rejected', decided_by=created_by, "
                        "decided_by_role='admin', decided_at='2027-01-02T09:00:00.000Z' WHERE id=:i"),
                   {"i": row.id})
        db.flush()
    db.rollback()


# ---------------------------------------------------------------------------
# 02 Siegel samt Status, Audit je Statuswechsel
# ---------------------------------------------------------------------------

def test_raw_sql_unrevoke_breaks_the_seal(db, model):
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    row, _a, approver = record_stress_model_release(db, model)
    revoke_stress_model_release(db, db.get(User, approver.id), row.id, reason="Fehler")
    db.commit()
    assert _status(db)["status"] == "revoked"
    _drop_update_trigger(db)
    db.execute(text("UPDATE stress_model_release_decisions SET status='released', revoked_by=NULL, "
                    "revoked_at=NULL, revocation_reason=NULL"))
    db.commit()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "Siegel" in got["reason"]


def test_a_raw_sql_status_change_alone_breaks_the_seal(db, model):
    """Der Status selbst steht im Siegel: eine abgelehnte Fassung per Roh-SQL
    auf «released» (nur die Statusspalte, CHECK erfuellt) ist keine Freigabe."""
    from services.stress_model_release import decide_stress_model_release
    row = _propose(db, model)
    decide_stress_model_release(db, make_operator(db, "b@example.ch"), row.id, approve=False)
    db.commit()
    _drop_update_trigger(db)
    db.execute(text("UPDATE stress_model_release_decisions SET status='released'"))
    db.commit()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "Siegel" in got["reason"]


def test_a_pending_row_is_sealed_too(db, model):
    """Ein per Roh-SQL geaenderter Antrag wird nicht entschieden."""
    from services.stress_model_release import decide_stress_model_release
    row = _propose(db, model)
    _drop_update_trigger(db)
    db.execute(text("UPDATE stress_model_release_decisions SET committee='Anderes Gremium'"))
    db.commit()
    err = _domain_error(decide_stress_model_release, db, make_operator(db, "b@example.ch"), row.id, approve=True)
    assert err.http_status == 409 and "Siegel" in str(err)


def test_every_status_change_writes_an_audit_entry(db, model):
    from models.review import AuditLog
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    row, author, approver = record_stress_model_release(db, model)
    revoke_stress_model_release(db, db.get(User, approver.id), row.id, reason="Neue Daten")
    db.commit()
    entries = (db.query(AuditLog).filter(AuditLog.table_name == "stress_model_release_decisions",
                                         AuditLog.record_id == row.id).order_by(AuditLog.created_at).all())
    assert [(e.user_id, e.old_value, e.new_value) for e in entries] == [
        (author.id, None, "pending_approval"), (approver.id, "pending_approval", "released"),
        (approver.id, "released", "revoked")]


# ---------------------------------------------------------------------------
# 05 KEK-Rotation
# ---------------------------------------------------------------------------

def _rotate(monkeypatch, *, keep_old: bool):
    from cryptography.fernet import Fernet

    from services import tenant_crypto
    old = tenant_crypto.settings.tenant_master_kek
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek_retired", old if keep_old else "")
    return old


def test_after_rotation_old_seals_stay_verifiable_with_the_key_in_the_ring(db, model, monkeypatch):
    record_stress_model_release(db, model)
    old = _rotate(monkeypatch, keep_old=False)
    got = _status(db)
    assert got["status"] == "ledger_invalid" and "TENANT_MASTER_KEK_RETIRED" in got["reason"]
    from services import tenant_crypto
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek_retired", old)
    assert _status(db)["released"] is True  # kein dauerhafter Ausschluss


def test_a_new_release_is_possible_after_rotation(db, model, monkeypatch):
    from services.stress_model_release import decide_stress_model_release
    row = _propose(db, model)  # Siegel mit dem alten Schluessel
    _rotate(monkeypatch, keep_old=True)
    decided = decide_stress_model_release(db, make_operator(db, "b@example.ch"), row.id, approve=True)
    db.commit()
    assert _status(db)["released"] is True
    from core.install_seal import seal_key, seal_key_id
    from services.tenant_crypto import _configured_master_kek, _resolve_master_kek
    assert decided.seal_key_id == seal_key_id(seal_key(_resolve_master_kek(_configured_master_kek())))


# ---------------------------------------------------------------------------
# 04 / 11 Antrag: nicht freigebbar, doppelt, Pruefzeitraum = Vorschlag
# ---------------------------------------------------------------------------

def test_a_second_open_proposal_is_a_typed_409(db, model):
    _propose(db, model)
    err = _domain_error(_propose, db, model, user=make_operator(db, "c@example.ch"))
    assert err.http_status == 409 and err.reason_code == "STRESS_MODEL_RELEASE_CONFLICT"


def test_the_partial_index_race_is_a_typed_409_not_a_500(db, model, monkeypatch):
    """A1182e: lesen, dann einfuegen -- der Teilindex faengt den gleichzeitigen
    Antrag; danach ein typisierter 409 und die Sitzung bleibt benutzbar."""
    import services.stress_model_release as smr
    _propose(db, model)
    monkeypatch.setattr(smr, "_ledger", lambda _db: [])  # der zweite Antrag hat den ersten nicht gesehen
    err = _domain_error(_propose, db, model, user=make_operator(db, "c@example.ch"))
    assert err.http_status == 409 and err.reason_code == "STRESS_MODEL_RELEASE_CONFLICT"
    assert db.execute(text("SELECT count(*) FROM stress_model_release_decisions")).scalar() == 1


def test_a_revoked_version_cannot_be_proposed_again(db, model):
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    row, _a, approver = record_stress_model_release(db, model)
    revoke_stress_model_release(db, db.get(User, approver.id), row.id, reason="Fehler")
    db.commit()
    err = _domain_error(_propose, db, model, user=make_operator(db, "c@example.ch"))
    assert err.http_status == 409 and "neue Paketfassung" in str(err)


def test_the_validation_period_is_bound_to_the_proposal_file(db, model, monkeypatch, tmp_path):
    """A1210b-11: Pruefzeitraum = ``validation_years`` der Vorschlagsdatei."""
    install_validation_proposal(monkeypatch, tmp_path, model, validation_years=(2025, 2026))
    err = _domain_error(_propose, db, model, terms=release_terms(model, (2025,)))
    assert err.http_status == 422 and "Vorschlag" in str(err)


def test_every_year_required_one_is_not_true(db, model):
    """Mutant A5: ``every_year_required: 1`` ist nicht ``True`` (Typspur)."""
    terms = release_terms(model)
    terms["coverage_rule"]["every_year_required"] = 1
    err = _domain_error(_propose, db, model, terms=terms)
    assert err.http_status == 422 and "coverage_rule" in str(err)


# ---------------------------------------------------------------------------
# 06 Gate gespeicherter Werte: Bindung an das Siegel, Payload, DSG-Auskunft
# ---------------------------------------------------------------------------

def test_a_stored_binding_with_another_seal_is_withheld(monkeypatch, tmp_path):
    """Mutant A4: gleiche Freigabe-ID, anderes Siegel -> zurueckgehalten."""
    from services.stress_model_release import gate_stored_stress_model
    rel = install_stress_model_release(monkeypatch, tmp_path)
    status = rel["status"]
    tag = {"model_version": status["model_version"], "model_sha256": status["model_sha256"],
           "release_id": status["release"]["id"], "seal_sha256": "0" * 64}
    stored = {"covid_2020": {"available": True, "cumulative_return_bps": -500, "stress_model": tag}}
    _gated, withheld = gate_stored_stress_model(stored, status)
    assert withheld == {"covid_2020"}
    ok = {"covid_2020": {**stored["covid_2020"], "stress_model": {**tag, "seal_sha256": status["release"]["seal_sha256"]}}}
    assert gate_stored_stress_model(ok, status)[1] == set()


def test_dsg_export_keeps_the_raw_value_and_notes_the_withheld_scenarios(monkeypatch, tmp_path):
    from core.customer_terms import DSG_STRESS_MODEL_WITHHELD_TEXT
    from core.export_row_notes import row_note
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    rel = install_stress_model_release(monkeypatch, tmp_path)
    status = rel["status"]
    tag = {"model_version": status["model_version"], "model_sha256": status["model_sha256"],
           "release_id": status["release"]["id"], "seal_sha256": status["release"]["seal_sha256"]}
    raw = json.dumps({"covid_2020": {"available": True, "cumulative_return_bps": -500, "stress_model": tag},
                      "bonds_crash_2022": {"available": True, "cumulative_return_bps": -900, "stress_model": None}})
    note = row_note("target_allocations")
    db = rel["db"]
    assert note(db, {"stress_evaluations_json": raw}) is None  # gueltige Freigabe: kein Vermerk
    revoke_stress_model_release(db, db.get(User, rel["row"].decided_by), rel["row"].id, reason="Test")
    db.commit()
    assert note(db, {"stress_evaluations_json": raw}) == {
        "stress_evaluations_withheld": {"covid_2020": DSG_STRESS_MODEL_WITHHELD_TEXT}}


def test_dsg_export_runs_the_note_per_target_allocation_row(monkeypatch):
    import services.data_export as de
    seen = []
    monkeypatch.setattr(de, "row_note", lambda table: (lambda _db, row: seen.append((table, row["id"])) or {"x": 1}))
    rows = de._with_row_notes(None, "target_allocations", [{"id": "a"}, {"id": "b"}])
    assert seen == [("target_allocations", "a"), ("target_allocations", "b")] and rows[0]["x"] == 1


def test_the_app_registers_the_dsg_note():
    import main  # noqa: F401 -- wie die App
    from core.export_row_notes import row_note
    from services.stress_model_release import _dsg_export_note
    assert row_note("target_allocations") is _dsg_export_note


# ---------------------------------------------------------------------------
# 03 Abfragebudget: eine Abfrage je Transaktion, Aggregator <= 50 mit Freigabe
# ---------------------------------------------------------------------------

def test_one_ledger_read_per_transaction_for_any_number_of_stress_fx(db, model):
    from services.backtest_stress import StressFx
    record_stress_model_release(db, model)
    seen: list[str] = []
    engine = db.get_bind()

    def _count(conn, cursor, statement, *args):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", _count)
    try:
        for _ in range(3):
            assert StressFx(db, "CHF").model_release["released"] is True
        db.commit()  # neue Transaktion: neu gelesen (Widerruf wirkt ab der naechsten Anfrage)
        assert StressFx(db, "CHF").model_release["released"] is True
    finally:
        event.remove(engine, "before_cursor_execute", _count)
    reads = [s for s in seen if "stress_model_release_decisions" in s]
    assert len(reads) == 2 and all("JOIN users" in s for s in reads)
    assert not [s for s in seen if s.lstrip().upper().startswith("SELECT") and "FROM users" in s
                and "stress_model_release_decisions" not in s]


def test_aggregator_budget_holds_with_a_releasable_package_and_a_valid_release(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from services.advisory_report import compute_advisory_report
    from tests import test_aggregator_n1_baseline as agg

    engine = create_engine(f"sqlite:///{tmp_path / 'agg.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    try:
        with factory() as s:
            mandate, _client, advisor = agg._seed_realistic_mandate(s)
            s.commit()
            model = install_validation_package(monkeypatch, tmp_path)
            record_stress_model_release(s, model)
            from services.stress_model_release import stress_model_release_status
            assert stress_model_release_status(s, customer=True)["released"] is True
            s.commit()
            with agg._QueryCounter() as counter:
                compute_advisory_report(s, mandate, advisor=advisor)
        by_table = counter.by_table()
        assert counter.count <= 50, sorted(by_table.items(), key=lambda kv: -kv[1])[:8]
        assert by_table.get("stress_model_release_decisions", 0) <= 1
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 08 Texte im Stressblock: ein Begriff, eine Datumsschreibweise, ein Doppelpunkt
# ---------------------------------------------------------------------------

def _sentences(text):
    import re
    return [s for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]


def test_stress_texts_use_one_term_one_date_format_and_one_colon_per_sentence():
    import re

    from core.customer_terms import STRESS_NOTE_BULLET
    from services.backtest_stress import compute_stress_bundle
    from tests.stress_fx_helpers import IDENTITY_FX
    from tests.test_h357c_a1210_review import W
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    texts = [bundle["currency_note"]] + [u["message"] for u in bundle["unavailable_scenarios"]] \
        + [u["table_text"] for u in bundle["unavailable_scenarios"]]
    flat = "\n".join(texts)
    assert "Näherung" not in flat and "Modell nicht freigegeben" in flat
    assert not re.search(r"\b0\d\.\d{1,2}\.\d{4}\b|\b\d{1,2}\.0\d\.\d{4}\b", flat), "Datum mit fuehrender Null"
    assert "bis 23.3.2020" in flat
    model_sentences = [x for x in _sentences(flat.replace(STRESS_NOTE_BULLET, ""))
                       if "Modell" in x or "veröffentlichten Wert" in x]
    assert len(model_sentences) >= 4
    for sentence in model_sentences:  # Saetze zur Modellsperre (h340-Satzregel)
        assert sentence.count(":") <= 1, sentence


def test_app_footer_recovery_detail_is_its_own_sentence():
    """App-Fusszeile: «… ohne Bestand. <recovery_detail>» -- ein eigener Satz."""
    from pathlib import Path

    from core.customer_terms import STRESS_RECOVERY_DETAIL
    detail = STRESS_RECOVERY_DETAIL
    assert detail[0].isupper() and detail.endswith(".") and detail.startswith("Erholung (Mt.) in Monaten")
    assert detail.count(":") <= 1
    js = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    assert "ohne Bestand. ' + escapeHtml(stress.recovery_detail||'')" in js


# ---------------------------------------------------------------------------
# 06 Gate an der Quelle: build_target_payload_from_allocation (jeder Leser)
# ---------------------------------------------------------------------------

def test_the_payload_builder_gates_stored_model_values_for_every_reader(session_factory, monkeypatch):
    """Ohne gueltige Freigabe haelt ``build_target_payload_from_allocation``
    gespeicherte Modellwerte zurueck -- im Dienst selbst, ohne Router (jeder
    Aufrufer: App, PDF, Bericht, Export)."""
    import services.portfolio_engine as pe
    from models.allocation import CapitalMarketAssumption, OptimizerPolicy, TargetAllocation
    from models.mandates import Mandate
    from models.profiling import RiskAssessment
    from tests.test_optimizer_phase6 import _seed_mandate

    monkeypatch.setattr(pe.settings, "optimizer_mode", "house_matrix")
    advisor_id, _cid, mid, _aid, _gid = _seed_mandate(session_factory)
    with session_factory() as s:
        mandate = s.get(Mandate, mid)
        result = pe.generate_target_allocation(s, mandate, advisor_id, preferences=None)
        s.commit()
        ta = s.get(TargetAllocation, result["target_allocation"].id)
        tag = {"model_version": "m", "model_sha256": "0" * 64, "release_id": "r-weg", "seal_sha256": "1" * 64}
        ta.stress_evaluations_json = json.dumps({
            "covid_2020": {"available": True, "cumulative_return_bps": -500, "stress_model": tag,
                           "reference_currency": "CHF", "currency_converted": True},
            "bonds_crash_2022": {"available": True, "cumulative_return_bps": -900, "stress_model": None,
                                 "reference_currency": "CHF", "currency_converted": True}})
        ta.optimizer_reasoning_json = json.dumps(["Stress 'covid_2020': Portfolio kumuliert -5 %", "andere Zeile"])
        s.commit()
        policy = s.query(OptimizerPolicy).first()
        cma = s.query(CapitalMarketAssumption).first()
        assessment = s.query(RiskAssessment).filter(RiskAssessment.mandate_id == mid).first()
        payload = pe.build_target_payload_from_allocation(s, mandate, ta, policy, cma, assessment, None)
    stress = payload["stress_evaluations"]
    assert stress["covid_2020"]["available"] is False
    assert stress["covid_2020"]["reason_code"] == "STRESS_MODEL_NOT_RELEASED"
    assert stress["bonds_crash_2022"]["available"] is True, stress["bonds_crash_2022"]  # ohne Modellwert: bleibt
    assert "Stress 'covid_2020': Portfolio kumuliert -5 %" not in json.dumps(payload, ensure_ascii=False, default=str)


# ---------------------------------------------------------------------------
# 04/12 Administration: nicht freigebbar -> Grund der Regel, kein Antragsformular
# ---------------------------------------------------------------------------

BACKEND = Path(__file__).resolve().parents[1]

_PANEL_NODE = r"""
const fs = require('fs');
function el(tag){ return {tag, children: [], style: {}, textContent: '', className: '', id: '', type: '',
  appendChild(c){ this.children.push(c); return c; }, addEventListener(){} }; }
const box = el('div');
global.document = { readyState: 'complete', createElement: el,
  getElementById: id => id === 'admin-mdata-stress-model' ? box : null };
global.window = {};
eval(fs.readFileSync(process.argv[1], 'utf8'));
const view = JSON.parse(process.argv[2]);
window.renderStressModelStatus(view);
const walk = n => [n.tag === 'input' ? '[input]' : n.textContent, ...n.children.flatMap(walk)];
process.stdout.write(JSON.stringify(walk(box)));
"""


def _render_panel(view: dict) -> list[str]:
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node fehlt")
    js = BACKEND.parent / "ares-desktop" / "frontend" / "admin-stress-model.js"
    out = subprocess.run([node, "-e", _PANEL_NODE, str(js), json.dumps(view)], capture_output=True, text=True,
                         encoding="utf-8", timeout=30, check=True)
    return json.loads(out.stdout)


def test_admin_panel_shows_the_not_releasable_reason_and_no_proposal_form():
    base = {"label": "nicht freigebbar", "reason": "kein Freigabedatensatz für Version und Hash des Pakets",
            "model_version": "v", "model_sha256": "s", "released": False, "pending": [],
            "proposal": {"terms": {"x": 1}}}
    blocked = _render_panel({**base, "releasable": False, "not_releasable_reason": "Prüfzeitraum ohne Daten"})
    assert blocked[1] == "nicht freigebbar (Prüfzeitraum ohne Daten)"
    assert "[input]" not in blocked and "Antrag stellen" not in blocked
    open_ = _render_panel({**base, "label": "nicht freigegeben", "releasable": True, "not_releasable_reason": None})
    assert open_[1] == "nicht freigegeben (kein Freigabedatensatz für Version und Hash des Pakets)"
    assert open_.count("[input]") == 3 and "Antrag stellen" in open_
