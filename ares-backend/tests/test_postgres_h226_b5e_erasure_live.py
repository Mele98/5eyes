"""H-226 B5e live auf PostgreSQL: DSG-Loeschung (Art. 32) laeuft im Serverbetrieb.

Vorher brach ``erase_client_personal_data`` unter PostgreSQL an der ersten
Katalogabfrage ab (``sqlite_master``: UndefinedTable) -- der Loeschanspruch
war im Bankbetrieb nicht erfuellbar. Belegt mit dem Migrator-Schema und der
unprivilegierten App-Rolle im Firmenkontext:

* Kernidentitaet, Staatsangehoerigkeit und Bankverbindung am Mandat werden
  redigiert, der Kunde ist als geloescht markiert;
* das Kundenportal-Konto wird deaktiviert und anonymisiert, offene
  Refresh-Tokens werden widerrufen;
* eine zweite Loeschung meldet 409, ein Kunde einer anderen Firma ist im
  Firmenkontext nicht sichtbar (404) und bleibt unveraendert.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402

NOW = "2026-12-07T18:00:00.000Z"
from services.client_erasure import REDACTION_MARKER as MARKER  # noqa: E402


def _orm_insert(conn, table: str, **values) -> None:
    """Zeile mit den skalaren Standardwerten des Datenmodells fuer alle
    Pflichtspalten (kein Raten von Fachwerten)."""
    from database import Base
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    row = {"created_at": NOW, "updated_at": NOW}
    for column in Base.metadata.tables[table].c:
        default = getattr(column.default, "arg", None)
        if not column.nullable and column.name not in values and default is not None and not callable(default):
            row[column.name] = default
    row.update(values)
    row = {k: v for k, v in row.items() if k in Base.metadata.tables[table].c}
    conn.execute(text(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + k for k in row)})"), row)


@pytest.fixture()
def erasure_db(server_db):  # noqa: F811
    with server_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
        _raw_insert(conn, "users", id="adv-a", username="adv-a", tenant_id="t-a", role="advisor")
        _raw_insert(conn, "users", id="adv-b", username="adv-b", tenant_id="t-b", role="advisor")
        _raw_insert(conn, "users", id="portal-a", username="portal-a", tenant_id="t-a", role="client",
                    full_name="Anna Muster", email="anna@synthetic.invalid")
        for cid, tid, adv in (("k-a", "t-a", "adv-a"), ("k-b", "t-b", "adv-b")):
            _raw_insert(conn, "clients", id=cid, client_number=f"N-{cid}", tenant_id=tid, advisor_id=adv,
                        first_name="Anna", last_name="Muster", date_of_birth="1970-01-01")
        _orm_insert(conn, "mandates", id="m-a", tenant_id="t-a", client_id="k-a", mandate_number="M-1",
                    opened_at=NOW, depot_bank="Bank X", depot_account_number="CH00 1234")
        _orm_insert(conn, "client_nationalities", id="nat-a", client_id="k-a", country_code="CH")
        _orm_insert(conn, "client_logins", id="cl-a", user_id="portal-a", client_id="k-a", created_by="adv-a",
                    is_active=1)
        _orm_insert(conn, "refresh_tokens", id="rt-a", user_id="portal-a", token_hash="h", family_id="f",
                    expires_at="2099-01-01T00:00:00.000Z")
    return server_db


def _erase(db_info, client_id):
    from services.client_erasure import erase_client_personal_data
    from services.tenant_context import set_tenant_context

    with Session(bind=db_info["app_engine"]()) as db:
        set_tenant_context(db, "t-a")
        result = erase_client_personal_data(db, client_id, reason="DSG Art. 32 Loeschbegehren (Test)")
        db.commit()
    return result


def _owner_value(db_info, sql):
    with db_info["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return conn.execute(text(sql)).one()


def test_erasure_redacts_identity_and_closes_the_portal_account(erasure_db):
    result = _erase(erasure_db, "k-a")
    assert result["status"] == "erased" and result["mandate_ids"] == ["m-a"]
    first, last, dob, erased = _owner_value(
        erasure_db, "SELECT first_name, last_name, date_of_birth, erased_at FROM clients WHERE id = 'k-a'")
    assert (first, last, dob) == (MARKER, MARKER, MARKER) and erased
    assert _owner_value(erasure_db, "SELECT country_code FROM client_nationalities WHERE id = 'nat-a'") == (MARKER,)
    assert _owner_value(erasure_db, "SELECT depot_bank, depot_account_number FROM mandates WHERE id = 'm-a'") \
        == (MARKER, MARKER)
    name, email, active = _owner_value(erasure_db, "SELECT full_name, email, is_active FROM users WHERE id = 'portal-a'")
    assert (name, email, active) == (MARKER, MARKER, 0)
    assert _owner_value(erasure_db, "SELECT is_active FROM client_logins WHERE id = 'cl-a'") == (0,)
    assert _owner_value(erasure_db, "SELECT revoked_at IS NOT NULL FROM refresh_tokens WHERE id = 'rt-a'") == (True,)


def test_second_erasure_and_foreign_firm_are_refused(erasure_db):
    _erase(erasure_db, "k-a")
    with pytest.raises(HTTPException) as again:
        _erase(erasure_db, "k-a")
    assert again.value.status_code == 409
    with pytest.raises(HTTPException) as foreign:
        _erase(erasure_db, "k-b")
    assert foreign.value.status_code == 404
    assert _owner_value(erasure_db, "SELECT first_name, erased_at FROM clients WHERE id = 'k-b'") == ("Anna", None)


def test_table_introspection_is_dialect_neutral(erasure_db):
    from services.client_erasure import _columns, _table_exists

    with Session(bind=erasure_db["app_engine"]()) as db:
        assert _table_exists(db, "client_logins") and not _table_exists(db, "gibt_es_nicht")
        assert {"first_name", "erased_at"} <= _columns(db, "clients")
        assert _columns(db, "gibt_es_nicht") == set()
