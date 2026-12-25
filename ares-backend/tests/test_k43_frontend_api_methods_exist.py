"""K-43 (H-282 §8): jede ``API.<methode>(``-Verwendung im Frontend existiert.

``API.delete`` gab es nie (nur ``API.del``): Vermoegenszufluss liess sich nicht
loeschen und blieb in der Rechnung, der Kalenderlink liess sich nicht
widerrufen -- beides mit Fehlermeldung "API.delete is not a function".
Der Waechter liest die Methoden des ``API``-Objekts aus ``ares-main-09.js``
und jede Verwendung in allen Frontend-Skripten und ``ares.html``.
"""
from __future__ import annotations

import re
from pathlib import Path

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _api_methods() -> set[str]:
    src = (FRONT / "ares-main-09.js").read_text(encoding="utf-8")
    start = src.index("const API = {")
    end = src.index("\n};", start)
    return set(re.findall(r"^  (?:async )?([A-Za-z_]\w*)\s*\(", src[start:end], re.M))


def _uses() -> dict[str, set[str]]:
    uses: dict[str, set[str]] = {}
    for path in sorted(FRONT.glob("*.js")) + [FRONT / "ares.html"]:
        for name in re.findall(r"\bAPI\.([A-Za-z_]\w*)\s*\(", path.read_text(encoding="utf-8")):
            uses.setdefault(name, set()).add(path.name)
    return uses


def test_api_object_has_the_http_methods():
    assert {"get", "post", "put", "del", "fetch"} <= _api_methods()


def test_every_api_call_in_the_frontend_names_an_existing_method():
    methods = _api_methods()
    missing = {name: sorted(files) for name, files in _uses().items() if name not in methods}
    assert missing == {}, f"Aufrufe ohne Methode im API-Objekt: {missing}"


def test_k43_delete_calls_use_del():
    assert "/wealth-inflows/" in (FRONT / "wealth-inflows.js").read_text(encoding="utf-8")
    for name in ("wealth-inflows.js", "ares-main-03.js"):
        assert "API.delete(" not in (FRONT / name).read_text(encoding="utf-8"), name
