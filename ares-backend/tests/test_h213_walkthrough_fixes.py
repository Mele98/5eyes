"""H-213: Befunde aus dem End-to-End-Durchlauf der Testumgebung (Berater-Sicht).

1. PDF-Fehlermeldungen zeigen dem Berater die lesbare Meldung des Servers
   (``detail.message``), nicht das rohe JSON mit Reason-Code und Feldlisten.
   Gefunden beim Erstellen der Kundeninformation ohne freigegebenen
   Datenbearbeitungs-Abschnitt (CLIENT_INFORMATION_PRIVACY_MISSING).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from monolith_source import read_monolith_bundle  # noqa: E402


def test_pdf_error_prefers_the_readable_server_message():
    html = read_monolith_bundle()
    start = html.index("async function _fetchAndSavePdf(")
    body = html[start:html.index("var blob=await res.blob();", start)]
    # P2-10 (H-284): ueber den deutschen Fehlertext (user-messages.js), nie rohes JSON.
    assert "AresUserMessages.apiErrorText(res.status," in body
    assert "JSON.stringify(parsed.detail)" not in body


# 2. Kundeninformation nur als Entwurf (keine vereinbarte Dienstleistungsgebuehr):
#    die Maske nennt den Grund und den Weg, statt still keine Uebergabe-Felder zu zeigen.
def test_fee_keys_match_the_cost_statement():
    from services.cost_disclosure import _ANNUAL_FEE_KEYS
    from services.recommendation_release_gate import _ANNUAL_FEE_MODEL_KEYS

    assert set(_ANNUAL_FEE_MODEL_KEYS) == set(_ANNUAL_FEE_KEYS)


class _Db:
    def __init__(self, row):
        self.row = row

    def execute(self, *_args, **_kwargs):
        row = self.row

        class _Result:
            def first(self):
                return row
        return _Result()


def test_fee_missing_judgement_follows_run_then_policy():
    from types import SimpleNamespace

    from services.recommendation_release_gate import _client_information_fee_missing as missing

    mandate = SimpleNamespace(id="m")
    assert missing(_Db(None), mandate) is False                       # kein Lauf: kein Urteil
    assert missing(_Db(("{}", None)), mandate) is True                 # weder Lauf noch Policy
    assert missing(_Db(('{"platform_fee_bps": 10}', None)), mandate) is False
    assert missing(_Db(("", '{"default_advisory_fee_bps": 80}')), mandate) is False  # Policy
    assert missing(_Db(('{"one_time_fee_bps": 50}', '{"default_advisory_fee_bps": 80}')), mandate) is True  # Lauf gewinnt


# 3. Abschlusspflichten des Beraters auf "Portfolio" (Modul advisor-closing.js);
#    Verhalten im Browser: test_livetest_h213_advisor_closing_ui.py.
def test_advisor_closing_module_is_loaded_packaged_and_uses_only_server_endpoints():
    import json
    import re

    frontend = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
    loader = (frontend / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './advisor-closing.js';") == 1
    package = json.loads((frontend.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/advisor-closing.js" in package["build"]["files"]
    source = (frontend / "advisor-closing.js").read_text(encoding="utf-8")
    calls = set(re.findall(r"API\.(get|post|put|delete)\(", source))
    assert calls == {"get", "post"}
    assert "/contract-layer" in source and "/advice-rationale" in source and "/w033-declarations" in source
    assert "innerHTML" not in source and "localStorage" not in source
