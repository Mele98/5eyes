"""K-49 (H-282 §8): "Demo-Fall laden" endete bei unvollstaendigem
Produktuniversum mit einem Serverfehler (500).

Ursache: ``POST /admin/system/foundation-example`` ruft
``upsert_foundation_example_case`` ohne jede Fehlerabbildung auf. Der
Demo-Fall legt zwar den Standardkatalog an (``ensure_default_products``, nur
fehlende Zeilen) und belegt dessen Nachweise synthetisch (C-COMP-02), laesst
das Universum der Firma aber bewusst unangetastet (das Gate bleibt
unveraendert, deaktivierte Fonds werden nicht reaktiviert). Deckt das
Universum die Strategie nicht, wirft die Produktauswahl einen ``ValueError``
("Produktselektion unvollstaendig ..."), den der Endpunkt als 500 durchreichte
-- der Empfehlungs-Endpunkt bildet denselben Fehler laengst auf 409 ab.

Jetzt: typisierte 409 ``FOUNDATION_EXAMPLE_INCOMPLETE`` mit deutscher Meldung,
die den fehlenden Teil (die nicht gedeckten Sub-Anlageklassen) nennt;
nichts vom Demo-Fall bleibt halb angelegt zurueck. Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys

from fastapi.testclient import TestClient
from models.clients import Client
from models.review import Product
from services.foundation_example import FOUNDATION_CLIENT_NUMBER
from services.portfolio_engine import ensure_default_products
from tests.test_system_admin_audit_trail import _client, app, system_router  # noqa: F401
from test_optimizer_shadow_mode import session_factory  # noqa: F401


def _keep_only_one_active_product(session_factory) -> None:
    with session_factory() as s:
        ensure_default_products(s, jurisdiction="CH")
        s.commit()
        keep = s.query(Product.id).filter(Product.asset_class == "Liquidität").order_by(Product.id).first()
        assert keep is not None
        s.query(Product).filter(Product.id != keep[0]).update({Product.is_active: 0}, synchronize_session=False)
        s.commit()


def _post(session_factory, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    try:
        _client(session_factory)  # setzt die Abhaengigkeiten (Admin, Test-DB)
        # 500 als Antwort sehen statt als Exception im Test
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post("/admin/system/foundation-example")
    finally:
        app.dependency_overrides.clear()


def test_incomplete_universe_is_a_typed_409_with_german_message(session_factory, monkeypatch):
    _keep_only_one_active_product(session_factory)
    response = _post(session_factory, monkeypatch)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == "FOUNDATION_EXAMPLE_INCOMPLETE"
    message = detail["message"]
    assert message.startswith("Der Demo-Fall kann nicht geladen werden")
    assert "Produktuniversum" in message and "Administration" in message
    # nennt, was fehlt (die nicht gedeckten Anlageklassen aus der Produktauswahl)
    assert "Aktien" in message
    assert "Schwellenländer" in message and "laender" not in message  # Anzeigeform mit Umlauten
    # Ursache steht maschinenlesbar daneben
    assert "Produktselektion" in detail["cause"]


def test_nothing_of_the_demo_case_remains_after_the_block(session_factory, monkeypatch):
    _keep_only_one_active_product(session_factory)
    response = _post(session_factory, monkeypatch)
    assert response.status_code == 409, response.text
    with session_factory() as s:
        assert s.query(Client).filter(Client.client_number == FOUNDATION_CLIENT_NUMBER).count() == 0
        # kein Fonds der Firma wurde reaktiviert (Gate unveraendert)
        assert s.query(Product).filter(Product.is_active == 1).count() == 1


def test_complete_catalog_still_loads_the_demo_case(session_factory, monkeypatch):
    response = _post(session_factory, monkeypatch)
    assert response.status_code == 200, response.text
    assert response.json()["client_number"] == FOUNDATION_CLIENT_NUMBER


# ---------------------------------------------------------------------------
# Codex H-287 (Auflage #1030): nur der bekannte Domaenenfehler wird uebersetzt
# ---------------------------------------------------------------------------

import pytest  # noqa: E402

import services.foundation_example as foundation_example  # noqa: E402
from core.reason_codes import DomainError  # noqa: E402

KNOWN = (
    "Produktselektion unvollstaendig: kein passendes Produkt fuer 1 Sub-Klassen "
    "(Aktien Schwellenlaender (5.0%)). Gesamt-Luecke: 5.0%. Bitte Produktuniversum erweitern."
)


@pytest.mark.parametrize("internal", [
    ValueError("invalid literal for int() with base 10: 'abc'"),
    ValueError("'Wachstum' is not a valid RiskBand"),
    ValueError(""),
    # sieht nur aehnlich aus: Muster mitten in einer fremden Meldung
    ValueError("Interner Zustand: kein passendes Produkt fuer 1 Sub-Klassen (x (1.0%)). Gesamt-Luecke: 1.0%"),
    # bekannter Praefix ohne die Liste der Sub-Klassen
    ValueError("Produktselektion unvollstaendig: unbekannte Ursache"),
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "Produktselektion unvollstaendig"),
])
def test_internal_value_errors_are_not_translated(internal):
    assert foundation_example.foundation_example_incomplete_error(internal) is None


def test_known_domain_error_is_translated():
    typed = foundation_example.foundation_example_incomplete_error(ValueError(KNOWN))
    assert isinstance(typed, DomainError)
    assert typed.extra["cause"] == KNOWN and "Schwellenländer" in typed.message


def test_internal_programming_error_stays_a_500_and_leaves_nothing(session_factory, monkeypatch):
    """Ein ValueError aus einem Programmfehler im Aufbau darf nicht als
    Konfigurationsmangel (409 FOUNDATION_EXAMPLE_INCOMPLETE) erscheinen."""
    original = foundation_example._build_foundation_summary

    def broken(db, user, client, mandate):
        original  # der Demo-Fall ist bis hier vollstaendig angelegt (ungespeichert)
        return {"positions": int("abc")}

    monkeypatch.setattr(foundation_example, "_build_foundation_summary", broken)
    response = _post(session_factory, monkeypatch)
    assert response.status_code == 500, response.text
    assert "FOUNDATION_EXAMPLE_INCOMPLETE" not in response.text
    assert "Demo-Fall" not in response.text and "Produktuniversum" not in response.text
    with session_factory() as s:
        assert s.query(Client).filter(Client.client_number == FOUNDATION_CLIENT_NUMBER).count() == 0


def test_internal_error_is_reraised_unchanged_after_rollback(session_factory, monkeypatch):
    boom = ValueError("invalid literal for int() with base 10: 'abc'")
    calls = []

    def broken(db, user):
        raise boom

    class _Db:
        def rollback(self):
            calls.append("rollback")

    monkeypatch.setattr(foundation_example, "_upsert_foundation_example_case", broken)
    with pytest.raises(ValueError) as caught:
        foundation_example.upsert_foundation_example_case(_Db(), object())
    assert caught.value is boom and not isinstance(caught.value, DomainError)
    assert calls == ["rollback"]


def test_already_typed_conflict_keeps_its_own_reason_code(session_factory, monkeypatch):
    """ReasonCodedConflictError ist eine ValueError-Unterklasse mit eigenem
    Code: weder als FOUNDATION_EXAMPLE_INCOMPLETE umetikettiert noch 500."""
    from services.preference_snapshot import PreferenceSnapshotMismatchError

    def conflict(db, user, client, mandate):
        raise PreferenceSnapshotMismatchError(["esg"])

    monkeypatch.setattr(foundation_example, "_build_foundation_summary", conflict)
    response = _post(session_factory, monkeypatch)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == PreferenceSnapshotMismatchError.reason_code
    assert detail["reason_code"] != "FOUNDATION_EXAMPLE_INCOMPLETE" and "esg" in detail["message"]
    with session_factory() as s:
        assert s.query(Client).filter(Client.client_number == FOUNDATION_CLIENT_NUMBER).count() == 0
