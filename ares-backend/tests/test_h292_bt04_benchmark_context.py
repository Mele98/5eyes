"""H-292 BT-04: ein typisierter Benchmark-Kontext fuer App, JSON und PDF.

Befund: die App sendet ``benchmark_sub_assets`` an ``backtest.pdf``; Route und
``_build_backtest_data`` kannten den Parameter nicht, das PDF zeigte still
KEINEN Benchmark. Aufloesung und Herkunft des Benchmarks fehlten im
PDF-Datenmodell.
"""
from __future__ import annotations

import datetime
import inspect
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def sf(tmp_path):
    from database import Base
    from models import (  # noqa: F401
        allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
    )

    engine = create_engine(f"sqlite:///{tmp_path / 'bt04.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield SF
    engine.dispose()


def _seed(SF) -> str:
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
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="K",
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
            target_equities_bps=6000, target_bonds_bps=3000, target_real_estate_bps=500,
            target_alternatives_bps=0, target_liquidity_bps=500,
            advisory_wealth_at_generation_rappen=500_000_00, policy_id=pid,
            set_by=adv, set_at=t, created_at=t, updated_at=t, **band,
        ))
        for y in range(2015, 2021):
            for de in DE:
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de,
                                             return_bps=400, source="seed", created_at=t, updated_at=t))
            for key in ("Aktien_Welt", "Obligationen_CH_IG"):
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=key.split("_")[0],
                                             sub_asset_class=key, return_bps=600, source="seed",
                                             created_at=t, updated_at=t))
        s.commit()
    return mid


def _mandate(s, mid):
    from models.mandates import Mandate

    return s.get(Mandate, mid)


SUB = {"Aktien_Welt": 6000, "Obligationen_CH_IG": 4000}


def test_json_result_carries_typed_benchmark_context(sf):
    from services.backtest_strategy import run_strategy_backtest

    mid = _seed(sf)
    with sf() as s:
        none = run_strategy_backtest(s, _mandate(s, mid))
        free = run_strategy_backtest(s, _mandate(s, mid),
                                     benchmark_weights_bps={"equities": 6000, "bonds": 4000})
        sub = run_strategy_backtest(s, _mandate(s, mid), benchmark_sub_weights_bps=SUB,
                                    benchmark_fee_bps=25)
    assert none["benchmark_context"]["kind"] == "none"
    assert none["benchmark_context"]["result_key"] is None
    ctx = free["benchmark_context"]
    assert ctx["kind"] == "free_mix" and ctx["result_key"] == "benchmark"
    assert ctx["label"] == "Explorativer Vergleich – frei gewählt, nicht freigegeben: Aktien 60 % · Obligationen 40 %"  # BT-09: Kennzeichnung freie Wahl
    ctx = sub["benchmark_context"]
    assert ctx["kind"] == "free_sub_asset_mix" and ctx["result_key"] == "benchmark_sub_asset"
    assert ctx["label"] == "Explorativer Vergleich – frei gewählt, nicht freigegeben: Aktien Welt (Industrieländer) 60 % · Anleihen Schweiz (Investment Grade) 40 %"  # BT-09: Kennzeichnung freie Wahl
    assert ctx["sub_weights_bps"] == SUB
    assert ctx["resolution_used"] == "annual"
    assert ctx["benchmark_fee_bps"] == 25
    assert (ctx["start_year"], ctx["end_year"]) == (2015, 2020)


def test_pdf_route_accepts_sub_asset_benchmark():
    from routers.allocation import get_strategy_backtest
    from routers.pdf_reports import _build_backtest_data, get_backtest_pdf

    assert "benchmark_sub_assets" in inspect.signature(get_strategy_backtest).parameters
    assert "benchmark_sub_assets" in inspect.signature(get_backtest_pdf).parameters
    assert "benchmark_sub_weights_bps" in inspect.signature(_build_backtest_data).parameters


def test_pdf_data_takes_the_same_context_and_sub_benchmark_path(sf):
    from routers.pdf_reports import _build_backtest_data
    from services.backtest_strategy import run_strategy_backtest

    mid = _seed(sf)
    with sf() as s:
        json_result = run_strategy_backtest(s, _mandate(s, mid), benchmark_sub_weights_bps=SUB)
        data = _build_backtest_data(_mandate(s, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None, benchmark_sub_weights_bps=SUB)
    assert data.benchmark_context == json_result["benchmark_context"], "JSON und PDF verschieden"
    assert data.resolution_used == "annual"
    sub_path = json_result["benchmark_sub_asset"]["rebalanced"]["wealth_path_rappen"]
    assert list(data.benchmark_wealth_path_rappen) == [tuple(p) if isinstance(p, list) else p
                                                       for p in sub_path]
    assert data.benchmark_metrics


def _pdf_text(data) -> str:
    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import build_backtest_flowables

    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=datetime.date(2026, 12, 21),
                     base_currency="CHF")
    return "\n".join(str(getattr(f, "text", "")) for f in build_backtest_flowables(ctx, data))


def test_pdf_shows_benchmark_label_and_resolution(sf):
    from routers.pdf_reports import _build_backtest_data

    mid = _seed(sf)
    with sf() as s:
        data = _build_backtest_data(_mandate(s, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None, benchmark_sub_weights_bps=SUB,
                                    resolution="annual")
    text = _pdf_text(data)
    assert "Aktien Welt (Industrieländer) 60 % · Anleihen Schweiz (Investment Grade) 40 %" in text
    assert "Auflösung:</font> jährlich" in text


def test_app_header_uses_benchmark_context_label():
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    start = bundle.index("function btRender(data)")
    body = bundle[start:bundle.index("\nfunction ", start + 10)]
    assert "var bmCtx = data.benchmark_context || {};" in body
    assert "escapeHtml(bmCtx.label)" in body


def test_pdf_constants_match_engine_without_new_module_edge():
    """Das PDF-Modul haelt die Benchmark-Art "none" lokal (Architektur-Ratsche:
    keine neue Modulkante); sie muss der Engine entsprechen."""
    from services import backtest_strategy as engine
    from services.pdf.documents import backtest as pdf

    assert pdf.BENCHMARK_KIND_NONE == engine.BENCHMARK_KIND_NONE
