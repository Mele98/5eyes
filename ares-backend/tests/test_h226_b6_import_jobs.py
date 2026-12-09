"""H-226 B6: Importauftraege (Staging, Vorschau, Uebernahme) ueber /api/v1.

Echte HTTP-Aufrufe als Machine Principal (DPoP). Belegt:

* AC-15: ohne Institutswerte gesperrt; Groessen-/Satzgrenze, nur
  unkomprimiertes JSON, Formelzeichen am Wertanfang abgewiesen;
* Vorschau ohne Fachwirkung und ohne Feldwerte in der Antwort; Ergebnis je
  Satz nach den Konfliktregeln (Zuordnung fehlt, Obergrenze/Feldhoheit,
  Validierung, Duplikat, Formel);
* AC-12: Ares-eigene Felder (Klassifizierung u. a.) und Saetze ohne Feldhoheit
  wirken nie; Uebernahme ueber denselben Kernel (Audit, Ledger);
* Reihenfolge ueber source_version, lokale Korrektur -> Quarantaene,
  Neupruefung bei der Uebernahme;
* AC-13: Loeschung im Quellsystem oeffnet einen Fall, loescht nie;
* gestagte Inhalte nach Uebernahme leer, nach Aufbewahrungsfrist entfernt;
* Auftraege sind nur fuer ihre Quelle sichtbar.
"""
from __future__ import annotations

import json
import time

import pytest
from sqlalchemy import text

from config import settings
from services import import_jobs
from tests.test_h226_b4a_machine_principal import env, keys  # noqa: F401
from tests.test_h226_b5a_integration_kernel import call, kernel, problem  # noqa: F401
from tests.test_h226_b5c_client_write import _four_eyes_policy, grant  # noqa: F401 (Vier-Augen-Regel fuer grant)


@pytest.fixture()
def imports(kernel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "import_max_payload_bytes", 20_000, raising=False)
    monkeypatch.setattr(settings, "import_max_records", 10, raising=False)
    monkeypatch.setattr(settings, "import_staging_retention_hours", 24, raising=False)
    for ext, ares in (("CRM-1", "k-a1"), ("CRM-2", "k-a2")):
        created = call(kernel, "POST", "/api/v1/external-references",
                       {"object_type": "client", "external_id": ext, "ares_id": ares}, key=f"ref-{ext}")
        assert created.status_code == 201, created.text
    grant(kernel, "first_name", "last_name")
    return kernel


def upsert(external_id, version=1, **fields):
    return {"external_id": external_id, "operation": "upsert", "source_version": version,
            "fields": fields or {"first_name": "Anna"}}


def stage(env, records, key="job-1", **kwargs):
    return call(env, "POST", "/api/v1/imports", {"object_type": "client", "records": records}, key=key, **kwargs)


def outcomes(response, phase="planned"):
    return [(r["external_id"], r[phase]["outcome"], r[phase]["reason_code"]) for r in response.json()["records"]]


def first_name(env, client_id="k-a1"):
    with env.factory() as db:
        return db.execute(text("SELECT first_name FROM clients WHERE id = :c"), {"c": client_id}).scalar()


@pytest.mark.parametrize("setting,code", [("import_max_records", "IMPORT_LIMIT_POLICY_MISSING"),
                                          ("import_staging_retention_hours", "RETENTION_POLICY_MISSING")])
def test_imports_are_blocked_without_institute_values(imports, monkeypatch, setting, code):
    monkeypatch.setattr(settings, setting, None, raising=False)
    problem(stage(imports, [upsert("CRM-1")]), 503, code)


def test_transport_limits(imports, monkeypatch):
    problem(stage(imports, [upsert("CRM-1")], headers={"Content-Encoding": "gzip"}), 415, "IMPORT_CONTENT_REFUSED")
    big = [upsert("CRM-1", first_name="x" * 30_000)]
    problem(stage(imports, big, key="job-big"), 413, "IMPORT_PAYLOAD_TOO_LARGE")
    many = [upsert(f"CRM-{i}") for i in range(11)]
    problem(stage(imports, many, key="job-many"), 413, "IMPORT_TOO_MANY_RECORDS")


def test_staging_previews_without_effect_and_without_values(imports):
    records = [
        upsert("CRM-1", first_name="Anna"),
        upsert("CRM-9", first_name="Berta"),                       # keine Zuordnung
        upsert("CRM-2", client_classification="Professioneller Kunde"),  # Ares-eigen
        upsert("CRM-2", 2, first_name="Doppelt"),                  # Duplikat im Auftrag
        {"external_id": "CRM-x", "operation": "move", "source_version": 1},  # Form
    ]
    response = stage(imports, records)
    assert response.status_code == 201, response.text
    assert outcomes(response) == [
        ("CRM-1", "apply", None),
        ("CRM-9", "quarantine", "SYNC_MAPPING_MISSING"),
        ("CRM-2", "quarantine", "AUTHORITY_ARES_EXCLUSIVE"),
        ("CRM-2", "reject", "API_BODY_INVALID"),
        ("CRM-x", "reject", "API_BODY_INVALID"),
    ]
    assert "Anna" not in response.text and "Professioneller" not in response.text
    assert first_name(imports) == "Test"


@pytest.mark.parametrize("fields,outcome,code", [
    ({"first_name": None}, "reject", "API_BODY_INVALID"),  # Feldhoheit ja, Validierung nein
    ({"first_name": "=HYPERLINK(\"x\")"}, "reject", "IMPORT_FORMULA_REFUSED"),
    ({"first_name": "@SUM(1)"}, "reject", "IMPORT_FORMULA_REFUSED"),
    ({"language": "FR"}, "quarantine", "CONNECTOR_AUTHORITY_UNAPPROVED"),
])
def test_record_level_rules(imports, fields, outcome, code):
    assert outcomes(stage(imports, [upsert("CRM-1", **fields)])) == [("CRM-1", outcome, code)]


def test_apply_writes_through_the_kernel_and_clears_staging(imports):
    job = stage(imports, [upsert("CRM-1", first_name="Anna"), upsert("CRM-9")]).json()
    applied = call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-1")
    assert applied.status_code == 200, applied.text
    assert outcomes(applied, "applied") == [("CRM-1", "applied", None),
                                            ("CRM-9", "quarantine", "SYNC_MAPPING_MISSING")]
    assert first_name(imports) == "Anna"
    with imports.factory() as db:
        assert db.execute(text("SELECT count(*) FROM import_records WHERE fields_json IS NOT NULL")).scalar() == 0
        ledger = db.execute(text("SELECT operation, fields FROM sync_ledger WHERE ares_object_id = 'k-a1' "
                                 "AND operation = 'update'")).all()
        audit = db.execute(text("SELECT new_value FROM audit_log WHERE table_name = 'clients' "
                                "AND action = 'UPDATE'")).scalar()
        version = db.execute(text("SELECT source_version FROM connector_object_versions")).scalar()
    assert [tuple(r) for r in ledger] == [("update", '["first_name"]')]
    assert audit == f"import:{job['id']}" and version == 1
    replay = call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-1")
    assert replay.status_code == 200 and replay.headers["Idempotent-Replayed"] == "true"
    problem(call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-2"), 409,
            "IMPORT_ALREADY_APPLIED")


def _apply(env, records, key):
    job = stage(env, records, key=f"s-{key}").json()
    return call(env, "POST", f"/api/v1/imports/{job['id']}/apply", key=f"a-{key}")


def test_source_version_orders_changes(imports):
    _apply(imports, [upsert("CRM-1", 5, first_name="Fuenf")], "v5")
    assert outcomes(stage(imports, [upsert("CRM-1", 5, first_name="Nochmal")], key="s-v5b")) == [
        ("CRM-1", "reject", "SYNC_STALE_SOURCE_VERSION")]
    assert outcomes(stage(imports, [upsert("CRM-1", 4, first_name="Alt")], key="s-v4")) == [
        ("CRM-1", "reject", "SYNC_STALE_SOURCE_VERSION")]
    assert outcomes(_apply(imports, [upsert("CRM-1", 6, first_name="Sechs")], "v6"), "applied") == [
        ("CRM-1", "applied", None)]
    assert first_name(imports) == "Sechs"


def test_local_correction_since_last_sync_is_quarantined(imports):
    _apply(imports, [upsert("CRM-1", 1, first_name="Extern")], "v1")
    with imports.factory() as db:
        db.execute(text("UPDATE clients SET first_name = 'Lokal korrigiert', updated_at = 'x' WHERE id = 'k-a1'"))
        db.commit()
    assert outcomes(stage(imports, [upsert("CRM-1", 2, first_name="Neu")], key="s-v2")) == [
        ("CRM-1", "quarantine", "SYNC_CONFLICT_LOCAL_CORRECTION")]
    assert first_name(imports) == "Lokal korrigiert"


def test_apply_rechecks_every_record(imports):
    job = stage(imports, [upsert("CRM-1", first_name="Anna")]).json()
    grant(imports, "first_name", action="revoke")
    applied = call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-r")
    assert outcomes(applied, "applied") == [("CRM-1", "quarantine", "CONNECTOR_AUTHORITY_UNAPPROVED")]
    assert first_name(imports) == "Test"


def test_source_deletion_opens_a_case_and_never_deletes(imports):
    job = stage(imports, [{"external_id": "CRM-2", "operation": "delete", "source_version": 3}]).json()
    assert [(r["planned"]["outcome"], r["planned"]["reason_code"]) for r in job["records"]] == [
        ("case", "SYNC_TOMBSTONE_CASE_OPENED")]
    call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-del")
    with imports.factory() as db:
        case = db.execute(text("SELECT case_type, status, ares_object_id FROM sync_cases")).one()
        client = db.execute(text("SELECT deleted_at, erased_at FROM clients WHERE id = 'k-a2'")).one()
        audit = db.execute(text("SELECT count(*) FROM audit_log WHERE table_name = 'sync_cases'")).scalar()
    assert tuple(case) == ("source_deletion", "open", "k-a2") and tuple(client) == (None, None) and audit == 1


def test_expired_staging_is_purged_and_cannot_be_applied(imports):
    job = stage(imports, [upsert("CRM-1", first_name="Anna")]).json()
    with imports.factory() as db:
        assert import_jobs.purge_staging(db, now=int(time.time()) + 25 * 3600) == 1
        db.execute(text("UPDATE import_jobs SET purge_after = 1"))
        db.commit()
        assert db.execute(text("SELECT count(*) FROM import_records WHERE fields_json IS NOT NULL")).scalar() == 0
    problem(call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="apply-x"), 409,
            "IMPORT_ALREADY_APPLIED")
    assert first_name(imports) == "Test"


def test_jobs_are_visible_only_to_their_source(imports):
    job = stage(imports, [upsert("CRM-1")]).json()
    problem(call(imports, "GET", f"/api/v1/imports/{job['id']}", client_id="core-a"), 404, "API_OBJECT_NOT_FOUND")
    problem(call(imports, "POST", f"/api/v1/imports/{job['id']}/apply", key="k-foreign", client_id="core-a"),
            404, "API_OBJECT_NOT_FOUND")
    assert call(imports, "GET", f"/api/v1/imports/{job['id']}").json()["status"] == "staged"


def test_import_needs_write_scope(imports):
    response = stage(imports, [upsert("CRM-1")], scope="clients:read")
    assert response.status_code == 403
    with imports.factory() as db:
        assert db.execute(text("SELECT count(*) FROM import_jobs")).scalar() == 0
    _ = json
