"""H-212 Betriebsauflage zu #955: rein lesender Preflight vor dem PostgreSQL-Upgrade.

``scripts/preflight_reference_packages.py`` listet VOR dem Upgrade auf
``e5f1a3c7d9b2`` jede Referenzpaket-Zeile, die die Zustandsregel verletzt
(Zeilen-ID, Paket, Version, Status), schreibt nie und korrigiert nichts.
Nur PostgreSQL: dort prueft der CHECK den Bestand; unter SQLite wirkt die Regel
als Trigger nur auf neue Schreibvorgaenge (kein Upgrade-Abbruch moeglich).

Hier (ohne Datenbank): die Regel ist textgleich mit dem Schema, das Skript
enthaelt keine Schreibanweisung und verlangt eine PostgreSQL-URL. Das Verhalten
gegen echtes PostgreSQL (Zeile wird gemeldet, Upgrade bleibt fail-closed, nach
Bereinigung laeuft es) prueft ``test_postgres_h208_reference_packages_live.py``
im CI-Job "Postgres RLS Adversarial Tests".
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND_ROOT / "scripts" / "preflight_reference_packages.py"


def _preflight():
    spec = importlib.util.spec_from_file_location("preflight_reference_packages", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rule_is_identical_to_the_schema_rule():
    from database import REFERENCE_PACKAGE_STATE_CHECK

    assert _preflight().state_check_sql() == REFERENCE_PACKAGE_STATE_CHECK


def test_report_lists_rows_by_id_and_exit_codes(capsys):
    preflight = _preflight()
    assert preflight.report(None) == 3
    assert preflight.report([]) == 0
    assert preflight.report([("alt-1", "alt-1", 1, "DRAFT")]) == 2
    out = capsys.readouterr().out
    assert "alt-1\talt-1\t1\tDRAFT" in out and "REFERENZPAKETE_UPGRADE_PREFLIGHT.md" in out


def test_postgres_url_is_required():
    with pytest.raises(SystemExit):
        _preflight().main([])


def test_preflight_never_contains_a_write_statement():
    source = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    body = code[code.index("def violation_query"):]
    for keyword in ("UPDATE ", "DELETE ", "INSERT ", "ALTER ", "DROP ", ".commit("):
        assert keyword not in body, keyword
    assert "SET TRANSACTION READ ONLY" in body and "rollback()" in body
