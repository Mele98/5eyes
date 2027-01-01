"""H-375 F4 (mcq) / C-H376-01 Pkt. 2 und 4: Rechennachweis, Versionen, kein Mischdruck.

* Die Reporting-Basis bindet Seed-, Ziehungs- und Kernversion und den
  Rechennachweis (SHA-256 der wirksamen Eingaben) des Laufs.
* Ein Lauf unter einem frueheren Schema (gespeicherte Basis ohne diese Felder
  bzw. mit Seed-Schema v2) ist ``stale`` und nennt die Schluessel.
* Der Bericht mischt keine gespeicherten ``mc_*``-Kennzahlen mit dem live
  gerechneten Faecher: die Kennzahlkarten lesen dieselbe Strategie-Payload.
* Nachdruck: zweimal gedruckt -> identische Zahlen; ueber den Versionswechsel
  (gespeicherte Basis v2) traegt der Faecher den Hinweis auf die Neuberechnung.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

import services.portfolio_engine_mc_simulation as sim

VALUATION = date(2027, 1, 2)


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.mandates import Mandate
    from models.users import User
    from services.foundation_example import upsert_foundation_example_case
    from services.valuation_clock import bound_valuation_date

    tmp = tmp_path_factory.mktemp("h375basis")
    engine = create_engine(f"sqlite:///{tmp / 'b.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    with bound_valuation_date(VALUATION):
        session.add(User(id="h375-b", username="h375b", password_hash="h", full_name="A", role="advisor",
                         is_active=1, created_at="2027-01-02T00:00:00.000Z", updated_at="2027-01-02T00:00:00.000Z"))
        session.commit()
        upsert_foundation_example_case(session, session.get(User, "h375-b"))
        session.commit()
    mandate = session.query(Mandate).order_by(Mandate.created_at.desc()).first()
    yield session, mandate
    session.close()
    engine.dispose()


def _payload(session, mandate):
    from services.advisory_report import _strategy_payload_for_report
    from services.monte_carlo_paths import resolve_allocation_cma
    from services.portfolio_engine import build_target_payload_from_allocation
    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(VALUATION):
        return _strategy_payload_for_report(
            session, mandate, build=build_target_payload_from_allocation, resolve_cma=resolve_allocation_cma,
        )


def test_reporting_basis_binds_versions_and_calculation_digest(case):
    session, mandate = case
    payload = _payload(session, mandate)
    mc = payload["monte_carlo"]
    reporting = payload["model_basis"]["reporting"]
    assert mc["seed_scheme"] == sim.MC_SEED_SCHEME == reporting["seed_scheme"]
    assert mc["draw_scheme"] == sim.MC_DRAW_SCHEME == reporting["draw_scheme"]
    assert mc["mc_model_version"] == sim.MC_KERNEL_MODEL_VERSION == reporting["mc_model_version"]
    assert mc["calculation_digest"].startswith("sha256:")
    assert reporting["mc_calculation_digest"] == mc["calculation_digest"]
    assert mc["simulations"] == 20_000
    # Die gespeicherte Basis der frisch berechneten Strategie ist ``verified``.
    replay = payload["reporting_model_basis_replay"]
    assert replay["status"] == "verified", replay


def test_old_scheme_snapshot_is_stale_with_reasons(case):
    from services.reporting_model_basis_replay import replay_reporting_model_basis

    session, mandate = case
    payload = _payload(session, mandate)
    live = dict(payload["model_basis"]["reporting"])
    old = {k: v for k, v in live.items() if k not in ("seed_scheme", "draw_scheme", "mc_model_version",
                                                       "mc_calculation_digest")}
    old.update(seed=792741732046896579, n_paths=2500)
    _basis, out = replay_reporting_model_basis(
        {**payload["model_basis"], "reporting": live}, {"reporting_model_basis": old},
    )
    replay = out["reporting_model_basis_replay"]
    assert replay["status"] == "stale"
    assert {"seed_scheme", "draw_scheme", "mc_model_version", "mc_calculation_digest", "seed", "n_paths"} <= set(
        replay["divergent_keys"])


def test_report_key_metrics_come_from_the_same_live_payload(case):
    """Kein Mischdruck: gespeicherte ``mc_*`` (hier absichtlich verfaelscht)
    erscheinen nie neben dem live gerechneten Faecher."""
    from services import advisory_report as ar
    from services.valuation_clock import bound_valuation_date

    session, mandate = case
    ta = ar._cached_current_ta(session, mandate)
    for name in ("mc_exp_vol_bps", "mc_exp_return_bps", "mc_max_drawdown_bps", "mc_var_95_bps"):
        setattr(ta, name, 1)
    with bound_valuation_date(VALUATION):
        metrics = ar._build_key_metrics(session, mandate)
    from core.mc_precision import display_kpi_bps

    mc = _payload(session, mandate)["monte_carlo"]
    # mcq2 (A1212 A3): Vol., Drawdown und VaR auf ihre Stufe >= 2 SE gerundet
    # (wie Anlagestrategie und App), die Rendite wie bisher.
    assert metrics["exp_vol_bps"] == display_kpi_bps(mc, "target_volatility_1y_bps")
    assert metrics["exp_return_bps"] == mc["target_annualized_return_p50_bps"]
    assert metrics["max_drawdown_bps"] == display_kpi_bps(mc, "target_max_drawdown_p50_bps")
    assert metrics["var_95_bps"] == display_kpi_bps(mc, "target_var_95_1y_bps")
    assert abs(metrics["var_95_bps"] - mc["target_var_95_1y_bps"]) <= mc["display_precision"]["kpi_steps_bps"][
        "target_var_95_1y_bps"] / 2
    session.rollback()


def test_reprint_is_identical_and_display_bound_to_precision(case):
    from core.mc_precision import display_series
    from services.monte_carlo_paths import report_fan_from_artifact

    session, mandate = case
    payload = _payload(session, mandate)
    first = report_fan_from_artifact(payload)
    second = report_fan_from_artifact(json.loads(json.dumps(payload, default=str)))
    assert first == second
    mc = payload["monte_carlo"]
    # mcq2 (A1212 A7): der Faecher wird UNGERUNDET gezeichnet (keine Treppen);
    # gerundet sind nur gedruckte Zahlen (display_series, mindestens CHF 1'000 = 2 SE).
    assert first["p50"] == [int(v) for v in mc["target_p50_series_rappen"]]
    assert display_series(mc, "target_p50_series_rappen")[20] % 100_000 == 0
    assert mc["target_p50_series_rappen"][20] % 100_000 != 0
    # Fundament-Fall: Median-Verzehr an der Grenze Ende 2050/Ende 2051 (Achsenjahr
    # = Stand Ende Jahr; 30 Seeds: Achsenlabel 2051 in 20, 2052 in 10 Laeufen).
    assert "um 2050/2051" in first["depletion_note"]
    assert first["precision_note"]
    # Dieselbe Aussage an der Marke im Faecher (nicht «bis Ende 2050» neben «um 2050/2051»).
    from reportlab.graphics.shapes import String

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    texts = [i.text for i in build_mc_paths_drawing(first, []).contents if isinstance(i, String)]
    assert "Median aufgebraucht um 2050/2051" in texts, [t for t in texts if "aufgebraucht" in t]


def test_reprint_over_version_change_is_marked_as_new_calculation(case):
    from services.monte_carlo_paths import report_fan_from_artifact

    session, mandate = case
    payload = dict(_payload(session, mandate))
    payload["reporting_model_basis_replay"] = {
        "status": "stale", "divergent_keys": ["mc_calculation_digest", "seed", "seed_scheme"],
    }
    fan = report_fan_from_artifact(payload)
    assert fan["version_note"]
    payload["reporting_model_basis_replay"] = {"status": "verified", "divergent_keys": []}
    assert report_fan_from_artifact(payload)["version_note"] is None
