"""S14-01 (Codex H-287, 17.12.2026): der Wechselkurs-Eingang prueft den
GESENDETEN Wert, nicht dessen naechste Gleitkommazahl.

Befund: ``FXRateEntry.rate`` war ein ``float``. Das JSON-Zahlentoken
``0.0056780000000000001`` wurde beim Parsen zu 0.005678 und bestand danach die
Pruefung "hoechstens zehn Dezimalen" -- ein ueberpraeziser Wert wurde still
gespeichert, obwohl der Vertrag "kein stilles Runden" lautet.

Vertrag jetzt: JSON-Zahl (Originalziffern bleiben erhalten), Ganzzahl oder
exakter Dezimaltext. Mehr als zehn Dezimalen -> 422, nichts gespeichert.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from models.fx_rate import FXRate
from routers.fx_rates import FXRateEntry, FXRatesPayload
from tests.test_k25b_fx_rate_precision import client, session_factory  # noqa: F401  (Fixtures)

OVER_PRECISE = (
    "0.0056780000000000001",          # Codex-Token: als float exakt 0.005678
    "0.00567800001",                  # elf Dezimalen, auch als float sichtbar
    "0.005678000000000000000000000000000001",  # jenseits der Decimal-Praezision (28)
    "5.6780000000000000001e-3",       # Exponentialschreibweise
    "1.00000000000000000001",
)


def _put_raw(client, body: str):
    return client.put("/fx-rates", content=body.encode("utf-8"),
                      headers={"Content-Type": "application/json"})


def _entry(token: str) -> FXRateEntry:
    return FXRateEntry.model_validate_json('{"currency":"JPY","rate":' + token + "}")


@pytest.mark.parametrize("token", OVER_PRECISE)
def test_model_rejects_over_precise_json_number_token(token):
    with pytest.raises(ValidationError) as err:
        _entry(token)
    assert "zehn Dezimalen" in str(err.value)


def test_http_rejects_over_precise_raw_token_and_stores_nothing(client, session_factory):
    for token in OVER_PRECISE:  # ein Client fuer alle Token (App-Start ist teuer)
        resp = _put_raw(client, '{"rates":[{"currency":"JPY","rate":' + token + "}]}")
        assert resp.status_code == 422, (token, resp.text)  # ohne Fix: 200 beim Codex-Token
        assert "zehn Dezimalen" in resp.text, token
        with session_factory() as s:
            assert s.query(FXRate).count() == 0, token


@pytest.mark.parametrize("token,expected_e10", [
    ("0.005678", 56_780_000),
    ("0.0056780000", 56_780_000),             # nachgestellte Nullen sind kein Mehr an Stellen
    ("0.00567800000000000000", 56_780_000),
    ("5.678e-3", 56_780_000),
    ('"0.005678"', 56_780_000),               # exakter Dezimaltext
    ("0.0000000001", 1),                      # kleinster darstellbarer Kurs
    ("1", 10_000_000_000),
    ("1000", 10_000_000_000_000),
    ("0.1234567891", 1_234_567_891),
])
def test_exact_value_is_taken_from_the_sent_token(token, expected_e10):
    entry = _entry(token)
    assert entry.rate_e10 == expected_e10
    assert entry.rate == expected_e10 / 10**10


def test_http_stores_exactly_the_sent_decimal_text(client, session_factory):
    resp = _put_raw(client, '{"rates":[{"currency":"JPY","rate":"0.0056780001"}]}')
    assert resp.status_code == 200, resp.text
    with session_factory() as s:
        row = s.query(FXRate).filter(FXRate.currency == "JPY", FXRate.is_current == 1).one()
        assert row.rate_e10 == 56_780_001
        assert row.rate_x10000 == 57


NON_RATES = (
    "NaN", "Infinity", "-Infinity", "true", "null", '"abc"', '"1e-3"', '" "', '"0,005678"',
    "0", "-0.5", "0.0", "1000.0000000001", "1e400", "[1]", '{"a":1}', '"NaN"',
)


def test_non_rates_are_a_stable_422(client, session_factory):
    for token in NON_RATES:
        resp = _put_raw(client, '{"rates":[{"currency":"JPY","rate":' + token + "}]}")
        assert resp.status_code == 422, (token, resp.text)
        with session_factory() as s:
            assert s.query(FXRate).count() == 0, token


def test_broken_json_is_a_422_not_a_500(client):
    assert _put_raw(client, '{"rates":[{"currency":"JPY","rate":0.5').status_code == 422
    assert _put_raw(client, "").status_code == 422


def test_chf_identity_is_exact_on_the_sent_token(client):
    assert _put_raw(client, '{"rates":[{"currency":"CHF","rate":1.0}]}').status_code == 200
    # als float exakt 1.0 -- frueher angenommen
    assert _put_raw(client, '{"rates":[{"currency":"CHF","rate":1.00000000000000000001}]}').status_code == 422
    assert _put_raw(client, '{"rates":[{"currency":"chf","rate":0.9999999999}]}').status_code == 422


def test_batch_with_one_over_precise_row_writes_nothing(client, session_factory):
    body = ('{"rates":[{"currency":"EUR","rate":0.93},'
            '{"currency":"JPY","rate":0.0056780000000000001}]}')
    assert _put_raw(client, body).status_code == 422
    with session_factory() as s:
        assert s.query(FXRate).count() == 0
    assert FXRatesPayload.model_validate_json('{"rates":[{"currency":"EUR","rate":0.93}]}').rates[0].rate_e10 == 9_300_000_000


def test_python_float_from_internal_callers_is_read_by_its_shortest_form():
    assert FXRateEntry(currency="JPY", rate=0.005678).rate_e10 == 56_780_000
    with pytest.raises(ValidationError):
        FXRateEntry(currency="JPY", rate=0.00567800001)
    with pytest.raises(ValidationError):
        FXRateEntry(currency="JPY", rate=float("nan"))
    with pytest.raises(ValidationError):
        FXRateEntry(currency="JPY", rate=True)


# --------------------------------------------------------------- Downgrade ----


def _migration():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "b25f1e10a9c4_fx_rate_exact_e10.py"
    spec = importlib.util.spec_from_file_location("s14_01_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LEGACY_DDL = (
    "CREATE TABLE fx_rates (id TEXT PRIMARY KEY, currency TEXT NOT NULL, "
    "rate_x10000 INTEGER NOT NULL, valid_from TEXT NOT NULL, valid_until TEXT, "
    "is_current INTEGER NOT NULL DEFAULT 1, source TEXT, notes TEXT, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, created_by TEXT)"
)


@pytest.mark.parametrize("label,e10,legacy", [
    ("feiner als vier Dezimalen", 56_780_000, 57),
    ("widerspruechliche Spalten", 8_800_000_000, 9_100),
])
def test_downgrade_aborts_before_any_change_when_a_rate_would_be_rounded(tmp_path, label, e10, legacy):
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    module = _migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'down.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text(LEGACY_DDL))
        conn.execute(sa.text(
            "INSERT INTO fx_rates (id, currency, rate_x10000, valid_from, created_at, updated_at) "
            "VALUES ('a','USD',8800,'t','t','t')"
        ))
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        conn.execute(sa.text(
            "INSERT INTO fx_rates (id, currency, rate_x10000, rate_e10, valid_from, created_at, updated_at) "
            "VALUES ('b','JPY',:legacy,:e10,'t','t','t')"
        ), {"legacy": legacy, "e10": e10})
        with pytest.raises(RuntimeError) as err:  # ohne Fix: Spalte still entfernt
            module.downgrade()
        assert module.LOSSY_DOWNGRADE_CODE in str(err.value) and "1 Wechselkurs-Zeile" in str(err.value)
        rows = conn.execute(sa.text("SELECT id, rate_x10000, rate_e10 FROM fx_rates ORDER BY id")).fetchall()
        assert rows == [("a", 8800, 8_800_000_000), ("b", legacy, e10)], label
    engine.dispose()


def test_downgrade_still_runs_when_every_rate_is_exactly_representable(tmp_path):
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    module = _migration()
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'down-ok.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text(LEGACY_DDL))
        conn.execute(sa.text(
            "INSERT INTO fx_rates (id, currency, rate_x10000, valid_from, created_at, updated_at) VALUES "
            "('a','USD',8800,'t','t','t'), ('c','GBP',10000000,'t','t','t')"
        ))
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        conn.execute(sa.text(  # nach dem Upgrade erfasst, auf vier Dezimalen belegt
            "INSERT INTO fx_rates (id, currency, rate_x10000, rate_e10, valid_from, created_at, updated_at) "
            "VALUES ('d','EUR',9300,9300000000,'t','t','t')"
        ))
        conn.execute(sa.text(  # Altschreiber ohne exakten Wert
            "INSERT INTO fx_rates (id, currency, rate_x10000, valid_from, created_at, updated_at) "
            "VALUES ('e','SEK',900,'t','t','t')"
        ))
        module.downgrade()
        columns = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(fx_rates)")).fetchall()]
        assert "rate_e10" not in columns
        assert dict(conn.execute(sa.text("SELECT id, rate_x10000 FROM fx_rates")).fetchall()) == {
            "a": 8800, "c": 10_000_000, "d": 9300, "e": 900,
        }
    engine.dispose()
