"""H-214 (H-212 §3 Lauf N): Negativpfad im Packaging-Smoke der gepackten EXE.

``run_negative_path_smoke`` laeuft im Windows-CI-Job gegen das tatsaechlich
gebaute Artefakt (nach ``run_strategy_smoke``). Hier wird der Pruefer selbst
gegen einen simulierten Server belegt: der erwartete Sperrzustand besteht,
jede Abweichung (Musterkatalog, ungesperrter Lauf, Kunden-PDF ohne rechtliche
Angaben, Bereitschaft nicht typisiert) ist rot.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("packaging_smoke_h214", ROOT / "scripts" / "packaging_smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

LOCKED = {
    ("GET", "/products"): (200, b"[]"),
    ("GET", "/product-universe/readiness?jurisdiction=CH"): (200, json.dumps({
        "state": "PRODUCT_UNIVERSE_NOT_CONFIGURED", "pool_products": 0}).encode()),
    ("POST", "/mandates/m/recommendations/generate"): (409, b'{"detail":{"reason_code":"REFERENCE_DATA_PACKAGE_MISSING"}}'),
    ("GET", "/mandates/m/recommendations"): (200, b"[]"),
    ("GET", "/mandates/m/recommendations/current/payload"): (409, b'{"detail":"Keine aktuelle Soll-Allokation gefunden."}'),
    ("GET", "/mandates/m/reports/kundeninformation.pdf"): (409, b'{"detail":{"reason_code":"CLIENT_INFORMATION_TENANT_DATA_MISSING"}}'),
}


def _server(overrides=None):
    answers = {**LOCKED, **(overrides or {})}

    def call(method, path, body=None, token=None):
        status, payload = answers[(method, path)]
        return status, {}, payload
    return call


def test_locked_fresh_installation_passes():
    smoke.run_negative_path_smoke(_server(), "t", "c", "m")


@pytest.mark.parametrize("override,needle", [
    ({("GET", "/products"): (200, b'[{"id":"muster"}]')}, "Musterkatalog"),
    ({("GET", "/product-universe/readiness?jurisdiction=CH"): (200, b'{"state":"READY","pool_products":3}')}, "Bereitschaft"),
    ({("POST", "/mandates/m/recommendations/generate"): (200, b"{}")}, "Empfehlungslauf"),
    ({("GET", "/mandates/m/recommendations/current/payload"): (200, b"{}")}, "Empfehlungslauf"),
    ({("GET", "/mandates/m/reports/kundeninformation.pdf"): (200, b"%PDF-1.4")}, "Kundeninformation"),
    # H-215 C-H215-960-02: Textfragmente zaehlen nie, nur detail.reason_code
    ({("POST", "/mandates/m/recommendations/generate"): (409, b'{"detail":"Soll-Allokation fehlt"}')}, "Empfehlungslauf"),
    ({("POST", "/mandates/m/recommendations/generate"): (409, b'{"detail":"REFERENCE_DATA_PACKAGE_MISSING"}')}, "Empfehlungslauf"),
    ({("POST", "/mandates/m/recommendations/generate"): (409, b'{"detail":{"reason_code":"ANDERER_CODE"}}')}, "Empfehlungslauf"),
    ({("GET", "/mandates/m/recommendations"): (200, b'[{"id":"r1"}]')}, "Empfehlungslauf"),
    ({("GET", "/mandates/m/reports/kundeninformation.pdf"): (409, b'{"detail":"CLIENT_INFORMATION_TENANT_DATA_MISSING"}')}, "Kundeninformation"),
])
def test_every_deviation_is_red(override, needle):
    with pytest.raises(smoke.SmokeError, match=needle):
        smoke.run_negative_path_smoke(_server(override), "t", "c", "m")


def test_strategy_smoke_runs_the_negative_path():
    import inspect

    assert "run_negative_path_smoke(call, token, client_id, mandate_id)" in inspect.getsource(smoke.run_strategy_smoke)
