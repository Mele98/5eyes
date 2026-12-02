"""H-215: Funde des Funktions-Sweeps (jede Seite, jede Admin-Sektion, je Rolle).

1. Das Banner "Datenuebermittlung" fragt bei jeder Anmeldung GET
   /privacy/egress-status ab. Portfolio Management (und Nur-Lesen/Compliance)
   erhielten 403 -- zwei Serverfehler je Anmeldung, Banner fehlte. Der Inhalt ist
   Firmen-Governance ohne Kundendaten; jetzt fuer alles Firmenpersonal lesbar.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_audit_2026_11_fondsuniversum_fixes as fu  # noqa: E402

session_factory = fu.session_factory  # fixture re-export
client = fu.client  # fixture re-export
TENANT = "tenant-sweep"


@pytest.mark.parametrize("role", ["admin", "advisor", "portfolio_management", "readonly", "compliance_reviewer"])
def test_egress_status_is_readable_for_all_firm_staff(session_factory, client, role):
    fu.h._seed_mandate(session_factory, suffix="sweep", tenant_id=TENANT)
    fu._as(f"{role}-sweep", role, TENANT)
    r = client.get("/privacy/egress-status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "approved" in body
    assert body["is_admin"] is (role == "admin")


def test_admin_open_does_not_dump_update_diagnostics():
    """2. Beim Oeffnen der Administration schrieb adminUpdateStatus() jedes Mal
    sechs Diagnosezeilen in das Ergebnisfeld unten. Jetzt nur noch Zustand
    und Uebersicht; die Zeilen erscheinen allein ueber den Details-Knopf."""
    import re

    html = (BACKEND_ROOT.parent / "ares-desktop" / "frontend" / "ares.html").read_text(encoding="utf-8")
    opener = html[html.index("async function openAdminModal()"):]
    opener = opener[:opener.index("\n}\n")]
    assert "adminUpdateStatus(true)" in opener and "adminUpdateStatus()" not in opener
    body = html[html.index("async function adminUpdateStatus(quiet)"):]
    body = body[:body.index("\n}\n")]
    assert body.index("if (quiet) return;") < body.index("showAdminResult(lines.join")
    assert re.search(r'onclick="adminUpdateStatus\(\)"[^>]*>Details<', html)
