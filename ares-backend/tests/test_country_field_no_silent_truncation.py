"""H-282 §8 P2: «Schweiz» wurde als SC (Seychellen) gespeichert.

Die Felder Domizil (Produkt) und Land (KYC-Wiedervorlage) hatten
``maxlength="2"``: der Browser kuerzte «Schweiz» auf «Sc», das Frontend machte
daraus «SC» -- ein gueltiger ISO-Code, also ohne Fehlermeldung gespeichert.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _country(values: list[str]) -> list[dict]:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = (FRONT / "product-master-data.js").read_text(encoding="utf-8")
    start = src.index("var ARES_COUNTRY_NAMES")
    script = src[start:] + "\nprocess.stdout.write(JSON.stringify(" + json.dumps(values) + ".map(aresCountryCode)));"
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_country_names_and_codes_resolve_correctly():
    got = _country(["Schweiz", "schweiz ", "Suisse", "ch", "IE", "Österreich", "Luxemburg", "Vereinigtes Königreich", ""])
    assert [g.get("code") for g in got] == ["CH", "CH", "CH", "CH", "IE", "AT", "LU", "GB", ""]


def test_unknown_country_is_an_error_not_a_truncated_code():
    got = _country(["Schwyz", "Seychellen-Inseln", "C H"])
    assert all("error" in g and "code" not in g for g in got), got


def test_country_inputs_are_no_longer_cut_to_two_characters():
    for name, field in (("product-master-data.js", "pf-domicile"), ("kyc-review-policy.js", "krp-jurisdiction")):
        src = (FRONT / name).read_text(encoding="utf-8")
        tag = re.search(r'id="' + field + r'"[^>]*>', src).group(0)
        assert 'maxlength="2"' not in tag, (name, tag)
        assert "aresCountryCode(" in src, name
