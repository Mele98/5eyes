"""H-206 S1/S3: Admin-Masken «Gebührenvereinbarung» und «IC-Freigabe».

Statische Vertraege (ohne Browser): die sechs Eingabefelder stehen im
Monolithen, die Logik im eigenen Modul ``admin-house-policy.js``; keine
vorbelegten Gebuehrenwerte, kein nativer Dialog, kein Dateipfad, und das
Modul spricht genau die Server-Endpunkte an, die die Regeln durchsetzen.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
from tests.monolith_source import read_monolith_bundle  # noqa: E402

HTML = read_monolith_bundle()
MODULE = (ROOT / "frontend" / "admin-house-policy.js").read_text(encoding="utf-8")
FEE_IDS = (
    "fee-default-advisory-bps", "fee-management-bps", "fee-custody-bps",
    "fee-platform-bps", "fee-onboarding-bps", "fee-entry-bps",
)


def test_fee_inputs_live_in_the_monolith_without_any_preset_value():
    for fee_id in FEE_IDS:
        match = re.search(r'<input[^>]*id="' + fee_id + r'"[^>]*>', HTML)
        assert match, fee_id
        tag = match.group(0)
        assert 'type="number"' in tag and 'min="0"' in tag and 'max="10000"' in tag and 'step="1"' in tag
        assert "value=" not in tag and "placeholder=" not in tag  # nie vorbelegt, kein Beispielsatz
        assert f"'{fee_id}'" in MODULE
    assert "Gebührenvereinbarung" in HTML


def test_module_is_included_and_packaged():
    assert '<script src="./admin-house-policy.js"></script>' in HTML
    files = json.loads((ROOT / "package.json").read_text("utf-8"))["build"]["files"]
    assert "frontend/admin-house-policy.js" in files


def test_navigation_and_panels_exist():
    for sec in ("sec-fees", "sec-refpkg"):
        assert f'id="{sec}"' in HTML
        assert f"adminShowSection('{sec}')" in HTML
        assert f"'{sec}'" in MODULE


def test_module_uses_the_enforcing_endpoints_only():
    for path in (
        "/admin/optimizer-policies?include_historic=true",
        "/admin/optimizer-policies/' + encodeURIComponent(state.target.id)",
        "/activate",
        "/admin/reference-packages/import",
        "/admin/reference-packages/template",
        "'/submit'",
        "'/approve'",
    ):
        assert path in MODULE, path
    assert "fee_agreement: read.body" in MODULE  # typisiertes Objekt statt fee_model_json-String
    assert "seen_sha256: p.content_sha256" in MODULE  # Freigabe nennt den gesehenen Pruefwert


def test_module_has_no_native_dialogs_paths_or_preset_fees():
    for forbidden in ("window.confirm", "window.prompt", "alert(", "prompt(", "localStorage", "sessionStorage"):
        assert forbidden not in MODULE, forbidden
    assert "readAsText" in MODULE and 'type="file"' in MODULE  # Dateiauswahl, kein Pfadfeld
    assert not re.search(r"_fee_bps['\"]?\s*:\s*\d", MODULE)  # keine Gebuehrenzahl im Code
    assert "Number(raw) > 10000" in MODULE and "/^\\d+$/" in MODULE


def test_template_is_labelled_as_unreviewed():
    assert "nicht vom Anlagekomitee geprüft" in MODULE
    assert "zweite" in MODULE and "Person" in MODULE
