"""fee6d (Koordinator 29.12., Befundklasse C-H340-05 / C-H351-03): Herkunft der
Gebuehren eines Empfehlungslaufs und Umfang des Kostenausweises.

Befund (Kopf f9074115):
1. Empfehlungslauf: ``resolve_fee_terms`` nannte jeden Lauf des Mandats
   «Gebührenvereinbarung dieses Mandats» (Backtest «gemäss Vereinbarung»),
   obwohl beide Schreibstellen (Engine, manueller Lauf) nur eine Kopie von
   ``policy.fee_model_json`` speichern -- eine Firmenvorgabe.
2. Kostenausweis: PDF (``COST_SCOPE_INCLUDED``) und Reporting
   (``Kostenausweis.tsx``) sagten fest «Gebühren gemäss
   Gebührenvereinbarung», ohne Beleg.

Vertrag jetzt:
* Der Lauf haelt beim Schreiben die Quelle fest (``fee_origin_json``: Art,
  Kennung, Fassung, Pruefwert; ``core.fee_agreement.run_fee_origin_evidence``).
* EINE Entscheidung ``core.fee_agreement.run_fee_origin``: Mandat nur mit
  Beleg auf eine Vereinbarung dieses Mandats; Policy-Beleg (Kennung = Policy
  des Laufs, Pruefwert gleich) -> Firmenvorgabe; Lauf ohne eigene
  Vereinbarung -> Policy des Laufs -> Firmenvorgabe; Altlauf ohne Beleg,
  fremde Kennung, abweichender Pruefwert, freie Eingabe -> «Herkunft nicht
  dokumentiert».
* Backtest, Strategie-Kostenbasis (fee6b) und Kostenausweis (API, PDF,
  Reporting) lesen dieselbe Entscheidung; der Umfangsatz kommt aus
  ``core.customer_terms.cost_scope_included``. Zahlen und Hash des
  eingefrorenen Nachweises bleiben unveraendert.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import core.customer_terms as ct
import core.fee_agreement as fa
from models.mandates import Mandate
from models.review import RecommendationRun
from tests.pk33_support import add_agreement, mandate_evidence
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h306_bt_rest import BAL, _firm_fee, _mandate_run, _notice, _years
from tests.test_audit_z1_strategy_gates import (  # noqa: F401
    _add_assessment, _make_client_and_mandate, _rec_body, _seed_runtime, advisor, auth_client, session_factory,
)

AGREED, FIRM, UNDOC = "agreed_mandate", "firm_policy_not_mandate_specific", "agreement_origin_undocumented"
FEES = json.dumps({"default_advisory_fee_bps": 100, "custody_fee_bps": 20})
OTHER = json.dumps({"default_advisory_fee_bps": 90, "custody_fee_bps": 20})
BACKEND = Path(__file__).resolve().parents[1]
REPORTING = BACKEND.parent / "ares-desktop" / "frontend" / "reporting" / "src"
SCOPE = {
    AGREED: "Enthalten: Gebühren gemäss Vereinbarung, Produktkosten (TER)",
    FIRM: "Enthalten: Gebühren gemäss Firmenvorgabe, Produktkosten (TER)",
    UNDOC: "Enthalten: Gebühren (Herkunft nicht dokumentiert), Produktkosten (TER)",
}


SHA_V1 = "a" * 64
# PK-33: der gelesene Datensatz der Mandatsvereinbarung «v-1» (freigegeben, unversehrt).
# PK-33b: unversehrt = Inhalt und Entscheid (``intact``), Kundennachweis gebunden.
RECORD = {"id": "v-1", "mandate_id": "m1", "status": "approved", "content_ok": True, "decision_ok": True,
          "intact": True, "client_evidence_ok": True, "content_sha256": SHA_V1, "version": 1,
          "fee_agreement_sha256": fa.agreement_record_sha256(FEES)}


def _origin(evidence, fees=FEES, *, run_mandate="m1", policy="p1", mandate="m1", record=RECORD):
    return fa.run_fee_origin(evidence, fees, run_mandate_id=run_mandate, run_policy_id=policy, mandate_id=mandate,
                             mandate_agreement=record)


# --- die eine Entscheidung -------------------------------------------------------


def test_run_origin_needs_recorded_evidence_of_this_mandate():
    mandate_ev = fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_MANDATE, "v-1", FEES, mandate_id="m1",
                                            record_sha256=SHA_V1, version=1)
    policy_ev = fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", FEES, version=3)
    assert json.loads(policy_ev) == {"v": 1, "kind": "optimizer_policy", "id": "p1", "version": 3,
                                     "fee_agreement_sha256": fa.agreement_record_sha256(FEES)}
    assert _origin(mandate_ev) == AGREED
    assert _origin(policy_ev) == FIRM
    cases = {
        "Altlauf ohne Beleg": _origin(None),
        "Beleg unlesbar": _origin("{kaputt"),
        "fremdes Mandat (Beleg)": _origin(mandate_ev, mandate="m2", run_mandate="m2"),
        "fremdes Mandat (Lauf)": _origin(mandate_ev, run_mandate="m2"),
        "Pruefwert abweichend (Mandat)": _origin(mandate_ev, OTHER),
        "Pruefwert abweichend (Policy)": _origin(policy_ev, OTHER),
        "fremde Policy": _origin(policy_ev, policy="p2"),
        "unbekannte Art": _origin(policy_ev.replace("optimizer_policy", "x")),
        "unbekannte Fassung": _origin(policy_ev.replace('"v":1', '"v":2')),
        # PK-33: ein Mandatsbeleg zaehlt nur mit seinem freigegebenen, unversehrten Datensatz.
        "Datensatz fehlt": _origin(mandate_ev, record=None),
        "Datensatz offen": _origin(mandate_ev, record=dict(RECORD, status="pending_approval")),
        "Datensatz zurueckgezogen": _origin(mandate_ev, record=dict(RECORD, status="withdrawn")),
        "Datensatz veraendert": _origin(mandate_ev, record=dict(RECORD, content_ok=False)),
        "Entscheid veraendert": _origin(mandate_ev, record=dict(RECORD, decision_ok=False, intact=False)),
        "Datensatz fremdes Mandat": _origin(mandate_ev, record=dict(RECORD, mandate_id="m2")),
        "Datensatz andere Kennung": _origin(mandate_ev, record=dict(RECORD, id="v-2")),
        "Datensatz andere Vereinbarung": _origin(mandate_ev, record=dict(RECORD, fee_agreement_sha256="b" * 64)),
        "Beleg anderer Inhalt": _origin(mandate_ev.replace(SHA_V1, "c" * 64)),
        # C-H357-05 (h357c): die Fassung im Beleg ist die des Datensatzes.
        "Datensatz andere Fassung": _origin(mandate_ev, record=dict(RECORD, version=2)),
    }
    assert cases == dict.fromkeys(cases, UNDOC)
    # PK-33b (A1197 F1): ohne Kundennachweis belegt der Datensatz den Tarif, nie «Vereinbarung».
    assert _origin(mandate_ev, record=dict(RECORD, client_evidence_ok=False)) == fa.FEE_ORIGIN_MANDATE_RECORDED
    # Lauf ohne eigene Vereinbarung liest die Policy des Laufs: Firmenvorgabe.
    assert _origin(None, None) == FIRM and _origin(None, None, policy=None) == UNDOC
    # Ohne gueltige Vereinbarung oder Kennung entsteht kein Beleg.
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", None) is None
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "", FEES) is None
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_MANDATE, "v-1", FEES, record_sha256=SHA_V1) is None
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_MANDATE, "v-1", FEES, mandate_id="m1") is None  # PK-33
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_MANDATE, "v-1", FEES, mandate_id="m1",
                                      record_sha256=SHA_V1) is None  # C-H357-05: ohne Fassung kein Beleg


def test_strategy_basis_counts_a_run_only_with_its_own_mandate_origin():
    sha = fa.agreement_record_sha256(FEES)
    basis = {"status": fa.FORECAST_COST_NET, "fee_agreement_sha256": sha,
             "agreement_record": {"kind": fa.STRATEGY_BASIS_RECORD_RUN, "id": "r1", "mandate_id": "m1"}}
    record = {"kind": fa.STRATEGY_BASIS_RECORD_RUN, "id": "r1", "mandate_id": "m1", "fee_model_json": FEES}
    got = {o: fa.strategy_cost_basis_origin(basis, mandate_id="m1", mandate_record=dict(record, origin=o))
           for o in (AGREED, FIRM, UNDOC)}
    assert got == {AGREED: AGREED, FIRM: UNDOC, UNDOC: UNDOC}


# --- Schreibstellen ----------------------------------------------------------------


def test_engine_run_records_the_policy_as_its_source(tmp_path):
    """Produktionsstrecke: der Lauf der Engine ist eine Kopie der Policy."""
    import test_golden_snapshot_ch_regression as G
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from services.portfolio_engine import generate_recommendation_run, generate_target_allocation

    engine = create_engine(f"sqlite:///{tmp_path / 'fee6d.db'}", connect_args={"check_same_thread": False})
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    from services.valuation_clock import bound_valuation_date

    import product_evidence_test_support as support

    # Synthetische Produktevidenz ueber den echten Freigabeweg (wie conftest
    # fuer die Bestandsmodule); alle Gates bleiben aktiv.
    with bound_valuation_date(G.AS_OF), support.synthetic_evidence_for_existing_flows():
        _engine_run_case(sf, G, generate_recommendation_run, generate_target_allocation)
    engine.dispose()


def _engine_run_case(sf, G, generate_recommendation_run, generate_target_allocation):
    combo = G.COMBOS[0]
    adv, _cid, mid, _aid = G._seed_ch_mandate(sf, suffix="fee6d", score_x10=combo["score_x10"])
    with sf() as s:
        m = s.get(Mandate, mid)
        ta_id = generate_target_allocation(s, m, adv, preferences=combo["preferences"])["target_allocation"].id
        s.commit()
    with sf() as s:
        m = s.get(Mandate, mid)
        run_id = generate_recommendation_run(s, m, adv, preferences=combo["preferences"],
                                             target_allocation_id=ta_id)["run"].id
        s.commit()
    with sf() as s:
        run = s.get(RecommendationRun, run_id)
        ev = json.loads(run.fee_origin_json)
        assert ev["kind"] == "optimizer_policy" and ev["id"] == run.policy_id
        assert ev["fee_agreement_sha256"] == fa.agreement_record_sha256(run.fee_assumptions_json)
        assert fa.recommendation_run_fee_origin(run, mid) == FIRM


@pytest.mark.parametrize("fees,want", [("policy", FIRM), ("other", UNDOC)])
def test_manual_run_records_a_source_only_for_the_policy_copy(auth_client, session_factory, advisor, fees, want):  # noqa: F811
    from models.allocation import OptimizerPolicy

    _seed_runtime(session_factory, advisor.id)
    _cid, mid = _make_client_and_mandate(session_factory, advisor)
    _add_assessment(session_factory, mid, advisor.id)
    with session_factory() as s:
        policy = s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
        policy.fee_model_json = FEES
        s.commit()
        policy_id = policy.id
    body = _rec_body(policy_id, fee_assumptions_json=FEES if fees == "policy" else OTHER)
    resp = auth_client.post(f"/mandates/{mid}/recommendations", json=body)
    assert resp.status_code == 201, resp.text
    with session_factory() as s:
        run = s.get(RecommendationRun, resp.json()["id"])
        assert (run.fee_origin_json is None) is (want == UNDOC)
        assert fa.recommendation_run_fee_origin(run, mid) == want


# --- Backtest: Herkunft folgt dem Beleg, Zahlen nicht --------------------------------


@pytest.mark.parametrize("evidence,source,text", [
    ("mandate", "mandate_recommendation_run", "Gebührenvereinbarung dieses Mandats"),
    ("policy", "recommendation_run_firm_policy", "Gebührenvorgabe der Firma, festgehalten im aktuellen Empfehlungslauf"),
    (None, "recommendation_run_origin_undocumented", "Gebührenannahme: Herkunft nicht dokumentiert"),
], ids=["mandate", "policy", "undocumented"])
def test_backtest_run_path_names_the_recorded_origin(sf, evidence, source, text):  # noqa: F811
    _years(sf, 2015, 2024)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _mandate_run(sf, mid, 50, 0, evidence=evidence)
    res = _run(sf, mid, start_year=2015, end_year=2024, production_mode=False)
    assert res["strategy_fee_bps"] == 50, "Zahlen bleiben die des Laufs"
    assert res["fee_source"] == source
    notice = _notice(res)
    assert text in notice, notice
    assert ("Gebührenvereinbarung dieses Mandats" in notice) is (evidence == "mandate")
    assert ("gemäss Vereinbarung" in json.dumps(res, ensure_ascii=False)) is (evidence == "mandate")


# --- Kostenausweis: API, PDF, Reporting -------------------------------------------------


def _certified(session_factory):  # noqa: F811
    from tests.test_cost_disclosure_frozen_evidence import _certified_mandate

    return _certified_mandate(session_factory, suffix="fee6d")


def _set_evidence(session_factory, run_id, kind):  # noqa: F811
    """Der Lauf erhaelt (wie aus der Engine) die Kopie der Policy-Vereinbarung,
    dann die festgehaltene Herkunft ``kind``; der eingefrorene Nachweis bleibt."""
    from models.allocation import OptimizerPolicy

    with session_factory() as db:
        run = db.get(RecommendationRun, run_id)
        run.fee_assumptions_json = db.get(OptimizerPolicy, run.policy_id).fee_model_json
        assert fa.agreement_record_sha256(run.fee_assumptions_json)
        run.fee_origin_json = {
            # PK-33: Beleg auf eine freigegebene Fassung dieses Mandats (echter Datensatz).
            "mandate": lambda: mandate_evidence(add_agreement(db, run.mandate_id, run.fee_assumptions_json)),
            "policy": lambda: fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, run.policy_id,
                                                         run.fee_assumptions_json),
            None: lambda: None,
        }[kind]()
        db.commit()


def _pdf_text(payload) -> str:
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from tests.test_h311_wm_honesty import _plain_texts

    return _plain_texts(build_kostenausweis_flowables(payload, make_advisory_styles()))


def test_cost_disclosure_scope_names_the_recorded_origin(session_factory):  # noqa: F811
    from tests.test_cost_disclosure_frozen_evidence import _payload, _snapshot_raw

    _adv, mid, run_id = _certified(session_factory)
    frozen_raw = _snapshot_raw(session_factory, run_id)
    assert "fee_origin" not in json.loads(frozen_raw)["payload"], "abgeleitet, nie eingefroren"
    seen = {}
    for kind, origin in (("policy", FIRM), (None, UNDOC), ("mandate", AGREED)):
        _set_evidence(session_factory, run_id, kind)
        payload = _payload(session_factory, mid)
        assert payload["evidence_frozen"] is True
        assert payload["fee_origin"] == origin
        assert payload["scope_included"].startswith(SCOPE[origin]), payload["scope_included"]
        text = _pdf_text(payload)
        assert SCOPE[origin] in text
        # PK-33b (A1197 F7): Verweis auf die Fassung nur beim Mandatsbeleg, genau einmal.
        reference = "Gebühren gemäss Gebührenvereinbarung Fassung 1, gültig ab 01.01.2026."
        assert payload.get("fee_agreement_reference") == (reference if kind == "mandate" else None)
        assert text.count("Gebührenvereinbarung") == (1 if kind == "mandate" else 0), text
        seen[kind] = (payload["content_hash"], payload["totals"], payload["cost_items"])
        assert _snapshot_raw(session_factory, run_id) == frozen_raw
    assert len({json.dumps(v, sort_keys=True) for v in seen.values()}) == 1, "Zahlen und Hash unveraendert"


def test_run_without_own_fees_reads_its_policy_as_firm_policy(session_factory):  # noqa: F811
    """Lauf ohne eigene Vereinbarung: Kostenausweis liest die Policy des Laufs."""
    from tests.test_cost_disclosure_frozen_evidence import _payload

    _adv, mid, run_id = _certified(session_factory)
    with session_factory() as db:
        run = db.get(RecommendationRun, run_id)
        assert not fa.agreement_record_sha256(run.fee_assumptions_json) and run.fee_origin_json is None
    payload = _payload(session_factory, mid)
    assert payload["fee_origin"] == FIRM
    assert payload["scope_included"].startswith(SCOPE[FIRM])


def test_pdf_and_reporting_fall_back_to_undocumented_without_server_text():
    from services.pdf.components.kostenausweis import COST_SCOPE_INCLUDED, scope_included_text

    assert COST_SCOPE_INCLUDED == ct.cost_scope_included(None) == ct.cost_scope_included("x")
    assert COST_SCOPE_INCLUDED.startswith(SCOPE[UNDOC])
    assert scope_included_text({}) == scope_included_text(None) == COST_SCOPE_INCLUDED
    assert scope_included_text({"scope_included": ct.cost_scope_included(FIRM)}).startswith(SCOPE[FIRM])
    tsx = (REPORTING / "pages" / "Kostenausweis.tsx").read_text(encoding="utf-8")
    # Reporting ohne Serverfeld: kein Herkunftssatz (fee6c), keine Vereinbarung.
    assert f"'{ct.COST_SCOPE_INCLUDED_NO_ORIGIN}'" in tsx
    assert ct.COST_SCOPE_INCLUDED_NO_ORIGIN == ct.COST_SCOPE_INCLUDED_TEMPLATE.format(fees="Gebühren")
    assert "{data.scope_included || COST_SCOPE_INCLUDED}" in tsx


# --- Waechter: Kostenausweis-Kontext ------------------------------------------------------

_COST_CONTEXT = (
    "services/cost_disclosure.py",
    "services/pdf/components/kostenausweis.py",
)
_COST_FRONTEND = (REPORTING / "pages" / "Kostenausweis.tsx",)
_AGREEMENT_WORDS = ("Gebührenvereinbarung", "vereinbart", "gemäss Vereinbarung")


def _literals(source: str) -> list[str]:
    tree = ast.parse(source)
    docs = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant):
            docs.add(id(body[0].value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            out.append(node.value)
    return out


def test_guard_no_agreement_claim_in_the_cost_disclosure_context():
    found = []
    for rel in _COST_CONTEXT:
        for text in _literals((BACKEND / rel).read_text(encoding="utf-8")):
            found += [(rel, text[:100]) for w in _AGREEMENT_WORDS if w in text]
    for path in _COST_FRONTEND:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(("//", "*", "/*")):
                continue
            found += [(path.name, line.strip()[:100]) for w in _AGREEMENT_WORDS if w in line]
    assert found == [], found
    # Verhalten: nur die belegte Mandatsherkunft nennt eine Vereinbarung.
    for origin in (FIRM, UNDOC, "assumed_user_input", "none", None, "x"):
        assert "Vereinbarung" not in ct.cost_scope_included(origin), origin
        assert "vereinbart" not in ct.cost_scope_included(origin), origin
    assert "gemäss Vereinbarung" in ct.cost_scope_included(AGREED)
