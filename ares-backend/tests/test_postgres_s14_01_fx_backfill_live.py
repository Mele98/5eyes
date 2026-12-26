"""S14-01 (Codex H-287) live auf PostgreSQL: Backfill ``fx_rates.rate_e10`` mit
BEFUELLTEN Altzeilen und das abbrechende Downgrade.

Der PG-Pflichtjob fuhr die Revision b25f1e10a9c4 bisher nur ueber leere
Tabellen. Hier: Kette bis zur Vorgaenger-Revision, Altzeilen einfuegen (inkl.
Kurs 1000 = 10^7 im Altformat, dessen exakter Wert 10^13 nicht in 32 Bit
passt), dann die Revision selbst.

Ohne ``POSTGRES_TEST_DATABASE_URL`` wird uebersprungen; in CI setzt der Job
"Postgres RLS Adversarial Tests" die Variable.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

REVISION = "b25f1e10a9c4"
LEGACY = {"USD": 8800, "JPY": 57, "GBP": 10_000_000, "SEK": 1, "EUR": 9300}
INT32_MAX = 2_147_483_647


def _qi(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _insert(conn, row_id: str, currency: str, legacy: int, e10: int | None = None, current: int = 1) -> None:
    conn.execute(text(
        "INSERT INTO fx_rates (id, currency, rate_x10000, " + ("rate_e10, " if e10 is not None else "") +
        "valid_from, is_current, source, created_at, updated_at) VALUES (:id, :ccy, :legacy, " +
        (":e10, " if e10 is not None else "") + "'2026-12-01T00:00:00Z', :cur, 'Manual', 't', 't')"
    ), {"id": row_id, "ccy": currency, "legacy": legacy, "cur": current,
        **({"e10": e10} if e10 is not None else {})})


@pytest.fixture()
def pg(request):
    pytest.importorskip("psycopg")
    from alembic import command  # noqa: PLC0415
    from alembic.config import Config as AlembicConfig  # noqa: PLC0415
    from alembic.script import ScriptDirectory  # noqa: PLC0415

    assert POSTGRES_URL is not None
    schema = f"s1401_{uuid.uuid4().hex[:12]}"
    admin_engine = create_engine(POSTGRES_URL, future=True)
    with admin_engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    separator = "&" if "?" in POSTGRES_URL else "?"
    scoped_url = f"{POSTGRES_URL}{separator}options=-csearch_path%3D{schema}"
    cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", scoped_url.replace("%", "%%"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    previous = ScriptDirectory.from_config(cfg).get_revision(REVISION).down_revision
    assert isinstance(previous, str)
    engine = create_engine(scoped_url, future=True)
    try:
        command.upgrade(cfg, previous)
        with engine.begin() as conn:
            columns = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = :s AND table_name = 'fx_rates'"), {"s": schema})}
            assert "rate_x10000" in columns and "rate_e10" not in columns
            for index, (currency, legacy) in enumerate(sorted(LEGACY.items())):
                _insert(conn, f"alt-{index}", currency, legacy)
            _insert(conn, "alt-hist", "USD", 8700, current=0)  # historische Zeile
        yield {"schema": schema, "engine": engine, "cfg": cfg, "previous": previous, "command": command}
    finally:
        engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin_engine.dispose()


def _rows(engine) -> dict[str, tuple[int, int | None]]:
    with engine.connect() as conn:
        return {r[0]: (r[1], r[2]) for r in conn.execute(text("SELECT id, rate_x10000, rate_e10 FROM fx_rates"))}


def test_backfill_of_populated_legacy_rows_is_lossless_and_64_bit(pg):
    pg["command"].upgrade(pg["cfg"], REVISION)
    with pg["engine"].connect() as conn:
        data_type = conn.execute(text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = :s AND table_name = 'fx_rates' AND column_name = 'rate_e10'"
        ), {"s": pg["schema"]}).scalar()
        by_currency = dict(conn.execute(text(
            "SELECT currency, rate_e10 FROM fx_rates WHERE is_current = 1")).fetchall())
        untouched = conn.execute(text("SELECT COUNT(*) FROM fx_rates WHERE rate_e10 IS NULL")).scalar()
    assert data_type == "bigint"
    assert by_currency == {ccy: legacy * 1_000_000 for ccy, legacy in LEGACY.items()}
    assert by_currency["GBP"] == 10 ** 13 > INT32_MAX  # CAST vor der Multiplikation
    assert _rows(pg["engine"])["alt-hist"] == (8700, 8_700_000_000) and untouched == 0

    # Nachrechnung ueber den EINEN Leser: 1 Mio. JPY x 0.0057 (Altwert) = CHF 5'700.00
    from services.currency.fx_rates import row_rate_e10  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415

    jpy = SimpleNamespace(rate_x10000=LEGACY["JPY"], rate_e10=by_currency["JPY"])
    assert row_rate_e10(jpy) == 57_000_000
    assert 1_000_000 * 100 * row_rate_e10(jpy) // 10 ** 10 == 570_000  # Rappen


def test_exact_rate_is_storable_and_blocks_the_downgrade(pg):
    command, cfg, engine = pg["command"], pg["cfg"], pg["engine"]
    command.upgrade(cfg, REVISION)
    before = _rows(engine)
    # verlustfrei rueckfuehrbar: Downgrade laeuft, Altwerte unveraendert
    command.downgrade(cfg, pg["previous"])
    with engine.connect() as conn:
        assert dict(conn.execute(text("SELECT id, rate_x10000 FROM fx_rates")).fetchall()) == {
            key: value[0] for key, value in before.items()
        }
    command.upgrade(cfg, REVISION)
    assert _rows(engine) == before

    # ein nach dem Upgrade exakt erfasster Kurs (JPY 0.005678): nicht rueckfuehrbar
    with engine.begin() as conn:
        conn.execute(text("UPDATE fx_rates SET is_current = 0 WHERE currency = 'JPY'"))
        _insert(conn, "neu-jpy", "JPY", 57, 56_780_000)
    with_exact = _rows(engine)
    with pytest.raises(Exception) as err:
        command.downgrade(cfg, pg["previous"])
    assert "FX_RATE_DOWNGRADE_WOULD_LOSE_PRECISION" in str(err.value)
    assert _rows(engine) == with_exact  # nichts geaendert, Spalte steht noch
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == REVISION
