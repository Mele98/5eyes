"""pk69h (A1182e P2-3) / pk69i (A1182f P3-15): Waechter -- kein Produktaufruf der
Nachweisregel (``core.client_signature_proof``) zaehlt typunabhaengig
(``ANY_MANDATE_TYPE``), ausser an den begruendeten Stellen der Allowlist.

pk69i schliesst die Umgehungen aus dem Bericht A1182f:
* Der Sentinel ist ein Klassenobjekt (Identitaet): ein zusammengesetzter oder
  abgeschriebener String (``"*ANY_" + "MANDATE_TYPE*"``) ist kein Sentinel
  (Laufzeitbeleg unten) -- und der Waechter meldet ihn trotzdem.
* ``getattr(proof, "ANY_MANDATE_TYPE")`` zaehlt (Namens-String).
* ``mandate_type_of=`` ist in Produktcode nur ``None`` (mit der Allowlist) oder
  die Weitergabe des gleichnamigen Parameters; eine eigene Lesefunktion (z. B.
  ``lambda c, t: mt``) ist rot. Die eine Lesefunktion liefert
  ``core.customer_terms.evidence_mandate_type_binding``.
* Die Allowlist ist an Datei, Funktion und den SHA-256 der Anweisung gebunden
  (Lehre H-351), nicht an eine Anzahl je Datei."""
from __future__ import annotations

import ast
import hashlib
import pathlib

from core.client_signature_proof import ANY_MANDATE_TYPE

BACKEND = pathlib.Path(__file__).resolve().parents[1]

# Begruendete typunabhaengige Stellen: (Datei, Funktion, SHA-256 der Anweisung).
ANY_MANDATE_TYPE_ALLOWLIST = {
    # evidence_mandate_type_binding: Dokumenttypen ausser dem Vertrag
    # (Protokoll, Strategie usw.) tragen keinen Mandatstyp.
    ("services/document_archive.py", "evidence_mandate_type_binding"),
    ("services/recommendation_release_gate.py", "_evidence_binding"),
    # strategy_agreed_for: Strategie-Dokumente tragen keinen Mandatstyp; sie
    # zaehlen nur nach dem typgebundenen contract_concluded_for desselben Mandats.
    ("services/recommendation_release_gate.py", "strategy_agreed_for"),
}
ALLOWLIST_STATEMENT_SHA256 = {
    ("services/document_archive.py", "evidence_mandate_type_binding"):
        "531dcde9e96b290b81a106480225031e789d25e1cf1c803a5b917ed94574b9cc",
    ("services/recommendation_release_gate.py", "_evidence_binding"):
        "982de3913f992e9e8fa1d595537f8b7de4cabcafd18403918bce5f4ddb5e3434",
    ("services/recommendation_release_gate.py", "strategy_agreed_for"):
        "1508d9f1bfd1af8d525e2a7ab2b6953ca098aeb5a318430de48ceb10602f3b8c",
}
_SENTINEL_FRAGMENTS = ("ANY_MANDATE", "MANDATE_TYPE*", "*ANY_")


def _is_sentinel_reference(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "ANY_MANDATE_TYPE":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "ANY_MANDATE_TYPE":
        return True
    # Namens-String (getattr, vars()[...]) und Bruchstuecke eines Sentinel-Texts.
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and any(
        fragment in node.value for fragment in _SENTINEL_FRAGMENTS)


def _statement_sha(source: str, stmt: ast.stmt) -> str:
    text = ast.get_source_segment(source, stmt) or ""
    normalized = " ".join(text.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _uses(source: str) -> list[tuple[str, str]]:
    """(Funktion, SHA-256 der Anweisung) je Sentinel-Referenz ausserhalb von Docstrings."""
    tree = ast.parse(source)
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, func: str, stmt: ast.stmt | None) -> None:
        for child in ast.iter_child_nodes(node):
            child_func = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            child_stmt = child if isinstance(child, ast.stmt) else stmt
            if id(child) in docstrings:
                continue
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                continue  # der Import allein zaehlt nicht
            if _is_sentinel_reference(child):
                found.append((func, _statement_sha(source, child_stmt) if child_stmt else ""))
            visit(child, child_func, child_stmt)

    visit(tree, "<module>", None)
    return found


def _foreign_type_readers(source: str) -> list[str]:
    """``mandate_type_of=`` mit einem anderen Wert als None bzw. der Weitergabe
    des gleichnamigen Parameters der (naechsten) umgebenden Funktion."""
    tree = ast.parse(source)
    bad: list[str] = []

    def visit(node: ast.AST, params: frozenset) -> None:
        for child in ast.iter_child_nodes(node):
            child_params = params
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                child_params = frozenset(a.arg for a in child.args.args + child.args.kwonlyargs)
            if isinstance(child, ast.Call):
                for kw in child.keywords:
                    if kw.arg != "mandate_type_of":
                        continue
                    value = kw.value
                    if isinstance(value, ast.Constant) and value.value is None:
                        continue
                    if isinstance(value, ast.Name) and value.id == "mandate_type_of" and "mandate_type_of" in params:
                        continue
                    bad.append(ast.unparse(child)[:160])
            visit(child, child_params)

    visit(tree, frozenset())
    return sorted(set(bad))


def _product_files():
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith(("tests/", "alembic/", ".venv", "venv/", "scripts/")) or "/site-packages/" in rel \
                or rel == "core/client_signature_proof.py":
            continue
        yield rel, path.read_text(encoding="utf-8-sig", errors="replace")


def test_guard_counts_name_attribute_literal_getattr_and_fragments():
    assert len(_uses("f(mandate_type=ANY_MANDATE_TYPE)")) == 1
    assert len(_uses("f(mandate_type=proof.ANY_MANDATE_TYPE)")) == 1
    assert len(_uses("f(mandate_type=getattr(proof, 'ANY_MANDATE_TYPE'))")) == 1
    assert len(_uses("f(mandate_type='*ANY_' + 'MANDATE_TYPE*')")) == 2
    assert len(_uses("f(mandate_type='*ANY_MANDATE_TYPE*')")) == 1
    assert _uses("from core.client_signature_proof import ANY_MANDATE_TYPE\n# ANY_MANDATE_TYPE") == []
    assert _uses('def f():\n    """Nutzt ANY_MANDATE_TYPE nicht."""\n    return 1') == []


def test_guard_rejects_an_own_mandate_type_reader():
    assert _foreign_type_readers("f(rows, m, t, mandate_type=mt, mandate_type_of=lambda c, t: mt)")
    assert _foreign_type_readers("f(rows, m, t, mandate_type=mt, mandate_type_of=my_reader)")
    assert not _foreign_type_readers("f(rows, m, t, mandate_type=ANY, mandate_type_of=None)")
    assert not _foreign_type_readers(
        "def g(*, mandate_type, mandate_type_of):\n    f(mandate_type=mandate_type, mandate_type_of=mandate_type_of)")
    assert _foreign_type_readers(
        "def g(*, mandate_type):\n    mandate_type_of = 1\n    f(mandate_type=mandate_type, mandate_type_of=mandate_type_of)")


def test_a_composed_or_copied_sentinel_string_is_no_sentinel():
    """Laufzeit: nur das Klassenobjekt zaehlt typunabhaengig; ein String ist ein
    Mandatstyp und verlangt die Typbindung (fail-closed)."""
    import pytest

    import core.client_signature_proof as proof

    assert proof.ANY_MANDATE_TYPE is ANY_MANDATE_TYPE and not isinstance(ANY_MANDATE_TYPE, str)
    forged = "*ANY_" + "MANDATE_TYPE*"
    proof._check_binding(ANY_MANDATE_TYPE, None)
    with pytest.raises(ValueError):
        proof._check_binding(forged, None)
    row = {"content_json": "{}", "title": "Beratungsvertrag"}
    assert proof._type_bound(row, ANY_MANDATE_TYPE, None) is True
    assert proof._type_bound(row, forged, lambda c, t: None) is False


def test_no_product_caller_counts_independent_of_the_mandate_type():
    found: dict[tuple[str, str], list[str]] = {}
    for rel, source in _product_files():
        for func, sha in _uses(source):
            found.setdefault((rel, func), []).append(sha)
    assert set(found) == ANY_MANDATE_TYPE_ALLOWLIST, sorted(found)
    # Position und Inhalt: genau eine Anweisung je Stelle, mit dem gepinnten Hash.
    for key, shas in found.items():
        assert len(set(shas)) == 1, (key, shas)
        assert shas[0] == ALLOWLIST_STATEMENT_SHA256[key], (key, shas[0])


def test_no_product_caller_brings_its_own_mandate_type_reader():
    bad = {rel: hits for rel, source in _product_files()
           if rel != "core/customer_terms.py" and (hits := _foreign_type_readers(source))}
    assert bad == {}
