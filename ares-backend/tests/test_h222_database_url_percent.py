"""H-222 (PostgreSQL-Ende-zu-Ende-Lauf): eine DATABASE_URL mit "%" (URL-kodierte
Passwortzeichen wie %40, ``options=-csearch_path%3D...``) brach den App-Start ab:
Alembic legt die URL in einem ConfigParser ab ("invalid interpolation syntax")."""
from __future__ import annotations

from pathlib import Path

from alembic.config import Config

BACKEND = Path(__file__).resolve().parents[1]
URL = "postgresql+psycopg://ares:p%40ss%21@db.example.test:5432/ares?options=-csearch_path%3Dares"


def test_escaped_url_round_trips_through_alembic_config():
    cfg = Config()
    cfg.set_main_option("sqlalchemy.url", URL.replace("%", "%%"))
    assert cfg.get_main_option("sqlalchemy.url") == URL


def test_negative_control_unescaped_url_breaks_alembic_config():
    import pytest

    with pytest.raises(ValueError, match="interpolation"):
        Config().set_main_option("sqlalchemy.url", URL)


def test_startup_and_alembic_env_escape_the_url():
    database = (BACKEND / "database.py").read_text(encoding="utf-8")
    env = (BACKEND / "alembic" / "env.py").read_text(encoding="utf-8")
    assert 'alembic_cfg.set_main_option("sqlalchemy.url", active_url.replace("%", "%%"))' in database
    assert 'config.set_main_option("sqlalchemy.url", _override.replace("%", "%%"))' in env
    assert 'config.set_main_option("sqlalchemy.url", build_database_url().replace("%", "%%"))' in env
