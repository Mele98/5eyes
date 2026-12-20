"""K-25b: Wechselkurse exakt (x10^10) statt auf vier Dezimalen.

Befund (Käuferprüfung H-282): Kurse wurden als ``rate_x10000`` gespeichert.
Für JPY (~0.0057 CHF) waren nur 0.0056 oder 0.0057 erfassbar; 0.00565 wurde
abgelehnt. Nachrechnung: JPY 1'000'000 zu 0.005678 = CHF 5'678.00 exakt; mit
dem nächstliegenden erfassbaren Altkurs 0.0057 waren es CHF 5'700.00
(+CHF 22.00, +0.39 %), im ungünstigsten Fall (0.00565) bis 0.9 %.
"""
from __future__ import annotations

import datetime
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402,F401 -- registriert alle ORM-Modelle
from models.fx_rate import FXRate  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.currency.fx_rates import (  # noqa: E402
    LEGACY_RATE_STEP,
    RATE_E10_SCALE,
    FXRateLoadError,
    FXRateSource,
    canonical_rate_fields,
    convert_storage_amount,
    legacy_rate_x10000,
    rate_e10,
    rate_e10_text,
    row_rate_e10,
)
from services.fx_basis import (  # noqa: E402
    FxQuote,
    bound_quote_rate_e10,
    compute_fx_basis_hash,
    load_fx_basis,
)
from tests.monolith_source import FRONTEND_DIR  # noqa: E402

JPY_E10 = 56_780_000  # 0.005678 CHF je JPY
JPY_AMOUNT = 1_000_000_00  # JPY 1'000'000 im Speicherformat (Faktor 100)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k25b.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def client(session_factory):
    # Integration K-25b x H285-10: einen Kurs aendert nur ein Admin (FX_RATE_CHANGE_ADMIN_ONLY).
    user = User(id="adm-k25b", username="adm-k25b", password_hash="h", full_name="Adm", role="admin",
                is_active=1, created_at=_now(), updated_at=_now())

    def override_db():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _row(**kw):
    now = _now()
    base = dict(id="fx-" + kw.get("currency", "X"), valid_from=now, valid_until=None, is_current=1,
                source="Manual", created_at=now, updated_at=now)
    base.update(kw)
    return FXRate(**base)


# ------------------------------------------------------------ Nachrechnung ----


def test_jpy_million_converts_to_exact_rappen():
    # 1'000'000 JPY * 0.005678 = CHF 5'678.00 -> 567'800 Rappen, exakt.
    exact = convert_storage_amount(JPY_AMOUNT, rate_from=JPY_E10, rate_to=RATE_E10_SCALE, target_currency="CHF")
    assert exact == 567_800
    # Altformat: nur 0.0056 / 0.0057 erfassbar -> CHF 5'600.00 bzw. 5'700.00.
    old_up = convert_storage_amount(JPY_AMOUNT, rate_from=57 * LEGACY_RATE_STEP, rate_to=RATE_E10_SCALE,
                                    target_currency="CHF")
    old_down = convert_storage_amount(JPY_AMOUNT, rate_from=56 * LEGACY_RATE_STEP, rate_to=RATE_E10_SCALE,
                                      target_currency="CHF")
    assert (old_up - exact, exact - old_down) == (2_200, 7_800)  # +CHF 22.00 / -CHF 78.00


def test_rate_is_an_exact_integer_and_never_silently_rounded():
    assert rate_e10(0.005678, "JPY") == JPY_E10
    assert rate_e10(0.00565, "JPY") == 56_500_000  # im Altformat abgelehnt
    assert rate_e10(0.88, "USD") == 8_800_000_000
    assert rate_e10(0.0000000001, "XXX") == 1
    with pytest.raises(ValueError):
        rate_e10(0.00000000001, "XXX")  # elf Dezimalen: kein belegter Kurs
    assert rate_e10_text(JPY_E10) == "0.005678"
    assert rate_e10_text(8_800_000_000) == "0.8800"
    assert rate_e10_text(11_000_000_000) == "1.1000"


def test_api_stores_and_returns_the_exact_rate(client, session_factory):
    for rate in (0.005678, 0.00565):
        resp = client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": rate}]})
        assert resp.status_code == 200, resp.text  # ohne Fix: 422 "mehr als vier Dezimalen"
        listed = {r["currency"]: r for r in resp.json()}
        assert listed["JPY"]["rate"] == rate
    with session_factory() as s:
        row = s.query(FXRate).filter(FXRate.currency == "JPY", FXRate.is_current == 1).one()
        assert row.rate_e10 == 56_500_000
        assert row.rate_x10000 == 57  # gerundeter Altwert
        assert s.query(FXRate).filter(FXRate.currency == "JPY").count() == 2  # versioniert


def test_api_rejects_more_than_ten_decimals_and_keeps_chf_identity(client, session_factory):
    resp = client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": 0.00567812345678}]})
    assert resp.status_code == 422
    assert "zehn Dezimalen" in resp.text
    assert client.put("/fx-rates", json={"rates": [{"currency": "CHF", "rate": 1.0000000001}]}).status_code == 422
    with session_factory() as s:
        assert s.query(FXRate).count() == 0


def test_unchanged_exact_rate_is_a_noop_and_a_finer_rate_is_a_change(client, session_factory):
    assert client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": 0.0057}]}).status_code == 200
    assert client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": 0.0057}]}).status_code == 200
    with session_factory() as s:
        assert s.query(FXRate).filter(FXRate.currency == "JPY").count() == 1
    # 0.005678 rundet im Altformat ebenfalls auf 57 -- ist aber ein anderer Kurs.
    assert client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": 0.005678}]}).status_code == 200
    with session_factory() as s:
        current = s.query(FXRate).filter(FXRate.currency == "JPY", FXRate.is_current == 1).one()
        assert (current.rate_x10000, current.rate_e10) == (57, JPY_E10)
        assert s.query(FXRate).filter(FXRate.currency == "JPY").count() == 2


def test_stored_exact_rate_drives_every_loader_end_to_end(client, session_factory):
    assert client.put("/fx-rates", json={"rates": [{"currency": "JPY", "rate": 0.005678}]}).status_code == 200
    with session_factory() as s:
        # Gebundene Basis (kundenwirksame Rechnung)
        basis = load_fx_basis(s, "CHF", ["JPY"])
        line = basis.convert(JPY_AMOUNT, "JPY")
        assert line.converted_amount_minor == 567_800
        assert line.fx_rate == "0.005678000000"
        assert line.fx_rate_ratio == "56780000/10000000000"
        assert basis.quote("JPY").as_dict()["rate_e10"] == JPY_E10
        # Modellquellen
        for source in (FXRateSource.from_db_for_model(s), FXRateSource.from_db(s),
                       FXRateSource.from_db_strict_for_model(s)):
            assert source.rate_to_chf("JPY") == 0.005678
            assert source.convert_storage_amount(JPY_AMOUNT, "JPY", "CHF") == 567_800
        # und zurueck: CHF 5'678.00 -> JPY 1'000'000 (Exponent 0)
        assert convert_storage_amount(
            567_800, rate_from=RATE_E10_SCALE, rate_to=JPY_E10, target_currency="JPY",
        ) == JPY_AMOUNT


# --------------------------------------------------------- Altzeilen/Leser ----


def test_legacy_row_without_exact_value_reads_as_before():
    legacy = SimpleNamespace(rate_x10000=8800)
    assert row_rate_e10(legacy) == 8_800_000_000
    assert row_rate_e10(SimpleNamespace(rate_x10000=8800, rate_e10=None)) == 8_800_000_000
    for bad in (0, -1, True, None, 10_000_001, 0.88):
        assert row_rate_e10(SimpleNamespace(rate_x10000=bad)) is None


def test_contradicting_columns_are_no_rate():
    assert row_rate_e10(SimpleNamespace(rate_x10000=57, rate_e10=JPY_E10)) == JPY_E10
    # Altschreiber aendert nur rate_x10000: zwei Wahrheiten -> kein Kurs.
    assert row_rate_e10(SimpleNamespace(rate_x10000=58, rate_e10=JPY_E10)) is None
    for bad in (0, -5, True, 1.5, 10 ** 13 + 1):
        assert row_rate_e10(SimpleNamespace(rate_x10000=57, rate_e10=bad)) is None


def test_contradicting_row_fails_closed_in_the_loaders(session_factory):
    with session_factory() as s:
        s.add(_row(currency="JPY", rate_x10000=58, rate_e10=JPY_E10))
        s.commit()
        with pytest.raises(FXRateLoadError):
            FXRateSource.from_db_for_model(s)
        basis = load_fx_basis(s, "CHF", ["JPY"])
        assert basis.quote("JPY") is None
        assert basis.statuses["JPY"] != "OK"


def test_existing_four_decimal_rates_keep_their_hashes_and_proof_texts(session_factory):
    """Ein auf vier Dezimalen belegter Kurs hat exakt die frühere Form: Hash der
    Basis, Kursverhältnis und Modell-Basis-ID bleiben, ob die Zeile den exakten
    Wert schon trägt (nach Migration) oder nicht (Altzeile)."""
    assert canonical_rate_fields(8_800_000_000) == {"rate_x10000": 8800}
    assert canonical_rate_fields(JPY_E10) == {"rate_x10000": 57, "rate_e10": JPY_E10}
    old = FxQuote("USD", 8800, "Manual", "2026-12-01T08:00:00", "r1")
    new = FxQuote.from_rate_e10("USD", 8_800_000_000, "Manual", "2026-12-01T08:00:00", "r1")
    assert old == new and new.rate_e10 is None
    assert old.as_dict() == {"currency": "USD", "rate_x10000": 8800, "source": "Manual",
                             "observed_at": "2026-12-01T08:00:00", "rate_id": "r1"}
    assert compute_fx_basis_hash("CHF", "2026-12-01", [old]) == compute_fx_basis_hash("CHF", "2026-12-01", [new])
    fine = FxQuote.from_rate_e10("USD", 8_800_000_001, "Manual", "2026-12-01T08:00:00", "r1")
    assert compute_fx_basis_hash("CHF", "2026-12-01", [fine]) != compute_fx_basis_hash("CHF", "2026-12-01", [old])

    ids = []
    for exact in (None, 8_800_000_000):
        with session_factory() as s:
            s.query(FXRate).delete()
            s.add(_row(currency="USD", rate_x10000=8800, rate_e10=exact, valid_from="2026-12-01T08:00:00Z"))
            s.commit()
            basis = load_fx_basis(s, "CHF", ["USD"], as_of=date(2026, 12, 2))
            line = basis.convert(100_00, "USD")
            ids.append((FXRateSource.from_db_for_model(s).basis_id, basis.fx_basis_hash,
                        line.fx_rate_ratio, line.converted_amount_minor))
    assert ids[0] == ids[1]
    assert ids[0][2:] == ("8800/10000", 88_00)


def test_bound_basis_quotes_are_read_in_both_forms():
    assert bound_quote_rate_e10({"rate_x10000": 8800}) == 8_800_000_000
    assert bound_quote_rate_e10({"rate_x10000": 57, "rate_e10": JPY_E10}) == JPY_E10
    for bad in ({"rate_x10000": 0}, {"rate_x10000": 58, "rate_e10": JPY_E10}, {"rate_e10": JPY_E10},
                {"rate_x10000": True}, {"rate_x10000": 57, "rate_e10": 0}, None, "x"):
        assert bound_quote_rate_e10(bad) is None
    with pytest.raises(ValueError):
        FxQuote("JPY", 58, "Manual", "2026-12-01", "r", JPY_E10)
    assert legacy_rate_x10000(JPY_E10) == 57
    assert legacy_rate_x10000(100_000) == 1  # nie eine Nullzeile (FX-REF-001)


# -------------------------------------------------------------- Migration ----


def test_migration_adds_exact_column_and_backfills_losslessly(tmp_path):
    import importlib.util

    path = BACKEND_ROOT / "alembic" / "versions" / "b25f1e10a9c4_fx_rate_exact_e10.py"
    spec = importlib.util.spec_from_file_location("k25b_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Integration #1024 x #1027: K-25b haengt hinter a24e1f7c5b90 (E-Mail je Firma eindeutig).
    assert (module.revision, module.down_revision) == ("b25f1e10a9c4", "a24e1f7c5b90")

    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "CREATE TABLE fx_rates (id TEXT PRIMARY KEY, currency TEXT NOT NULL, "
            "rate_x10000 INTEGER NOT NULL, valid_from TEXT NOT NULL, valid_until TEXT, "
            "is_current INTEGER NOT NULL DEFAULT 1, source TEXT, notes TEXT, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, created_by TEXT)"
        ))
        conn.execute(sa.text(
            "INSERT INTO fx_rates (id, currency, rate_x10000, valid_from, created_at, updated_at) VALUES "
            "('a','USD',8800,'t','t','t'), ('b','JPY',57,'t','t','t'), ('c','GBP',10000000,'t','t','t')"
        ))
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        rows = dict(conn.execute(sa.text("SELECT currency, rate_e10 FROM fx_rates")).fetchall())
        assert rows == {"USD": 8_800_000_000, "JPY": 57_000_000, "GBP": 10 ** 13}
        module.downgrade()
        columns = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(fx_rates)")).fetchall()]
        assert "rate_e10" not in columns and "rate_x10000" in columns
    engine.dispose()


def test_model_and_runtime_columns_declare_the_exact_rate():
    column = FXRate.__table__.c.rate_e10
    assert isinstance(column.type, sa.BigInteger) and column.nullable
    source = (BACKEND_ROOT / "database.py").read_text(encoding="utf-8")
    assert "'fx_rates': [\n            ('rate_e10', 'INTEGER')," in source


# ------------------------------------------------------------------- App ----


def test_editors_do_not_truncate_to_four_decimals():
    for name in ("fx-rates-editor.js", "advisor-guidance.js"):
        text = (FRONTEND_DIR / name).read_text(encoding="utf-8")
        assert 'step="0.0001"' not in text, name
        assert 'type="number" step="any" min="0"' in text, name
    assert "toFixed(4)" not in (FRONTEND_DIR / "fx-rates-editor.js").read_text(encoding="utf-8")
