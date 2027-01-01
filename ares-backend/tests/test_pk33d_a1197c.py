"""PK-33d (Pruefer A1197c, H-384): Nachbesserung zu PK-33c.

Uebernommen sind die Proben des Pruefers (``scratchpad/a1197c/test_zz_a1197c_probe.py``),
umgedreht: jede belegte vorher den Defekt und ist jetzt rot ohne den Fix.

* P2-1 Kundendokumente beim Fassungswechsel: Tatsache statt Anweisung, VOR den
  Zahlen (Kostenausweis bei der Gebuehr, Backtest bei der Kostenannahme), einmal
  je Dokument; «Hinweise zu diesem Backtest» nie allein am Seitenende.
* P2-2 Ablauf ohne Nachfolgerin: «ist am … abgelaufen; seither gilt die
  Firmenvorgabe» in Kostenausweis, Backtest, Veraltet-Meldung und Maske; ohne
  Firmenvorgabe 409 mit Grund.
* P3-1 Cache-Scope traegt den Stand der Fassungen; P3-2 ein Verweis «gültig vom
  … bis …» in Kostenausweis, Backtest und Anlagestrategie; P3-3 eine Uhr je
  Bewertungsstichtag; P3-5 Leser = DB; P3-6 Downgrade behaelt den Mandanten-
  Guard; P3-8 Schreiber prueft mit der Leserregel, MWST-Satz nicht doppelt.

Stichtag eingefroren (2027-01-02, ein Fall am 2027-06-01 mit Fassungswechsel),
echte DB-Zeilen, kein Nachweis weggepatcht.
"""
from __future__ import annotations

import io
import json
import re
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text

import core.customer_terms as ct
import core.fee_agreement as fa
from models.mandates import Mandate
from tests.pk33_support import add_agreement, mandate_evidence
from tests.test_pk33_mandate_fee_agreement import POLICY_JSON, STAFFEL_JSON, STICHTAG, _Policy, env  # noqa: F401
from tests.test_pk33c_a1197b import _migration, _records, _tamper, frozen  # noqa: F401

STAFFEL_V2 = STAFFEL_JSON.replace("80]", "70]")
STAFFEL_V3 = STAFFEL_JSON.replace("80]", "60]")
INSTRUCTION = re.compile(r"neu\s+berechnen|berechnen Sie|Bitte\s", re.IGNORECASE)


def _run(row, mandate_id, policy_id="pol-1"):
    return SimpleNamespace(fee_origin_json=mandate_evidence(row), fee_assumptions_json=row.fee_model_json,
                           mandate_id=mandate_id, policy_id=policy_id)


def _policy_run(mandate_id):
    return SimpleNamespace(fee_origin_json=fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON,
                                                                      version=3),
                           fee_assumptions_json=POLICY_JSON, mandate_id=mandate_id, policy_id="pol-1")


def _add_policy(s, fee_model_json=POLICY_JSON, policy_id="pol-1"):
    from models.allocation import OptimizerPolicy

    row = s.get(OptimizerPolicy, policy_id)
    if row is None:
        row = OptimizerPolicy(id=policy_id, policy_name="Testhaus", version=1, valid_from="2026-01-01",
                              is_current=1, created_by="pk33-admin", created_at="2026-01-01T00:00:00Z",
                              updated_at="2026-01-01T00:00:00Z")
        s.add(row)
    row.fee_model_json = fee_model_json
    s.flush()
    return row


# --- P2-1 / P2-2: ein Verweistext, Tatsache statt Anweisung ---------------------------------


def _reference(s, m, run):
    from services.cost_disclosure import with_fee_origin_scope

    return with_fee_origin_scope({}, run, m.id, s, tenant_id=m.tenant_id).get("fee_agreement_reference")


def test_p2_1_superseded_version_is_named_as_fact_before_the_numbers(env, frozen):
    """s2 des Pruefers: Lauf auf Fassung 2, am 01.06.2027 gilt Fassung 3."""
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-01", supersedes_id=v1.id)
        add_agreement(s, m.id, STAFFEL_V3, valid_from="2027-06-01", supersedes_id=v2.id)
        s.commit()
        run = _run(v2, m.id)
        active = _reference(s, m, run)
        frozen("2027-06-01T09:00:00.000000Z")
        changed = _reference(s, m, run)
    # P3-2: «gültig vom … bis …», sobald das Ende feststeht (freigegebene Nachfolgerin).
    assert active == "Gebühren gemäss Gebührenvereinbarung Fassung 2, gültig vom 01.01.2027 bis 31.05.2027."
    assert changed == ("Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027). "
                       "Seit 01.06.2027 gilt Fassung 3.")
    assert not INSTRUCTION.search(changed)


def test_p2_1_no_customer_text_carries_an_instruction():
    """Lehre H-355: kein Kundentext der Fassung enthaelt eine Anweisung; die
    Anweisung gibt es genau einmal, fuer App und Maske."""
    customer = [*ct.FEE_AGREEMENT_REFERENCE_LABEL.values(), ct.FEE_AGREEMENT_VALIDITY_RANGE, ct.FEE_AGREEMENT_VALIDITY_OPEN, ct.FEE_AGREEMENT_FIRM_DEFAULT_USED,
                ct.FEE_AGREEMENT_NOW_VALID, ct.FEE_AGREEMENT_NOT_APPLICABLE,
                *ct.FEE_AGREEMENT_VERSION_REFERENCE.values(), *ct.FEE_AGREEMENT_VERSION_USED.values(),
                *ct.FEE_AGREEMENT_NOW_VALID_AFTER_DEFAULT.values(), *ct.FEE_AGREEMENT_ENDED.values(),
                *ct.NOTICE_FEE_VERSION_APPLIED.values()]
    assert [t for t in customer if INSTRUCTION.search(t)] == []
    assert INSTRUCTION.search(ct.FEE_AGREEMENT_ADVISOR_HINT)
    assert not hasattr(ct, "FEE_VERSION_STALE_NOTICE") and not hasattr(ct, "FEE_AGREEMENT_STALE_NOTE")


def test_p2_2_expiry_without_successor_says_the_firm_default_applies(env, frozen):
    """Probe ``test_a1197c_p2_3_expiry_without_successor`` umgedreht."""
    from services.portfolio_engine_payload import strategy_fee_agreement_stale
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        _add_policy(s)
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", valid_until="2027-01-02")
        s.commit()
        run = _run(v1, m.id)
        constraints = {"mandate_cost_basis": _basis(s, m)}
        assert _reference(s, m, run) == "Gebühren gemäss Gebührenvereinbarung Fassung 1, gültig vom 01.01.2026 bis 02.01.2027."
        assert strategy_fee_agreement_stale(s, m, constraints, _Policy())[0] is None
        frozen("2027-01-02T23:00:00.000000Z")  # 03.01.2027 00:00 in Zuerich
        ended = _reference(s, m, run)
        stale = strategy_fee_agreement_stale(s, m, constraints, _Policy())[0]
    expected = ("Gebührenvereinbarung: Berechnet mit Fassung 1 (gültig vom 01.01.2026 bis 02.01.2027). "
                "Die Gebührenvereinbarung ist am 02.01.2027 abgelaufen; seither gilt die Firmenvorgabe.")
    assert ended == expected
    assert "andere Fassung" not in ended and "heute geltende" not in ended
    # Veraltet-Meldung (App, 409 der Prognose): derselbe Grund, dazu die Anweisung.
    assert stale.kind == "fee_agreement_version" and stale.cause_text == expected.rstrip(".")
    assert str(stale) == f"Die gespeicherte Soll-Allokation ist veraltet. {expected} Bitte Strategie neu berechnen."


def test_p2_2_expiry_without_firm_default_is_fail_closed(env, frozen):
    from services.portfolio_engine_payload import strategy_fee_agreement_stale
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        _add_policy(s, fee_model_json=None)
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", valid_until="2027-01-02")
        s.commit()
        run = _run(v1, m.id)
        constraints = {"mandate_cost_basis": _basis(s, m)}
        frozen("2027-01-03T09:00:00.000000Z")
        with pytest.raises(HTTPException) as exc:
            _reference(s, m, run)
        stale = strategy_fee_agreement_stale(s, m, constraints, SimpleNamespace(fee_model_json=None))[0]
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "MFA_ENDED_NO_DEFAULT"
    assert "02.01.2027 abgelaufen" in exc.value.detail["message"]
    assert "keine Firmenvorgabe erfasst" in exc.value.detail["message"]
    assert "seither gilt die Firmenvorgabe" not in str(stale) and "keine Firmenvorgabe erfasst" in str(stale)


def test_p2_2_new_version_on_a_policy_run_is_named(env, frozen):
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        run = _policy_run(m.id)
        assert _reference(s, m, run) is None
        add_agreement(s, m.id, STAFFEL_JSON, valid_from="2027-01-01")
        s.commit()
        out = _reference(s, m, run)
    assert out == "Berechnet mit der Firmenvorgabe. Heute gilt Fassung 1 der Gebührenvereinbarung (gültig ab 01.01.2027)."


def test_p2_2_mask_names_the_expiry(env, frozen, monkeypatch):
    """Maske (Berateransicht): dieselbe Tatsache wie Kostenausweis und Backtest."""
    import services.mandate_fee_agreements as mfa
    from tests.test_pk33_mandate_fee_agreement import USERS
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", valid_until="2027-01-02")
        s.commit()
        monkeypatch.setattr(mfa, "today", lambda: date(2027, 1, 3))
        out = mfa.list_out(s, USERS["admin"], m)
    assert out["status_text"].startswith(
        "Die Gebührenvereinbarung ist am 02.01.2027 abgelaufen; seither gilt die Firmenvorgabe.")


def test_p2_1_mask_names_the_version_of_the_stored_strategy(env, frozen, monkeypatch):
    """G5-Befund: die Maske las die gespeicherten Randbedingungen als Text und
    nannte «Berechnet mit der Firmenvorgabe»; richtig ist die Fassung der
    Strategie -- und nur hier (Berateransicht) die Anweisung."""
    import services.mandate_fee_agreements as mfa
    from models.allocation import TargetAllocation
    from tests.test_pk33b_a1197 import _fill
    from tests.test_pk33_mandate_fee_agreement import USERS
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        _add_policy(s)
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-01", supersedes_id=v1.id)
        add_agreement(s, m.id, STAFFEL_V3, valid_from="2027-06-01", supersedes_id=v2.id)
        s.commit()
        basis = _basis(s, m)
        assert basis["agreement_record"]["id"] == v2.id
        s.add(_fill(TargetAllocation, mandate_id=m.id, tenant_id=m.tenant_id, policy_id="pol-1", is_current=1,
                    effective_constraints_json=json.dumps({"mandate_cost_basis": basis})))
        s.commit()
        monkeypatch.setattr(mfa, "today", lambda: date(2027, 1, 2))
        fresh = mfa.list_out(s, USERS["admin"], m)["status_text"]
        frozen("2027-06-01T09:00:00.000000Z")
        monkeypatch.setattr(mfa, "today", lambda: date(2027, 6, 1))
        stale = mfa.list_out(s, USERS["admin"], m)["status_text"]
    assert "veraltet" not in fresh
    assert stale == ("Am Stichtag 01.06.2027 gilt Fassung 3. Die gespeicherte Soll-Allokation ist veraltet. "
                     "Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027). "
                     "Seit 01.06.2027 gilt Fassung 3. Bitte Strategie neu berechnen.")
    # Ablauf ohne Nachfolgerin: der Satz steht einmal (in der Veraltet-Meldung).
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["other"])
        frozen()
        add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", valid_until="2027-01-02")
        s.commit()
        basis = _basis(s, m)
        s.add(_fill(TargetAllocation, mandate_id=m.id, tenant_id=m.tenant_id, policy_id="pol-1", is_current=1,
                    effective_constraints_json=json.dumps({"mandate_cost_basis": basis})))
        s.commit()
        frozen("2027-01-03T09:00:00.000000Z")
        monkeypatch.setattr(mfa, "today", lambda: date(2027, 1, 3))
        ended = mfa.list_out(s, USERS["admin"], m)["status_text"]
    assert ended == ("Die gespeicherte Soll-Allokation ist veraltet. Gebührenvereinbarung: Berechnet mit Fassung 1 "
                     "(gültig vom 01.01.2026 bis 02.01.2027). Die Gebührenvereinbarung ist am 02.01.2027 abgelaufen; "
                     "seither gilt die Firmenvorgabe. Bitte Strategie neu berechnen.")


def _basis(s, m, day=STICHTAG, chf=2_500_000):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    return mandate_forecast_cost_basis(s, m, _Policy(), day, basis_rappen=chf * 100, basis_currency="CHF")


def test_p2_1_backtest_texts_reference_and_advisor_hint(env, frozen):
    """Backtest: der Verweis ist derselbe Text wie im Kostenausweis; die
    Anweisung nur im App-Feld, nie im Hinweis."""
    from models.allocation import TargetAllocation
    from services.backtest_data import FEE_SOURCE_STRATEGY_BASIS_MANDATE, fee_version_texts
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        _add_policy(s)
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        v2 = add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-01", supersedes_id=v1.id)
        add_agreement(s, m.id, STAFFEL_V3, valid_from="2027-06-01", supersedes_id=v2.id)
        s.commit()
        ta = TargetAllocation(id="ta-pk33d", mandate_id=m.id, version=1, is_current=1, policy_id="pol-1",
                              effective_constraints_json=json.dumps({"mandate_cost_basis": {"agreement_record": {
                                  "kind": fa.RUN_FEE_SOURCE_MANDATE, "id": v2.id}}}),
                              created_at="2027-01-02T09:00:00Z")
        for column in TargetAllocation.__table__.columns:
            if getattr(ta, column.name) is None and not column.nullable and column.default is None \
                    and column.server_default is None and column.name not in ("id",):
                setattr(ta, column.name, "x" if str(column.type).startswith(("VARCHAR", "TEXT", "STRING")) else 0)
        s.add(ta)
        s.commit()
        source = FEE_SOURCE_STRATEGY_BASIS_MANDATE
        active = fee_version_texts(s, m, ta.id, source)
        frozen("2027-06-01T09:00:00.000000Z")
        changed = fee_version_texts(s, m, ta.id, source)
    assert active == ("Gebühren: Die Gebührenvereinbarung (Fassung 2) ist für den ganzen Zeitraum angewendet, auch "
                      "für Jahre vor ihrer Gültigkeit.",
                      "Gebühren gemäss Gebührenvereinbarung Fassung 2, gültig vom 01.01.2027 bis 31.05.2027.", False)
    assert changed[1] == ("Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027). "
                          "Seit 01.06.2027 gilt Fassung 3.")
    assert changed[2] is True and changed[0] == active[0]
    assert not INSTRUCTION.search(changed[0] + changed[1])


# --- P2-1: Gate-Hinweis im Kundendokument ohne Anweisung -----------------------------------


@pytest.mark.parametrize("advisor, customer", [
    ("Soll-Allokation veraltet – Projektionen ausgeblendet. Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig "
     "vom 01.01.2027 bis 31.05.2027). Seit 01.06.2027 gilt Fassung 3. Prognosen dieser Strategie werden deshalb "
     "nicht angezeigt. Bitte Strategie neu berechnen.",
     "Soll-Allokation veraltet – Projektionen ausgeblendet. Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig "
     "vom 01.01.2027 bis 31.05.2027). Seit 01.06.2027 gilt Fassung 3. Prognosen dieser Strategie werden deshalb "
     "nicht angezeigt."),
    ("Soll-Allokation veraltet – Projektionen ausgeblendet. Sterbetafel aktualisiert (BFS 2025) – Planungshorizont "
     "neu berechnen. Prognosen dieser Strategie werden deshalb nicht angezeigt. Bitte Strategie neu berechnen.",
     "Soll-Allokation veraltet – Projektionen ausgeblendet. Sterbetafel aktualisiert (BFS 2025). Prognosen dieser "
     "Strategie werden deshalb nicht angezeigt."),
    ("Kein aktuelles Risikoprofil – Projektionen ausgeblendet. Die Soll-Allokation kann nicht gegen ein eindeutiges "
     "aktuelles Risikoprofil geprueft werden. Bitte Risikoprofil erfassen und Strategie neu berechnen.",
     "Kein aktuelles Risikoprofil – Projektionen ausgeblendet. Die Soll-Allokation kann nicht gegen ein eindeutiges "
     "aktuelles Risikoprofil geprueft werden."),
])
def test_p2_1_customer_gate_text_drops_the_instruction(advisor, customer):
    from services.report_projection_gate import STATUS_STALE, ProjectionGate, customer_gate_text

    assert customer_gate_text(advisor) == customer
    gate = ProjectionGate(STATUS_STALE, "inputs", advisor.split(" – Projektionen ausgeblendet. ", 1)[1])
    assert gate.advisor_message.endswith("neu berechnen.") and not INSTRUCTION.search(gate.customer_message)


# --- P3-3: eine Uhr je Bewertungsstichtag --------------------------------------------------


def test_p3_3_fee_day_of_a_run_is_its_bound_valuation_date(env, frozen):
    """UTC-Host, 31.12.2026 23:30 Z: der Lauf bindet den 31.12. (Bewertungs-
    stichtag); alle Gebuehrenkanaele des Laufs nehmen denselben Tag -- die
    Drift vergleicht mit dem Zuercher Tag (01.01.) und meldet den Wechsel."""
    from services.portfolio_engine_payload import fee_agreement_today, fee_agreement_wall_day, mandate_run_fee_fields
    from services.valuation_clock import bound_valuation_date, bound_valuation_date_or_none
    frozen("2026-12-31T23:30:00.000000Z")
    assert fee_agreement_wall_day() == date(2027, 1, 1) == fee_agreement_today() == fee_agreement_today(None)
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        add_agreement(s, m.id, STAFFEL_V2, valid_from="2027-01-01", supersedes_id=v1.id)
        s.commit()
        with bound_valuation_date(date(2026, 12, 31)):
            day = fee_agreement_today(bound_valuation_date_or_none())
            assert day == date(2026, 12, 31) and fee_agreement_wall_day() == date(2027, 1, 1)
            fields = mandate_run_fee_fields(s, m, _Policy(), day)
    assert json.loads(fields["fee_origin_json"])["id"] == v1.id


def test_p3_3_generate_reads_the_fee_day_three_times_from_one_clock():
    """Verdrahtung: Generate liest den Gebuehrentag an drei Stellen, alle ueber
    ``fee_agreement_today`` (gebundener Stichtag); Drift und Maske ueber die Wanduhr."""
    import inspect

    import services.backtest_data as bd
    import services.manual_target_allocation as manual
    import services.mandate_fee_agreements as mfa
    import services.portfolio_engine as engine
    import services.portfolio_engine_payload as payload

    bound = "fee_agreement_today(bound_valuation_date_or_none())"
    assert inspect.getsource(engine).count(bound) == 3 and "fee_agreement_today()" not in inspect.getsource(engine)
    assert inspect.getsource(manual).count(bound) == 2 and "fee_agreement_today()" not in inspect.getsource(manual)
    assert "return bound or fee_agreement_wall_day()" in inspect.getsource(payload.fee_agreement_today)
    assert "fee_agreement_wall_day().isoformat()" in inspect.getsource(payload.fee_agreement_drift_state_for)
    assert "return fee_agreement_wall_day()" in inspect.getsource(mfa.today)
    assert "fee_agreement_wall_day().isoformat()" in inspect.getsource(bd.fee_version_texts)


# --- P3-5: dieselbe Person -- Leser exakt wie die DB ---------------------------------------


PAIRS = [("pk33-advisor\t", "Pk33-Advisor "), ("adv", "ADV"), (" adv", "adv "), ("adv\u00a0", "adv"),
         ("adv\n", "adv"), ("Ädv", "ädv"), ("a", "b"), ("x-1", "X-1  ")]


@pytest.mark.parametrize("built", ["create_all", "alembic"])
def test_p3_5_same_person_reader_equals_the_database(tmp_path, built):
    """Matrix echter Zeilen: die DB nimmt die Freigabe genau dann an, wenn der
    Leser zwei verschiedene Personen sieht (Probe ``test_zz_a1197c_mig``)."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / f'{built}.db'}")
    if built == "create_all":
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            for stmt in ("DROP TRIGGER IF EXISTS trg_mandate_fee_agreements_tenant_guard",
                         "PRAGMA foreign_keys=OFF"):
                conn.execute(text(stmt))
    else:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            _migration("b4e7d2a9c6f1_pk33_mandate_fee_agreements.py").upgrade()
            _migration("c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py").upgrade()
    verdicts = []
    for i, (created, decided) in enumerate(PAIRS):
        row = {"id": f"a{i}", "tenant_id": "t", "mandate_id": "m", "client_id": "c", "version": i + 1,
               "status": "pending_approval", "valid_from": "2027-01-01", "fee_model_json": "{}",
               "vat_treatment": "plus_vat", "billing_frequency": "annual", "evidence_kind": "meeting_minutes",
               "evidence_date": "2026-12-20", "evidence_reference": "r", "content_sha256": "c" * 64,
               "created_by": created, "created_at": "t0"}
        with engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys=OFF"))
            conn.execute(text("INSERT INTO mandate_fee_agreements (" + ", ".join(row) + ") VALUES ("
                              + ", ".join(f":{k}" for k in row) + ")"), row)
        try:
            with engine.begin() as conn:
                conn.execute(text("UPDATE mandate_fee_agreements SET status = 'approved', decided_by = :w, "
                                  "decided_at = 't1', decision_sha256 = :d WHERE id = :i"),
                             {"w": decided, "d": "d" * 64, "i": row["id"]})
            accepted = True
        except Exception:  # noqa: BLE001 - CHECK oder Trigger
            accepted = False
        verdicts.append((repr(created), repr(decided), accepted, not fa.same_person_id(created, decided)))
    engine.dispose()
    assert [v for v in verdicts if v[2] != v[3]] == []
    assert any(v[2] for v in verdicts) and not all(v[2] for v in verdicts)


# --- P3-6: Downgrade behaelt den Mandanten-Guard -------------------------------------------


def test_p3_6_downgrade_on_create_all_keeps_the_tenant_guard(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'guard.db'}")
    Base.metadata.create_all(engine)
    guard = "trg_mandate_fee_agreements_tenant_guard"

    def triggers():
        with engine.connect() as conn:
            return {r[0] for r in conn.execute(text(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'mandate_fee_agreements'"))}

    assert guard in triggers()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration("c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py").downgrade()
    assert guard in triggers()
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration("c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py").upgrade()
    assert guard in triggers()
    engine.dispose()


# --- P3-8: Kleinigkeiten -------------------------------------------------------------------


def test_p3_8_writer_checks_with_the_reader_rule(monkeypatch):
    sha = fa.agreement_record_sha256(POLICY_JSON)
    out = fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON, version=3)
    assert fa.run_fee_origin_evidence_ok(out, json.loads(out), sha)
    monkeypatch.setattr(fa, "run_fee_origin_evidence_ok", lambda *a: False)
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON, version=3) is None


def test_p3_8_vat_rate_is_not_named_twice():
    item = {"category": ct.COST_VAT_CATEGORY, "rate_bps": 810, "basis_label": "Dienstleistungskosten netto (exkl. MWST)",
            "label": "Mehrwertsteuer 8.1 % auf Dienstleistungskosten"}
    assert ct.cost_row_basis_text(item) == "Dienstleistungskosten netto (exkl. MWST)"
    assert ct.cost_row_basis_text(item | {"label": "Mehrwertsteuer"}) == (
        "Dienstleistungskosten netto (exkl. MWST); 8.1 % auf die Gebühren")


# --- P3-1: Cache-Scope traegt den Stand der Fassungen --------------------------------------


def test_p3_1_cache_scope_changes_with_the_fee_agreement_state(env, frozen):
    from services.advisory_decision_envelope import advisory_report_cache_scope
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        empty = advisory_report_cache_scope(s, m)
        row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        first = advisory_report_cache_scope(s, m)
        assert first != empty and advisory_report_cache_scope(s, m) == first
        _tamper(s, "UPDATE mandate_fee_agreements SET fee_model_json = :j WHERE id = :id", id=row.id, j=POLICY_JSON)
        tampered = advisory_report_cache_scope(s, m)
        frozen("2027-01-02T23:00:00.000000Z")  # neuer Zuercher Tag
        next_day = advisory_report_cache_scope(s, m)
        other = advisory_report_cache_scope(s, s.get(Mandate, env["mids"]["other"]))
    assert len({empty, first, tampered, next_day}) == 4
    assert other != first


# --- P2-1: Kundendokumente -- Verweis vor den Zahlen, einmal, keine Anweisung, keine verwaiste Ueberschrift ---

CHANGED = ("Gebührenvereinbarung: Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027). "
           "Seit 01.06.2027 gilt Fassung 3.")


# Regel wie die Layout-Sonde von #1182 (tests/pdf_layout_probe.py, ``is_heading``):
# Ueberschrift = Absatz in einem Titelstil oder mit keepWithNext; dazu die
# Titelstile der Beratungsberichts-Palette (Kostenausweis).
HEADING_STYLE_NAMES = frozenset({"WATitle", "WASectionTitle", "WAHeading", "WASubheading", "ARH1", "ARH2", "ARH3"})


def _is_heading(flowable) -> bool:
    from reportlab.platypus import Paragraph

    if not isinstance(flowable, Paragraph):
        return False
    style = getattr(flowable, "style", None)
    return bool(getattr(style, "name", None) in HEADING_STYLE_NAMES or getattr(style, "keepWithNext", 0)
                or getattr(flowable, "keepWithNext", 0))


def _page_end_headings(monkeypatch, render):
    """Lokale Layout-Probe (Regel A1182b, G5): Seiten, deren letzter gezeichneter
    Inhalt eine Ueberschrift ist (``Frame.add``, nur lesend)."""
    from reportlab.platypus import Spacer
    from reportlab.platypus.frames import Frame

    placed = []
    original = Frame.add

    def add(self, flowable, canv, trySplit=0):
        ok = original(self, flowable, canv, trySplit)
        if ok:
            placed.append((canv.getPageNumber(), flowable))
        return ok

    monkeypatch.setattr(Frame, "add", add)
    render()
    monkeypatch.setattr(Frame, "add", original)
    last = {}
    for page, flowable in placed:
        if isinstance(flowable, Spacer) or getattr(flowable, "height", 1) == 0:
            continue
        last[page] = flowable
    return [(page, flowable.getPlainText()[:60]) for page, flowable in sorted(last.items()) if _is_heading(flowable)]


def _backtest(**over):
    import dataclasses

    from tests.test_backtest_pdf import _sample_data
    return dataclasses.replace(_sample_data(), **over)


def _pdf_pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages]


def test_p2_1_backtest_heading_never_ends_a_page(monkeypatch):
    """Probe s2 des Pruefers: der laengere Kostenabsatz schiebt «Hinweise zu
    diesem Backtest» ans Seitenende. Ueber alle Verschiebungen (eine Zeile
    Vorlauf mehr je Schritt) endet keine Seite mit einer Ueberschrift."""
    from tests.test_backtest_pdf import _ctx
    from services.pdf.reportlab_renderer import ReportLabRenderer

    orphans = []
    for n in range(84, 100):
        data = _backtest(warnings=["Kurzer Hinweis."], recalculation_note="Neuberechnung. " * (n * 4),
                         fee_agreement_reference=CHANGED)
        orphans += [(n, *o) for o in _page_end_headings(monkeypatch, lambda: ReportLabRenderer().render_backtest(
            _ctx(), data))]
    assert orphans == []


def test_p2_1_backtest_pdf_names_the_version_once_before_the_costs_without_instruction():
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from services.report_projection_gate import customer_gate_text
    from tests.test_backtest_pdf import _ctx

    advisor = ("Soll-Allokation veraltet – Projektionen ausgeblendet. " + CHANGED
               + " Prognosen dieser Strategie werden deshalb nicht angezeigt. Bitte Strategie neu berechnen.")
    for hint in (None, customer_gate_text(advisor)):
        pages = _pdf_pages(ReportLabRenderer().render_backtest(_ctx(), _backtest(
            fee_agreement_reference=CHANGED, projection_hidden_hint=hint)))
        text = " ".join(pages)
        assert text.count("Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027).") == 1, hint
        assert not re.search(r"neu\s+berechnen", text), hint
        first = next(i for i, p in enumerate(pages) if "Berechnet mit Fassung 2" in p)
        assert first <= 1, (first, hint)  # Seite 1/2, vor dem Anhang mit den Kostenannahmen
        assert text.index("Berechnet mit Fassung 2") < text.index("Anhang: Methodik und Grenzen")


def test_p2_1_kostenausweis_pdf_names_the_version_before_the_numbers(monkeypatch):
    from services.pdf.base import CostDisclosurePDFData
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_cost_disclosure_pdf import _ctx, _full_payload

    payload = _full_payload() | {"fee_agreement_reference": CHANGED, "fee_origin": fa.FEE_ORIGIN_AGREED_MANDATE}
    data = CostDisclosurePDFData(mandate_number="M-1", advisory_wealth_rappen=1_000_000_00, payload=payload)
    pages = _pdf_pages(ReportLabRenderer().render_cost_disclosure(_ctx(), data))
    text = " ".join(pages)
    assert text.count("Berechnet mit Fassung 2 (gültig vom 01.01.2027 bis 31.05.2027).") == 1
    assert not re.search(r"neu\s+berechnen", text)
    page = next(i for i, p in enumerate(pages) if "Berechnet mit Fassung 2" in p)
    assert page <= 1 and pages[page].index("Berechnet mit Fassung 2") < pages[page].index("7'500")
    for warnings in range(0, 40, 3):
        many = payload | {"warnings": [f"Hinweis {i}: Angabe geschätzt." for i in range(warnings)]}
        orphans = _page_end_headings(monkeypatch, lambda: ReportLabRenderer().render_cost_disclosure(
            _ctx(), CostDisclosurePDFData(mandate_number="M-1", advisory_wealth_rappen=1_000_000_00, payload=many)))
        assert orphans == [], (warnings, orphans)


def test_p3_2_strategy_pdf_names_the_version_used(env, frozen):
    """Kostenbasis der Strategie traegt den Verweis (derselbe Text wie
    Kostenausweis und Backtest); der Abschnitt Investitionsansatz druckt ihn."""
    from reportlab.platypus import Paragraph

    from services.pdf.base import PDFContext
    from services.pdf.documents.anlagestrategie import _investitionsansatz_section
    from services.portfolio_engine_payload import strategy_basis_with_reference
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        s.commit()
        basis = _basis(s, m)
        out = strategy_basis_with_reference(s, m.id, "pol-1", basis, _records(s, m.id))
        policy_basis = strategy_basis_with_reference(s, m.id, "pol-1", {"status": "gross"}, [])
    assert out["fee_agreement_reference"] == "Gebühren gemäss Gebührenvereinbarung Fassung 1, gültig ab 01.01.2026."
    assert "fee_agreement_reference" not in policy_basis
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=date(2027, 1, 2), base_currency="CHF")
    texts = [f.getPlainText() for f in _investitionsansatz_section(
        ctx, SimpleNamespace(forecast_fee_reference=out["fee_agreement_reference"])) if isinstance(f, Paragraph)]
    assert texts.count(out["fee_agreement_reference"]) == 1


# --- A1182e (Koordination): Nachdruck des Vertrags --------------------------------------------


@pytest.mark.xfail(strict=True, reason="#1182: vertrag.pdf laeuft auf #1197 noch ueber den alten Archivpfad "
                                       "(jeder Abruf legt eine neue Fassung an); Fix kommt mit #1182, nicht doppelt hier")
def test_fee_evidence_stays_valid_after_three_contract_reprints(env, frozen):
    """Gebührennachweis bleibt nach 3 Vertragsnachdrucken gültig: dreimal der
    Archivpfad von ``GET …/vertrag.pdf`` (neue Fassung je Abruf) -- der
    unterschriebene Vertrag, auf den die Vereinbarung zeigt, bleibt Nachweis."""
    from services.document_archive import archive_generated_pdf
    from services.recommendation_release_gate import CONTRACT_DOCUMENT_TYPE
    mid = env["mids"]["own"]
    with env["sf"]() as s:
        row = add_agreement(s, mid, STAFFEL_JSON)
        s.commit()
        assert _records(s, mid)[0]["client_evidence_ok"] is True  # Positivkontrolle
        advisor = SimpleNamespace(id="pk33-advisor", role="advisor", full_name="Berater PK33", username="pk33-advisor", tenant_id=s.get(Mandate, mid).tenant_id)
        for n in range(3):
            archive_generated_pdf(s, mandate_id=mid, document_type=CONTRACT_DOCUMENT_TYPE,
                                  title="Beratungsvertrag", pdf_bytes=b"%PDF-1.4 nachdruck " + str(n).encode(),
                                  content_hash=f"nachdruck-{n}", current_user=advisor)
            s.commit()
        rec = _records(s, mid)[0]
        basis = _basis(s, s.get(Mandate, mid), day=STICHTAG)
    assert row.evidence_document_id
    assert rec["client_evidence_ok"] is True
    assert basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE
