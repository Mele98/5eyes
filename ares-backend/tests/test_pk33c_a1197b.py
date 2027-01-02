"""PK-33c (Pruefer A1197b, H-373): Nachbesserung zu PK-33b.

Uebernommen sind die Proben des Pruefers (``scratchpad/a1197b/test_zz_a1197b_probe.py``),
umgedreht: jede belegte vorher den Defekt und ist jetzt rot ohne den Fix.

* P1-1 fail-closed fuer ALLE Leser: Strategie-Herkunft und Lauf-Herkunft lesen
  zuerst alle Fassungen; beschaedigt -> 409 (Prognose, Anlagestrategie-/
  Beratungs-PDF, Depot-Check, Review ueber ``build_target_payload_from_allocation``).
* P2-2 Archiv-Bytes bei jedem Lesen geprueft.
* P2-3 Fassungswechsel in allen Kanaelen (Strategie STALE, Kostenausweis,
  Backtest); Querschnitt: eine irrelevante Aenderung laesst FRESH.
* P2-4 (C-H357-05) Version exakt ``int`` 1, Kennungen kanonisch (Leser und Schreiber).
* P2-5 Unterschriftstag Europe/Zurich; P3-1 ein Stichtag; P3-2 Gross-/Kleinschreibung,
  Downgrade auf einer per ``create_all`` angelegten DB.
* Mutanten Mb/Mk/Mn des Pruefers: jetzt durch Tests belegt.

Stichtag eingefroren (2027-01-02, Fixture ``frozen``), echte DB-Zeilen, kein
Nachweis weggepatcht.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import pathlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text

import core.customer_terms as ct
import core.fee_agreement as fa
from models.mandates import Mandate
from tests.pk33_support import add_agreement, add_client_signed_contract, decide, mandate_evidence
from tests.test_pk33_mandate_fee_agreement import (  # noqa: F401  (Fixture env)
    POLICY_JSON, STAFFEL_JSON, STICHTAG, _Policy, _create, _with, env,
)

FROZEN_UTC = "2027-01-02T09:00:00.000000Z"
STAFFEL_V2 = STAFFEL_JSON.replace("80]", "70]")


@pytest.fixture()
def frozen(monkeypatch):
    """Eine Uhr fuer den Stichtag, eingefroren auf den 02.01.2027 (Zuerich)."""
    import services.advisory_decision_envelope as envelope
    import services.cost_disclosure as cd
    import services.portfolio_engine_payload as payload

    def freeze(stamp: str = FROZEN_UTC):
        monkeypatch.setattr(payload, "_utc_now_stamp", lambda: stamp)
        monkeypatch.setattr(cd, "_fee_agreement_day", lambda: fa_day(stamp))
        monkeypatch.setattr(envelope, "utc_now", lambda: stamp)

    freeze()
    return freeze


def fa_day(stamp):
    from core.client_signature_proof import zurich_day

    return zurich_day(stamp)


def _basis(s, m, day=STICHTAG, chf=2_500_000):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    return mandate_forecast_cost_basis(s, m, _Policy(), day, basis_rappen=chf * 100, basis_currency="CHF")


def _run(row, mandate_id):
    return SimpleNamespace(fee_origin_json=mandate_evidence(row), fee_assumptions_json=row.fee_model_json,
                           mandate_id=mandate_id, policy_id="pol-1")


def _tamper(s, sql, **params):
    s.execute(text("DROP TRIGGER IF EXISTS trg_mandate_fee_agreements_immutable"))
    s.execute(text(sql), params)
    s.commit()


def _records(s, mid):
    from services.portfolio_engine_payload import mandate_fee_agreement_records

    return mandate_fee_agreement_records(s, mid)


# --- P1-1: jeder Leser sperrt bei einer beschaedigten Fassung ---------------------------------


def test_p1_1_strategy_and_run_origin_block_when_any_version_is_tampered(env, frozen):
    """Probe q2 umgedreht: v2 ersetzt v1 und ist manipuliert -> keine Herkunft
    «gemäss Vereinbarung» aus der gebundenen v1 mehr, sondern 409."""
    from services.portfolio_engine_payload import (MandateFeeAgreementIntegrityFailed, run_fee_origin_for,
                                                   strategy_basis_origin_for, strategy_fee_agreement_stale)
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        basis = _basis(s, m)
        assert basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE
        assert strategy_basis_origin_for(s, m.id, None, basis) == fa.FEE_ORIGIN_AGREED_MANDATE  # Positivkontrolle
        assert run_fee_origin_for(s, _run(v1, m.id), m.id) == fa.FEE_ORIGIN_AGREED_MANDATE
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-06-01", supersedes_id=v1.id)
        s.commit()
        _tamper(s, "UPDATE mandate_fee_agreements SET fee_model_json = :j WHERE id = :id", id=v2.id, j=POLICY_JSON)
        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            strategy_basis_origin_for(s, m.id, None, basis)
        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            run_fee_origin_for(s, _run(v1, m.id), m.id)
        with pytest.raises(MandateFeeAgreementIntegrityFailed):  # gespeicherte Strategie (Payload-Pfad)
            strategy_fee_agreement_stale(s, m, {"mandate_cost_basis": basis})


def test_p1_1_decision_tamper_of_the_bound_version_blocks_the_run_reader(env, frozen):
    """Mutant Mn (``mandate_agreement_backs`` ohne ``intact``): Entscheid der
    gebundenen Fassung manipuliert -> 409 statt «Vereinbarung»."""
    from services.portfolio_engine_payload import MandateFeeAgreementIntegrityFailed, run_fee_origin_for
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        _tamper(s, "UPDATE mandate_fee_agreements SET decided_by = 'pk33-advisor-2' WHERE id = :id", id=v1.id)
        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            run_fee_origin_for(s, _run(v1, m.id), m.id)
        rec = _records(s, m.id)[0]
    assert rec["content_ok"] is True and rec["intact"] is False
    ev = json.loads(mandate_evidence(v1))
    assert fa.mandate_agreement_backs(rec, record_id=v1.id, mandate_id=m.id, sha=rec["fee_agreement_sha256"],
                                      record_sha256=ev["record_sha256"], version=1) is False


def test_p1_1_no_reader_by_id_is_left():
    """Keine Lesestelle per Kennung mehr (sie umging die Sperre)."""
    import services.portfolio_engine_payload as payload

    assert not hasattr(payload, "mandate_fee_agreement_by_id")
    assert not hasattr(fa, "read_mandate_fee_agreement") and not hasattr(fa, "MANDATE_FEE_AGREEMENT_BY_ID_SQL")
    backend = pathlib.Path(__file__).resolve().parents[1]
    for path in list((backend / "services").rglob("*.py")) + list((backend / "routers").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "mandate_fee_agreement_by_id" not in source and "read_mandate_fee_agreement(" not in source, path


def test_p1_1_pending_with_reason_is_integrity_failed(env, frozen):
    """Mutant Mk: offene Fassung mit Begruendung (DB-Regel umgangen) -> beschaedigt."""
    from services.portfolio_engine_payload import MandateFeeAgreementIntegrityFailed, run_fee_origin_for
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        pending = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-06-01", supersedes_id=v1.id,
                                status=fa.MANDATE_AGREEMENT_PENDING)
        s.commit()
        for trigger in ("immutable", "decision_check"):
            s.execute(text(f"DROP TRIGGER IF EXISTS trg_mandate_fee_agreements_{trigger}"))
        s.commit()
        engine = s.get_bind()
    # Der Modell-CHECK der create_all-DB verbietet es; die Tabelle ohne CHECK (Alembic-Weg)
    # nicht -- die Lesestelle muss es selbst erkennen.
    raw = engine.raw_connection()
    try:
        raw.execute("PRAGMA ignore_check_constraints = ON")
        raw.execute("UPDATE mandate_fee_agreements SET decision_reason = 'x' WHERE id = ?", (pending.id,))
        raw.commit()
    finally:
        raw.close()
    with env["sf"]() as s:
        rec = next(r for r in _records(s, m.id) if r["id"] == pending.id)
        assert rec["decision_ok"] is False and rec["intact"] is False
        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            run_fee_origin_for(s, _run(v1, m.id), m.id)


# --- P2-2: Archiv-Bytes bei jedem Lesen ----------------------------------------------------


def test_p2_2_archive_bytes_changed_after_binding_is_not_client_evidence(env, frozen):
    """Probe q1 umgedreht: Bytes geaendert, Pruefwert unveraendert -> kein Kundennachweis."""
    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        s.commit()
        assert _records(s, env["mids"]["own"])[0]["client_evidence_ok"] is True  # Positivkontrolle
        s.execute(text("UPDATE contract_documents SET pdf_base64 = :b WHERE id = :id"),
                  {"b": base64.b64encode(b"%PDF-manipuliert").decode(), "id": row.evidence_document_id})
        s.commit()
        rec = _records(s, env["mids"]["own"])[0]
        basis = _basis(s, s.get(Mandate, env["mids"]["own"]), day=STICHTAG)
    assert rec["client_evidence_ok"] is False
    assert basis["fee_origin"] == fa.FEE_ORIGIN_MANDATE_RECORDED  # «Kundenbestätigung ausstehend», nie «Vereinbarung»


# --- P2-1: Vor-Ort-Nachweis an das Dokument gebunden (CASES umgedreht) ----------------------


def _onsite(s, mandate_id, doc, **over):
    import uuid

    from sqlalchemy import Integer, String

    from models.onsite_signature import OnsiteSignatureEvidence

    m = s.get(Mandate, mandate_id)
    values = dict(tenant_id=m.tenant_id, mandate_id=mandate_id, client_id=m.client_id, document_id=doc.id,
                  document_type=doc.document_type, document_version=doc.version, signer_role="client",
                  signed_at="2026-12-20T15:30:00.000Z", advisor_id="pk33-advisor",
                  final_document_hash=doc.checksum_sha256, displayed_document_hash=doc.checksum_sha256,
                  identity_check_result="verified", id_document_valid=1, transaction_id=str(uuid.uuid4()))
    values.update(over)
    for col in OnsiteSignatureEvidence.__table__.columns:
        if col.name in values or col.nullable or col.default is not None or col.primary_key:
            continue
        values[col.name] = 1 if isinstance(col.type, Integer) else ("f" * 64 if isinstance(col.type, String)
                                                                     and col.type.length == 64 else "n/a")
    s.add(OnsiteSignatureEvidence(id=str(uuid.uuid4()), **values))


@pytest.mark.parametrize("over,expect", [
    pytest.param({}, 201, id="gebunden"),
    pytest.param({"final_document_hash": "0" * 64}, 422, id="hash-anders"),
    pytest.param({"identity_check_result": "x"}, 422, id="identitaet-x"),
])
def test_p2_1_onsite_evidence_counts_only_bound_to_the_document(env, frozen, over, expect):
    """Probe q1 / PR-CASES «Vor-Ort-Nachweis des Kunden» umgedreht: Hashes 0*64 und
    Identitaet «x» zaehlen nicht mehr."""
    with env["sf"]() as s:
        doc = add_client_signed_contract(s, env["mids"]["own"], signed_by_client=0,
                                         signed_at="2026-12-20T15:30:00.000Z")
        _onsite(s, env["mids"]["own"], doc, **over)
        s.commit()
        doc_id = doc.id
    resp = _create(env, _with(evidence__document_id=doc_id, evidence__date="2026-12-20"))
    assert resp.status_code == expect, resp.text
    if expect == 422:
        assert resp.json()["detail"]["reason_code"] == "MFA_EVIDENCE_DOCUMENT"


# --- P2-4: C-H357-05 ----------------------------------------------------------------------


def _canon(ev):
    return json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@pytest.mark.parametrize("v", [True, 1.0, "1", None])
def test_p2_4_version_must_be_exactly_int_one(env, frozen, v):
    """Probe C-H357-05 umgedreht (Leser): ``v`` true/1.0/«1» belegt nichts."""
    from services.portfolio_engine_payload import run_fee_origin_for
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON)
        s.commit()
        ev = json.loads(mandate_evidence(row))
        assert run_fee_origin_for(s, _run(row, m.id), m.id) == fa.FEE_ORIGIN_AGREED_MANDATE  # Positivkontrolle
        ev["v"] = v
        run = _run(row, m.id)
        run.fee_origin_json = _canon(ev)  # kanonisch: nur der Typ von «v» entscheidet
        origin = run_fee_origin_for(s, run, m.id)
    pol = fa.run_fee_origin(_canon({"v": v, "kind": fa.RUN_FEE_SOURCE_POLICY, "id": "pol-1",
                                    "fee_agreement_sha256": fa.agreement_record_sha256(POLICY_JSON)}),
                            POLICY_JSON, run_mandate_id=m.id, run_policy_id="pol-1", mandate_id=m.id)
    assert origin == fa.FEE_ORIGIN_UNDOCUMENTED and pol == fa.FEE_ORIGIN_UNDOCUMENTED


@pytest.mark.parametrize("field,value", [
    ("id", " "), ("id", ""), ("id", 7), ("version", True), ("version", 1.0), ("version", 0),
    ("mandate_id", " x"), ("mandate_id", ""),
])
def test_p2_4_ids_canonical_and_version_exact_in_the_reader(env, frozen, field, value):
    from services.portfolio_engine_payload import run_fee_origin_for
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON)
        s.commit()
        ev = json.loads(mandate_evidence(row))
        if field == "mandate_id" and value == " x":
            value = " " + m.id
        ev[field] = value
        run = _run(row, m.id)
        run.fee_origin_json = _canon(ev)  # kanonisch: nur das geaenderte Feld entscheidet
        assert run_fee_origin_for(s, run, m.id) == fa.FEE_ORIGIN_UNDOCUMENTED


@pytest.mark.parametrize("kwargs", [
    {"source_id": " p1"}, {"source_id": ""}, {"source_id": 5}, {"version": True}, {"version": 1.0},
    {"version": 0}, {"version": "2"},
])
def test_p2_4_writer_refuses_non_canonical_evidence(kwargs):
    base = {"source_id": "p1", "version": 3}
    base.update(kwargs)
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, base["source_id"], POLICY_JSON,
                                      version=base["version"]) is None
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_MANDATE, "r1", POLICY_JSON, version=1, mandate_id=" m",
                                      record_sha256="a" * 64) is None
    good = json.loads(fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", POLICY_JSON, version=3))
    assert good["v"] == 1 and type(good["v"]) is int and good["version"] == 3 and good["id"] == "p1"


# --- P2-5 / P3-1: Kalendertag Europe/Zurich -----------------------------------------------


@pytest.mark.parametrize("evidence_day,expect", [("2026-12-21", 201), ("2026-12-20", 422)])
def test_p2_5_signature_day_is_zurich_not_utc(env, frozen, evidence_day, expect):
    """Probe q4 umgedreht: Unterschrift am 21.12.2026 00:30 in Zuerich (= 20.12. 23:30 UTC)."""
    with env["sf"]() as s:
        doc = add_client_signed_contract(s, env["mids"]["own"], signed_at="2026-12-20T23:30:00.000Z")
        s.commit()
    resp = _create(env, _with(evidence__document_id=doc.id, evidence__date=evidence_day, valid_from="2026-12-21"))
    assert resp.status_code == expect, resp.text
    if expect == 201:
        assert "21.12.2026" in resp.json()["client_evidence_text"]
    else:
        assert "(21.12.2026)" in resp.json()["detail"]["message"]


def test_p2_5_read_side_needs_the_zurich_signature_day(env, frozen):
    """Mutant Mb: direkt geschriebene Fassung mit Nachweisdatum ≠ Unterschriftstag
    -> «Kundenbestätigung ausstehend» (zweite Sperre beim Lesen)."""
    with env["sf"]() as s:
        mid = env["mids"]["own"]
        doc = add_client_signed_contract(s, mid, signed_at="2026-12-20T23:30:00.000Z")
        ok = add_agreement(s, mid, STAFFEL_JSON, valid_from="2026-12-21", document=doc)
        s.commit()
        assert ok.evidence_date == "2026-12-21"
        assert _records(s, mid)[0]["client_evidence_ok"] is True
    with env["sf"]() as s:
        mid = env["mids"]["other"]
        doc = add_client_signed_contract(s, mid, signed_at="2026-12-20T23:30:00.000Z")
        row = add_agreement(s, mid, STAFFEL_JSON, valid_from="2026-12-21", document=doc)
        s.commit()
        _tamper(s, "UPDATE mandate_fee_agreements SET evidence_date = '2026-12-20', content_sha256 = :c "
                   "WHERE id = :id", id=row.id, c=fa.mandate_agreement_content_sha256(
                       {**{c: getattr(row, c) for c in fa.MANDATE_AGREEMENT_CONTENT_FIELDS},
                        "evidence_date": "2026-12-20"}))
        rec = _records(s, mid)[0]
    assert rec["content_ok"] is True and rec["client_evidence_ok"] is False


def test_p3_1_one_clock_for_the_stichtag(env, frozen):
    """23:30 UTC am 31.05.2027 ist in Zuerich schon der 01.06. (Wechseltag):
    Generate, Maske, Backtest-Hinweis und Drift sehen dieselbe Fassung."""
    import services.mandate_fee_agreements as mfa
    from services.portfolio_engine_payload import fee_agreement_today, mandate_run_fee_fields

    frozen("2027-05-31T22:30:00.000000Z")
    assert fee_agreement_today().isoformat() == "2027-06-01"
    frozen("2027-05-31T21:59:59.999999Z")
    assert fee_agreement_today().isoformat() == "2027-05-31"
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-06-01", supersedes_id=v1.id)
        s.commit()
        frozen("2027-05-31T22:30:00.000000Z")
        fields = mandate_run_fee_fields(s, m, _Policy(), fee_agreement_today())
        assert json.loads(fields["fee_origin_json"])["id"] == v2.id
    # PK-33d (A1197c P3-3): Maske und Backtest-Drift lesen den Zuercher Tag
    # (Wanduhr); Generate den gebundenen Bewertungsstichtag (test_pk33d_a1197c).
    source = pathlib.Path(mfa.__file__).read_text(encoding="utf-8")
    assert "return fee_agreement_wall_day()" in source and "valuation_date" not in source
    import services.backtest_data as bd
    assert "fee_agreement_wall_day().isoformat()" in pathlib.Path(bd.__file__).read_text(encoding="utf-8")


# --- P2-3: Fassungswechsel in allen Kanaelen ----------------------------------------------


def test_p2_3_cost_disclosure_names_the_end_of_a_superseded_version(env, frozen):
    from services.cost_disclosure import with_fee_origin_scope
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        run = SimpleNamespace(**vars(_run(v1, m.id)))
        fresh = with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
        assert fresh["fee_agreement_reference"] == ("Gebühren gemäss Gebührenvereinbarung Fassung 1, gültig ab "
                                                    "01.01.2026.")
        add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-02", supersedes_id=v1.id)
        s.commit()
        stale = with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
    # PK-33d (A1197c P2-1): Tatsache statt Anweisung.
    assert stale["fee_agreement_reference"] == (
        "Gebührenvereinbarung: Berechnet mit Fassung 1 (gültig vom 01.01.2026 bis 01.01.2027). "
        "Seit 02.01.2027 gilt Fassung 2.")
    assert "gültig ab 01.01.2026" not in stale["fee_agreement_reference"]


def test_p2_3_cost_disclosure_of_policy_run_turns_stale_when_an_agreement_applies(env, frozen):
    from services.cost_disclosure import with_fee_origin_scope
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        run = SimpleNamespace(fee_origin_json=fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1",
                                                                         POLICY_JSON, version=3),
                              fee_assumptions_json=POLICY_JSON, mandate_id=m.id, policy_id="pol-1")
        assert "fee_agreement_reference" not in with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
        add_agreement(s, m.id, STAFFEL_JSON, status=fa.MANDATE_AGREEMENT_PENDING)  # Querschnitt: offen -> FRESH
        s.commit()
        assert "fee_agreement_reference" not in with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], STAFFEL_V2, valid_from="2027-01-01", version=None)
        s.commit()
    with env["sf"]() as s:
        out = with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
    assert out["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY
    assert out["fee_agreement_reference"] == ("Berechnet mit der Firmenvorgabe. Heute gilt Fassung 2 der "
                                              "Gebührenvereinbarung (gültig ab 01.01.2027).")


def test_p2_3_cost_disclosure_of_policy_run_blocks_on_tampered_agreement(env, frozen):
    """Probe q2b: auch der Ausweis eines Policy-Laufs sperrt bei einer beschaedigten Fassung."""
    from services.cost_disclosure import with_fee_origin_scope
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        _tamper(s, "UPDATE mandate_fee_agreements SET fee_model_json = :j WHERE id = :id", id=row.id, j=POLICY_JSON)
        run = SimpleNamespace(fee_origin_json=fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1",
                                                                         POLICY_JSON, version=3),
                              fee_assumptions_json=POLICY_JSON, mandate_id=m.id, policy_id="pol-1")
        with pytest.raises(HTTPException) as exc:
            with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id)
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "MFA_INTEGRITY_FAILED"


def test_p2_3_strategy_turns_stale_on_a_version_change_and_stays_fresh_otherwise(env, frozen):
    from services.portfolio_engine_payload import strategy_fee_agreement_stale
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        constraints = {"mandate_cost_basis": _basis(s, m)}
        assert strategy_fee_agreement_stale(s, m, constraints)[0] is None
        # Querschnitt: offene, abgelehnte und zurueckgezogene Fassungen aendern nichts.
        for status in (fa.MANDATE_AGREEMENT_PENDING, fa.MANDATE_AGREEMENT_REJECTED):
            row = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-02", supersedes_id=v1.id,
                                status=fa.MANDATE_AGREEMENT_PENDING)
            if status != fa.MANDATE_AGREEMENT_PENDING:
                decide(s, row, status, reason="nein")
            s.commit()
            assert strategy_fee_agreement_stale(s, m, constraints)[0] is None, status
        add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-03", supersedes_id=v1.id)
        s.commit()
        assert strategy_fee_agreement_stale(s, m, constraints)[0] is None  # Wechsel erst morgen
        frozen("2027-01-02T23:00:00.000000Z")  # 03.01. 00:00 in Zuerich
        reason = strategy_fee_agreement_stale(s, m, constraints)[0]
    assert reason is not None and reason.kind == "fee_agreement_version"


def test_p2_3_policy_strategy_without_agreement_is_unchanged(env, frozen):
    """Ohne erfasste Fassung keine Aussage und keine weitere Abfrage (Goldens)."""
    from services.portfolio_engine_payload import fee_agreement_drift_for, strategy_fee_agreement_stale
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        assert strategy_fee_agreement_stale(s, m, {}) == (None, [])
        assert fee_agreement_drift_for(s, m, None, records=[]) is None


def test_p2_3_backtest_notice_names_the_successor(env, frozen):
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-02", supersedes_id=v1.id)
        s.commit()
        records = _records(s, m.id)
    v1rec = next(r for r in records if r["id"] == v1.id)
    drift = fa.fee_agreement_drift_state(records, v1.id, "2027-01-02", fa.FORECAST_VAT_INCLUDED)
    # PK-33d (A1197c P2-1): Tatsache; die Anweisung nur in App und Maske.
    assert ct.fee_agreement_version_reference(fa.FEE_ORIGIN_AGREED_MANDATE, v1rec, records=records, drift=drift) == (
        "Gebührenvereinbarung: Berechnet mit Fassung 1 (gültig vom 01.01.2026 bis 01.01.2027). "
        "Seit 02.01.2027 gilt Fassung 2.")
    assert v2.version == 2


def test_p2_3_run_fee_agreement_drift_is_gone():
    import services.portfolio_engine_payload as payload

    assert not hasattr(payload, "run_fee_agreement_drift")


# --- P3-2: Vier Augen ohne Gross-/Kleinschreibung, Downgrade -------------------------------


def test_p3_2_case_variant_self_approval_fails_db_and_read(env, frozen):
    """Probe q3 umgedreht: decided_by = 'PK33-ADVISOR' bei created_by = 'pk33-advisor'."""
    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, status=fa.MANDATE_AGREEMENT_PENDING)
        s.commit()
        with pytest.raises(Exception, match="CHECK|decision"):
            decide(s, row, decided_by="PK33-ADVISOR")
        s.rollback()
    data = {c: None for c in fa.MANDATE_AGREEMENT_COLUMNS} | {"id": "x", "content_sha256": "c" * 64,
                                                             "status": "approved", "created_by": "pk33-advisor",
                                                             "decided_by": " PK33-Advisor", "decided_at": "t"}
    data["decision_sha256"] = fa.mandate_agreement_decision_sha256(data)
    assert fa.mandate_agreement_decision_ok(data) is False
    assert fa.mandate_agreement_decision_ok(data | {"decided_by": "pk33-admin",
                                                    "decision_sha256": fa.mandate_agreement_decision_sha256(
                                                        data | {"decided_by": "pk33-admin"})}) is True
    assert fa.same_person_id("A", "a") and fa.same_person_id(None, "a") and not fa.same_person_id("a", "b")


def _migration(name):
    path = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.context = SimpleNamespace(is_offline_mode=lambda: False)
    return module


C3 = "c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py"


def test_p3_2_sqlite_trigger_compares_case_insensitive(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration("b4e7d2a9c6f1_pk33_mandate_fee_agreements.py").upgrade()
        _migration(C3).upgrade()
    row = {"id": "a1", "tenant_id": "t", "mandate_id": "m", "client_id": "c", "version": 1, "status": "pending_approval",
           "valid_from": "2027-01-01", "fee_model_json": "{}", "vat_treatment": "plus_vat",
           "billing_frequency": "annual", "evidence_kind": "signed_agreement", "evidence_date": "2026-12-20",
           "evidence_reference": "r", "content_sha256": "c" * 64, "created_by": "adv", "created_at": "t0"}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO mandate_fee_agreements (" + ", ".join(row) + ") VALUES ("
                          + ", ".join(f":{k}" for k in row) + ")"), row)
    for who in ("ADV", " adv", "Adv "):
        with engine.begin() as conn, pytest.raises(Exception, match="decision invalid"):
            conn.execute(text("UPDATE mandate_fee_agreements SET status = 'approved', decided_by = :w, "
                              "decided_at = 't1', decision_sha256 = :d WHERE id = 'a1'"), {"w": who, "d": "d" * 64})
    engine.dispose()


@pytest.mark.parametrize("built", ["create_all", "alembic"])
def test_p3_2_downgrade_works_on_both_sqlite_builds(tmp_path, built):
    """Downgrade c3a7e5b9d2f4 auf einer per create_all angelegten DB (Modell-CHECK
    mit decision_sha256 in der Tabelle) und auf dem Alembic-Weg."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / f'{built}.db'}")
    if built == "create_all":
        Base.metadata.create_all(engine)
    else:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            _migration("b4e7d2a9c6f1_pk33_mandate_fee_agreements.py").upgrade()
            _migration(C3).upgrade()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration(C3).downgrade()
    with engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(mandate_fee_agreements)"))}
        triggers = {r[0] for r in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'mandate_fee_agreements'"))}
        ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'mandate_fee_agreements'")).scalar()
    assert "decision_sha256" not in cols and "evidence_document_id" not in cols
    # PK-33d (A1197c P3-6): der Mandanten-Guard der create_all-DB bleibt.
    expected = {"trg_mandate_fee_agreements_immutable", "trg_mandate_fee_agreements_no_delete"}
    assert triggers == (expected | {"trg_mandate_fee_agreements_tenant_guard"} if built == "create_all" else expected)
    if built == "create_all":
        assert "ck_mandate_fee_agreements_decision" not in ddl and "ck_mandate_fee_agreements_version" in ddl
    engine.dispose()


def test_p3_2_single_alembic_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    backend = pathlib.Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert len(heads) == 1, heads


# --- P1-1 / P2-3 am echten Strategiepfad (Prognose, Anlagestrategie-/Beratungs-PDF) --------


@pytest.fixture()
def strategy(tmp_path, frozen):
    """Beispielmandat mit gespeicherter Strategie (Firmenvorgabe) aus dem Seed."""
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.allocation import CapitalMarketAssumption, OptimizerPolicy, TargetAllocation
    from models.users import User
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
    from services.portfolio_engine import _current_risk_assessment_or_none, build_target_payload_from_allocation

    engine = create_engine(f"sqlite:///{tmp_path / 'strategy.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    adv = User(id="advisor-1", username="advisor", password_hash="h", full_name="Advisor", role="advisor",
               is_active=1, created_at="2026-03-27T00:00:00.000Z", updated_at="2026-03-27T00:00:00.000Z")
    s.add(adv)
    s.commit()
    upsert_foundation_example_case(s, adv)
    s.commit()
    m = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
    ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == m.id, TargetAllocation.is_current == 1,
                                          TargetAllocation.deleted_at.is_(None)).one()

    def build():
        s.expire_all()
        policy = s.query(OptimizerPolicy).filter(OptimizerPolicy.id == ta.policy_id).one()
        cma = s.query(CapitalMarketAssumption).filter(CapitalMarketAssumption.id == ta.capital_market_assumptions_id).one()
        return build_target_payload_from_allocation(db=s, mandate=m, allocation=ta, policy=policy, cma=cma,
                                                    assessment=_current_risk_assessment_or_none(s, m.id),
                                                    preferences=None)

    try:
        yield SimpleNamespace(s=s, m=m, ta=ta, build=build)
    finally:
        s.close()
        engine.dispose()


def _users(s, *ids):
    from models.users import User

    for uid in ids:
        if s.get(User, uid) is None:
            s.add(User(id=uid, username=uid, password_hash="h", full_name=uid, role="admin", is_active=1,
                       created_at="2026-03-27T00:00:00.000Z", updated_at="2026-03-27T00:00:00.000Z"))
    s.flush()


def test_p2_3_strategy_payload_turns_stale_after_a_version_change_and_fresh_otherwise(strategy, frozen):
    """Gespeicherte Strategie auf Firmenvorgabe; ab dem Tag, an dem eine
    freigegebene Fassung gilt, ist sie veraltet (Prognose/PDF: 409 STALE).
    Querschnitt: eine offene Fassung und eine erst morgen geltende lassen FRESH."""
    from services.portfolio_engine import StaleAllocationInputError

    from models.allocation import OptimizerPolicy

    s, m = strategy.s, strategy.m
    # PK-33e (A1197d P1-1): bis die Fassung gilt, gilt die Firmenvorgabe -- sie muss
    # erfasst sein (ohne sie sperrt der Kanal, test_pk33e_a1197d).
    s.get(OptimizerPolicy, strategy.ta.policy_id).fee_model_json = POLICY_JSON
    s.commit()
    strategy.build()  # Positivkontrolle: keine Fassung -> FRESH
    _users(s, "pk33-advisor", "pk33-admin")
    row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2027-01-03", status=fa.MANDATE_AGREEMENT_PENDING)
    s.commit()
    strategy.build()  # offen -> FRESH
    decide(s, row)
    s.commit()
    strategy.build()  # freigegeben, gilt ab 03.01.; heute 02.01. -> FRESH
    frozen("2027-01-02T23:30:00.000000Z")  # 03.01. 00:30 in Zuerich
    with pytest.raises(StaleAllocationInputError) as stale:
        strategy.build()
    assert stale.value.args[0].kind == "fee_agreement_version"


def test_p1_1_strategy_payload_is_409_when_any_version_is_tampered(strategy):
    s, m = strategy.s, strategy.m
    _users(s, "pk33-advisor", "pk33-admin")
    row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", status=fa.MANDATE_AGREEMENT_PENDING)
    s.commit()
    strategy.build()  # Positivkontrolle
    _tamper(s, "UPDATE mandate_fee_agreements SET fee_model_json = :j WHERE id = :id", id=row.id, j=POLICY_JSON)
    with pytest.raises(HTTPException) as exc:
        strategy.build()
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "MFA_INTEGRITY_FAILED"


# --- P3-3: Maske ---------------------------------------------------------------------------


def test_p3_3_mask_labels_damaged_and_ended_versions(env, frozen):
    import services.mandate_fee_agreements as mfa

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-02", supersedes_id=v1.id)
        s.commit()
    listed = env["client"].get(f"/mandates/{env['mids']['own']}/fee-agreements").json()
    labels = {it["version"]: it["status_label"] for it in listed["items"]}
    assert labels == {1: "freigegeben, gültig bis 01.01.2027", 2: "freigegeben"}
    one = next(it for it in listed["items"] if it["version"] == 1)
    assert one["evidence_text"].startswith("vom Kunden unterzeichnet am 15.12.2025: Beratungsvertrag «")
    assert one["reference_text"] == "Ablage Mandat / Gebühren"
    assert all(len(part.rsplit(" ", 1)[1]) == 12 for part in one["checksums_text"].split(", "))
    assert one["fees"]["base_lines"] + one["fees"]["tier_lines"] == one["fees"]["lines"]
    with env["sf"]() as s:
        _tamper(s, "UPDATE mandate_fee_agreements SET evidence_reference = 'x' WHERE version = 2")
    listed = env["client"].get(f"/mandates/{env['mids']['own']}/fee-agreements").json()
    damaged = next(it for it in listed["items"] if it["version"] == 2)
    assert damaged["status_label"] == "gesperrt – beschädigt"
    assert "freigegeben" not in damaged["status_label"]
    assert mfa.agreement_out  # Maske: Texte nur aus core.customer_terms (test_texts_come_from_customer_terms_only)


def test_p3_3_signed_agreement_needs_the_document(env, frozen):
    resp = _create(env, _with(evidence__kind="signed_agreement"))
    assert resp.status_code == 422 and resp.json()["detail"]["reason_code"] == "MFA_EVIDENCE_SIGNED_DOCUMENT"
    assert _create(env).status_code == 201  # Gesprächsprotokoll ohne Dokument bleibt erfassbar


def test_p3_3_texts_say_no_invoice_and_no_nested_brackets():
    recorded = fa.FEE_ORIGIN_MANDATE_RECORDED
    texts = [str(v) for v in ct.MANDATE_FEE_AGREEMENT_LABELS.values()] + [
        str(v) for v in ct.FEE_AGREEMENT_VERSION_REFERENCE.values()] + [
        # G5 (A1197b): «SOLL-Strategie (nach Gebühren gemäss … (Kundenbestätigung ausstehend))»
        f"SOLL-Strategie ({fa.with_fee_origin('nach Gebühren', recorded)})",
        f"SOLL-Strategie ({ct.with_fee_origin('nach Gebühren', recorded)})",
        f"({fa.forecast_cost_head(recorded)})", fa.fee_origin_phrase(recorded, suffix="Staffel"),
        ct.cost_scope_included(recorded)]
    assert not any("berechnet" in t and "keine Gebühren" in t for t in texts)
    assert ct.MANDATE_FEE_AGREEMENT_LABELS["intro"].count(
        "Ares stellt keine Rechnung; die erfassten Sätze dienen als Rechengrundlage.") == 1
    for t in texts:
        depth = 0
        for ch in t:
            depth += {"(": 1, ")": -1}.get(ch, 0)
            assert depth <= 1, t
        assert t.count("Kundenbestätigung ausstehend") <= 1, t


def test_p3_3_drawdown_legend_sits_below_the_curves():
    src = (pathlib.Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(
        encoding="utf-8")
    # Drawdown: je Serie eine Legendenzeile unter der Zeitachse (Hoehe und Rand wachsen mit).
    assert "var lr = opts.isDrawdown ? series.length * 14 : 0, H = (opts.height || 240) + lr;" in src
    assert "marginBottom = 36 + lr;" in src
    assert "var legendY = lr ? H - marginBottom + 30 : marginTop + 12;" in src


# --- P3-4: Kostenausweis, Spalte «Satz» ---------------------------------------------------


def test_p3_4_vat_row_shows_its_share_of_assets_and_the_rate_as_a_note():
    vat = {"category": "Mehrwertsteuer", "rate_bps": 810, "amount_rappen": 174_960, "basis_rappen": 2_160_000,
           "basis_label": "Dienstleistungskosten netto (exkl. MWST)"}
    fee = {"category": "Dienstleistungskosten", "rate_bps": 80, "amount_rappen": 2_160_000,
           "basis_rappen": 270_000_000, "basis_label": "Beratungsvermögen"}
    # Orakel: 1'749.60 / 2'700'000 = 0.0648 % -> 6 bps (0.06 %); Gebuehr 0.80 % unveraendert.
    assert ct.cost_row_rate_bps(vat, 270_000_000) == 6 and ct.cost_row_rate_bps(fee, 270_000_000) == 80
    assert ct.cost_row_rate_bps(vat, 0) is None and ct.cost_row_rate_bps(vat, None) is None
    assert ct.cost_row_basis_text(vat) == "Dienstleistungskosten netto (exkl. MWST); 8.1 % auf die Gebühren"
    assert ct.cost_row_basis_text(fee) == "Beratungsvermögen"
    assert [ct.vat_rate_text(b) for b in (810, 2600, 775, 800)] == ["8.1 %", "26 %", "7.75 %", "8 %"]


def test_p3_4_pdf_cost_table_has_no_vat_rate_in_the_asset_column():
    """Gerendertes PDF (Text aus den Seiten): MWST-Zeile 0.06 % in «Satz», Satz
    einmal (in der Bezeichnung), Kopf «MWST 8.1 %», nirgends «8.10 %»."""
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from services.pdf.documents.advisory_report import make_advisory_styles
    from tests.test_h318b_depotcheck import _initial_investment_cost_payload, _pdf_text

    data = _initial_investment_cost_payload()
    data["cost_items"][1].update(category="Mehrwertsteuer", basis_label="Dienstleistungskosten netto (exkl. MWST)")
    data["vat"] = {"liable": True, "rate_bps": 810, "complete": True,
                   "annual": {"net_rappen": 2_160_000, "vat_rappen": 174_960, "gross_rappen": 2_334_960}}
    text = " ".join(_pdf_text(build_kostenausweis_flowables(data, make_advisory_styles())).split())
    # PK-33d (A1197c P3-8): der Satz steht in der Bezeichnung, nicht nochmals in der Basis.
    assert "8.10" not in text and "8.1 % auf die Gebühren" not in text and "MWST 8.1 %" in text
    assert text.count("8.1 % auf Dienstleistungskosten") == 1
    row = text[text.index("Mehrwertsteuer 8.1 % auf Dienstleistungskosten"):][:120]
    assert "0.06 %" in row, row


# --- C-H357-05 (Vorarbeit h357c): Form des Laufbelegs, Fassung an den Datensatz gebunden ---


@pytest.mark.parametrize("bad", [" ", "\u00a0x", "a\u200bb", "a b", "x" * 129, "\tx"])
def test_c_h357_05_ids_without_any_whitespace_or_format_chars(bad):
    assert fa.canonical_record_id(bad) is False
    assert fa.run_fee_origin_record_id(json.dumps({"kind": fa.RUN_FEE_SOURCE_MANDATE, "id": bad})) is None
    assert fa.canonical_record_id("x" * 128) is True


def test_c_h357_05_evidence_form_is_exact():
    sha = fa.agreement_record_sha256(POLICY_JSON)
    good = fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON, version=3)
    origin = lambda text: fa.run_fee_origin(text, POLICY_JSON, run_mandate_id="m", run_policy_id="pol-1",  # noqa: E731
                                            mandate_id="m")
    assert origin(good) == fa.FEE_ORIGIN_FIRM_POLICY  # Positivkontrolle
    ev = json.loads(good)
    for bad in (dict(ev, extra=1), dict(ev, mandate_id="m"), dict(ev, record_sha256="a" * 64),
                dict(ev, fee_agreement_sha256=sha.upper())):
        assert origin(json.dumps(bad, sort_keys=True, separators=(",", ":"))) == fa.FEE_ORIGIN_UNDOCUMENTED, bad
    assert origin(json.dumps(ev, sort_keys=True)) == fa.FEE_ORIGIN_UNDOCUMENTED  # nicht kanonisch serialisiert
    assert origin(good.replace('"v":1', '"v":1,"v":1')) == fa.FEE_ORIGIN_UNDOCUMENTED  # doppelter Schluessel


def test_c_h357_05_mandate_evidence_version_must_match_the_record(env, frozen):
    from services.portfolio_engine_payload import run_fee_origin_for
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON)
        s.commit()
        assert run_fee_origin_for(s, _run(row, m.id), m.id) == fa.FEE_ORIGIN_AGREED_MANDATE  # Positivkontrolle
        for change in ({"version": 2}, {"version": None}):
            ev = json.loads(mandate_evidence(row))
            ev.update(change)
            if ev["version"] is None:
                del ev["version"]
            run = _run(row, m.id)
            run.fee_origin_json = json.dumps(ev, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            assert run_fee_origin_for(s, run, m.id) == fa.FEE_ORIGIN_UNDOCUMENTED, change
