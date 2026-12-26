"""R-00c Nachtrag (H-307 Q2): «nach TER» nur bei tatsaechlichem TER-Abzug.

Befund: ``services/portfolio_engine_cma._expected_metrics`` zieht die
gewichtete TER nur ab, wenn eine Produktauswahl gebunden ist (Argument
``products``). Kein Aufrufer bindet eine (Strategie vor der Produktauswahl);
die erwartete Rendite ist damit immer VOR TER. App, PDF und Erlaeuterungen
behaupteten trotzdem «nach TER» / «nach Produktkosten (TER)».

Waechter: solange kein Aufrufer ``products`` uebergibt, darf kein Kundenkanal
(Backend-Strings, App, Reporting-App) «nach TER» oder «nach Produktkosten»
behaupten. Bindet ein Aufrufer kuenftig Produkte, wird der erste Test rot und
verlangt, den Text an den tatsaechlichen Abzug zu binden.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
CLAIM = re.compile(r"nach\s+(?:der\s+)?(?:TER\b|Produktkosten)", re.IGNORECASE)
_PY_ROOTS = ("services", "routers", "core", "schemas")


def _py_files():
    for root in _PY_ROOTS:
        yield from sorted((BACKEND / root).rglob("*.py"))


def _expected_metrics_calls_with_products() -> list[str]:
    found = []
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name != "_expected_metrics":
                continue
            products = next((kw.value for kw in node.keywords if kw.arg == "products"), None)
            if products is None and len(node.args) >= 4:
                products = node.args[3]
            if products is not None and not (isinstance(products, ast.Constant) and products.value is None):
                found.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
    return found


def _python_string_claims() -> list[str]:
    hits = []
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and CLAIM.search(node.value):
                hits.append(f"{path.relative_to(BACKEND)}:{node.lineno}: {node.value[:80]!r}")
    return hits


_JS_COMMENT = re.compile(r"/\*.*?\*/|(?<![:'\"\\])//[^\n]*", re.DOTALL)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _frontend_claims() -> list[str]:
    """App (Monolith-Bundle inkl. ausgelagerter Teile + eigenstaendige Module,
    tests/monolith_source.read_frontend_sources) und Reporting-App."""
    from tests.monolith_source import read_frontend_sources

    sources = {"app": read_frontend_sources()}
    reporting = FRONTEND / "reporting" / "src"
    for path in sorted([*reporting.rglob("*.ts"), *reporting.rglob("*.tsx")]):
        if "generated" not in path.parts:
            sources[str(path.relative_to(FRONTEND))] = path.read_text(encoding="utf-8", errors="replace")
    hits = []
    for name, text in sources.items():
        text = _JS_COMMENT.sub("", _HTML_COMMENT.sub("", text))
        for match in CLAIM.finditer(text):
            hits.append(f"{name}: {text[max(0, match.start() - 30):match.end() + 20]!r}")
    return hits


def test_no_caller_binds_a_product_selection_for_expected_return():
    assert _expected_metrics_calls_with_products() == [], (
        "Ein Aufrufer zieht jetzt die TER ab: den Kundentext «vor TER» an genau diesen Abzug "
        "binden (gleicher Kostenvektor, Orakel, gepaarte Seeds) und diesen Waechter nachfuehren."
    )


def test_backend_strings_never_claim_after_ter():
    assert _python_string_claims() == []


def test_app_and_reporting_never_claim_after_ter():
    assert _frontend_claims() == []


def test_customer_texts_say_before_ter():
    from core.fee_agreement import EXPECTED_RETURN_FEE_SCOPE_NOTE
    from services.pdf.components.static_texts import KENNZAHLEN_DEFINITIONS

    assert "vor Produktkosten (TER), keine Produktauswahl gebunden" in EXPECTED_RETURN_FEE_SCOPE_NOTE
    definitions = dict(KENNZAHLEN_DEFINITIONS)
    assert "vor Produktkosten (TER, keine Produktauswahl gebunden)" in definitions["Erwartete Rendite"]
    from tests.monolith_source import read_monolith_bundle

    assert "abMetricBox('Erw. Rendite (vor TER)'" in read_monolith_bundle()


def test_guard_detects_a_claim():
    assert CLAIM.search("p.a., nach TER, vor Gebühren")
    assert CLAIM.search("Erwartete Rendite nach Produktkosten (TER)")
    assert not CLAIM.search("vor Produktkosten (TER), keine Produktauswahl gebunden")
