"""H-292 BT-11 (RETURN-SCHEMA-001): SQLite-Startschema lehnte Sub-Asset-Renditen ab.

Befund: init_db legte ``uq_acr_year_class (year, asset_class)`` an; jede
Sub-Asset-Zeile eines Jahres mit Top-Level-Zeile scheiterte (IntegrityError).
Fix: NULL-sicherer Schluessel ``(year, asset_class, COALESCE(sub_asset_class,''))``
in Modell, SQLite-Startpfad (Migration bestehender DBs ohne Datenverlust,
Duplikate werden inventarisiert statt still bereinigt) und Alembic.
"""
from __future__ import annotations

import sys
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import database  # noqa: E402

_LEGACY_TABLE = (
    "CREATE TABLE asset_class_annual_returns (id TEXT PRIMARY KEY, year INTEGER NOT NULL, "
    "asset_class TEXT NOT NULL, return_bps INTEGER NOT NULL, source TEXT, created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, sub_asset_class TEXT)"
)


def _insert(conn, rid, year, ac, bps, sub=None):
    conn.execute(text(
        "INSERT INTO asset_class_annual_returns (id, year, asset_class, sub_asset_class, return_bps, "
        "source, created_at, updated_at) VALUES (:id, :y, :ac, :sub, :bps, 'x', 't', 't')"),
        {"id": rid, "y": year, "ac": ac, "sub": sub, "bps": bps})


def _indexes(engine):
    with engine.begin() as c:
        return set(c.execute(text("SELECT name FROM sqlite_master WHERE type='index' "
                                  "AND tbl_name='asset_class_annual_returns'")).scalars())


@pytest.fixture()
def legacy_engine(tmp_path):
    """Bestands-Desktop-DB: alter 2-Spalten-Index, Top-Level-Daten."""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as c:
        c.execute(text(_LEGACY_TABLE))
        c.execute(text("CREATE UNIQUE INDEX uq_acr_year_class ON asset_class_annual_returns(year, asset_class)"))
        _insert(c, "a", 2020, "Aktien", 1250)
        _insert(c, "b", 2020, "Obligationen", 100)
    yield engine
    engine.dispose()


def test_existing_db_is_migrated_without_data_loss(legacy_engine):
    with legacy_engine.begin() as c:
        before = c.execute(text("SELECT id, year, asset_class, return_bps FROM asset_class_annual_returns "
                                "ORDER BY id")).all()
    database.ensure_snapshot_tables(legacy_engine)
    database.ensure_snapshot_tables(legacy_engine)  # idempotent
    assert _indexes(legacy_engine) >= {"uq_acr_year_class_sub"}
    assert "uq_acr_year_class" not in _indexes(legacy_engine)
    with legacy_engine.begin() as c:
        after = c.execute(text("SELECT id, year, asset_class, return_bps FROM asset_class_annual_returns "
                               "ORDER BY id")).all()
        _insert(c, "s", 2020, "Aktien", 380, sub="Aktien_CH_Large")  # jetzt zulaessig
    assert after == before
    # Schluessel bleibt wirksam: zweite Top-Level-Zeile bzw. zweites gleiches Sub-Asset
    for rid, sub in (("dup-top", None), ("dup-sub", "Aktien_CH_Large")):
        with pytest.raises(IntegrityError):
            with legacy_engine.begin() as c:
                _insert(c, rid, 2020, "Aktien", 1, sub=sub)


def test_duplicates_are_inventoried_not_silently_removed(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dups.db'}")
    with engine.begin() as c:
        c.execute(text(_LEGACY_TABLE))  # ohne alten Index -> Duplikate moeglich
        _insert(c, "d1", 2019, "Aktien", 100)
        _insert(c, "d2", 2019, "Aktien", 200)
    with pytest.raises(database.AnnualReturnKeyDuplicates, match="2019"):
        database.ensure_snapshot_tables(engine)
    with engine.begin() as c:
        ids = c.execute(text("SELECT id FROM asset_class_annual_returns ORDER BY id")).scalars().all()
    assert ids == ["d1", "d2"]
    assert "uq_acr_year_class_sub" not in _indexes(engine)
    engine.dispose()


def test_fresh_init_db_has_only_the_null_safe_key(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    database.init_db(engine)
    idx = _indexes(engine)
    engine.dispose()
    assert "uq_acr_year_class_sub" in idx
    assert "uq_acr_year_class" not in idx


def _alembic_cfg(url, buffer=None):
    from alembic.config import Config as AlembicConfig

    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"), output_buffer=buffer)
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def test_alembic_head_creates_the_key(tmp_path):
    from alembic import command

    url = f"sqlite:///{tmp_path / 'alembic.db'}"
    command.upgrade(_alembic_cfg(url), "head")
    engine = create_engine(url)
    assert "uq_acr_year_class_sub" in _indexes(engine)
    with engine.begin() as c:
        _insert(c, "t", 2020, "Aktien", 1)
        _insert(c, "s", 2020, "Aktien", 2, sub="Aktien_CH_Large")
    with pytest.raises(IntegrityError):
        with engine.begin() as c:
            _insert(c, "t2", 2020, "Aktien", 3)
    engine.dispose()


def test_alembic_emits_postgres_ddl_for_the_key():
    from alembic import command

    out = StringIO()
    command.upgrade(_alembic_cfg("postgresql://migration-test:unused@localhost/unused", out), "head", sql=True)
    ddl = out.getvalue().lower()
    assert "create unique index uq_acr_year_class_sub on asset_class_annual_returns " \
           "(year, asset_class, coalesce(sub_asset_class, ''))" in ddl


def test_alembic_refuses_duplicates_without_deleting(tmp_path):
    from alembic import command

    url = f"sqlite:///{tmp_path / 'alembic_dups.db'}"
    command.upgrade(_alembic_cfg(url), "b7e2c4a9d1f6")
    engine = create_engine(url)
    with engine.begin() as c:
        _insert(c, "d1", 2019, "Aktien", 100)
        _insert(c, "d2", 2019, "Aktien", 200)
    with pytest.raises(RuntimeError, match="doppelte Zeilen"):
        command.upgrade(_alembic_cfg(url), "head")
    with engine.begin() as c:
        ids = c.execute(text("SELECT id FROM asset_class_annual_returns ORDER BY id")).scalars().all()
    engine.dispose()
    assert ids == ["d1", "d2"]
