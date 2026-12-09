"""H-226 B1 / AC-20 live: echte TLS-Identitaetspruefung zur Datenbank.

Gegen einen PostgreSQL mit TLS, dessen Serverzertifikat von einer Test-CA
fuer ``localhost`` ausgestellt ist (CI-Schritt im Job ``postgres-rls``):

* ``sslmode=verify-full`` mit richtiger CA und richtigem Hostnamen verbindet;
* fremde CA -> Verbindungsaufbau scheitert ("certificate verify failed");
* richtige CA, aber falscher Hostname (127.0.0.1 statt localhost) -> scheitert
  an der Hostnamenpruefung;
* Positivkontrolle: ``sslmode=require`` ohne Vertrauensanker verbindet ohne
  Identitaetspruefung -- genau deshalb laesst die Produktion nur ``verify-full``
  zu (AC-34).

Uebersprungen ohne ``POSTGRES_TLS_TEST_CA``; mit ``POSTGRES_TLS_TEST_REQUIRED=1``
(CI) ist eine fehlende Umgebung ein Fehler, kein Skip.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

CA = os.getenv("POSTGRES_TLS_TEST_CA")
WRONG_CA = os.getenv("POSTGRES_TLS_TEST_WRONG_CA")
PORT = os.getenv("POSTGRES_TLS_TEST_PORT", "5433")
PASSWORD = os.getenv("POSTGRES_TLS_TEST_PASSWORD", "postgres")
REQUIRED = os.getenv("POSTGRES_TLS_TEST_REQUIRED") == "1"

if REQUIRED and not (CA and WRONG_CA):
    raise RuntimeError("POSTGRES_TLS_TEST_REQUIRED=1, aber POSTGRES_TLS_TEST_CA/_WRONG_CA fehlen")

pytestmark = pytest.mark.skipif(
    not (CA and WRONG_CA),
    reason="POSTGRES_TLS_TEST_CA nicht gesetzt; ohne TLS-Datenbank nicht pruefbar",
)


def _url(host: str, sslmode: str, rootcert: str | None) -> str:
    query = f"sslmode={sslmode}" + (f"&sslrootcert={rootcert}" if rootcert else "")
    return f"postgresql+psycopg://postgres:{PASSWORD}@{host}:{PORT}/postgres?{query}"


def _connect(url: str) -> str:
    engine = create_engine(url, future=True, connect_args={"connect_timeout": 10})
    try:
        with engine.connect() as conn:
            return str(conn.execute(text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).scalar())
    finally:
        engine.dispose()


def test_verify_full_with_right_ca_and_hostname_connects_encrypted():
    assert _connect(_url("localhost", "verify-full", CA)) == "True"


def test_verify_full_rejects_a_foreign_ca():
    with pytest.raises(OperationalError) as exc:
        _connect(_url("localhost", "verify-full", WRONG_CA))
    assert "certificate verify failed" in str(exc.value).lower()


def test_verify_full_rejects_a_wrong_hostname():
    with pytest.raises(OperationalError) as exc:
        _connect(_url("127.0.0.1", "verify-full", CA))
    message = str(exc.value).lower()
    assert "does not match host name" in message or "hostname" in message


def test_positive_control_require_connects_without_identity_check():
    """require verschluesselt, prueft aber ohne Vertrauensanker keine Identitaet:
    derselbe Server ist ohne CA erreichbar. (Mit sslrootcert behandelt libpq
    require wie verify-ca -- daher hier bewusst ohne.) Genau deshalb laesst die
    Produktion nur verify-full zu (AC-34)."""
    assert _connect(_url("localhost", "require", None)) == "True"
