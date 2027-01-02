"""C-H376-03 (Codex H-376, P1 + Darstellung): Mindestscore und Risikodarstellung.

Befund P1 (api376.py / edge376.py 1200): ``TenantUpdate`` und
``TenantSelfServiceUpdate`` nahmen ``false`` (-> 0 = keine Schwelle), ``true``
(-> 1) und ``"2600"`` (-> 2600) an; der Leser lieferte fuer -1, True und "x"
«keine Schwelle» und schnitt 2600.9 auf 2600 ab.

Fix: StrictInt 0..10000 oder explizites null (fehlendes Feld = unveraendert),
falscher Typ -> 422 und die bestehende Schwelle bleibt; Leser fail-closed
(InvalidMinRiskScoreError -> 409 RISK_SCORE_FIRM_MINIMUM_INVALID, VV gesperrt);
CHECK ganzzahlig 0..10000 (Modell, Alembic, SQLite-Trigger); Entscheid am
ungerundeten ganzzahligen Score.

Darstellung: die Finanzierungsluecke steht beim Szenario (Zelle), die Zahl der
Simulationen mit Luecke am Ende kommt aus einem Zaehler der Engine; VaR/CVaR
unveraendert, Methode versioniert (``var_method_version``).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import customer_terms as T  # noqa: E402
from core import depletion_display as D  # noqa: E402  (A1216/H-401)
from models import tenant  # noqa: E402,F401  (Mapper-Registry)


@pytest.fixture(autouse=True)
def _frozen_valuation_date():
    import datetime

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(datetime.date(2027, 1, 2)):
        yield


# ------------------------------------------------------------ Schema (api376.py)

@pytest.mark.parametrize("model", ["TenantUpdate", "TenantSelfServiceUpdate"])
@pytest.mark.parametrize("value", [False, True, "2600", 2600.9, 2600.0, -1, 10001, "x"])
def test_codex_api376_wrong_types_are_refused(model, value):
    from pydantic import ValidationError

    import schemas.tenants as st

    with pytest.raises(ValidationError):
        getattr(st, model)(min_risk_score_for_mandate_bps=value)


@pytest.mark.parametrize("model", ["TenantUpdate", "TenantSelfServiceUpdate"])
def test_schema_accepts_integers_null_and_leaves_a_missing_field_unset(model):
    import schemas.tenants as st

    cls = getattr(st, model)
    for value in (0, 1, 2600, 10000):
        assert cls(min_risk_score_for_mandate_bps=value).min_risk_score_for_mandate_bps == value
    assert "min_risk_score_for_mandate_bps" not in cls().model_dump(exclude_unset=True)
    assert cls(min_risk_score_for_mandate_bps=None).model_dump(exclude_unset=True) == {
        "min_risk_score_for_mandate_bps": None}


# ------------------------------------------------------------ Leser (edge376.py 1200)

@pytest.mark.parametrize("raw, expected", [(None, None), (0, None), (2600, 2600), (10000, 10000)])
def test_codex_edge376_reader_valid(raw, expected):
    from core.minimum_risk_score import normalized_min_risk_score_bps

    assert normalized_min_risk_score_bps(raw) == expected


@pytest.mark.parametrize("raw", [True, False, -1, "x", 2600.9, "2600", 10001])
def test_codex_edge376_reader_is_fail_closed(raw):
    from core.minimum_risk_score import InvalidMinRiskScoreError, normalized_min_risk_score_bps

    with pytest.raises(InvalidMinRiskScoreError) as exc:
        normalized_min_risk_score_bps(raw)
    assert exc.value.code == "RISK_SCORE_FIRM_MINIMUM_INVALID"


class _Tenant:
    def __init__(self, bps):
        self.min_risk_score_for_mandate_bps = bps


class _Mandate:
    def __init__(self, mandate_type, tenant=None):
        self.mandate_type = mandate_type
        self.tenant = tenant


@pytest.mark.parametrize("stored", [True, -1, "x", 2600.9])
def test_invalid_stored_threshold_blocks_vv_typed_and_leaves_advice(monkeypatch, stored):
    from core.reason_codes import DomainError
    from services import risk_assessment_semantics as ras

    monkeypatch.setattr(ras, "validate_risk_assessment_model_input", lambda a, mandate_type=None: a)
    with pytest.raises(DomainError) as info:
        ras.assert_minimum_risk_score_for_assessment(_Mandate("Vermögensverwaltung", _Tenant(stored)), 100)
    assert info.value.http_status == 409
    assert info.value.reason_code == "RISK_SCORE_FIRM_MINIMUM_INVALID"
    assert info.value.message == T.MIN_RISK_SCORE_INVALID_MESSAGE
    # Score 100 (Maximum) sperrt trotzdem: die Schwelle ist ungueltig, nicht aufgehoben.
    ras.assert_minimum_risk_score_for_assessment(_Mandate("Anlageberatung", _Tenant(stored)), 0)


def test_invalid_stored_threshold_blocks_the_risk_profile_pdf_sentence():
    from core.reason_codes import DomainError
    from routers.pdf_reports import _min_risk_score_lines

    with pytest.raises(DomainError) as info:
        _min_risk_score_lines(_Mandate("Vermögensverwaltung", _Tenant("x")), object(), 26)
    assert info.value.reason_code == "RISK_SCORE_FIRM_MINIMUM_INVALID"
    assert _min_risk_score_lines(_Mandate("Vermögensverwaltung", _Tenant(2600)), object(), 26)[0][1] == (
        T.MIN_RISK_SCORE_PDF_MET_TEXT)


@pytest.mark.parametrize("score, threshold, below", [
    (25, 2600, True), (26, 2600, False), (27, 2600, False), (26, 2601, True), (25, 2501, True), (25, 2500, False),
])
def test_decision_on_the_unrounded_integer_score(score, threshold, below):
    """Codex: gueltige 2600 -> 25/26/27 unterschritten/erreicht/erreicht; +-1 bp."""
    from fractions import Fraction

    from core.minimum_risk_score import score_below_minimum

    assert score_below_minimum(score, threshold) is below
    assert (Fraction(score, 100) < Fraction(threshold, 10000)) is below


@pytest.mark.parametrize("score", [25.9, 26.0, True, "26"])
def test_non_integer_score_is_never_truncated(score):
    from core.minimum_risk_score import score_below_minimum

    with pytest.raises(TypeError):
        score_below_minimum(score, 2600)


def test_willingness_score_is_exact_without_rounding():
    """Der wirksame Score ist eine exakte Ganzzahl: (Punkte - 3) / 9 * 90 + 10
    hat fuer 3..12 Punkte keinen Rest (Fraction), die Rundung der Engine ist dort
    wirkungslos; Faehigkeit kommt ganzzahlig aus der Matrix."""
    from fractions import Fraction

    for points in range(3, 13):
        exact = Fraction(points - 3, 9) * 90 + 10
        assert exact.denominator == 1


# ------------------------------------------------------------ API (Firmenkonto)

from tests.test_w4_4_longevity_planning_quantile import api  # noqa: E402,F401  (Fixture)


def test_api_wrong_type_is_422_and_the_threshold_stays(api):
    from models.review import AuditLog

    client, factory = api
    assert client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": 2600}).status_code == 200
    for bad in (False, True, "2600", 2600.9, 2600.0, -1, 10001):
        resp = client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": bad})
        assert resp.status_code == 422, (bad, resp.text)
        assert client.get("/tenants/me").json()["min_risk_score_for_mandate_bps"] == 2600, bad
    assert client.put("/tenants/me", json={"display_name": "Firma AG"}).json()["min_risk_score_for_mandate_bps"] == 2600
    assert client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": None}).json()[
        "min_risk_score_for_mandate_bps"] is None
    with factory() as s:
        entries = s.query(AuditLog).filter(AuditLog.field_name == "tenant.min_risk_score_for_mandate_bps").all()
        assert [(e.old_value, e.new_value) for e in entries] == [("keine", "2600"), ("2600", "keine")]


def test_router_can_correct_an_invalid_stored_value(monkeypatch):
    """Ungueltiger Bestand sperrt, bleibt aber per Firmeneinstellung korrigierbar (Audit «ungültig»)."""
    import routers.tenants as rt

    logged = []
    monkeypatch.setattr(rt, "log", lambda *a, **kw: logged.append((kw["old_value"], kw["new_value"])))
    monkeypatch.setattr(rt, "_extract_client_ip", lambda request: "127.0.0.1")
    firm = _Tenant("x")
    firm.id = "t1"
    user = type("U", (), {"id": "u1", "full_name": "Admin"})()
    rt._apply_min_risk_score(None, user, firm, None, {"min_risk_score_for_mandate_bps": 2600})
    assert firm.min_risk_score_for_mandate_bps == 2600 and logged == [("ungültig", "2600")]


# ------------------------------------------------------------ Datenbank

CHECK_CASES = [(None, True), (0, True), (2600, True), (10000, True),
               (-1, False), (10001, False), (2600.9, False), ("x", False)]


def _insert(conn, value) -> bool:
    import sqlalchemy as sa

    try:
        with conn.begin_nested():
            conn.execute(sa.text("INSERT INTO tenants (id, min_risk_score_for_mandate_bps) VALUES (:i, :v)"),
                         {"i": repr(value), "v": value})
        return True
    except sa.exc.IntegrityError:
        return False


def test_model_check_constraint_guards_the_range():
    import sqlalchemy as sa

    from models.tenant import MIN_RISK_SCORE_BPS_CHECK, Tenant

    engine = sa.create_engine("sqlite://")
    meta = sa.MetaData()
    sa.Table("tenants", meta, sa.Column("id", sa.String, primary_key=True),
             Tenant.__table__.c.min_risk_score_for_mandate_bps.copy())
    meta.create_all(engine)
    with engine.connect() as conn:
        assert [(v, _insert(conn, v)) for v, _ in CHECK_CASES] == CHECK_CASES
    migration = (BACKEND / "alembic" / "versions" / "f2c6a9d4b871_tenant_min_risk_score_for_mandate.py").read_text(
        encoding="utf-8")
    flat = " ".join(migration.split())
    assert " ".join(MIN_RISK_SCORE_BPS_CHECK.split()) in flat.replace('" "', "")
    assert 'name="ck_tenants_min_risk_score_bps"' in migration


def test_alembic_upgrade_adds_the_check_on_sqlite():
    import importlib.util

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = BACKEND / "alembic" / "versions" / "f2c6a9d4b871_tenant_min_risk_score_for_mandate.py"
    spec = importlib.util.spec_from_file_location("mig_f2c6a9d4b871", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE tenants (id TEXT PRIMARY KEY)"))
        mig.op = Operations(MigrationContext.configure(conn))
        mig.upgrade()
        assert [(v, _insert(conn, v)) for v, _ in CHECK_CASES] == CHECK_CASES


def test_runtime_triggers_guard_a_legacy_sqlite_table():
    """Bestands-DB ohne CHECK (Laufzeitpatch ADD COLUMN): dieselbe Bedingung als Trigger."""
    import sqlalchemy as sa

    from database import TENANT_MIN_RISK_SCORE_SQLITE_TRIGGERS

    engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE tenants (id TEXT PRIMARY KEY, min_risk_score_for_mandate_bps INTEGER)"))
        for ddl in TENANT_MIN_RISK_SCORE_SQLITE_TRIGGERS:
            conn.execute(sa.text(ddl))
        assert [(v, _insert(conn, v)) for v, _ in CHECK_CASES] == CHECK_CASES
        with pytest.raises(sa.exc.IntegrityError):
            with conn.begin_nested():
                conn.execute(sa.text("UPDATE tenants SET min_risk_score_for_mandate_bps = -5 WHERE id = '0'"))


def test_runtime_patch_installs_the_triggers(tmp_path):
    import sqlalchemy as sa

    import database

    import importlib

    for module in sorted((BACKEND / "models").glob("*.py")):
        importlib.import_module("models." + module.stem)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    database.Base.metadata.create_all(engine)
    database.ensure_runtime_columns(engine)
    with engine.connect() as conn:
        names = {row[0] for row in conn.execute(sa.text(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'tenants'"))}
    assert {"trg_tenants_min_risk_score_bps_insert", "trg_tenants_min_risk_score_bps_update"} <= names


# ------------------------------------------------------------ Darstellung

def _rows(**overrides):
    from services.pdf.components.sollist_vergleich import make_sollist_kennzahlen_table

    kw = dict(
        target_median_end_rappen=-523723552, target_p90_end_rappen=874679376, target_p10_end_rappen=-767148465,
        current_median_end_rappen=-610844790, current_p90_end_rappen=468816223, current_p10_end_rappen=-773544913,
        target_cagr_bps=492, current_cagr_bps=416, target_volatility_1y_bps=1188, current_volatility_1y_bps=806,
        risk_free_bps=80, end_year_label="2071",
        target_depletion_note="Vermögen aufgebraucht bis Ende 2051",
        current_depletion_note="Vermögen aufgebraucht bis Ende 2047",
        target_negative_end_paths=1312, current_negative_end_paths=1388, simulations=2500,
    )
    kw.update(overrides)
    flow = make_sollist_kennzahlen_table(**kw)
    return {row[0].getPlainText(): [c.getPlainText() for c in row[1:]] for row in flow[0]._cellvalues}


def test_gap_belongs_to_its_scenario_and_counts_come_from_counters():
    rows = _rows()
    assert rows["Endvermögen Ende 2070 pessimistisch (P10)"] == [
        "CHF 0 (Finanzierungslücke CHF 7'671'485)", "CHF 0 (Finanzierungslücke CHF 7'735'449)"]
    assert rows["Erwartetes Endvermögen Ende 2070 (Median)"][0] == "CHF 0 (Finanzierungslücke CHF 5'237'236)"
    assert rows["Simulationen mit Finanzierungslücke Ende 2070"] == ["1'312 von 2'500", "1'388 von 2'500"]
    assert not any(label.startswith("Finanzierungslücke") for label in rows)


def test_counter_row_appears_even_when_no_shown_quantile_is_negative():
    """312 von 2'500 negativ, P10 aber positiv: die Zahl erscheint trotzdem (Zaehler, kein Quantil)."""
    rows = _rows(target_median_end_rappen=150_000_00, target_p10_end_rappen=1_00, current_median_end_rappen=90_00,
                 current_p10_end_rappen=5_00, target_negative_end_paths=312, current_negative_end_paths=0,
                 target_depletion_note=None, current_depletion_note=None)
    assert rows["Simulationen mit Finanzierungslücke Ende 2070"] == ["312 von 2'500", "0 von 2'500"]
    none = _rows(target_median_end_rappen=150_000_00, target_p10_end_rappen=1_00, current_median_end_rappen=90_00,
                 current_p10_end_rappen=5_00, target_negative_end_paths=0, current_negative_end_paths=0,
                 target_depletion_note=None, current_depletion_note=None)
    assert not any("Finanzierungslücke" in label for label in none)


def test_counter_text_oracle_and_not_calculated():
    assert D.funding_gap_simulations_text(312, 2500) == "312 von 2'500"
    assert D.funding_gap_simulations_text(0, 250) == "0 von 250"
    for bad in ((None, 2500), (3, None), (True, 2500), (3, 0)):
        assert D.funding_gap_simulations_text(*bad) == "nicht berechnet"


def _fan_counter_run(monkeypatch, runs):
    """Lauf des Kontrollfalls (drei Entnahmen zu CHF 35'000, 1'500 bp Aktienvolatilitaet);
    N kommt aus ``simulation_prefs`` (C-H385-04: nie gepatcht), die Pfade aus einem Spion."""
    import services.portfolio_engine as pe
    import services.portfolio_engine_mc_simulation as mcs
    import tests.test_aa4_year1_var_cashflow_neutral as aa4

    seen = []
    real = mcs._percentile

    def spy(values, q):
        seen.append((q, list(values)))
        return real(values, q)

    monkeypatch.setattr(mcs, "_percentile", spy)
    kw = aa4._kwargs([-35_000_00, -35_000_00, -35_000_00])
    kw["cma"].equity_ch_vol_bps = kw["cma"].equity_intl_vol_bps = 1500
    if runs is not None:
        kw["simulation_prefs"] = {**kw["simulation_prefs"], "monteCarloRuns": runs}
    assert "monteCarloRuns" not in aa4._kwargs([0])["simulation_prefs"]
    return pe._run_allocation_monte_carlo(**kw), seen, real


def _assert_counter_is_the_fan_count(res, seen, real):
    n = int(res["simulations"])
    for side in ("target", "current"):
        last = next(v for q, v in seen if q == 0.5 and len(v) == n and real(v, 0.5) == res[f"{side}_p50_series_rappen"][-1]
                    and real(v, 0.1) == res[f"{side}_p10_series_rappen"][-1])
        oracle = sum(1 for value in last if value < 0)
        assert res[f"{side}_negative_end_paths"] == oracle
    assert 0 < res["target_negative_end_paths"] < n  # gemischter Fall, nicht trivial
    assert res["var_method_version"] == "empirical_floor_tail_mean_v1"


def test_engine_counts_negative_end_paths_of_the_fan(monkeypatch):
    """Zaehler = Anzahl Pfadwerte < 0 in der letzten Spalte derselben Faecher-Pfade
    (unabhaengig gezaehlt an der Liste, aus der P50 stammt). 500er-Vertrag ueber
    ``simulation_prefs.monteCarloRuns`` gesetzt und N geprueft (C-H385-04)."""
    res, seen, real = _fan_counter_run(monkeypatch, 500)
    assert res["simulations"] == 500
    _assert_counter_is_the_fan_count(res, seen, real)


def test_engine_counter_control_with_the_default_run_count(monkeypatch):
    """Kontrollprobe C-H385-04: unveraenderte Voreinstellung -> N = Standard (2'500)."""
    from services.portfolio_engine import DEFAULT_MONTE_CARLO_SIMULATIONS

    res, seen, real = _fan_counter_run(monkeypatch, None)
    assert DEFAULT_MONTE_CARLO_SIMULATIONS == 2500 and res["simulations"] == 2500
    _assert_counter_is_the_fan_count(res, seen, real)


def test_var_values_unchanged_codex_a4_1876():
    """Codex: A4, 60 Pfade, Index floor(60 * 0.05) = 3 ab null -> 1876 bp (nicht 1890.05)."""
    import services.portfolio_engine_mc_simulation as mcs

    returns = [-2494, -2263, -2157, -1876, -1301] + [500] * 55
    assert max(0, -mcs._lower_tail_threshold_value(returns, 5, 100)) == 1876
    assert max(0, -mcs._lower_tail_expected_value(returns, 5, 100)) == 2305


def test_strategy_pdf_passes_the_counters_through():
    src = (BACKEND / "services" / "pdf" / "documents" / "anlagestrategie.py").read_text(encoding="utf-8")
    assert 'target_negative_end_paths=getattr(data, "target_negative_end_paths", None)' in src
    router = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert '_optional_count(mc, "target_negative_end_paths")' in router and "mc_simulations=mc_simulations" in router


def test_g5_table_repeats_its_head_and_hints_are_separate_9pt_paragraphs():
    """G5 (Bild 31.12.): die Sharpe-Zeile stand allein ohne Kopf auf der Folgeseite
    und die Hinweise waren ein 8-pt-Textblock."""
    from services.pdf.components.sollist_vergleich import make_sollist_kennzahlen_table

    flow = make_sollist_kennzahlen_table(
        target_median_end_rappen=-523723552, target_p90_end_rappen=874679376, target_p10_end_rappen=-767148465,
        current_median_end_rappen=-610844790, current_p90_end_rappen=468816223, current_p10_end_rappen=-773544913,
        target_cagr_bps=492, current_cagr_bps=416, target_volatility_1y_bps=1188, current_volatility_1y_bps=806,
        risk_free_bps=80, end_year_label="2071", target_depletion_note="Vermögen aufgebraucht bis Ende 2051",
        current_depletion_note=None, target_negative_end_paths=3, current_negative_end_paths=2, simulations=10,
    )
    table = flow[0]
    assert table.repeatRows == 1
    rows = len(table._cellvalues)
    assert ("NOSPLIT", (0, rows - 3), (-1, rows - 1)) in [tuple(c[:3]) for c in table._spanCmds + table._nosplitCmds]
    hints = flow[2:]
    texts = [p.getPlainText() for p in hints]
    assert len(hints) == 3 and texts[1] == D.FUNDING_GAP_DEFINITION_TEXT and texts[2] == D.FUNDING_GAP_SCENARIO_NOTE
    assert all(p.style.fontSize >= 9 for p in hints)
