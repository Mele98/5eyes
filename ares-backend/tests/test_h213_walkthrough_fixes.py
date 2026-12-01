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
    assert "parsed.detail.message||JSON.stringify(parsed.detail)" in body
