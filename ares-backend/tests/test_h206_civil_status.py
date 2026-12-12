"""H-206 S4a: Zivilstand wird vor dem DB-Zugriff feldbezogen geprueft.

Rot vor H-206: ``ClientUpdate(civil_status=<beliebig>)`` wurde angenommen und
erst der DB-CHECK lehnte mit einem generischen Fehler ab. Jetzt: genau die
sechs Werte (und null) sind zulaessig; alles andere ist 422 mit
``CLIENT_CIVIL_STATUS_INVALID``, Feld ``civil_status`` und der Werteliste, ohne
den eingegebenen Text zurueckzugeben. Gegenprobe: der DB-CHECK bleibt.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from schemas.clients import CIVIL_STATUS_VALUES, ClientCreate, ClientUpdate
from tests.monolith_source import read_monolith_bundle

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", [*CIVIL_STATUS_VALUES, None])
def test_canonical_values_and_null_pass(value):
    assert ClientUpdate(civil_status=value).civil_status == value
    assert ClientCreate(client_number="X-1", first_name="A", last_name="B", advisor_id="u-1", civil_status=value).civil_status == value


@pytest.mark.parametrize("value", ["verwitwet", "kein-kanonischer-wert", "", " Ledig"])
def test_other_values_are_refused_field_bound_without_echo(value):
    with pytest.raises(ValidationError) as excinfo:
        ClientUpdate(civil_status=value)
    error = excinfo.value.errors()[0]
    assert error["type"] == "CLIENT_CIVIL_STATUS_INVALID"
    assert error["loc"] == ("civil_status",)
    assert "Verwitwet" in error["msg"] and "Eingetragene Partnerschaft" in error["msg"]
    if value.strip():
        assert value not in error["msg"].replace("Verwitwet", "").replace("Ledig,", "")


def test_values_match_db_check_and_classic_ui():
    schema = (BACKEND / "ares_schema.sql").read_text(encoding="utf-8-sig")
    block = re.search(r"civil_status\s+TEXT CHECK\(civil_status IN \((.*?)\)\)", schema, re.S).group(1)
    assert tuple(re.findall(r"'([^']+)'", block)) == CIVIL_STATUS_VALUES
    html = read_monolith_bundle()
    select = re.search(r'<select[^>]*id="es-civil"[^>]*>(.*?)</select>', html, re.S).group(1)
    ui_values = [v for v in re.findall(r'value="([^"]*)"', select) if v]
    assert tuple(ui_values) == CIVIL_STATUS_VALUES


def test_db_check_still_refuses_direct_sql(tmp_path):
    con = sqlite3.connect(tmp_path / "c.db")
    try:
        con.execute("CREATE TABLE c (civil_status TEXT CHECK(civil_status IN "
                    "('Ledig','Verheiratet','Eingetragene Partnerschaft','Geschieden','Verwitwet','Getrennt')))")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO c VALUES ('verwitwet')")
    finally:
        con.close()
