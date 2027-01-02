"""K-24 Nachtrag (Codex H-287, C-H283-09): signiertes Reinvermoegen in allen Kanaelen.

Befund am Kopf 26a353f6: der Server fuehrt ``net_wealth_rappen`` mit Vorzeichen,
aber die Maske verlor es an drei Stellen:

* ``currentAllocationInputSnapshot()`` kappte ``totalNetRappen`` auf 0 (vor dem
  ersten Generate und nach Dirty-State);
* ``mandate-view.js`` las ``totalNetRappen`` als Boolean: ueberschuldet oder
  exakt 0 hiess «Noch keine Vermögensbasis» bzw. «Strategie ausstehend»;
* die Kontextkarte der Soll-Torte zeigte die gekappte Basis als «Reinvermögen».

Nachrechnung (wie K-24): Depot 200'000, Kredit 500'000 -> Reinvermoegen -300'000.
Die gekappte Basis ``total_wealth_rappen`` (Steuer, Allokationsnenner, externe
Basis, Simulation, Reserve, Hash) bleibt unveraendert; siehe Verbraucherregister
unten.
"""
from __future__ import annotations

import ast
import datetime
import json
import re
import shutil
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models.clients import Client
from models.fx_rate import FXRate
from models.mandates import Mandate
from models.wealth import WealthPosition
from services.advisory_report import _build_wealth_summary
from services.currency.fx_rates import FxBasisError
from services.pdf.components.swiss_numbers import format_chf_rappen
from tests.monolith_source import read_monolith_bundle
from tests.test_k24_net_wealth_signed import (  # noqa: F401 - SF ist eine Fixture
    SF, _credit, _depot, _field, _generate_and_reload, _seed,
)
from tests.test_kn_u_frontend_units import _run as _run_mandate_view
from tests.test_total_wealth_all_liabilities_frontend import _donut_script, _extract_js_function, _run_node

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
ROUNDING = FRONTEND / "presentation-rounding.js"
MINUS = "−"  # Typografie «screen» der App; das PDF schreibt "-"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")


# --------------------------------------------------------------------------
# Maske: echter Snapshot (ares-main-09.js) + echte mandate-view.js + AresRounding
# --------------------------------------------------------------------------

def _pos(assignment: str, chf: int, currency: str = "CHF") -> dict:
    return {"assignment": assignment, "current_value_rappen": chf * 100, "currency": currency}


def _mask(scenarios: dict) -> dict:
    """Je Szenario {pos, mix}: Snapshot, Kachel «Reinvermögen total», Anteilszeile."""
    snapshot_fn = _extract_js_function((FRONTEND / "ares-main-09.js").read_text(encoding="utf-8"),
                                       "currentAllocationInputSnapshot")
    script = (
        "globalThis.currentGoals=[];globalThis.activeClientCashflows=function(){return [];};"
        "globalThis.activeClientCashflowSummary=function(){return null;};"
        "globalThis.ccyOf=function(c){return c||null;};"
        "globalThis.formatRappen=function(r,c){return c?AresRounding.formatStoredAmount(Number(r)||0,c,0,{typography:'screen'}):'—';};"
        "globalThis.currentAllocationInputSnapshot=" + snapshot_fn + ";"
        "var S=" + json.dumps(scenarios, ensure_ascii=False) + ",out={};"
        "Object.keys(S).forEach(function(k){POS=S[k].pos;MIX=S[k].mix||null;"
        "var snap=currentAllocationInputSnapshot();clearStrategySummaryForDirtyState();"
        "out[k]={net:snap.totalNetRappen,adv:snap.advisoryRappen,gross:snap.totalGrossRappen,liab:snap.liabilitiesRappen,"
        "fxOpen:snap.fxOpen,ccy:snap.wealthCurrency,tile:aresSnapshotAmount(snap,'net'),advTile:aresSnapshotAmount(snap,'advisory'),"
        "share:EL['sr-wealth-share'].textContent,wealth:EL['sr-wealth'].textContent};});"
        "return out;"
    )
    return _run_mandate_view(script, extra_sources=(ROUNDING,))


BERATUNG, ANDERES, SCHULD = "Beratungsvermögen", "Anderes Vermögen", "Verbindlichkeit"


@needs_node
def test_pre_strategy_mask_keeps_the_sign_and_tells_empty_from_over_indebted():
    out = _mask({
        "nur_schulden": {"pos": [_pos(SCHULD, 500_000)]},
        "vermoegen_kleiner_schulden": {"pos": [_pos(BERATUNG, 200_000), _pos(SCHULD, 500_000)]},
        "exakt_null": {"pos": [_pos(BERATUNG, 200_000), _pos(SCHULD, 200_000)]},
        "leer": {"pos": []},
        "solvent": {"pos": [_pos(BERATUNG, 150_000), _pos(ANDERES, 350_000), _pos(SCHULD, 200_000)]},
    })
    # Nur Schulden: Minus, kein «keine Basis», keine positive Strategieaussage.
    a = out["nur_schulden"]
    assert a["net"] == -50_000_000 and a["adv"] == 0, a
    assert a["tile"] == f"CHF {MINUS}500'000", a
    assert a["share"] == f"Überschuldet: Reinvermögen CHF {MINUS}500'000", a
    # Vermoegen kleiner Schulden: -300'000; Beratungsvermoegen (Strategiebasis) bleibt 200'000.
    b = out["vermoegen_kleiner_schulden"]
    assert b["net"] == -30_000_000 and b["adv"] == 20_000_000 and b["gross"] == 20_000_000 and b["liab"] == 50_000_000, b
    assert b["tile"] == f"CHF {MINUS}300'000" and b["advTile"] == "CHF 200'000", b
    assert b["share"] == f"Überschuldet: Reinvermögen CHF {MINUS}300'000", b
    # Exakt 0 mit erfassten Positionen ist ein Betrag, keine fehlende Basis.
    c = out["exakt_null"]
    assert c["net"] == 0 and c["tile"] == "CHF 0", c
    assert c["share"] == "Kein Anteil: Reinvermögen CHF 0", c
    # Wirklich nichts erfasst: weiterhin der Leerzustand.
    d = out["leer"]
    assert d["net"] == 0 and d["tile"] == "Noch keine Vermögensbasis" and d["share"] == "Strategie ausstehend", d
    # Solvent: unveraendert (150 von 300 = 50 %).
    e = out["solvent"]
    assert e["net"] == 30_000_000 and e["tile"] == "CHF 300'000", e
    assert e["share"].replace(" ", " ") == "50 % des Reinvermögens", e
    for key, row in out.items():
        assert "Noch keine Vermögensbasis" not in row["tile"] or key == "leer", (key, row)


@needs_node
def test_pre_strategy_mask_foreign_currency_and_missing_fx_fail_closed():
    mixed = [_pos(BERATUNG, 100_000, "EUR"), _pos(SCHULD, 300_000, "USD")]
    out = _mask({
        # Mehrwaehrung mit belegter Serverumrechnung in die Mandatswaehrung EUR.
        "fremdwaehrung": {"pos": mixed, "mix": {"currency": "EUR", "advisoryRappen": 10_000_000,
                                                "grossRappen": 10_000_000, "liabilitiesRappen": 27_500_000}},
        # Eine Fremdwaehrung ohne Mischung: Rohsumme in dieser Waehrung.
        "eine_waehrung": {"pos": [_pos(BERATUNG, 100_000, "USD"), _pos(SCHULD, 250_000, "USD")]},
        # Kurs fehlt: kein Betrag, kein Vorzeichen, keine Null.
        "kurs_fehlt": {"pos": mixed, "mix": {"blocked": True, "currencies": ["EUR", "USD"],
                                             "error": {"reason_code": "CCX_FX_BASIS_MISSING", "currencies": ["USD"]}}},
    })
    fx = out["fremdwaehrung"]
    assert fx["net"] == -17_500_000 and fx["ccy"] == "EUR" and fx["fxOpen"] is False, fx
    assert fx["tile"] == f"EUR {MINUS}175'000" and fx["share"] == f"Überschuldet: Reinvermögen EUR {MINUS}175'000", fx
    one = out["eine_waehrung"]
    assert one["net"] == -15_000_000 and one["tile"] == f"USD {MINUS}150'000", one
    blocked = out["kurs_fehlt"]
    assert blocked["fxOpen"] is True, blocked
    assert blocked["tile"] == "Umrechnung offen – Kurs USD fehlt oder nur Ersatzkurs", blocked
    assert blocked["share"].startswith("Kein Anteil: Umrechnung offen"), blocked
    for text in (blocked["tile"], blocked["share"], blocked["wealth"]):
        assert MINUS not in text and "CHF 0" not in text and "Überschuldet" not in text, blocked


@needs_node
def test_context_card_shows_signed_net_wealth_after_generate(tmp_path):
    html = read_monolith_bundle()
    total_allocation = {"foundation_rappen": 0, "foundation_in_net_wealth_rappen": 0, "net_wealth_non_positive": True,
                        "uncovered_liabilities_rappen": 30_000_000, "total_base_rappen": 0}
    label = "<span>Reinvermögen (gesamt, netto aller Verbindlichkeiten)</span><strong>"
    script = _donut_script(html, total_allocation, 0)
    signed = _run_node(tmp_path, script.replace("total_wealth_rappen:0,", "total_wealth_rappen:0, net_wealth_rappen:-30000000,"))["html"]
    assert script.count("total_wealth_rappen:0,") == 1
    assert label + f"CHF {MINUS}300'000</strong>" in signed, signed
    assert label + "CHF 0</strong>" not in signed, signed
    assert "Kein positives Reinvermögen." in signed, signed
    # Exakt 0 und solvent: die (dann gleiche) nichtnegative Basis.
    zero = _run_node(tmp_path, script.replace("total_wealth_rappen:0,", "total_wealth_rappen:0, net_wealth_rappen:0,"))["html"]
    assert label + "CHF 0</strong>" in zero, zero
    solvent = _run_node(tmp_path, _donut_script(html, {**total_allocation, "net_wealth_non_positive": False,
                                                       "uncovered_liabilities_rappen": 0, "total_base_rappen": 30_000_000},
                                                30_000_000).replace("total_wealth_rappen:30000000,",
                                                                    "total_wealth_rappen:30000000, net_wealth_rappen:30000000,"))["html"]
    assert label + "CHF 300'000</strong>" in solvent, solvent


# --------------------------------------------------------------------------
# Server: App = PDF = Generate; Basis und Reserve unberuehrt; FX fail-closed
# --------------------------------------------------------------------------

def _pdf_wealth(SF, m):
    with SF() as s:
        mandate = s.query(Mandate).filter(Mandate.id == m).one()
        client = s.query(Client).filter(Client.id == mandate.client_id).one()
        return _build_wealth_summary(s, mandate, client)


@needs_node
@pytest.mark.parametrize("depot_chf, credit_chf, net_chf", [
    (0, 500_000, -500_000),        # nur Schulden
    (200_000, 500_000, -300_000),  # Vermoegen kleiner Schulden
    (200_000, 200_000, 0),         # exakt 0
    (500_000, 200_000, 300_000),   # solvent
])
def test_app_equals_pdf_equals_generate(SF, depot_chf, credit_chf, net_chf):
    positions = ([_depot(depot_chf)] if depot_chf else []) + [_credit(credit_chf)]
    m = _seed(SF, positions)
    pdf = _pdf_wealth(SF, m)
    assert pdf["gesamtvermoegen_rappen"] == net_chf * 100 and pdf["amount_currency"] == "CHF", pdf
    app = _mask({"x": {"pos": [_pos(p["assignment"], p["current_value_rappen"] // 100) for p in positions]}})["x"]
    assert app["net"] == pdf["gesamtvermoegen_rappen"], (app, pdf)
    assert app["tile"].replace(MINUS, "-") == format_chf_rappen(pdf["gesamtvermoegen_rappen"], currency="CHF"), app
    if depot_chf:  # ohne Beratungsvermoegen gibt es keine Strategie zu rechnen
        result, payload = _generate_and_reload(SF, m)
        assert result["net_wealth_rappen"] == _field(payload, "net_wealth_rappen") == net_chf * 100
        assert result["total_wealth_rappen"] == max(0, net_chf * 100)


def test_net_wealth_does_not_move_allocation_basis_or_reserve(SF, tmp_path):
    """Gleiche gekappte Basis (0), verschiedenes Reinvermoegen: Strategie identisch."""
    over, _ = _generate_and_reload(SF, _seed(SF, [_depot(200_000), _credit(500_000)]))
    engine = create_engine(f"sqlite:///{tmp_path / 'k24_zero.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    try:
        other = sessionmaker(autoflush=False, expire_on_commit=False, bind=engine)
        zero, _ = _generate_and_reload(other, _seed(other, [_depot(200_000), _credit(200_000)]))
    finally:
        engine.dispose()
    assert over["net_wealth_rappen"] == -30_000_000 and zero["net_wealth_rappen"] == 0
    for key in ("total_wealth_rappen", "advisory_wealth_rappen", "investable_advisory_wealth_rappen",
                "strategy_base_rappen", "reserve_needed_rappen", "external_reserve_rappen"):
        assert over[key] == zero[key], key
    assert over["total_wealth_rappen"] == 0
    assert over["advisory_wealth_rappen"] == over["strategy_base_rappen"] == 20_000_000

    def targets(result):
        return [(b["asset_class"], b["target_weight_bps"], b["target_amount_rappen"]) for b in result["buckets"]]
    assert targets(over) == targets(zero)
    assert sum(w for _n, w, _a in targets(over)) == 10_000


def test_input_hash_and_staleness_do_not_read_the_display_field():
    """Freshness-Vertrag: ``net_wealth_rappen`` geht in keinen Hash/Dirty-Vergleich ein."""
    tree = ast.parse((BACKEND / "services" / "portfolio_engine.py").read_text(encoding="utf-8"))
    hash_fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_compute_input_snapshot_hash")
    source = ast.unparse(hash_fn)
    assert "total_wealth_rappen" in source and "net_wealth_rappen" not in source
    # Maske: totalNetRappen wird nur in den zwei Anzeigehelfern gelesen (kein Dirty-Vergleich).
    readers = {}
    for path in sorted(FRONTEND.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        hits = len(re.findall(r"\.totalNetRappen\b", text))
        if hits:
            readers[path.name] = hits
    assert readers == {"mandate-view.js": 1}, readers


def _usd_credit(usd):
    return dict(label="USD-Kredit", position_type="Custom", assignment="Verbindlichkeit", current_value_rappen=usd * 100)


def _seed_usd_credit(SF, with_rate: bool):
    m = _seed(SF, [_depot(100_000), _usd_credit(200_000)])
    stamp = datetime.datetime.now(datetime.UTC).isoformat()
    with SF() as s:
        row = s.query(WealthPosition).filter(WealthPosition.label == "USD-Kredit").one()
        row.currency = "USD"
        if with_rate:
            s.add(FXRate(id=str(uuid.uuid4()), currency="USD", rate_x10000=8_000, valid_from=stamp, is_current=1,
                         source="Manual", created_at=stamp, updated_at=stamp))
        s.commit()
    return m


def test_foreign_currency_debt_is_converted_before_the_sign(SF):
    # USD 200'000 x 0.80 = CHF 160'000; 100'000 - 160'000 = -60'000.
    m = _seed_usd_credit(SF, with_rate=True)
    pdf = _pdf_wealth(SF, m)
    assert pdf["gesamtvermoegen_rappen"] == -6_000_000 and pdf["fx_status"] is None, pdf
    result, payload = _generate_and_reload(SF, m)
    assert result["net_wealth_rappen"] == _field(payload, "net_wealth_rappen") == -6_000_000
    assert result["total_wealth_rappen"] == 0


def test_missing_fx_rate_publishes_no_net_wealth(SF):
    m = _seed_usd_credit(SF, with_rate=False)
    pdf = _pdf_wealth(SF, m)
    assert pdf["gesamtvermoegen_rappen"] is None and pdf["amount_currency"] is None and pdf["fx_status"], pdf
    with pytest.raises(FxBasisError) as excinfo:
        _generate_and_reload(SF, m)
    assert "USD" in str(excinfo.value), excinfo.value


# --------------------------------------------------------------------------
# Verbraucherregister: Datei:Funktion -> Semantik (Codex-Pflicht)
# --------------------------------------------------------------------------

CAPPED = "gekappte Basis (>= 0)"
SIGNED = "signierte Anzeige"

# Jeder Leser/Schreiber von ``total_wealth_rappen`` im Produktcode. Ein neuer
# Verbraucher macht den Test rot und muss hier klassifiziert werden.
TOTAL_WEALTH_CONSUMERS = {
    "routers/allocation.py:get_ist_projection_basis": f"{CAPPED}: Gesamtvermoegens-Mix/Ist-Projektionsbasis",
    "schemas/allocation.py:TargetAllocationGenerateResponse": f"{CAPPED}: API-Feld; daneben net_wealth_rappen ({SIGNED})",
    "services/advisory_report.py:_recompute_reserve_reasoning": f"{CAPPED}: Steuerbasis fuer den Reserve-Nachvollzug",
    "services/foundation_example.py:_build_foundation_summary": f"{CAPPED}: Kennzahl des Rechenbeispiels (kein Reinvermoegens-Label)",
    "services/manual_target_allocation.py:build_manual_target_allocation": f"{CAPPED}: Persistenzanker total_wealth_at_generation_rappen",
    "services/portfolio_engine.py:_tax_removal_wealth_basis_rappen": f"{CAPPED}: Steuer-Deduplizierung (Obergrenze)",
    "services/portfolio_engine.py:_load_allocation_inputs": f"{CAPPED}: Quelle; net_wealth_rappen entsteht daneben ({SIGNED})",
    "services/portfolio_engine.py:_compute_input_snapshot_hash": f"{CAPPED}: Input-Hash/Staleness (net_wealth_rappen nicht enthalten)",
    "services/portfolio_engine.py:generate_target_allocation": f"{CAPPED}: Solver, externe Basis, Simulation, Persistenz; Antwort zusaetzlich {SIGNED}",
    "services/portfolio_engine.py:evaluate_goal_sensitivity": f"{CAPPED}: externe Vermoegensbasis der Sensitivitaet",
    "services/portfolio_engine.py:build_target_payload_from_allocation": f"{CAPPED}: Payload-Neuaufbau; Antwort zusaetzlich {SIGNED}",
    "services/portfolio_engine_gesamtvermoegen.py:_build_total_wealth_allocation": f"{CAPPED}: Nenner total_allocation",
    "services/portfolio_engine_mc_simulation.py:_monte_carlo_goal_summary": f"{CAPPED}: externe Basis der Zielpfade",
    "services/portfolio_engine_mc_simulation.py:goal_path_measures": f"{CAPPED}: reicht total_wealth_rappen unveraendert an _monte_carlo_goal_summary (eine Zielmessung, mcq2)",
    "services/portfolio_engine_mc_simulation.py:_run_allocation_monte_carlo": f"{CAPPED}: Simulationsstart",
    "services/portfolio_engine_payload.py:_build_goal_analysis": f"{CAPPED}: externe Basis der Zielanalyse",
    "services/wealth_cashflows.py:derive_tax_cashflow": f"{CAPPED}: Vermoegenssteuer-Basis",
}

# Maske: Leser von total_wealth_rappen bzw. des Snapshot-Felds totalNetRappen.
FRONTEND_CONSUMERS = {
    "ares-main-09.js:currentAllocationInputSnapshot": f"{SIGNED}: schreibt totalNetRappen = Aktiven - Verbindlichkeiten",
    "ares-main-09.js:syncAllocationDonutFromStrategyState": f"{CAPPED}: Obergrenze des Fundament-Anteils; Zeile «Reinvermögen» aus net_wealth_rappen ({SIGNED})",
    "ist-projection-basis.js:aresWealthShareText": f"{CAPPED}: Nenner des Anteils; Ueberschuldung aus net_wealth_rappen ({SIGNED})",
    "mandate-view.js:netOf": f"{SIGNED}: Kachel «Reinvermögen total» und Anteilszeile vor der Strategie",
}


def _python_consumers() -> set[str]:
    name, found = "total_wealth_rappen", set()

    def visit(node, owner, rel):
        if owner == "<module>" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owner = node.name
        hit = ((isinstance(node, ast.Name) and node.id == name) or (isinstance(node, ast.arg) and node.arg == name)
               or (isinstance(node, ast.keyword) and node.arg == name) or (isinstance(node, ast.Attribute) and node.attr == name)
               or (isinstance(node, ast.Constant) and node.value == name))
        if hit:
            found.add(f"{rel}:{owner}")
        for child in ast.iter_child_nodes(node):
            visit(child, owner, rel)

    for folder in ("routers", "schemas", "services", "core", "models", "jurisdictions"):
        for path in sorted((BACKEND / folder).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if name in text:
                visit(ast.parse(text), "<module>", path.relative_to(BACKEND).as_posix())
    return found


def _js_consumers() -> set[str]:
    found = set()
    for path in sorted(FRONTEND.glob("*.js")):
        owner = "<modul>"
        for line in path.read_text(encoding="utf-8").splitlines():
            head = re.match(r"\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", line)
            if head:
                owner = head.group(1)
            code = line.split("//", 1)[0]
            if re.search(r"\btotal_wealth_rappen\b|\btotalNetRappen\b", code):
                found.add(f"{path.name}:{owner}")
    return found


def test_consumer_register_is_complete():
    assert _python_consumers() == set(TOTAL_WEALTH_CONSUMERS)
    assert _js_consumers() == set(FRONTEND_CONSUMERS)
    # Nur ausgewiesene Anzeigestellen duerfen signiert sein; alle Rechenverbraucher bleiben gekappt.
    assert all(text.startswith(CAPPED) for text in TOTAL_WEALTH_CONSUMERS.values())
    engine = (BACKEND / "services" / "portfolio_engine.py").read_text(encoding="utf-8")
    assert engine.count("total_wealth_rappen = max(0, net_wealth_rappen)") == 2


def test_codex_reproducer_contract_holds():
    """Codex-Reproducer test_2026_12_12_h283_k24_cross_channel (ohne SHA-Bindung)."""
    main = (FRONTEND / "ares-main-09.js").read_text(encoding="utf-8").replace(" ", "")
    mandate = (FRONTEND / "mandate-view.js").read_text(encoding="utf-8")
    assert "totalNetRappen:totalGrossRappen-liabilitiesRappen" in main
    assert "totalNetRappen:Math.max(0,totalGrossRappen-liabilitiesRappen)" not in main
    assert "return s.totalNetRappen ?" not in mandate
    assert "total && advisory" not in mandate
