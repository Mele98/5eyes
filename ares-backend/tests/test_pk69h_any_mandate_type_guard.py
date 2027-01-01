"""pk69h (A1182e P2-3): Waechter -- kein Produktaufruf der Nachweisregel
(``core.client_signature_proof``) zaehlt typunabhaengig (``ANY_MANDATE_TYPE``),
ausser an den begruendeten Stellen der Allowlist. Gezaehlt werden der Name
(``ANY_MANDATE_TYPE``/``proof.ANY_MANDATE_TYPE``) UND der Literalwert des
Sentinels -- ein abgeschriebener String umgeht den Waechter nicht."""
from __future__ import annotations

import ast
import pathlib

from core.client_signature_proof import ANY_MANDATE_TYPE

# Begruendete typunabhaengige Aufrufer (Datei -> Anzahl Vorkommen). Jede neue
# Stelle braucht eine Begruendung im Code und einen Eintrag hier.
ANY_MANDATE_TYPE_ALLOWLIST = {
    # evidence_mandate_type_binding: Dokumenttypen ausser dem Vertrag
    # (Protokoll, Strategie usw.) tragen keinen Mandatstyp.
    "services/document_archive.py": 1,
    # strategy_agreed_for: Strategie-Dokumente tragen keinen Mandatstyp; sie
    # zaehlen nur nach dem typgebundenen contract_concluded_for desselben Mandats.
    "services/recommendation_release_gate.py": 2,
}


def _uses(source: str) -> int:
    tree = ast.parse(source)
    return sum(1 for node in ast.walk(tree)
               if (isinstance(node, ast.Name) and node.id == "ANY_MANDATE_TYPE")
               or (isinstance(node, ast.Attribute) and node.attr == "ANY_MANDATE_TYPE")
               or (isinstance(node, ast.Constant) and node.value == ANY_MANDATE_TYPE))


def test_guard_counts_name_attribute_and_literal():
    assert _uses("f(mandate_type=ANY_MANDATE_TYPE)") == 1
    assert _uses("f(mandate_type=proof.ANY_MANDATE_TYPE)") == 1
    assert _uses("f(mandate_type=%r)" % ANY_MANDATE_TYPE) == 1
    assert _uses("from core.client_signature_proof import ANY_MANDATE_TYPE\n# ANY_MANDATE_TYPE") == 0


def test_no_product_caller_counts_independent_of_the_mandate_type():
    backend = pathlib.Path(__file__).resolve().parents[1]
    found = {}
    for path in backend.rglob("*.py"):
        rel = path.relative_to(backend).as_posix()
        if rel.startswith(("tests/", "alembic/", ".venv", "venv/")) or "/site-packages/" in rel \
                or rel == "core/client_signature_proof.py":
            continue
        n = _uses(path.read_text(encoding="utf-8-sig", errors="replace"))
        if n:
            found[rel] = n
    assert found == ANY_MANDATE_TYPE_ALLOWLIST
