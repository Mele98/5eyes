"""H-316: Migration a9e4c2f7b316 (Up/Down/Up) und gleiche DDL in allen drei Quellen."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

COLUMNS = (("wealth_positions", "provider_fee_json"), ("mandates", "benchmark_fee_json"))


def _cols(path, table):
    with sqlite3.connect(path) as conn:
        return {r[1]: r for r in conn.execute(f"PRAGMA table_info({table})")}


def test_upgrade_downgrade_upgrade(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory

    from tests.h10_support import alembic_cfg

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert "a9e4c2f7b316" in {r.revision for r in script.walk_revisions()}  # H-314 W4-1 haengt dahinter
    assert script.get_heads() == ["d4b8e2c6a9f3"]  # h357c: Stress-Modellfreigabe hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b Beobachtungsstatus hinter D1-12 hinter H-328 hinter H-316
    assert script.get_revision("a9e4c2f7b316").down_revision == "e3c7a9d2f5b1"
    path = tmp_path / "h316.db"
    cfg = alembic_cfg(f"sqlite:///{path}")
    command.upgrade(cfg, "head")
    for table, column in COLUMNS:
        row = _cols(path, table)[column]
        assert row[2].upper() == "TEXT" and row[3] == 0 and row[4] is None  # NULL, kein Default
    command.downgrade(cfg, "e3c7a9d2f5b1")
    for table, column in COLUMNS:
        assert column not in _cols(path, table)
    command.upgrade(cfg, "head")
    for table, column in COLUMNS:
        assert column in _cols(path, table)


def test_runtime_patch_schema_sql_and_models_agree():
    import database
    from models.mandates import Mandate
    from models.wealth import WealthPosition

    source = Path(database.__file__).read_text(encoding="utf-8")
    schema = (BACKEND / "ares_schema.sql").read_text(encoding="utf-8")
    for table, column in COLUMNS:
        assert f"('{column}', 'TEXT')" in source
        assert f"    {column}" in schema
    assert "provider_fee_json" in WealthPosition.__table__.columns
    assert "benchmark_fee_json" in Mandate.__table__.columns
