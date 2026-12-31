"""fee6 (H-353 Befund 1, Codex C-H340-05): «gemäss Vereinbarung» nur mit Beleg.

Befund (Kopf 60efcb53): Eine Gebuehr allein aus der Firmenvorgabe
(``firm_policy_not_mandate_specific``) hiess im Backtest-PDF «1.30 % p.a.
gemäss Vereinbarung» (Kopf), «SOLL-Strategie (nach Gebühren gemäss
Vereinbarung)» (Legende) und «Wertentwicklung nach Gebühren gemäss
Vereinbarung (…)» (Kostenhinweis). Ursache: ``is_agreed_origin`` zaehlte die
Firmenvorgabe mit; ein Ergebnis ohne ``fee_source`` galt still als Firma.

Vertrag jetzt -- EINE Herkunftsregel (``core.fee_agreement.with_fee_origin`` /
``fee_origin_phrase``, gespiegelt in ``core.customer_terms``):

* Mandatsvereinbarung (Lauf des Mandats): «gemäss Vereinbarung»;
* Firmenvorgabe: «gemäss Firmenvorgabe», Gebührenannahme «nicht
  mandatsspezifisch vereinbart»;
* Annahme (freie Eingabe): «nach angenommener Gebühr», Kunden-PDF brutto;
* Herkunft unbekannt (Ergebnis ohne ``fee_source``, Prognose-Basis ohne
  ``fee_origin``): «Herkunft nicht dokumentiert», nie Mandat oder Firma.

Kanaele: API (Pflichthinweis, ``series_cost_basis``), App (Legende), Backtest-
PDF (Kopf, Legende, Hinweis), Beratungsbericht (Kostenbasis der Simulation),
Kostenausweis/Seitengebuehr und Prognose. Waechter: kein Literal «gemäss
Vereinbarung» ausserhalb der einen Quelle.
"""
from __future__ import annotations

import ast
import dataclasses
import datetime as _dt
import io
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.customer_terms as ct
import core.fee_agreement as fa
from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h306_bt_rest import BAL, _firm_fee, _mandate_run, _years

AGREED, FIRM, ASSUMED, NONE = (
    "agreed_mandate", "firm_policy_not_mandate_specific", "assumed_user_input", "none",
)
UNDOC = "agreement_origin_undocumented"
CLAIM = "gemäss Vereinbarung"
UNDOC_TEXT = "Herkunft nicht dokumentiert"
BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
_OPEN_GATE = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})


def _costs(notices) -> str:
    return next(n["text"] for n in notices if n["key"] == "costs")


# --- eine Quelle -------------------------------------------------------------
def test_one_origin_rule_mirrored_in_both_leaves():
    assert ct.FEE_ORIGIN_UNDOCUMENTED == fa.FEE_ORIGIN_UNDOCUMENTED == UNDOC
    # PK-33b (A1197 F1): intern freigegeben ohne Kundennachweis -> eigene Herkunft, nie «Vereinbarung».
    assert ct.FEE_ORIGIN_LEADS == fa.FEE_ORIGIN_LEADS == {
        AGREED: CLAIM, FIRM: "gemäss Firmenvorgabe",
        "mandate_recorded": "gemäss erfasstem Gebührenmodell des Mandats (Kundenbestätigung ausstehend)"}
    assert ct.FEE_ORIGIN_UNDOCUMENTED_TEXT == fa.FORECAST_ORIGIN_UNDOCUMENTED == UNDOC_TEXT
    for origin in (AGREED, FIRM, UNDOC, ASSUMED, NONE, None, "", "unbekannt"):
        for text in ("nach Gebühren", "Strategie 1.20 % p.a."):
            assert ct.with_fee_origin(text, origin) == fa.with_fee_origin(text, origin)
    assert fa.with_fee_origin("nach Gebühren", AGREED) == "nach Gebühren gemäss Vereinbarung"
    assert fa.with_fee_origin("nach Gebühren", FIRM) == "nach Gebühren gemäss Firmenvorgabe"
    for other in (UNDOC, ASSUMED, NONE, None, "unbekannt"):
        assert fa.with_fee_origin("nach Gebühren", other) == f"nach Gebühren, {UNDOC_TEXT}"


def test_only_the_mandate_agreement_is_agreed():
    assert ct.is_agreed_origin(AGREED) is True
    for other in (FIRM, UNDOC, ASSUMED, NONE, None):
        assert ct.is_agreed_origin(other) is False, other
    # Rechenbasis (netto) bleibt fuer jede Vereinbarung/Vorgabe.
    assert [ct.deducts_agreement_fee(o) for o in (AGREED, FIRM, UNDOC, ASSUMED, NONE)] == [
        True, True, True, False, False]
    assert [ct.cost_basis_for_origin(o) for o in (AGREED, FIRM, UNDOC, ASSUMED, NONE)] == [
        "net", "net", "net", "assumed", "gross"]


def test_origin_follows_the_recorded_source_only():
    cases = [
        ("fee_agreement", "mandate_recommendation_run", AGREED),
        ("fee_agreement", "firm_current_policy", FIRM),
        ("fee_agreement", "strategy_cost_basis", FIRM),
        ("fee_agreement", None, UNDOC),  # Altergebnis ohne gespeicherte Herkunft
        ("fee_agreement", "irgendwas", UNDOC),
        ("user_input", None, ASSUMED),
        ("gross", None, NONE),
    ]
    assert [ct.fee_origin(basis, source) for basis, source, _ in cases] == [want for *_, want in cases]


# --- Texte je Herkunft (API-Quelle, alle Kanaele lesen sie) ----------------
_SHORT = (
    ("mandate_recommendation_run", "nach Gebühren gemäss Vereinbarung", "Gebührenvereinbarung dieses Mandats"),
    ("firm_current_policy", "nach Gebühren gemäss Firmenvorgabe", "Gebührenvorgabe der Firma"),
    ("strategy_cost_basis", "nach Gebühren gemäss Firmenvorgabe", "Gebührenvorgabe der Firma bei der Berechnung"),
    (None, f"nach Gebühren, {UNDOC_TEXT}", "Gebührenannahme: Herkunft nicht dokumentiert"),
)


@pytest.mark.parametrize("fee_bps", [130, 0])
def test_short_label_and_cost_notice_per_origin(fee_bps):
    """Alle Herkunftsarten in einem Lauf (Mandat = Positivkontrolle)."""
    for source, short, source_text in _SHORT:
        _check_short(source, short, source_text, fee_bps)
    _check_assumed_and_gross()


def _check_short(source, short, source_text, fee_bps):
    assert ct.strategy_basis_short(fee_bps, "fee_agreement", source) == short
    notices = ct.required_notices(currency="CHF", resolution_used="annual",
                                  fee_label="1.30 %" if fee_bps else None, fee_basis="fee_agreement",
                                  fee_source=source, fee_bps=fee_bps or None)
    costs = _costs(notices)
    rate = "1.30 % p.a." if fee_bps else "0.00 % p.a."
    assert costs.startswith(f"Wertentwicklung {short} ({rate})"), costs
    assert source_text in costs
    assert (CLAIM in costs) is (source == "mandate_recommendation_run"), costs
    if source != "mandate_recommendation_run":
        assert "Gebührenvereinbarung der Firma" not in costs and "vereinbart ist kein" not in costs


def _check_assumed_and_gross():
    assert ct.strategy_basis_short(40, "user_input") == "nach angenommener Gebühr"
    assert ct.strategy_basis_short(0, "gross") == "vor Gebühren"
    for basis, label in (("user_input", "0.40 %"), ("gross", None)):
        costs = _costs(ct.required_notices(currency="CHF", resolution_used="annual", fee_label=label,
                                           fee_basis=basis))
        assert CLAIM not in costs and "Firmenvorgabe" not in costs


def test_schedule_texts_do_not_assert_an_agreement():
    """Staffeltexte gelten fuer jede Herkunft -- «erfasst», nie «vereinbart»."""
    for text in (ct.BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT, ct.FEE_SCHEDULE_CURRENCY_MISMATCH_TEXT,
                 ct.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY_TEXT, ct.COST_DISCLOSURE_FEE_SCHEDULE_CURRENCY_TEXT,
                 ct.BACKTEST_FEE_SCHEDULE_INDEX_TEXT, fa.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY):
        assert "vereinbar" not in text and "Vereinbarung" not in text, text
    assert ct.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY_TEXT == fa.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY


# --- Prognose, Beratungsbericht, Kostenausweis/Seitengebuehr ---------------
_FEE_JSON = ('{"default_advisory_fee_bps": 100, "custody_fee_bps": 20, "not_applicable": '
             '["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}')
_VAT = {"liable": True, "rate_bps": 810}
_FORECAST_HEADS = {
    AGREED: "nach Mandatsgebühren gemäss Vereinbarung (Mandat) 1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.",
    FIRM: "nach Mandatsgebühren gemäss Firmenvorgabe 1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.",
    None: "nach Mandatsgebühren (Herkunft nicht dokumentiert) 1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.",
}


def _legacy_basis() -> dict:
    """Prognose-Basis vor H-340: Kopf ohne Klammer, kein ``fee_origin``."""
    basis = fa.forecast_cost_basis(_FEE_JSON, _VAT, FIRM)
    old = "nach Mandatsgebühren gemäss Firmenvorgabe"
    legacy = {k: v for k, v in basis.items() if k != "fee_origin"}
    legacy["label"] = basis["label"].replace(old, "nach Mandatsgebühren gemäss Vereinbarung")
    legacy["note"] = basis["note"].replace(old, "nach Mandatsgebühren gemäss Vereinbarung")
    return legacy


def test_forecast_and_advisory_report_name_the_recorded_origin():
    """Mandat (Positivkontrolle), Firma, Altbasis ohne Herkunft -- Prognose,
    Beratungsbericht und SOLL-Seitengebuehr."""
    for origin in (AGREED, FIRM, None):
        _check_forecast(origin)


def _check_forecast(origin):
    from services.pdf.documents.advisory_report import _report_cost_note

    basis = fa.forecast_cost_basis(_FEE_JSON, _VAT, origin) if origin else _legacy_basis()
    assert basis.get("fee_origin") == origin
    fields = fa.forecast_cost_fields(basis)
    assert fields["cost_basis_label"] == _FORECAST_HEADS[origin]
    note = _report_cost_note({"goal_based_investing": {"monte_carlo_paths": fields}})
    assert note.startswith(f"Kostenbasis der Prognose: {_FORECAST_HEADS[origin]}")
    assert (CLAIM in note) is (origin == AGREED)
    side = fa.side_fee_text(fa.side_fee_from_forecast_basis(basis))
    want = {AGREED: "gemäss Vereinbarung", FIRM: "gemäss Firmenvorgabe", None: f", {UNDOC_TEXT}"}[origin]
    assert side.startswith("1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.") and side.endswith(want), side


def test_stored_forecast_basis_without_origin_is_undocumented():
    basis = fa.forecast_cost_basis(_FEE_JSON, _VAT, FIRM)
    old = {k: v for k, v in basis.items() if k != "fee_origin"}
    side = fa.side_fee_text(fa.side_fee_from_forecast_basis(old))
    assert side.endswith(f", {UNDOC_TEXT}") and CLAIM not in side and "Firmenvorgabe" not in side


def test_side_fee_and_cost_comparison_per_origin():
    texts = {o: fa.side_fee_text(fa.side_fee("soll", origin=o, annual_bps=95, vat_status=fa.SIDE_VAT_PLUS,
                                                vat_rate_bps=810))
             for o in (AGREED, FIRM, UNDOC)}
    base = "0.95 % p.a. zzgl. MWST 8.1 % = 1.03 % p.a."
    assert texts == {AGREED: f"{base} gemäss Vereinbarung", FIRM: f"{base} gemäss Firmenvorgabe",
                     UNDOC: f"{base}, {UNDOC_TEXT}"}
    assessed = fa.side_fee_text(fa.side_fee("benchmark", origin=ASSUMED, annual_bps=20,
                                            vat_status=fa.SIDE_VAT_NONE))
    assert assessed.startswith("angenommene Gebühr") and CLAIM not in assessed
    # Strategiemodell A/B: eigene Gebuehrenordnung der Policy = Firmenvorgabe.
    ab = fa.policy_net_return(fa.SIDE_POLICY_A, _FEE_JSON, _VAT, 500)
    assert ab["fee_text"].endswith("gemäss Firmenvorgabe") and CLAIM not in ab["fee_text"]
    # Kostenausweis: SOLL = Dienstleistungskosten des Kostenausweises, keine Vertragsbehauptung.
    cmp_ = fa.depot_cost_comparison([], {"advisory_wealth_rappen": 100_000_00, "cost_items": [
        {"category": fa.SOLL_SERVICE_CATEGORY, "frequency": "jährlich", "amount_rappen": 1_200_00}]})
    assert cmp_["soll"]["text"] == "Dienstleistungskosten gemäss Kostenausweis"
    for text in (str(cmp_["soll"]["text"]), str(cmp_["label"])):
        assert CLAIM not in text


# --- API, App und Backtest-PDF aus einem echten Lauf ------------------------
def _pdf_text(ctx, data) -> str:
    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer

    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _app_legend(series_cost_basis: dict) -> list[str]:
    import json

    from tests.test_h316_side_fees_frontend import _run as _node

    out = _node("btRender({benchmark:{},series_cost_basis:" + json.dumps(series_cost_basis) + "});"
                "console.log(JSON.stringify({line:LINE[0]}));")
    return out["line"]


# Erwartung je Herkunft: (Kurzlabel, Kopf der Hauptseite, Gebuehrenannahme)
_EXPECT = {
    "mandate": ("nach Gebühren gemäss Vereinbarung", "Strategie 1.00 % p.a. gemäss Vereinbarung",
                "Gebührenvereinbarung dieses Mandats"),
    "firm": ("nach Gebühren gemäss Firmenvorgabe", "Strategie 1.20 % p.a. gemäss Firmenvorgabe",
             "nicht mandatsspezifisch vereinbart"),
    "undocumented": (f"nach Gebühren, {UNDOC_TEXT}", f"Strategie 1.20 % p.a., {UNDOC_TEXT}",
                     "Gebührenannahme: Herkunft nicht dokumentiert"),
    "assumed": ("nach angenommener Gebühr", "Strategie vor Gebühren", "frei eingegeben"),
}


@pytest.mark.timeout(300)
def test_api_app_and_backtest_pdf_per_origin(sf):  # noqa: F811
    """Ein Mandat, nacheinander: Firmenvorgabe, Altergebnis ohne Herkunft,
    freie Annahme, dann Mandatsvereinbarung (Positivkontrolle)."""
    _years(sf, 2015, 2024)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    firm = _channels(sf, mid, "firm")
    assert firm["fee_source"] in ("strategy_cost_basis", "firm_current_policy")
    _channels(sf, mid, "undocumented")
    _channels(sf, mid, "assumed")
    _mandate_run(sf, mid, 80, 20)
    _channels(sf, mid, "mandate")


def _channels(sf, mid, kind):  # noqa: F811
    from routers.pdf_reports import _build_backtest_data
    from services.backtest_strategy import required_notices_for_result
    from services.pdf.base import PDFContext
    from services.pdf.documents.backtest import _head_cost_text

    fees = {"strategy_fee_bps": 40} if kind == "assumed" else {}
    api = _run(sf, mid, start_year=2015, end_year=2024, production_mode=False,
               benchmark_weights_bps=dict(BAL), **fees)
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 29), base_currency="CHF")
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=dict(BAL), projection_gate=_OPEN_GATE, **fees)
    if kind == "undocumented":
        # Altergebnis: Vereinbarung abgezogen, Herkunft nicht gespeichert.
        api = {**api, "fee_source": None}
        api["series_cost_basis"] = ct.series_cost_basis(api)
        api["required_notices"] = required_notices_for_result(api, currency="CHF")
        data = dataclasses.replace(data, fee_source=None)
    short, head, source_text = _EXPECT[kind]
    api_costs = _costs(api["required_notices"])
    # API
    assert api["series_cost_basis"]["soll"] == short, kind
    assert source_text in api_costs, (kind, api_costs)
    # App: Legende liest series_cost_basis der API
    legend = _app_legend(api["series_cost_basis"])
    assert legend[0] == f"SOLL (Rebalancing, {short})", kind
    # Backtest-PDF: Kopf, Legende, Hinweise
    assert head in _head_cost_text(data), kind
    flat = _pdf_text(ctx, data)
    assert f"Kosten: {head}" in flat, (kind, flat[:600])
    if kind != "assumed":
        assert f"SOLL-Strategie ({short})" in flat, kind
        assert f"Wertentwicklung {short}" in flat, kind
    for channel, text in (("api", api_costs + " " + api["series_cost_basis"]["soll"]),
                          ("app", " ".join(legend)), ("pdf", flat)):
        assert (CLAIM in text) is (kind == "mandate"), (channel, kind)
    assert ("Firmenvorgabe" in flat) is (kind == "firm"), kind
    assert (UNDOC_TEXT in flat) is (kind == "undocumented"), kind
    return api


# --- Waechter ----------------------------------------------------------------
# Erlaubt: die eine Quelle (FEE_ORIGIN_LEADS, gespiegelt) und die Zuordnung
# frueher eingefrorener Prognose-Etiketten (Eingang, nicht Ausgabe).
_ALLOWED = {
    "core/fee_agreement.py": {"gemäss Vereinbarung", "gemäss Vereinbarung (Mandat)",
                              "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch)",
                              "nach Mandatsgebühren gemäss Vereinbarung (Mandat)",
                              "nach Mandatsgebühren gemäss Vereinbarung"},
    "core/customer_terms.py": {"gemäss Vereinbarung"},
    "core/goal_metric_contract.py": {
        "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch)",
        "nach Mandatsgebühren gemäss Vereinbarung (Mandat)",
        "nach Mandatsgebühren gemäss Vereinbarung"},
}


def _string_literals(tree: ast.AST) -> list[str]:
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docs.add(id(body[0].value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            out.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            out.append("".join(v.value for v in node.values if isinstance(v, ast.Constant)))
    return out


def test_guard_no_agreement_claim_outside_the_one_source():
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", "scripts/", "alembic/", ".venv")) or "/site-packages/" in rel:
            continue
        source = path.read_text(encoding="utf-8")
        if CLAIM not in source:
            continue
        allowed = _ALLOWED.get(rel, set())
        for text in _string_literals(ast.parse(source)):
            if CLAIM in text and text not in allowed:
                found.append((rel, text))
    for path in sorted(FRONTEND.rglob("*")):
        if path.suffix not in (".js", ".ts", ".tsx", ".html") or "node_modules" in path.parts \
                or ".test." in path.name or "dist" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if CLAIM in line:
                found.append((path.relative_to(FRONTEND).as_posix(), line.strip()[:120]))
    assert found == [], found


def test_guard_no_text_producer_claims_an_agreement_without_mandate():
    """Verhalten: jede Textfunktion mit jeder Herkunft ausser dem Mandat."""
    for source in (None, "firm_current_policy", "strategy_cost_basis", "x"):
        assert CLAIM not in ct.strategy_basis_short(100, "fee_agreement", source), source
        assert not re.search(CLAIM, _costs(ct.required_notices(
            currency="CHF", resolution_used="annual", fee_label="1.00 %", fee_basis="fee_agreement",
            fee_source=source, fee_bps=100))), source
    for origin in (FIRM, UNDOC, ASSUMED, NONE, None, "x"):
        outputs = [ct.with_fee_origin("nach Gebühren", origin), fa.with_fee_origin("Strategie", origin),
                   fa.fee_origin_phrase(origin), fa.forecast_cost_head(origin),
                   fa.side_fee_text(fa.side_fee("soll", origin=origin or NONE, annual_bps=100,
                                                vat_status=fa.SIDE_VAT_NONE))]
        for text in outputs:
            assert CLAIM not in text, (origin, text)
