"""H-294 (Codex-Kundenabnahme Backtesting): Kundenkanal-Sperre fuer
historische Simulation, Vergleichsindex und historische Stress-Szenarien.

Codex: «Bis zur Nachpruefung betroffene Kundenansichten, PDF, Berichtskapitel
und Exporte sperren oder den betroffenen Inhalt ausdruecklich als nicht
verfuegbar auslassen.»

Vertrag (zentraler Gate ``config.backtest_customer_release``):
* Standard gesperrt; offen nur bei ausdruecklichem Owner-Wert
  ``backtest_customer_release=True``.
* Gesperrt: Backtest-PDF und Backtest-/Stress-API -> 409
  ``BACKTEST_NOT_RELEASED`` mit dem deutschen Sperrtext; Depotcheck-PDF,
  Beratungsbericht (PDF, Reporting-App/Kundenportal-JSON) lassen den
  historischen Inhalt aus und zeigen «Historische Simulation: nicht verfuegbar
  (Freigabe ausstehend)» -- keine Zahl, insbesondere keine «0 %».
* Offen: bisheriger Stand (Positivkontrolle derselben Kanaele).
* ``CHANNELS``: abschliessende Liste aller Aufrufstellen der historischen
  Rechner/Renderer. Eine neue Aufrufstelle ohne Eintrag (und ohne Gate) macht
  ``test_every_historical_call_site_is_a_listed_channel`` rot.
"""
from __future__ import annotations

import ast
import re
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import config  # noqa: E402
from core.reason_codes import DomainError  # noqa: E402
from tests.test_depot_e2e_snapshot_identity import (  # noqa: E402,F401
    _request,
    _seed_with_holdings,
    session_factory,
)

NOTE = "Historische Simulation: nicht verfügbar (Freigabe ausstehend)"
MESSAGE = (
    "Historische Simulation und Vergleichsindex sind noch nicht für "
    "Kundendokumente freigegeben."
)
CODE = "BACKTEST_NOT_RELEASED"

# ---------------------------------------------------------------------------
# Kanalliste: (Datei, umschliessende Funktion, aufgerufener historischer
# Rechner/Renderer) -> Art.
#   "gate"     -- Einstieg eines Kanals; die Funktion wertet den Gate aus.
#   "intern"   -- nur ueber einen "gate"-Einstieg erreichbar (Rechenkette oder
#                 Renderer, der ausschliesslich bereits gefilterte Daten erhaelt).
#   "bindung"  -- beraterinterne, hash-gebundene Depot-Check-Eingaben; der
#                 Kunden-PDF-Pfad filtert sie in _build_depotcheck_data.
# ---------------------------------------------------------------------------
CHANNELS = {
    # Backtest-/Stress-API (Beraterapp, Export) -> 409
    ("routers/allocation.py", "get_backtest_stress_replays", "gated_stress_replays"): "gate",
    ("routers/allocation.py", "get_backtest_ab", "run_ab_backtest"): "gate",
    ("routers/allocation.py", "get_strategy_backtest", "run_strategy_backtest"): "gate",
    ("routers/allocation.py", "create_depot_snapshot", "compute_ist_stress"): "gate",
    ("routers/allocation.py", "get_depot_snapshot_stress_replays", "compute_ist_stress"): "gate",
    # Backtest-PDF -> 409; Depotcheck-PDF -> Hinweis statt Inhalt
    ("routers/pdf_reports.py", "get_backtest_pdf", "_build_backtest_data"): "gate",
    ("routers/pdf_reports.py", "get_backtest_pdf", "render_backtest"): "gate",
    ("routers/pdf_reports.py", "_build_depotcheck_data", "_build_depotcheck_performance"): "gate",
    ("routers/pdf_reports.py", "_build_depotcheck_performance", "_build_backtest_data"): "intern",
    ("routers/pdf_reports.py", "_build_backtest_data", "run_strategy_backtest"): "intern",
    # Beratungsbericht (PDF, Reporting-App, Kundenportal) -> Hinweis statt Inhalt
    ("services/advisory_report.py", "_build_stress_replay", "compute_stress_replays"): "gate",
    ("services/advisory_report.py", "_build_ab_backtest", "run_ab_backtest"): "gate",
    ("services/advisory_report.py", "_compute_advisory_report_inner", "_build_stress_replay"): "intern",
    ("services/advisory_report.py", "_compute_advisory_report_inner", "_build_ab_backtest"): "intern",
    # Rechenkette
    ("services/backtest_ab.py", "_evaluate_policy", "compute_stress_for_weights"): "intern",
    ("services/backtest_stress.py", "compute_stress_replays", "compute_stress_for_weights"): "intern",
    ("services/backtest_stress.py", "gated_stress_replays", "compute_stress_replays"): "intern",
    ("services/depot_snapshot.py", "compute_ist_stress", "compute_stress_for_weights"): "intern",
    ("services/depot_check_snapshot.py", "capture_depot_check_inputs", "gated_stress_replays"): "bindung",
    # Renderer (erhalten nur gefilterte Daten)
    ("services/pdf/documents/advisory_report.py", "_build_all_flowables", "_build_stress_replay_flowables"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_all_flowables", "_build_ab_backtest_flowables"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_stress_replay_flowables", "_stress_replay_table"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_ab_backtest_flowables", "_ab_stress_diff_table"): "intern",
    ("services/pdf/documents/backtest.py", "build_backtest_flowables", "make_backtest_metrics_table"): "intern",
    ("services/pdf/documents/backtest.py", "_build_hidden_soll_flowables", "make_backtest_metrics_table"): "intern",
    ("services/pdf/documents/depotcheck.py", "build_depotcheck_flowables", "make_stress_table"): "intern",
    ("services/pdf/documents/depotcheck.py", "build_depotcheck_flowables", "make_backtest_metrics_table"): "intern",
    ("services/pdf/reportlab_renderer.py", "render_backtest", "build_backtest_flowables"): "intern",
}
_HISTORICAL_CALLEES = frozenset(callee for _f, _fn, callee in CHANNELS)
_GATE_NAMES = frozenset({"backtest_customer_release", "require_backtest_customer_release"})
_SKIP_DIRS = frozenset({"tests", "alembic", "scripts", "migrations", "node_modules",
                        "venv", ".venv", "__pycache__"})


def _call_sites() -> tuple[set, dict]:
    sites: set = set()
    gated: dict = {}
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        rel = path.relative_to(BACKEND_ROOT)
        if set(rel.parts) & _SKIP_DIRS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))

        def visit(node, fn, fn_node):
            for child in ast.iter_child_nodes(node):
                cur, cur_node = fn, fn_node
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    cur, cur_node = child.name, child
                if isinstance(child, ast.Call):
                    func = child.func
                    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                    if name in _HISTORICAL_CALLEES:
                        key = (rel.as_posix(), cur, name)
                        sites.add(key)
                        gated[key] = any(
                            isinstance(n, ast.Name) and n.id in _GATE_NAMES
                            for n in ast.walk(cur_node)
                        ) if cur_node is not None else False
                visit(child, cur, cur_node)

        visit(tree, None, None)
    return sites, gated


def test_every_historical_call_site_is_a_listed_channel():
    sites, gated = _call_sites()
    unlisted = sorted(sites - set(CHANNELS))
    assert not unlisted, (
        "Neue Aufrufstelle eines historischen Rechners/Renderers ohne Eintrag in "
        f"CHANNELS (H-294-Gate pruefen und Kanal eintragen): {unlisted}"
    )
    assert not sorted(set(CHANNELS) - sites), "CHANNELS enthaelt verschwundene Aufrufstellen"
    ungated = sorted(key for key, kind in CHANNELS.items() if kind == "gate" and not gated[key])
    assert not ungated, f"Kanaleinstieg ohne backtest_customer_release-Gate: {ungated}"


# ---------------------------------------------------------------------------
# Gate selbst
# ---------------------------------------------------------------------------


def test_gate_default_is_closed_and_opens_only_for_explicit_true(monkeypatch):
    assert config.Settings.model_fields["backtest_customer_release"].default is False
    monkeypatch.delenv("BACKTEST_CUSTOMER_RELEASE", raising=False)
    assert config.Settings(_env_file=None).backtest_customer_release is False
    for value in (False, None, "true", 1):
        monkeypatch.setattr(config.settings, "backtest_customer_release", value)
        assert config.backtest_customer_release() is False, value
    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    assert config.backtest_customer_release() is True


def test_reason_code_and_http_status(monkeypatch):
    monkeypatch.setattr(config.settings, "backtest_customer_release", False)
    with pytest.raises(DomainError) as exc:
        config.require_backtest_customer_release()
    assert exc.value.status_code == 409
    assert exc.value.detail == {"reason_code": CODE, "message": MESSAGE}
    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    assert config.require_backtest_customer_release() is None


def test_advisor_ui_shows_the_block_reason_instead_of_a_generic_hint():
    js = (BACKEND_ROOT.parent / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    load = js[js.index("/backtest/stress-replays'"):][:200]
    # Gesperrt: der Depot-Check zeigt den Sperrtext (dcRenderStressReplays -> warning).
    assert "catch(e){stress={warning:e.detail}}" in load


# ---------------------------------------------------------------------------
# Kanaele end-to-end (Foundation-Mandat mit Depotbestand)
# ---------------------------------------------------------------------------


def _pdf_text(pdf: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages)


def _no_percent_figure(text: str) -> None:
    assert not re.search(r"\d\s*%", text), f"Zahl statt Hinweis: {text!r}"


def _between(text: str, start: str, end: str) -> str:
    idx = text.index(start) + len(start)
    return text[idx:text.index(end, idx)]


def _api_client(session_factory, advisor):  # noqa: F811
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from services.auth import get_current_user, require_advisor
    from tests.risk_fixture_helpers import noop_lifespan

    def override_db():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor
    app.dependency_overrides[require_advisor] = lambda: advisor
    return TestClient(app), noop_lifespan


def _run_channels(session_factory, monkeypatch, released: bool) -> dict:  # noqa: F811
    from main import app
    from routers.pdf_reports import get_backtest_pdf, get_depotcheck_pdf
    from services.advisory_report import compute_advisory_report
    from services.advisory_report_cache import clear_all
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload

    monkeypatch.setattr(config.settings, "backtest_customer_release", released)
    clear_all()
    out: dict = {}
    with session_factory() as session:
        mandate, advisor = _seed_with_holdings(session)
        mid = mandate.id
        out["depotcheck_pdf"] = _pdf_text(get_depotcheck_pdf(
            mid, _request(), analysis_snapshot_id=None, db=session, current_user=advisor,
        ).body)
        payload = compute_advisory_report(session, mandate, advisor=advisor)
        out["report"] = payload
        out["advisory_pdf"] = _pdf_text(render_advisory_report_pdf_from_payload(payload))
        try:
            out["backtest_pdf"] = get_backtest_pdf(mid, db=session, current_user=advisor)
        except DomainError as exc:
            out["backtest_pdf"] = exc

    client, noop = _api_client(session_factory, advisor)
    monkeypatch.setattr(app.router, "lifespan_context", noop)
    try:
        with client:
            out["api"] = {
                "strategy": client.get(f"/mandates/{mid}/backtest/strategy"),
                "stress": client.get(f"/mandates/{mid}/backtest/stress-replays"),
                "ab": client.get(f"/mandates/{mid}/backtest/ab?policy_a=x&policy_b=y"),
                "ist_stress": client.get(f"/mandates/{mid}/depot-snapshots/unknown/stress-replays"),
                "backtest_pdf": client.get(f"/mandates/{mid}/reports/backtest.pdf"),
                "report_json": client.get(f"/mandates/{mid}/advisory-report"),
            }
    finally:
        app.dependency_overrides.clear()
    return out


@pytest.mark.timeout(600)
def test_closed_gate_blocks_or_omits_every_customer_channel(session_factory, monkeypatch):  # noqa: F811
    out = _run_channels(session_factory, monkeypatch, released=False)

    # Backtest-PDF und Backtest-/Stress-API: 409 BACKTEST_NOT_RELEASED.
    assert isinstance(out["backtest_pdf"], DomainError)
    assert out["backtest_pdf"].status_code == 409
    for name in ("strategy", "stress", "ab", "ist_stress", "backtest_pdf"):
        resp = out["api"][name]
        assert resp.status_code == 409, (name, resp.status_code, resp.text[:300])
        assert resp.json()["detail"] == {"reason_code": CODE, "message": MESSAGE}, name

    # Depotcheck-PDF: Stress und Performancevergleich ausgelassen, Hinweis da.
    dc = out["depotcheck_pdf"]
    stress = _between(dc, "HISTORISCHE STRESS-SZENARIEN", "Seite ")
    assert NOTE in " ".join(stress.split()), stress
    _no_percent_figure(stress)
    perf = _between(dc, "\nPerformancevergleich\n", "Seite ")
    assert NOTE in " ".join(perf.split()), perf
    _no_percent_figure(perf)
    assert "Historischer Vermögensverlauf" not in dc
    assert "Dotcom" not in dc
    # Rest bleibt: Kosten und Risikoanalyse (Modellwerte) vorhanden.
    assert "Kosten und Gebühren" in dc and "Risikoanalyse" in dc

    # Beratungsbericht (Reporting-App/Kundenportal-JSON): Schluessel bleiben, keine Zahl.
    for payload in (out["report"], out["api"]["report_json"].json()):
        sr = payload["stress_replay"]
        assert sr["release_withheld"] is True and sr["reason_code"] == CODE
        assert sr["note"] == NOTE and sr["scenarios"] == [] and sr["weights_bps"] == {}
        ab = payload["ab_backtest"]
        assert ab["stress_diff"] == []
        if not ab["data_pending"]:
            assert NOTE in ab["warnings"]
    assert out["api"]["report_json"].status_code == 200

    # Beratungsbericht-PDF: Sektion 17 nur mit Hinweis.
    ar = out["advisory_pdf"]
    sec = _between(ar, "Sektion 17\nHistorische Stress-Szenarien", "Sektion 18")
    assert NOTE in " ".join(sec.split()), sec
    _no_percent_figure(sec)
    assert "Dotcom" not in ar


@pytest.mark.timeout(600)
def test_open_gate_keeps_previous_state(session_factory, monkeypatch):  # noqa: F811
    out = _run_channels(session_factory, monkeypatch, released=True)

    assert not isinstance(out["backtest_pdf"], DomainError)
    assert out["backtest_pdf"].status_code == 200
    assert out["api"]["backtest_pdf"].status_code == 200
    assert out["api"]["strategy"].status_code == 200
    assert out["api"]["stress"].status_code == 200 and out["api"]["stress"].json()["scenarios"]
    # Ohne Gate greifen wieder die fachlichen Pruefungen (Policy/Snapshot unbekannt).
    assert out["api"]["ab"].status_code in (400, 404, 409)
    assert out["api"]["ab"].json().get("detail") != {"reason_code": CODE, "message": MESSAGE}
    assert out["api"]["ist_stress"].status_code == 404

    dc = out["depotcheck_pdf"]
    assert NOTE not in " ".join(dc.split())
    assert "Dotcom" in _between(dc, "HISTORISCHE STRESS-SZENARIEN", "Seite ")
    for payload in (out["report"], out["api"]["report_json"].json()):
        sr = payload["stress_replay"]
        assert "release_withheld" not in sr and sr["scenarios"], sr
    ar = out["advisory_pdf"]
    assert NOTE not in " ".join(ar.split())
    assert "Dotcom" in _between(ar, "Sektion 17\nHistorische Stress-Szenarien", "Sektion 18")


def test_withheld_placeholder_carries_no_figure():
    assert config.backtest_withheld(scenarios=[]) == {
        "data_pending": True, "release_withheld": True, "reason_code": CODE,
        "note": NOTE, "scenarios": [],
    }


@pytest.mark.parametrize("released", [False, True])
def test_ab_section_drops_historical_stress_diff_but_keeps_model_figures(monkeypatch, released):
    """A/B-Strategievergleich (Beratungsbericht Sektion 18): modellbasierte
    Kennzahlen (Kapitalmarktannahmen) bleiben, historische Stress-Differenzen
    nur nach Freigabe."""
    import services.backtest_ab as backtest_ab
    from services import advisory_report as ar
    from services.pdf.documents import advisory_report as ar_pdf

    policies = [SimpleNamespace(id="p-b", policy_name="Haus B", version=2, is_current=1),
                SimpleNamespace(id="p-a", policy_name="Haus A", version=1, is_current=0)]

    class _Query:
        def __init__(self):
            self._calls = 0

        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def first(self):
            return policies.pop(0)

    db = SimpleNamespace(query=lambda *a, **k: _Query())
    raw = {
        "policy_a": {"policy_id": "p-a", "expected_return_bps": 310},
        "policy_b": {"policy_id": "p-b", "expected_return_bps": 420},
        "stress_diff": [{"id": "gfc", "label": "Finanzkrise 2008", "period": "2008",
                         "a_cumulative_return_bps": -2100, "b_cumulative_return_bps": -2500,
                         "delta_cumulative_return_bps": -400}],
        "warnings": [],
    }
    monkeypatch.setattr(backtest_ab, "run_ab_backtest", lambda *a, **k: raw)
    monkeypatch.setattr(config.settings, "backtest_customer_release", released)
    section = ar._build_ab_backtest(db, SimpleNamespace(id="m-1"))
    assert section["policy_b"]["expected_return_bps"] == 420  # Modellwert bleibt
    stress_tables, notes = [], []
    real_table, real_note = ar_pdf._ab_stress_diff_table, ar_pdf._editorial_note
    monkeypatch.setattr(ar_pdf, "_ab_stress_diff_table",
                        lambda rows, st: stress_tables.append(rows) or real_table(rows, st))
    monkeypatch.setattr(ar_pdf, "_editorial_note",
                        lambda title, body, st: notes.append(body) or real_note(title, body, st))
    ar_pdf._build_ab_backtest_flowables(section, ar_pdf.make_advisory_styles())
    if released:
        assert section["stress_diff"] and NOTE not in section["warnings"]
        assert stress_tables and NOTE not in notes
    else:
        assert section["stress_diff"] == [] and NOTE in section["warnings"]
        assert stress_tables == [] and NOTE in notes
