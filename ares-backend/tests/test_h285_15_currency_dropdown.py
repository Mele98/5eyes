"""H285-15 Nachtrag (Abnahme 17.12.2026): das Währungsfeld der Vermögensposition
bietet nur an, was der Server beim Erfassen annimmt.

Befund: ``setWealthCurrency`` (advisor-guidance.js) füllte das Feld mit JEDER
Zeile aus ``GET /fx-rates/current``. Diese Liste enthält auch die Ersatzkurse
(Quelle ``Default``) für SGD, HKD und CNY; die Neuerfassung lehnt genau diese
Währungen ab (``require_known_currency``: Rundungstabelle oder erfasster Kurs).

Geprüft wird die echte Funktion in Node (mit den echten Modulen
presentation-rounding.js und fx-rates-editor.js) gegen die echte Serverregel.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core.presentation_rounding import CURRENCY_EXPONENTS
from services.currency.fx_rates import DEFAULT_FX_RATES
from services.wealth_position_semantics import WealthPositionSemanticsError, require_known_currency

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
MODULES = ("presentation-rounding.js", "fx-rates-editor.js", "advisor-guidance.js")

HARNESS = r"""
var SEL={innerHTML:'',value:''};
var document={readyState:'complete',addEventListener:function(){},
  getElementById:function(id){return id==='maw-currency'?SEL:null;},querySelector:function(){return null;},querySelectorAll:function(){return [];}};
var window={};
function escapeHtml(s){return String(s);}
function mandateCurrency(){return BASE;}
function newRecordCurrency(){return mandateCurrency()||'CHF';}
var API={get:function(path){if(path!=='/fx-rates/current')throw new Error(path);return Promise.resolve(ROWS);}};
"""


def _offered(rows: list[dict], *, selected: str | None, base: str = "CHF") -> dict:
    """Optionen und Vorauswahl des Feldes, nachdem die Kursliste geladen ist."""
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    code = (
        f"var ROWS={json.dumps(rows)};var BASE={json.dumps(base)};" + HARNESS
        + "\n".join((FRONTEND / name).read_text(encoding="utf-8") for name in MODULES)
        + f"\nwindow.setWealthCurrency({json.dumps(selected)});"
        + "\nsetTimeout(function(){console.log(JSON.stringify({options:(SEL.innerHTML.match(/value=\"([A-Z]+)\"/g)||[])"
        + ".map(function(m){return m.slice(7,-1);}),value:SEL.value}));},20);"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
        fh.write(code)
        path = fh.name
    out = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    Path(path).unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _server_rows(recorded: dict[str, str]) -> list[dict]:
    """Form von ``GET /fx-rates/current``: Ersatzkurs je Standardwährung, überdeckt
    bzw. ergänzt um die erfassten Kurse (``recorded``: Währung -> Quelle)."""
    rows = {c: {"currency": c, "rate": r, "source": "Default"} for c, r in DEFAULT_FX_RATES.items()}
    for ccy, source in recorded.items():
        rows[ccy] = {"currency": ccy, "rate": 0.5, "source": source}
    return [rows[c] for c in sorted(rows)]


def _server_accepts(recorded: dict[str, str]) -> list[str]:
    """Die echte Serverregel je Währung der Kursliste (``require_known_currency``)."""
    engine = create_engine("sqlite://")
    accepted = []
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE fx_rates (currency TEXT, is_current INTEGER)"))
            for ccy in recorded:
                conn.execute(text("INSERT INTO fx_rates VALUES (:c, 1)"), {"c": ccy})
        with Session(bind=engine) as db:
            for row in _server_rows(recorded):
                try:
                    require_known_currency(db, row["currency"])
                except WealthPositionSemanticsError:
                    continue
                accepted.append(row["currency"])
    finally:
        engine.dispose()
    return accepted


def test_new_position_offers_no_currency_the_server_rejects():
    """Ohne erfassten Kurs: SGD, HKD und CNY stehen in der Kursliste (Ersatzkurs), aber nicht im Feld."""
    assert {"SGD", "HKD", "CNY"} <= set(DEFAULT_FX_RATES) and not {"SGD", "HKD", "CNY"} & set(CURRENCY_EXPONENTS)
    shown = _offered(_server_rows({}), selected=None)

    assert not {"SGD", "HKD", "CNY"} & set(shown["options"]), shown
    assert sorted(shown["options"]) == sorted(_server_accepts({})) == sorted(CURRENCY_EXPONENTS)
    assert shown["value"] == "CHF"  # Vorauswahl = Währung des Mandats


def test_new_position_offers_exactly_what_the_server_accepts_with_recorded_rates():
    """Erfasster Kurs (auch ausserhalb der Standardliste) -> angeboten; die übrigen Ersatzkurse nicht."""
    recorded = {"SGD": "Manual", "PLN": "ECB", "EUR": "Manual"}
    shown = _offered(_server_rows(recorded), selected=None, base="EUR")

    assert sorted(shown["options"]) == sorted(_server_accepts(recorded))
    assert {"SGD", "PLN"} <= set(shown["options"]) and not {"HKD", "CNY"} & set(shown["options"])
    assert shown["value"] == "EUR"


def test_editing_keeps_the_stored_legacy_currency_selectable_and_preselected():
    """Altbestand in HKD (ohne erfassten Kurs): beim Bearbeiten wählbar und vorausgewählt,
    SGD und CNY kommen dadurch nicht zurück."""
    shown = _offered(_server_rows({}), selected="HKD")

    assert shown["value"] == "HKD"
    assert sorted(shown["options"]) == sorted([*CURRENCY_EXPONENTS, "HKD"])


def test_frontend_rounding_table_matches_the_server_table():
    """Das Feld liest die Rundungstabelle des Frontends; sie muss der des Servers entsprechen."""
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    script = "console.log(JSON.stringify(Object.keys(require(process.argv[1]).CURRENCY_EXPONENTS)))"
    out = subprocess.run(["node", "-e", script, str(FRONTEND / "presentation-rounding.js")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    assert sorted(json.loads(out.stdout)) == sorted(CURRENCY_EXPONENTS)
