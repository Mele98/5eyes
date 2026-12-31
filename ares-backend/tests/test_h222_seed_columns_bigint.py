"""H-222: Optimierungs-Seeds sind 64-Bit-Werte; jede Seed-Spalte ist BIGINT.

Gefunden bei der PostgreSQL-Datenuebernahme der Testumgebung: ``seed`` und
``validation_seed`` (optimizer_runs) sowie ``optimization_seed``
(target_allocations) waren ``Integer`` -- auf PostgreSQL 32 Bit,
``NumericValueOutOfRange`` bei echten Seeds (~1.8e18). Ratsche auf der ORM-Seite
(jede kuenftige ``*seed``-Spalte muss BigInteger sein) plus Migrationsvertrag.
"""
from __future__ import annotations

import importlib
import pkgutil
import re

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import BigInteger, Integer

from tests.test_money_columns_bigint_guard import BACKEND_ROOT

SEED_NAME = re.compile(r"(^|_)seed$")


def _metadata():
    import models
    from database import Base

    for module in pkgutil.iter_modules(models.__path__):
        importlib.import_module(f"models.{module.name}")
    return Base.metadata


def test_every_orm_seed_column_is_64_bit():
    narrow = sorted(
        f"{table.name}.{column.name}"
        for table in _metadata().tables.values()
        for column in table.columns
        if SEED_NAME.search(column.name) and isinstance(column.type, Integer)
        and not isinstance(column.type, BigInteger)
    )
    assert narrow == []


def test_seed_migration_covers_the_columns_and_is_the_head():
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    # C-H225-03: Leerlauf-Spalte (a9c4e2f7b1d3) folgt direkt auf diese Revision;
    # H-226 B2: KEK-Umschlag (f1e7c3a9b5d4) folgt darauf, danach B4a (c4b8e2a6d1f9).
    assert script.get_heads() == ["d9e4b7a2c6f1"]  # R5 sqlock Trigger-Generation hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b Beobachtungsstatus hinter D1-12 Handelskalender je Jahresrendite hinter H-328 Tageskurs-Herkunft hinter H-314 W4-1 Produkt-Beta hinter W4-4 Planungsstandard Lebensdauer hinter H-316 Seitengebuehren hinter R-00d Fehlbetrags-Snapshot hinter H-297 Produktdaten-Pruefstatus hinter H-292 BT-18 Zinsreihen-Quarantaene hinter H-292 BT-11 Renditeschluessel hinter H-292 BT-12 Renditeprovenienz hinter K-26 CMA-Index je Firma hinter K-25c MWST-Status der Firma hinter K-25b exakter Wechselkurs hinter E-Mail je Firma eindeutig (H-287) hinter B2c Register hinter B8 Worker-Fencing hinter B6
    assert script.get_revision("d7a1c4e9b2f6").down_revision == "c5a8e3f2b7d4"  # H-297 Produktdaten-Pruefstatus (Integration)
    assert script.get_revision("c5a8e3f2b7d4").down_revision == "f1d6b3a8c2e5"  # H-292 BT-18
    assert script.get_revision("f1d6b3a8c2e5").down_revision == "b7e2c4a9d1f6"  # H-292 BT-11
    assert script.get_revision("b7e2c4a9d1f6").down_revision == "a8c4e1f7d2b9"  # H-292 BT-12 (Integration)
    assert script.get_revision("a8c4e1f7d2b9").down_revision == "c25e7a3d9b16"  # K-26 CMA-Index je Firma
    assert script.get_revision("c25e7a3d9b16").down_revision == "b25f1e10a9c4"  # K-25c MWST-Status der Firma
    assert script.get_revision("b25f1e10a9c4").down_revision == "a24e1f7c5b90"  # K-25b exakter Wechselkurs
    assert script.get_revision("a24e1f7c5b90").down_revision == "f4b8d2a6c9e3"  # E-Mail je Firma eindeutig (H-287)
    assert script.get_revision("f4b8d2a6c9e3").down_revision == "0160355f4282"  # SIEM-Export
    assert script.get_revision("0160355f4282").down_revision == "c8e2f6a4b9d3"
    assert script.get_revision("c8e2f6a4b9d3").down_revision == "a5c3e9b7d1f8"
    assert script.get_revision("a5c3e9b7d1f8").down_revision == "e4a7c1f9b3d6"
    assert script.get_revision("e4a7c1f9b3d6").down_revision == "b2d8f4a6c1e3"
    assert script.get_revision("b2d8f4a6c1e3").down_revision == "b7e3d9f1c5a2"
    assert script.get_revision("b7e3d9f1c5a2").down_revision == "d5e1b9c3a7f4"
    assert script.get_revision("d5e1b9c3a7f4").down_revision == "a3f9c1e7b5d2"
    assert script.get_revision("a3f9c1e7b5d2").down_revision == "e6d2a8c4f1b7"
    assert script.get_revision("e6d2a8c4f1b7").down_revision == "c4b8e2a6d1f9"
    assert script.get_revision("c4b8e2a6d1f9").down_revision == "f1e7c3a9b5d4"
    assert script.get_revision("f1e7c3a9b5d4").down_revision == "a9c4e2f7b1d3"
    assert script.get_revision("a9c4e2f7b1d3").down_revision == "b5e2c9d4a7f1"
    module = script.get_revision("b5e2c9d4a7f1").module
    assert set(module.SEED_COLUMNS) == {
        ("optimizer_runs", "seed"), ("optimizer_runs", "validation_seed"), ("target_allocations", "optimization_seed"),
    }


def test_python_seed_values_exceed_32_bit():
    """Begruendung des Befunds: echte Seeds liegen oberhalb von 2^31."""
    assert 1_809_070_102_909_003_391 > 2**31 - 1
