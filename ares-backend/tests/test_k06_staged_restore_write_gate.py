"""K-06: solange eine Wiederherstellung vorbereitet ist, nimmt Ares keine Aenderungen an.

Beim naechsten Start ersetzt die Sicherung die Datenbank. Alles, was zwischen
Vorbereiten und Neustart geschrieben wuerde, laege nur noch in der
Sicherheitskopie -- stiller Datenverlust. ``core.middleware.StagedRestoreWriteGate``
lehnt darum an einer einzigen Stelle jede zustandsaendernde Anfrage mit 409 ab,
bis neu gestartet oder abgebrochen wurde. Lesen und Abbrechen bleiben moeglich.
Codex H-287: An-/Abmelden sind nicht mehr ausgenommen, und die Sperre gilt an
der Datenbankgrenze fuer jeden Schreiber (test_k06_restore_write_fence.py).

Die Marke ist dieselbe Datei, die ``config.apply_pending_restore`` beim Start
auswertet (``restore-pending/restore.json`` neben der Datenbank). Der Weg
"echtes Vorbereiten ueber den Endpunkt -> Sperre -> Abbrechen" steht in
``test_k06_in_product_restore.py``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import config  # noqa: E402
from config import restore_is_staged, settings  # noqa: E402
from core.middleware import RESTORE_STAGED_CODE, RESTORE_STAGED_MESSAGE, StagedRestoreWriteGate  # noqa: E402
from main import app  # noqa: E402
from models.clients import Client  # noqa: E402
from test_data_classification_gate import (  # noqa: E402,F401
    _client_payload,
    _wealth_position_payload,
    advisor_user,
    auth_client,
    session_factory,
)

MESSAGE = "Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die Wiederherstellung abbrechen."


@pytest.fixture()
def marker(auth_client, tmp_path, monkeypatch):  # noqa: F811
    """Datenordner einer Desktop-Installation; liefert den Pfad der Marke."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(settings, "database_url", None, raising=False)
    monkeypatch.setattr(settings, "db_path", str(data / "ares.db"))
    return data / config.RESTORE_PENDING_DIR / config.RESTORE_MARKER_FILE


def _stage(marker: Path) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('{"scheme": "ares-restore-pending/1"}', "utf-8")


def _client_count(session_factory) -> int:  # noqa: F811
    with session_factory() as session:
        return session.query(Client).count()


def test_message_is_the_agreed_german_text():
    assert RESTORE_STAGED_MESSAGE == MESSAGE
    assert RESTORE_STAGED_CODE == "RESTORE_STAGED_WRITES_BLOCKED"


def test_write_is_refused_while_staged_and_works_again_after_cancel(auth_client, session_factory, marker):  # noqa: F811
    # Ausgangslage: nichts vorbereitet -> Schreiben funktioniert.
    assert restore_is_staged(settings) is False
    first = auth_client.post("/clients", json=_client_payload("K06-GATE-1", "synthetic"))
    assert first.status_code == 201, first.text
    client_id = first.json()["id"]
    assert _client_count(session_factory) == 1

    _stage(marker)
    assert restore_is_staged(settings) is True

    # Kunde anlegen, Kunde aendern/loeschen, Vermoegensposition anlegen: alles 409, nichts gespeichert.
    refused = [
        auth_client.post("/clients", json=_client_payload("K06-GATE-2", "synthetic")),
        auth_client.put(f"/clients/{client_id}", json={"first_name": "Geaendert"}),
        auth_client.patch(f"/clients/{client_id}", json={"first_name": "Geaendert"}),
        auth_client.delete(f"/clients/{client_id}"),
        auth_client.post(f"/clients/{client_id}/wealth-positions", json=_wealth_position_payload("synthetic")),
    ]
    for response in refused:
        assert response.status_code == 409, (response.request.method, response.request.url, response.text)
        assert response.json() == {"detail": {"code": RESTORE_STAGED_CODE, "message": MESSAGE}}
    assert _client_count(session_factory) == 1
    with session_factory() as session:
        assert session.get(Client, client_id).first_name == "Phase"

    # Lesen bleibt moeglich.
    listed = auth_client.get("/clients")
    assert listed.status_code == 200
    assert auth_client.get(f"/clients/{client_id}").status_code == 200
    assert auth_client.get("/health").status_code == 200

    # Abgebrochen (Marke weg) -> Schreiben funktioniert wieder.
    marker.unlink()
    again = auth_client.post("/clients", json=_client_payload("K06-GATE-2", "synthetic"))
    assert again.status_code == 201, again.text
    assert _client_count(session_factory) == 2


@pytest.mark.parametrize("method,path", [
    ("POST", "/admin/system/db/restore/cancel"),
    ("POST", "/admin/system/db/restore"),
])
def test_cancel_and_restage_requests_pass_the_gate(auth_client, marker, method, path):  # noqa: F811
    """Was man zum Abbrechen braucht, erreicht den Endpunkt (dessen eigene
    Pruefungen -- Rolle, Passwort, Eingabe -- gelten unveraendert). An-/Abmelden
    und Sitzungserneuerung gehoeren seit Codex H-287 nicht mehr dazu: sie
    schreiben (test_k06_restore_write_fence.py)."""
    _stage(marker)
    response = auth_client.request(method, path, json={})
    body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
    detail = body.get("detail") if isinstance(body, dict) else None
    assert not (isinstance(detail, dict) and detail.get("code") == RESTORE_STAGED_CODE), response.text


@pytest.mark.parametrize("path", [
    "/auth/login", "/auth/logout", "/auth/refresh", "/auth/change-password", "/auth/2fa/setup", "/admin/system/backup", "/admin/system/recovery-key/export",
    "/admin/system/db/restore/cancel/x", "/gibt-es-nicht",
])
def test_every_other_write_is_refused_before_routing(auth_client, marker, path):  # noqa: F811
    _stage(marker)
    response = auth_client.post(path, json={})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == RESTORE_STAGED_CODE


def test_exemptions_are_exactly_the_documented_ones():
    assert StagedRestoreWriteGate.EXEMPT_PATHS == frozenset({
        "/admin/system/db/restore", "/admin/system/db/restore/cancel"})
    assert StagedRestoreWriteGate.SAFE_METHODS == frozenset({"GET", "HEAD", "OPTIONS"})
    # Die Ausnahmen sind echte Routen (kein toter Eintrag nach einer Umbenennung).
    routes = {getattr(route, "path", "") for route in app.routes}
    assert StagedRestoreWriteGate.EXEMPT_PATHS <= routes


def test_gate_is_inert_without_marker_and_for_non_file_databases(marker, monkeypatch):
    assert restore_is_staged(settings) is False
    _stage(marker)
    assert restore_is_staged(settings) is True
    # Server-Datenbank: keine Datei, keine Wiederherstellung im Produkt, keine Sperre.
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://u@db.example.test/ares", raising=False)
    assert restore_is_staged(settings) is False
