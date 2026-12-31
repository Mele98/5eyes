"""H-314 W4-1: Migration b4d8e2f6a1c3 (Up/Down/Up) und gleiche Spalten in Laufzeitpatch und Modell."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

COLUMNS = (("equity_beta_x100", "INTEGER"), ("beta_source", "VARCHAR"), ("beta_as_of", "VARCHAR"))


def _cols(path):
    with sqlite3.connect(path) as conn:
        return {r[1]: r for r in conn.execute("PRAGMA table_info(products)")}


def test_upgrade_downgrade_upgrade(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory

    from tests.h10_support import alembic_cfg

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    # int4c: Kopf ist D1-12 (#1178/#1179, d3b9f6a1c8e7) hinter H-328 (#1177,
    # c4d8e2a6f9b1), dieses direkt hinter W4-1.
    assert script.get_heads() == ["d9e4b7a2c6f1"]  # R5 sqlock Trigger-Generation hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b hinter D1-12
    assert script.get_revision("d3b9f6a1c8e7").down_revision == "c4d8e2a6f9b1"
    assert script.get_revision("c4d8e2a6f9b1").down_revision == "b4d8e2f6a1c3"
    # int4b: W4-1 haengt hinter W4-4 (#1173, b7d4e2a9c615), im PR an a9e4c2f7b316.
    assert script.get_revision("b4d8e2f6a1c3").down_revision == "b7d4e2a9c615"
    path = tmp_path / "w41.db"
    cfg = alembic_cfg(f"sqlite:///{path}")
    command.upgrade(cfg, "head")
    for column, sql_type in COLUMNS:
        row = _cols(path)[column]
        assert row[2].upper() == sql_type and row[3] == 0 and row[4] is None  # NULL = nicht erfasst, kein Default
    command.downgrade(cfg, "b7d4e2a9c615")
    assert not {c for c, _t in COLUMNS} & set(_cols(path))
    import sqlite3  # int4b: der Schritt zurueck nimmt nur W4-1 weg, W4-4 bleibt
    with sqlite3.connect(path) as conn:
        assert "longevity_planning_quantile_bps" in {r[1] for r in conn.execute("PRAGMA table_info(tenants)")}
    command.upgrade(cfg, "head")
    assert {c for c, _t in COLUMNS} <= set(_cols(path))


def test_runtime_patch_and_model_agree():
    import database
    from models.review import Product

    source = Path(database.__file__).read_text(encoding="utf-8")
    for column, sql_type in (("equity_beta_x100", "INTEGER"), ("beta_source", "TEXT"), ("beta_as_of", "TEXT")):
        assert f"('{column}', '{sql_type}')" in source
        assert column in Product.__table__.columns
