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
from tests.stress_fx_helpers import seed_flat_stress_fx  # noqa: E402  (H-306 Rest 1)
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
    # H-306 AUD-DC-02: IST-Stress des gebundenen Depot-Checks im PDF.
    ("routers/pdf_reports.py", "_build_depotcheck_data", "analysis_ist_stress"): "gate",
    ("routers/pdf_reports.py", "_build_backtest_data", "run_strategy_backtest"): "intern",
    # Beratungsbericht (PDF, Reporting-App, Kundenportal) -> Hinweis statt Inhalt
    ("services/advisory_report.py", "_build_stress_replay", "compute_stress_replays"): "gate",
    # [INT] #1103 x #1130: Aufruf liegt seit D8 in _build_ab_backtest_section.
    ("services/advisory_report.py", "_build_ab_backtest_section", "run_ab_backtest"): "gate",
    ("services/advisory_report.py", "_compute_advisory_report_inner", "_build_stress_replay"): "intern",
    ("services/advisory_report.py", "_compute_advisory_report_inner", "_build_ab_backtest"): "intern",
    # Rechenkette
    # H-306 Rest 1: Stress in der Referenzwaehrung ueber compute_stress_bundle.
    ("services/backtest_ab.py", "_evaluate_policy", "compute_stress_bundle"): "intern",
    ("services/backtest_stress.py", "compute_stress_replays", "compute_stress_bundle"): "intern",
    ("services/backtest_stress.py", "compute_stress_for_weights", "compute_stress_bundle"): "intern",
    ("services/backtest_stress.py", "gated_stress_replays", "compute_stress_replays"): "intern",
    ("services/depot_snapshot.py", "compute_ist_stress", "compute_stress_bundle"): "intern",
    ("services/depot_check_snapshot.py", "capture_depot_check_inputs", "gated_stress_replays"): "bindung",
    ("services/depot_check_snapshot.py", "analysis_ist_stress", "compute_ist_stress"): "intern",
    # Renderer (erhalten nur gefilterte Daten)
    ("services/pdf/documents/advisory_report.py", "_build_planned_flowables", "_build_stress_replay_flowables"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_planned_flowables", "_build_ab_backtest_flowables"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_stress_replay_flowables", "_stress_replay_table"): "intern",
    ("services/pdf/documents/advisory_report.py", "_build_ab_backtest_flowables", "_ab_stress_diff_table"): "intern",
    # H-314 W4-2: Kennzahlen vor und nach Gebuehren mit TE/IR (ersetzt im
    # Hauptteil make_backtest_metrics_table).
    ("services/pdf/documents/backtest.py", "build_backtest_flowables", "make_gross_net_metrics_table"): "intern",
    ("services/pdf/documents/backtest.py", "_build_hidden_soll_flowables", "make_backtest_metrics_table"): "intern",
    ("services/pdf/documents/depotcheck.py", "build_depotcheck_flowables", "make_stress_table"): "intern",
    ("services/pdf/documents/depotcheck.py", "build_depotcheck_flowables", "make_backtest_metrics_table"): "intern",
    ("services/pdf/documents/depotcheck.py", "_append_ist_part", "make_stress_table"): "intern",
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


# pk69e (A1182b P2-5): ohne Simulation steht der Performancevergleich als
# Abschnitt (Zwischentitel in Versalien) unter den Kosten statt als eigene Seite.
_PERF_START = "\nPERFORMANCEVERGLEICH\n"


def _between(text: str, start: str, end: str) -> str:
    idx = text.index(start) + len(start)
    return text[idx:text.index(end, idx)]


def _stress_section(text: str) -> str:
    """PK-09: Abschnittsnummern laufen fortlaufend -- der Stress-Abschnitt
    hat keine feste Nummer mehr; Text bis zum naechsten Abschnitt."""
    match = re.search(r"Sektion (\d+)\nHistorische Stress-Szenarien", text)
    assert match, "Stress-Abschnitt fehlt"
    return _between(text, match.group(0), f"Sektion {int(match.group(1)) + 1}")


def _withheld_stress_listing(text: str) -> str:
    """PK-09: gesperrt -> kein Abschnitt, Eintrag mit Grund im Anhang."""
    from core.customer_terms import OMITTED_SECTIONS_TITLE

    assert not re.search(r"Sektion \d+\nHistorische Stress-Szenarien", text)
    flat = " ".join(text.split())
    entry = f"Historische Stress-Szenarien: {NOTE}"
    assert OMITTED_SECTIONS_TITLE in flat and entry in flat, flat[-1500:]
    start = flat.index(entry)
    return flat[start:start + len(entry) + 40]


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
        seed_flat_stress_fx(session)  # H-306 Rest 1: Kurse des Stresszeitraums
        from tests.advisory_protocol_fixture import add_protocol_entry

        add_protocol_entry(session, mandate, advisor)  # H-350 A1: Final setzt Protokoll voraus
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
    perf = _between(dc, _PERF_START, "Seite ")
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

    # Beratungsbericht-PDF: kein Stress-Abschnitt; der Grund steht im Anhang
    # «Nicht Bestandteil dieses Berichts» (PK-09), ohne Zahl.
    ar = out["advisory_pdf"]
    sec = _withheld_stress_listing(ar)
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
    assert "Dotcom" in _stress_section(ar)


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


# ---------------------------------------------------------------------------
# H-297 A4 (Codex): je Kanal eine Probe mit vorhandenem Datenbestand, direktem
# Aufruf und unveraendert nutzbarer unabhaengiger Funktion. Der Datenbestand
# (Foundation-Mandat, Depot-Check-Analyse, Report-Cache) entsteht bei OFFENEM
# Gate; danach wird gesperrt und jeder Kanal direkt abgefragt.
# ---------------------------------------------------------------------------

# Schluessel, aus denen sich historische Werte rekonstruieren liessen.
_HISTORICAL_KEYS = frozenset({
    "cumulative_return_bps", "max_drawdown_bps", "recovery_months", "annual_breakdown",
    "a_cumulative_return_bps", "b_cumulative_return_bps", "delta_cumulative_return_bps",
    "a_max_drawdown_bps", "b_max_drawdown_bps", "delta_max_drawdown_bps",
    "a_recovery_months", "b_recovery_months", "wealth_path_rappen",
    "benchmark_wealth_path_rappen", "soll_wealth_path_rappen", "stress_scenarios",
})


# Gleichnamige MODELLwerte (Monte Carlo der Soll-Allokation, nicht historisch);
# sie bleiben nach Codex unberuehrt und werden unten auf Unveraendertheit geprueft.
_MODEL_PATHS = frozenset({"$.ausgangslage.key_metrics.max_drawdown_bps"})


def _historical_leaks(node, path="$") -> list[str]:
    leaks = []
    if isinstance(node, dict):
        for key, value in node.items():
            if (key in _HISTORICAL_KEYS and value not in (None, [], {})
                    and f"{path}.{key}" not in _MODEL_PATHS):
                leaks.append(f"{path}.{key}")
            leaks.extend(_historical_leaks(value, f"{path}.{key}"))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            leaks.extend(_historical_leaks(value, f"{path}[{i}]"))
    elif isinstance(node, str) and "Dotcom" in node:
        leaks.append(f"{path} (Szenarioname)")
    return leaks


def _strip_volatile(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines()
        if not re.search(r"Generiert|Erstellt am|Audit|Prüfsumme|\d{2}:\d{2}", line)
    )


@pytest.fixture()
def a4(session_factory, monkeypatch):  # noqa: F811
    """Datenbestand bei offenem Gate, dann Sperre."""
    from routers.allocation import create_depot_check_analysis
    from routers.pdf_reports import _build_anlagestrategie_data, _build_pdf_context
    from services import depot_snapshot as ds
    from services.advisory_report import compute_advisory_report
    from services.advisory_report_cache import cached_compute_advisory_report, clear_all
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_depot_e2e_snapshot_identity import FX, NOW

    monkeypatch.setattr(config.settings, "aggregator_cache_enabled", True)
    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    clear_all()
    session = session_factory()
    mandate, advisor = _seed_with_holdings(session)
    seed_flat_stress_fx(session)  # H-306 Rest 1: Kurse des Stresszeitraums
    snapshot = ds.build_depot_snapshot(session, mandate, as_of=__import__("datetime").date.today(), fx_source=FX)
    ds.persist_depot_snapshot(session, snapshot, mandate=mandate, created_by=advisor.id, created_at=NOW)
    session.commit()
    analysis = create_depot_check_analysis(mandate.id, snapshot["snapshot_id"], _request(),
                                           db=session, current_user=advisor)

    def anlagestrategie_text():
        ctx = _build_pdf_context(mandate, advisor, session, document="Anlagestrategie")
        return _pdf_text(ReportLabRenderer().render_anlagestrategie(
            ctx, _build_anlagestrategie_data(mandate, session)))

    open_state = {
        "cached": cached_compute_advisory_report(session, mandate, advisor=advisor),
        "report": compute_advisory_report(session, mandate, advisor=advisor),
        "anlagestrategie": anlagestrategie_text(),
        "analysis": analysis,
    }
    assert open_state["cached"]["stress_replay"]["scenarios"], "Positivkontrolle: Cache mit Stresszahlen"
    assert analysis["inputs"]["stress"]["scenarios"], "Positivkontrolle: gebundene Stresszahlen"
    monkeypatch.setattr(config.settings, "backtest_customer_release", False)
    yield SimpleNamespace(session=session, mandate=mandate, advisor=advisor, open=open_state,
                          anlagestrategie_text=anlagestrategie_text, factory=session_factory)
    session.close()
    clear_all()


@pytest.mark.timeout(600)
def test_a4_classic_portal_conversation_and_direct_api(a4):
    """Classic/Portal/Gespraech + direkte API: keine historischen Pfade,
    Stresszahlen, Vergleiche oder alten Cachewerte; typisierter Status ohne Zahl."""
    from routers import allocation
    from services.advisory_report import compute_advisory_report
    from services.advisory_report_cache import cached_compute_advisory_report

    s, m, adv = a4.session, a4.mandate, a4.advisor
    # Direkte Aufrufe der Routenfunktionen (ohne HTTP-Schicht).
    for call in (
        lambda: allocation.get_strategy_backtest(m.id, db=s, current_user=adv),
        lambda: allocation.get_backtest_stress_replays(m.id, db=s, current_user=adv),
        lambda: allocation.get_backtest_ab(m.id, "a", "b", db=s, current_user=adv),
        lambda: allocation.get_depot_snapshot_stress_replays(m.id, "x", db=s, current_user=adv),
    ):
        with pytest.raises(DomainError) as exc:
            call()
        assert exc.value.status_code == 409
        assert exc.value.detail == {"reason_code": CODE, "message": MESSAGE}
    # Alter Cachewert (bei offenem Gate befuellt) wird nach dem Sperren nicht ausgeliefert.
    cached = cached_compute_advisory_report(s, m, advisor=adv)
    portal = compute_advisory_report(s, m, client_facing=True)
    stored = allocation.get_depot_check(m.id, analysis_snapshot_id=a4.open["analysis"]["analysis_snapshot_id"],
                                        db=s, current_user=adv)
    for name, payload in (("cache", cached), ("portal", portal), ("depot-check-json", stored)):
        assert _historical_leaks(payload) == [], (name, _historical_leaks(payload))
    for sr in (cached["stress_replay"], portal["stress_replay"], stored["inputs"]["stress"]):
        assert sr["reason_code"] == CODE and sr["release_withheld"] is True and sr["note"] == NOTE
    # Unabhaengige Funktion unveraendert: Zielrechnung (Monte Carlo) bleibt.
    assert cached["goal_based_investing"] == a4.open["report"]["goal_based_investing"]
    assert cached["ausgangslage"]["key_metrics"] == a4.open["report"]["ausgangslage"]["key_metrics"]
    # Die gebundene Analyse selbst bleibt unveraendert (nur die Antwort ersetzt).
    from services import depot_check_snapshot as dca
    again = dca.load_depot_check_analysis(s, m, a4.open["analysis"]["analysis_snapshot_id"])
    assert again["inputs"]["stress"]["scenarios"] == a4.open["analysis"]["inputs"]["stress"]["scenarios"]


@pytest.mark.timeout(600)
def test_a4_backtest_pdf_blocks_before_rendering(a4, monkeypatch):
    """Eigenstaendiges Backtest-PDF: Sperre vor Datenbau und Rendering, kein PDF
    aus Cache oder frueherer Ansicht, nichts archiviert."""
    import routers.pdf_reports as pdf_reports
    from models.review import ContractDocument
    from services.pdf.reportlab_renderer import ReportLabRenderer

    calls = []
    monkeypatch.setattr(pdf_reports, "_build_backtest_data", lambda *a, **k: calls.append("data"))
    monkeypatch.setattr(ReportLabRenderer, "render_backtest", lambda *a, **k: calls.append("render"))
    before = a4.session.query(ContractDocument).count()
    with pytest.raises(DomainError) as exc:
        pdf_reports.get_backtest_pdf(a4.mandate.id, db=a4.session, current_user=a4.advisor)
    assert exc.value.detail["reason_code"] == CODE
    assert calls == [] and a4.session.query(ContractDocument).count() == before


@pytest.mark.timeout(600)
def test_a4_depotcheck_pdf_sections_unavailable_rest_usable(a4):
    """Depotcheck-PDF: Benchmark-/Stresssektion «nicht verfuegbar», keine
    Ersatznull/Erholungsdauer; unabhaengige Teile bleiben."""
    from routers.pdf_reports import get_depotcheck_pdf

    text = _pdf_text(get_depotcheck_pdf(
        a4.mandate.id, _request(), analysis_snapshot_id=a4.open["analysis"]["analysis_snapshot_id"],
        db=a4.session, current_user=a4.advisor,
    ).body)
    for start in ("HISTORISCHE STRESS-SZENARIEN", _PERF_START):
        sec = _between(text, start, "Seite ")
        assert NOTE in " ".join(sec.split()), sec
        _no_percent_figure(sec)
        assert not re.search(r"\d+\s*(Monate|Mt\.)", sec), sec
    assert "Hausmatrix" not in _between(text, _PERF_START, "Seite ")
    for usable in ("Risikoanalyse", "Kosten und Gebühren", "Diversifikation und Klumpenrisiken"):
        assert usable in text, usable


@pytest.mark.timeout(600)
def test_a4_advisory_and_strategy_pdf_keep_independent_goal_calculation(a4):
    """Beratungs- und Anlagestrategie-PDF: eingebettete Replay-/Vergleichs-
    abschnitte gesperrt; Zielrechnung und Modellwerte bleiben unveraendert."""
    from services.advisory_report import compute_advisory_report
    from services.pdf.documents.advisory_report import render_advisory_report_pdf
    from tests.advisory_protocol_fixture import add_protocol_entry

    add_protocol_entry(a4.session, a4.mandate, a4.advisor)  # H-350 A1: Final setzt Protokoll voraus
    closed = compute_advisory_report(a4.session, a4.mandate, advisor=a4.advisor)
    # Direkter Aufruf des Druckeinstiegs (derselbe Aggregator wie die App).
    pdf = render_advisory_report_pdf(a4.session, a4.mandate, a4.advisor)
    assert pdf is not None, "Beratungsbericht-PDF nicht erzeugt"
    ar = _pdf_text(pdf)
    sec = _withheld_stress_listing(ar)
    assert "Dotcom" not in ar
    _no_percent_figure(sec)
    assert closed["goal_based_investing"] == a4.open["report"]["goal_based_investing"]
    assert closed["performance_attribution"] == a4.open["report"]["performance_attribution"]
    # Anlagestrategie-PDF: kein historischer Renderer, gate-unabhaengig identisch.
    closed_text = a4.anlagestrategie_text()
    assert _strip_volatile(closed_text) == _strip_volatile(a4.open["anlagestrategie"])
    assert NOTE not in closed_text and "Dotcom" not in closed_text


@pytest.mark.timeout(600)
def test_a4_reporting_app_same_status_no_reconstructable_fields(a4):
    """Reporting-App: API, Deep-Link und Berichtsvorschau lesen denselben
    Payload (einziger Datenabruf ``/advisory-report``); er enthaelt keine
    rekonstruierbaren historischen Felder."""
    from routers.allocation import get_advisory_report

    payload = get_advisory_report(a4.mandate.id, db=a4.session, current_user=a4.advisor)
    assert _historical_leaks(payload) == []
    assert payload["stress_replay"]["reason_code"] == CODE
    assert set(payload) >= {"stress_replay", "ab_backtest"}  # Schema der App unveraendert
    src = BACKEND_ROOT.parent / "ares-desktop" / "frontend" / "reporting" / "src"
    offenders = [
        p.relative_to(src).as_posix() for p in src.rglob("*.ts*")
        if "generated" not in p.parts and "test" not in p.parts
        and re.search(r"/backtest/|stress-replays|reports/backtest", p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], f"Reporting-App ruft historische Endpunkte direkt: {offenders}"


@pytest.mark.timeout(600)
def test_a4_export_handoff_print_signature_archive_follow_the_same_rule(a4, monkeypatch):
    """Export/Weitergabe/Archiv: ein vor der Sperre archivierter Beleg (Backtest-
    PDF, abgelegt wie die Archivfassung von #1105: «Sonstiges»/«Strategie-
    Backtest») wird ueber das Dokumentarchiv byte-gleich und klar datiert
    ausgeliefert; eine Neuausgabe als aktueller Vergleich gibt es nicht, und
    gesperrte Aufrufe legen nichts Neues ab. Druck/Signatur/Weitergabe:
    kein Pfad ausserhalb von CHANNELS erreicht die historischen Rechner."""
    import base64
    import hashlib

    from main import app
    from models.review import ContractDocument
    from routers.pdf_reports import get_backtest_pdf

    s, m, adv = a4.session, a4.mandate, a4.advisor
    # Vorhandener historischer Beleg (bei offenem Gate erzeugt, dann archiviert).
    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    old_pdf = get_backtest_pdf(m.id, db=s, current_user=adv).body
    assert old_pdf[:4] == b"%PDF", "Positivkontrolle: Beleg bei offenem Gate erzeugt"
    monkeypatch.setattr(config.settings, "backtest_customer_release", False)
    s.add(ContractDocument(
        id="h294-archiv-bt", mandate_id=m.id, tenant_id=getattr(m, "tenant_id", None),
        document_type="Sonstiges", title="Strategie-Backtest", status="Final",
        pdf_base64=base64.b64encode(old_pdf).decode("ascii"),
        checksum_sha256=hashlib.sha256(old_pdf).hexdigest(),
        pdf_generated_at="2026-12-01T10:00:00+00:00", version=1, created_by=adv.id,
        created_at="2026-12-01T10:00:00+00:00", updated_at="2026-12-01T10:00:00+00:00",
    ))
    s.commit()
    docs_before = s.query(ContractDocument).filter(ContractDocument.mandate_id == m.id).count()

    client, noop = _api_client(a4.factory, adv)
    monkeypatch.setattr(app.router, "lifespan_context", noop)
    try:
        with client:
            archived = client.get(f"/mandates/{m.id}/documents/h294-archiv-bt/pdf")
            reissue = client.get(f"/mandates/{m.id}/reports/backtest.pdf")
            report_json = client.get(f"/mandates/{m.id}/advisory-report")
    finally:
        app.dependency_overrides.clear()

    # Historischer Beleg unveraendert und klar datiert (kein aktueller Vergleich).
    assert archived.status_code == 200, archived.text[:300]
    assert archived.content == old_pdf
    assert archived.headers["X-Ares-Archive-Copy"] == "true"
    assert archived.headers["X-Ares-Archived-On"] == "2026-12-01"
    assert "Archivexemplar_2026-12-01" in archived.headers["Content-Disposition"]
    # Neuausgabe aus aktuellen Daten gesperrt, typisiert, ohne Zahl.
    assert reissue.status_code == 409
    assert reissue.json()["detail"] == {"reason_code": CODE, "message": MESSAGE}
    # JSON-Export (Berichtsdaten) ohne rekonstruierbare historische Felder.
    assert report_json.status_code == 200 and _historical_leaks(report_json.json()) == []
    # Gesperrte Aufrufe legen kein neues Kundendokument ab.
    assert s.query(ContractDocument).filter(ContractDocument.mandate_id == m.id).count() == docs_before

    sites, _ = _call_sites()
    reaching = {f for f, _fn, _c in sites}
    for path in ("services/document_archive.py", "services/portfolio_handoff.py",
                 "routers/portfolio_handoff.py", "routers/onsite_signature.py",
                 "routers/client_portal.py", "routers/review.py", "services/data_export.py"):
        assert path not in reaching, path


# H-306 rest2: gespeichertes Format seit der Umrechnung in die Referenzwaehrung
# (aeltere Eintraege ohne ``currency_converted`` liefert der Lesepfad nie als Zahl).
_OPT_STRESS = {"global_financial_crisis_2008": {"end_wealth_rappen": 81_000_000,
                                                "max_drawdown_bps": 3_800,
                                                "cumulative_return_bps": -1_900,
                                                "label": "Globale Finanzkrise 2008",
                                                "available": True, "reference_currency": "CHF",
                                                "currency_converted": True}}
_SOLVER_STRESS_PREFIXES = ("Stress '", "Stress-Auswertung")


@pytest.mark.timeout(600)
def test_a4_advisor_optimizer_stress_panel_follows_the_gate(a4, monkeypatch):
    """Classic/Gespraech, Beraterpanel «Stress-Tests (historisch)»: die
    gespeicherten Krisen-Szenarien des Solvers (Finanzkrise 2008 usw.) sind
    nach Codex Stresskennzahlen mit historischem Etikett. Gesperrt: weder die
    Strategie-Antwort (direkter Aufruf ueber HTTP) noch die Rohfelder der
    Allokation/Solver-Laeufe liefern sie; die Allokation selbst bleibt
    unveraendert nutzbar, der Datenbestand wird nicht angetastet."""
    import json

    from sqlalchemy import text

    from main import app

    s, m = a4.session, a4.mandate
    raw = json.dumps(_OPT_STRESS)
    # Vorhandener Datenbestand: gespeicherte Solver-Stresswerte an der Allokation.
    s.execute(text("UPDATE target_allocations SET stress_evaluations_json = :v WHERE mandate_id = :m"),
              {"v": raw, "m": m.id})
    s.commit()

    client, noop = _api_client(a4.factory, a4.advisor)
    monkeypatch.setattr(app.router, "lifespan_context", noop)

    def fetch():
        out = {}
        with client:
            for name, url in (("payload", "target-allocation/current/payload"),
                              ("current", "target-allocation/current"),
                              ("runs", "optimizer-runs")):
                resp = client.get(f"/mandates/{m.id}/{url}")
                assert resp.status_code == 200, (name, resp.text[:400])
                out[name] = resp.json()
        return out

    try:
        closed_all = fetch()
        monkeypatch.setattr(config.settings, "backtest_customer_release", True)
        opened_all = fetch()
        monkeypatch.setattr(config.settings, "backtest_customer_release", False)
    finally:
        app.dependency_overrides.clear()
    closed, opened = closed_all["payload"], opened_all["payload"]

    # Gate auf: Kontrolle zeigt die Zahlen.
    assert opened["stress_evaluations"] == _OPT_STRESS
    assert json.loads(opened["target_allocation"]["stress_evaluations_json"]) == _OPT_STRESS
    # Gate zu: keine Zahl, kein Rohfeld, kein Szenarioname.
    assert closed["stress_evaluations"] is None
    assert closed["target_allocation"]["stress_evaluations_json"] is None
    for name in ("global_financial_crisis_2008", "Globale Finanzkrise", "covid_2020"):
        for channel, body in closed_all.items():
            assert name not in json.dumps(body, ensure_ascii=False), (channel, name)
    assert "global_financial_crisis_2008" in json.dumps(opened_all["current"])
    assert opened_all["runs"] and any(p in json.dumps(opened_all["runs"], ensure_ascii=False)
                                      for p in _SOLVER_STRESS_PREFIXES)
    assert len(closed_all["runs"]) == len(opened_all["runs"])
    # Begruendung: nur die Solver-Stresszeilen fehlen, alles andere bleibt.
    stress_lines = [r for r in opened["reasoning"] if r.startswith(_SOLVER_STRESS_PREFIXES)]
    assert stress_lines, "Positivkontrolle: Solver-Begruendung mit Stresszeilen"
    assert closed["reasoning"] == [r for r in opened["reasoning"] if r not in stress_lines]
    # Unabhaengige Funktion unveraendert: Allokation und Zielrechnung identisch.
    for key in ("buckets", "sub_allocations", "goal_analysis", "monte_carlo"):
        assert closed.get(key) == opened.get(key), key
    # Datenbestand unveraendert (nur die Antwort ersetzt).
    stored = s.execute(text("SELECT stress_evaluations_json FROM target_allocations WHERE mandate_id = :m"),
                       {"m": m.id}).scalars().all()
    assert stored and all(v == raw for v in stored)

