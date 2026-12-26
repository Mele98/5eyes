"""H-215: typisierte Ablehnungen behalten ihren Reason-Code auf jedem Router-Pfad.

Lauf N der gepackten EXE (H-214) fand: ``POST /recommendations/generate``
lehnte ohne Referenzpaket nur mit Freitext ab, weil der Router den Fehler ohne
``from exc`` in eine HTTPException uebersetzte. Die Middleware
(``core.middleware.http_exception_with_typed_cause_handler``) typisiert nur ueber
``__cause__``. Diese Wache verbietet deshalb jedes ``raise HTTPException(...)``
in einem ``except ... as name``-Block, das den gefangenen Fehler im Inhalt
verwendet, aber ohne ``from name`` ausgeloest wird.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROUTERS = Path(__file__).resolve().parents[1] / "routers"


def _causeless_refusals(source: str) -> list[int]:
    hits = []
    for handler in ast.walk(ast.parse(source)):
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        for node in ast.walk(handler):
            if not (isinstance(node, ast.Raise) and node.cause is None and isinstance(node.exc, ast.Call)):
                continue
            func = node.exc.func
            if getattr(func, "id", getattr(func, "attr", None)) != "HTTPException":
                continue
            if any(isinstance(n, ast.Name) and n.id == handler.name for n in ast.walk(node.exc)):
                hits.append(node.lineno)
    return hits


def test_no_router_drops_the_cause_of_a_refusal():
    offenders = [f"{path.name}:{line}" for path in sorted(ROUTERS.glob("*.py"))
                 for line in _causeless_refusals(path.read_text(encoding="utf-8"))]
    assert offenders == [], ("raise HTTPException(...) ohne 'from <exc>' verliert den Reason-Code: "
                             + ", ".join(offenders))


def test_guard_detects_the_pattern():
    bad = "try:\n    f()\nexcept ValueError as exc:\n    raise HTTPException(status_code=409, detail=str(exc))\n"
    good = bad.rstrip("\n") + " from exc\n"
    unrelated = "try:\n    f()\nexcept ValueError as exc:\n    raise HTTPException(status_code=409, detail='x')\n"
    assert _causeless_refusals(bad) == [4]
    assert _causeless_refusals(good) == []
    assert _causeless_refusals(unrelated) == []
