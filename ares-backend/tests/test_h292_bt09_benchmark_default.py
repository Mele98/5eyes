"""H-292 BT-09 / Entscheid D3: Benchmark-Standard und freie Wahl.

* Standard: die Referenzzeile der freigegebenen Hausmatrix fuer das
  Risikoprofil des Kunden, als solche gekennzeichnet (App, JSON, PDF).
* Freie Wahl bleibt moeglich, heisst (H-294) «explorativer Vergleich – frei
  gewählt, nicht freigegeben» und loest eine Passungswarnung aus, wenn der Aktienanteil
  mehr als 20 Prozentpunkte von der Strategie abweicht.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.test_backtest_projection_gate import _setup
from tests.test_sim_horizon_from_risk_profile_backend import (  # noqa: F401
    advisor_user,
    auth_client,
    session_factory,
)

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")
CONSERVATIVE = {"equities": 1500, "bonds": 6500, "real_estate": 500, "alternatives": 0, "liquidity": 1500}


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def sf(tmp_path):
    from database import Base
    from models import (  # noqa: F401
        allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
    )

    engine = create_engine(f"sqlite:///{tmp_path / 'bt09.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield SF
    engine.dispose()


def _seed(SF, weights=CONSERVATIVE) -> str:
    from models.allocation import OptimizerPolicy, TargetAllocation
    from models.clients import Client
    from models.mandates import Mandate
    from models.snapshots import AssetClassAnnualReturn
    from models.users import User

    t = _now()
    sfx = uuid.uuid4().hex[:6]
    adv, cid, mid, pid = f"adv-{sfx}", str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    with SF() as s:
        s.add(User(id=adv, username=adv, password_hash="h", full_name="A", role="advisor",
                   is_active=1, created_at=t, updated_at=t))
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="G",
                     advisor_id=adv, created_at=t, updated_at=t))
        s.add(Mandate(id=mid, client_id=cid, mandate_number=f"M-{sfx}", mandate_type="Anlageberatung",
                      opened_at=t, base_currency="CHF", created_at=t, updated_at=t))
        s.add(OptimizerPolicy(id=pid, policy_name="T", version=1, is_current=1, valid_from=t,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000,
                              max_alternatives_bps=1000, min_liquidity_bps=0,
                              created_by=adv, created_at=t, updated_at=t))
        band = {f"band_{b}_{m}_bps": (0 if m == "min" else 10000)
                for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")
                for m in ("min", "max")}
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            target_equities_bps=weights["equities"], target_bonds_bps=weights["bonds"],
            target_real_estate_bps=weights["real_estate"],
            target_alternatives_bps=weights["alternatives"], target_liquidity_bps=weights["liquidity"],
            advisory_wealth_at_generation_rappen=500_000_00, policy_id=pid,
            set_by=adv, set_at=t, created_at=t, updated_at=t, **band,
        ))
        for y in range(2015, 2020):
            for de in DE:
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de,
                                             return_bps=400, source="seed", created_at=t, updated_at=t))
            s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class="Aktien",
                                         sub_asset_class="Aktien_Welt", return_bps=500, source="seed",
                                         created_at=t, updated_at=t))
        s.commit()
    return mid


def _run(SF, mid, **kw):
    from models.mandates import Mandate
    from services.backtest_strategy import run_strategy_backtest

    with SF() as s:
        return run_strategy_backtest(s, s.get(Mandate, mid), **kw)


def test_free_unsuitable_benchmark_is_labelled_and_warned(sf):
    mid = _seed(sf)
    res = _run(sf, mid, benchmark_weights_bps={"equities": 10000})
    ctx = res["benchmark_context"]
    assert ctx["kind"] == "free_mix"
    assert ctx["approval"] == "exploratory"
    assert ctx["label"] == "Explorativer Vergleich – frei gewählt, nicht freigegeben: Aktien 100.0 %"  # C-H355-04
    assert (ctx["equity_share_bps"], ctx["strategy_equity_share_bps"]) == (10000, 1500)
    assert ctx["suitability_warning"] in res["warnings"]
    assert "Aktienanteil des Benchmarks 100.00 % gegenüber 15.00 % in der Strategie" in ctx["suitability_warning"]


def test_free_benchmark_within_20pp_has_no_warning(sf):
    mid = _seed(sf)
    res = _run(sf, mid, benchmark_weights_bps={"equities": 3500, "bonds": 6500})
    ctx = res["benchmark_context"]
    assert ctx["approval"] == "exploratory"
    assert ctx["suitability_warning"] is None
    assert not any("passt nicht zur Strategie" in w for w in res["warnings"])


def test_free_sub_asset_benchmark_is_checked_on_equity_share(sf):
    mid = _seed(sf)
    res = _run(sf, mid, benchmark_sub_weights_bps={"Aktien_Welt": 10000})
    ctx = res["benchmark_context"]
    assert ctx["kind"] == "free_sub_asset_mix" and ctx["approval"] == "exploratory"
    assert ctx["label"].startswith("Explorativer Vergleich – frei gewählt, nicht freigegeben: Aktien Welt (Proxy)")
    assert ctx["suitability_warning"] in res["warnings"]


def test_reference_benchmark_is_labelled_as_house_matrix(sf):
    mid = _seed(sf)
    ref = {"source": "house_matrix", "use": "strategy_backtest_benchmark", "currency": "CHF",
           "policy_version": 1, "valid_from": "2026-01-01", "profile_name": "Konservativ", "score_bucket": 2}
    res = _run(sf, mid, benchmark_weights_bps={"equities": 1000, "bonds": 9000}, benchmark_reference=ref)
    ctx = res["benchmark_context"]
    assert ctx["kind"] == "house_matrix_reference"
    assert ctx["approval"] == "house_matrix_reference"
    assert ctx["label"] == "Referenz der Hausmatrix (Konservativ): Aktien 10.0 % · Obligationen 90.0 %"  # C-H355-04
    assert ctx["reference"] == ref
    assert ctx["suitability_warning"] is None


def test_default_without_resolvable_reference_is_explicit(sf):
    from models.mandates import Mandate
    from services.house_matrix_benchmark import resolve_house_matrix_reference

    mid = _seed(sf)  # kein Risikoprofil -> keine Hausmatrix-Zeile
    with sf() as s:
        weights, reference, note = resolve_house_matrix_reference(s, s.get(Mandate, mid))
    assert weights is None and reference is None and note
    res = _run(sf, mid, benchmark_note=note)
    assert res["benchmark_context"]["kind"] == "none"
    assert res["benchmark"] is None
    assert any(w.startswith("Kein Standard-Benchmark: ") for w in res["warnings"]), res["warnings"]


@pytest.mark.timeout(240)
def test_api_and_pdf_default_to_house_matrix_reference(session_factory, advisor_user, auth_client):  # noqa: F811
    from io import BytesIO

    from pypdf import PdfReader

    mid = _setup(session_factory, advisor_user)
    resp = auth_client.get(f"/mandates/{mid}/backtest/strategy")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ctx = body["benchmark_context"]
    assert ctx["kind"] == "house_matrix_reference", ctx
    assert ctx["label"].startswith("Referenz der Hausmatrix")
    assert ctx["reference"]["source"] == "house_matrix"
    assert ctx["reference"]["policy_id"] and ctx["reference"]["policy_version"] is not None
    assert body["benchmark"] is not None
    pdf = auth_client.get(f"/mandates/{mid}/reports/backtest.pdf")
    assert pdf.status_code == 200, pdf.text
    text = " ".join((PdfReader(BytesIO(pdf.content)).pages[1].extract_text() or "").split())
    assert "Referenz der Hausmatrix" in text, text


# --- H-294 (Codex-Audit, D3): datierte Version, Nutzung, Waehrung; explorativ --
REF = {"source": "house_matrix", "use": "strategy_backtest_benchmark", "currency": "CHF",
       "policy_version": 3, "valid_from": "2026-01-01", "valid_to": None, "as_of": "2026-12-21",
       "profile_name": "Konservativ", "score_bucket": 2}


class _Policy:
    def __init__(self, valid_from, valid_to=None, version=3):
        self.valid_from, self.valid_to, self.version = valid_from, valid_to, version


def test_h294_reference_only_valid_on_dated_version(monkeypatch):
    from services import house_matrix_benchmark as hm

    class _Res:
        available, weights_bps, note, score_bucket, profile_name = True, {"equities": 1000}, None, 2, "K"

    class _TA:
        policy_id = "p1"

    for policy, ok in ((_Policy("2026-01-01"), True), (_Policy("2027-01-01"), False),
                       (_Policy("2025-01-01", "2026-06-30"), False), (_Policy("2026-01-01", version=None), False)):
        ta = _TA()
        ta.policy = policy
        monkeypatch.setattr(hm, "_current_target_allocation", lambda db, m, ta=ta: ta)
        monkeypatch.setattr(hm, "resolve_depotcheck_benchmark", lambda *a, **k: _Res())
        mandate = type("M", (), {"base_currency": "EUR"})()
        weights, ref, note = hm.resolve_house_matrix_reference(None, mandate, as_of="2026-12-21")
        if ok:
            assert ref["use"] == "strategy_backtest_benchmark" and ref["currency"] == "EUR"
            assert (ref["policy_version"], ref["valid_from"], ref["as_of"]) == (3, "2026-01-01", "2026-12-21")
        else:
            assert weights is None and ref is None and "kein verbindlicher Standard-Benchmark" in note


def test_h294_reference_for_other_currency_or_use_is_exploratory(sf):
    mid = _seed(sf)
    for bad in (dict(REF, currency="EUR"), dict(REF, use="depot_check"), dict(REF, valid_from=None)):
        res = _run(sf, mid, benchmark_weights_bps={"equities": 1000, "bonds": 9000}, benchmark_reference=bad)
        if bad["currency"] == "EUR":
            # Waehrungsvergleich nur, wenn die Engine die Ergebniswaehrung meldet.
            from services.backtest_strategy import benchmark_context_with_governance

            ctx = benchmark_context_with_governance(dict(res, return_currency="CHF"), reference=bad).to_payload()
        else:
            ctx = res["benchmark_context"]
        assert ctx["approval"] == "exploratory" and ctx["kind"] != "house_matrix_reference", ctx
        assert ctx["label"].startswith("Explorativer Vergleich – Hausmatrix-Referenz nicht bestätigt")
        assert ctx["reference"] is None and ctx["binding_note"]


def test_h294_free_choice_never_replaces_binding_reference(sf):
    mid = _seed(sf)
    res = _run(sf, mid, benchmark_weights_bps={"equities": 1500, "bonds": 8500}, binding_reference=REF)
    ctx = res["benchmark_context"]
    assert ctx["approval"] == "exploratory" and ctx["label"].startswith("Explorativer Vergleich – frei gewählt")
    assert ctx["binding_reference"] == REF
    note = "Explorativer Vergleich; verbindliche Referenz bleibt die Hausmatrix-Version 3 (Konservativ), gültig ab 2026-01-01, CHF."
    assert ctx["binding_note"] == note and note in res["warnings"]


def test_h294_routes_always_resolve_binding_reference():
    import inspect

    from routers import allocation, pdf_reports

    src = inspect.getsource(allocation.get_strategy_backtest) if hasattr(allocation, "get_strategy_backtest") \
        else inspect.getsource(allocation)
    assert "binding_reference=binding" in src and "binding = hm_reference" in src
    pdf = inspect.getsource(pdf_reports)
    assert "binding_reference=binding_reference" in pdf
    assert "_depotcheck_dated_reference(db, mandate, benchmark_status)" in pdf
