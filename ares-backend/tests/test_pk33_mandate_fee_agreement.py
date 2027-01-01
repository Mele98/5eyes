"""PK-33 (H-361, 30.12.): Gebuehrenvereinbarung je Mandat.

Befund (fee6d, #1176 @088d861a): Ares hatte keinen Datensatz fuer die mit dem
Kunden vereinbarten Gebuehren; «gemäss Vereinbarung» erschien nie, alles lief
als «Firmenvorgabe». Jetzt: Tabelle ``mandate_fee_agreements`` (versioniert,
Vier-Augen, unveraenderlich nach Freigabe, Pruefwert), API und Maske; Engine,
Prognose, Empfehlungslauf, Backtest und Kostenausweis rechnen mit der am
Stichtag geltenden, freigegebenen Fassung. Ohne Fassung bitgleich wie vorher.

Stichtag der Tests: 2027-01-02 (eingefroren, nie die Wanduhr).
Orakel unabhaengig mit ``fractions.Fraction`` (nie ueber die Produktfunktion).
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import core.customer_terms as ct
import core.fee_agreement as fa
from database import Base, get_db
from models.clients import Client
from models.mandates import Mandate, MandateFeeAgreement
from models.tenant import Tenant
from models.users import User
from services.auth import get_current_user
from tests.pk33_support import add_agreement, mandate_evidence, record_of
from tests.risk_fixture_helpers import noop_lifespan

STICHTAG = dt.date(2027, 1, 2)
NA = ["default_advisory_fee_bps", "custody_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]
# Staffel H-361 PK-33 / H-323 PK-16: 1.00 % bis CHF 1 Mio., 0.80 % darueber, Mindestgebuehr CHF 5'000.
STAFFEL_INPUT = {
    "valid_from": "2027-01-01",
    "fees": {"management_fee_bps": "schedule", **{k: "not_applicable" for k in NA}},
    "schedule": {"mode": "marginal", "tiers": [{"up_to_chf": "1'000'000", "rate_percent": "1.00"},
                                               {"up_to_chf": None, "rate_percent": "0.80"}],
                 "minimum_fee_chf": "5'000", "flat_fee_chf": None},
    "vat_treatment": "plus_vat", "billing_frequency": "quarterly",
    # PK-33c (A1197b P3-3): «unterzeichnete Vereinbarung» nur mit Dokument (``_with`` setzt sie dann).
    "evidence": {"kind": "meeting_minutes", "date": "2026-12-20", "reference": "Ablage 2026/117"},
}
STAFFEL_JSON = json.dumps({"management_fee_bps": None, "not_applicable": NA, "schedule": {
    "applies_to": "management_fee_bps", "currency": "CHF", "mode": "marginal",
    "tiers": [[100_000_000, 100], [None, 80]], "minimum_fee_rappen": 500_000, "flat_fee_rappen": None}})
POLICY_JSON = json.dumps({"management_fee_bps": 120, "not_applicable": NA})


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


def _user(uid, role, tenant="main"):
    return User(id=uid, username=uid, password_hash="h", full_name=uid, role=role, is_active=1, tenant_id=tenant,
                email=f"{uid}@example.test", created_at=_now(), updated_at=_now())


USERS = {
    "adv": _user("pk33-advisor", "advisor"),
    "adv2": _user("pk33-advisor-2", "advisor"),
    "admin": _user("pk33-admin", "admin"),
    "ro": _user("pk33-readonly", "readonly"),
    "root": _user("pk33-root", "super_admin"),
    "f_admin": _user("pk33-foreign-admin", "admin", "t2"),
    "f_adv": _user("pk33-foreign-advisor", "advisor", "t2"),
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from main import app
    import services.mandate_fee_agreements as mfa

    engine = create_engine(f"sqlite:///{tmp_path / 'pk33.db'}", connect_args={"check_same_thread": False})
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with sf() as s:
        for tid in ("main", "t2"):
            s.add(Tenant(id=tid, display_name=tid, slug=tid, created_at=_now(), updated_at=_now(),
                         vat_liable=1, vat_rate_bps=810))
        for u in USERS.values():
            s.add(User(**{c.name: getattr(u, c.name) for c in User.__table__.columns}))
        mids = {}
        for key, owner, tenant in (("own", "pk33-advisor", "main"), ("other", "pk33-advisor", "main"),
                                   ("foreign", "pk33-foreign-advisor", "t2")):
            cid, mid = str(uuid.uuid4()), str(uuid.uuid4())
            s.add(Client(id=cid, client_number=f"C-{cid[:6]}", first_name="T", last_name=key, advisor_id=owner,
                         tenant_id=tenant, created_at=_now(), updated_at=_now()))
            s.add(Mandate(id=mid, client_id=cid, tenant_id=tenant, mandate_number=f"M-{mid[:6]}",
                          mandate_type="Vermögensverwaltung", opened_at=_now(), created_at=_now(), updated_at=_now()))
            mids[key] = mid
        s.commit()
    state = {"user": USERS["adv"]}

    def _db():
        with sf() as s:
            yield s

    monkeypatch.setattr(app.router, "lifespan_context", noop_lifespan)
    monkeypatch.setattr(mfa, "today", lambda: STICHTAG)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    with TestClient(app) as client:
        yield {"client": client, "sf": sf, "mids": mids, "state": state}
    app.dependency_overrides.clear()
    engine.dispose()


def _as(env, key):
    env["state"]["user"] = USERS[key]
    return env["client"]


def _create(env, body=None, mandate="own", who="adv"):
    return _as(env, who).post(f"/mandates/{env['mids'][mandate]}/fee-agreements", json=body or STAFFEL_INPUT)


def _act(env, aid, action, who="admin", mandate="own", **body):
    client = _as(env, who)
    url = f"/mandates/{env['mids'][mandate]}/fee-agreements/{aid}/{action}"
    if action == "withdraw":  # PK-33b: Zurueckziehen begruendet
        body = body or {"reason": "Fassung irrtuemlich erfasst"}
    return client.post(url, json=body) if action in ("reject", "withdraw") else client.post(url)


# --- 1. Ablauf: erfassen -> Vier-Augen-Freigabe -> aktiv -----------------------------------


def test_capture_then_four_eyes_approval_makes_it_active(env):
    resp = _create(env)
    assert resp.status_code == 201, resp.text
    item = resp.json()
    assert item["status"] == "pending_approval" and item["version"] == 1
    assert item["status_label"] == "zur Freigabe" and item["may_approve"] is False and item["may_withdraw"] is True
    assert item["fees"]["schedule"]["tiers"] == [{"up_to_chf": "1'000'000.00", "rate_percent": "1.00"},
                                                {"up_to_chf": None, "rate_percent": "0.80"}]
    assert item["fees"]["schedule"]["minimum_fee_chf"] == "5'000.00"
    # Anzeige: Schweizer Datum und Name, nie ISO oder Kennung
    assert item["valid_from_text"] == "01.01.2027" and item["valid_until_text"] is None
    assert item["evidence_text"] == ("Gesprächsprotokoll vom 20.12.2026 – Kundenbestätigung ausstehend, "
                                     "noch keine Vereinbarung")
    assert item["reference_text"] == "Ablage 2026/117" and "content_sha256" not in item["checksums_text"]
    assert item["checksums_text"] == f"Prüfwert der Fassung {item['content_sha256'][:12]}"
    assert item["fees"]["tier_lines"] == ["bis CHF 1'000'000.00: 1.00 % p.a.", "darüber: 0.80 % p.a.",
                                          "Mindestgebühr CHF 5'000.00 p.a."]
    assert item["created_text"].startswith("pk33-advisor, ") and item["decided_text"] is None
    assert item["fees"]["lines"] == [
        "Beratungsgebühr: nicht anwendbar",
        "Vermögensverwaltungsgebühr: Staffel nach Vermögen, je Stufe (jeder Teil des Vermögens zum Satz seiner Stufe)",
        "Depot-/Verwahrgebühr: nicht anwendbar", "Plattformgebühr: nicht anwendbar",
        "Einrichtungsgebühr: nicht anwendbar", "Einstiegsgebühr: nicht anwendbar",
        "bis CHF 1'000'000.00: 1.00 % p.a.", "darüber: 0.80 % p.a.", "Mindestgebühr CHF 5'000.00 p.a."]
    listed = _as(env, "adv").get(f"/mandates/{env['mids']['own']}/fee-agreements").json()
    assert listed["active_version"] is None and listed["stichtag"] == "2027-01-02"
    # PK-33e (A1197d P3-6): ohne erfasste Firmenvorgabe (keine Policy) keine Behauptung «Firmenvorgabe».
    assert listed["status_text"] == ("Am Stichtag 02.01.2027 gilt keine Gebührenvereinbarung: keine freigegebene "
                                     "Gebührenvereinbarung erfasst.")
    # Beraterin darf nicht freigeben; der Firmen-Admin (zweite Person) schon.
    denied = _act(env, item["id"], "approve", who="adv")
    assert denied.status_code == 403 and denied.json()["detail"]["reason_code"] == "MFA_APPROVER_ROLE"
    ok = _act(env, item["id"], "approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "approved" and ok.json()["decided_by"] == "pk33-admin"
    listed = _as(env, "adv").get(f"/mandates/{env['mids']['own']}/fee-agreements").json()
    assert listed["active_version"] == 1
    # PK-33b (A1197 F1): intern freigegeben, ohne Kundennachweis -- keine «Vereinbarung».
    assert listed["status_text"] == "Am Stichtag 02.01.2027 gilt Fassung 1, intern freigegeben, ohne Kundennachweis."
    assert listed["items"][0]["client_evidence_ok"] is False
    with env["sf"]() as s:
        actions = [r[0] for r in s.execute(text(
            "SELECT action FROM audit_log WHERE table_name = 'mandate_fee_agreements' ORDER BY created_at")).all()]
    assert actions == ["CREATE", "APPROVE"], actions


def test_same_person_cannot_approve_and_decisions_are_final(env):
    created = _create(env, who="admin").json()  # der Admin erfasst selbst
    same = _act(env, created["id"], "approve", who="admin")
    assert same.status_code == 403 and same.json()["detail"]["reason_code"] == "MFA_SAME_PERSON"
    rej = _act(env, created["id"], "reject", reason=" ")
    assert rej.status_code == 403  # auch Ablehnen: nie die erfassende Person
    withdrawn = _act(env, created["id"], "withdraw", who="admin")
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "withdrawn"
    again = _act(env, created["id"], "withdraw", who="admin")
    assert again.status_code == 409 and again.json()["detail"]["reason_code"] == "MFA_NOT_PENDING"


def test_reject_needs_a_reason_and_second_approval_is_409(env):
    a = _create(env).json()
    assert _act(env, a["id"], "reject", reason="").status_code == 422
    rej = _act(env, a["id"], "reject", reason="Satz weicht vom Protokoll ab")
    assert rej.status_code == 200 and rej.json()["status"] == "rejected"
    assert rej.json()["decision_reason"] == "Satz weicht vom Protokoll ab"
    assert _act(env, a["id"], "approve").status_code == 409
    b = _create(env).json()  # nach Ablehnung: neue Fassung moeglich
    assert b["version"] == 2
    assert _act(env, b["id"], "approve").status_code == 200
    second = _act(env, b["id"], "approve")
    assert second.status_code == 409 and "freigegeben" in second.json()["detail"]["message"]


def test_two_concurrent_approvals_one_wins_other_409(env):
    """Zwei Sitzungen lesen die offene Fassung; nur ein bedingtes UPDATE gewinnt."""
    import services.mandate_fee_agreements as mfa

    aid = _create(env).json()["id"]
    admin2 = _user("pk33-admin-2", "admin")
    with env["sf"]() as s:
        s.add(User(**{c.name: getattr(admin2, c.name) for c in User.__table__.columns}))
        s.commit()
    s1, s2 = env["sf"](), env["sf"]()
    try:
        m1, m2 = s1.get(Mandate, env["mids"]["own"]), s2.get(Mandate, env["mids"]["own"])
        r2 = s2.get(MandateFeeAgreement, aid)  # zweite Sitzung sieht «offen»
        assert r2.status == "pending_approval"
        mfa.approve_agreement(s1, USERS["admin"], m1, aid)
        s1.commit()
        with pytest.raises(mfa.MandateFeeAgreementError) as lost:
            mfa._decide(s2, r2, admin2, "approved", None)
        assert lost.value.status_code == 409
    finally:
        s1.close()
        s2.close()
    with env["sf"]() as s:
        row = s.get(MandateFeeAgreement, aid)
        assert row.status == "approved" and row.decided_by == "pk33-admin"


def test_pending_exists_is_409_and_withdraw_by_creator(env):
    a = _create(env).json()
    dup = _create(env)
    assert dup.status_code == 409 and dup.json()["detail"]["reason_code"] == "MFA_PENDING_EXISTS"
    assert _act(env, a["id"], "withdraw", who="adv").status_code == 200


# --- 2. Unveraenderlich nach Freigabe ----------------------------------------------------


@pytest.mark.parametrize("sql", [
    "UPDATE mandate_fee_agreements SET fee_model_json = '{}' WHERE id = :id",
    "UPDATE mandate_fee_agreements SET valid_until = '2027-12-31' WHERE id = :id",
    "UPDATE mandate_fee_agreements SET status = 'withdrawn' WHERE id = :id",
    "UPDATE mandate_fee_agreements SET content_sha256 = 'x' WHERE id = :id",
    "UPDATE mandate_fee_agreements SET decision_sha256 = 'x' WHERE id = :id",
    "UPDATE mandate_fee_agreements SET evidence_document_id = 'x' WHERE id = :id",
    "DELETE FROM mandate_fee_agreements WHERE id = :id",
])
def test_approved_agreement_is_immutable_in_the_database(env, sql):
    aid = _create(env).json()["id"]
    assert _act(env, aid, "approve").status_code == 200
    with env["sf"]() as s, pytest.raises(Exception) as exc:
        s.execute(text(sql), {"id": aid})
        s.commit()
    assert "immutable" in str(exc.value)


def test_pending_agreement_content_is_immutable_too(env):
    aid = _create(env).json()["id"]
    with env["sf"]() as s, pytest.raises(Exception) as exc:
        s.execute(text("UPDATE mandate_fee_agreements SET evidence_reference = 'x' WHERE id = :id"), {"id": aid})
        s.commit()
    assert "immutable" in str(exc.value)


def test_trigger_columns_match_the_migration():
    import pathlib
    import runpy

    from models.mandates import MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS

    from models.mandates import MANDATE_FEE_AGREEMENT_DECISION_CHECK

    versions = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions"
    ns = runpy.run_path(str(versions / "b4e7d2a9c6f1_pk33_mandate_fee_agreements.py"))
    assert ns["down_revision"] == "e8f1c5a9d3b6"
    # PK-33b: die Folgerevision fuehrt Spalten, Trigger und Entscheid-Regel nach.
    nb = runpy.run_path(str(versions / "c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py"))
    assert tuple(nb["IMMUTABLE_COLUMNS"]) == MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS
    assert nb["DECISION_CHECK"] == MANDATE_FEE_AGREEMENT_DECISION_CHECK
    assert nb["down_revision"] == "b4e7d2a9c6f1"
    assert tuple(ns["IMMUTABLE_COLUMNS"]) + ("evidence_document_id",) == MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS
    assert set(MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS) == set(fa.MANDATE_AGREEMENT_CONTENT_FIELDS) | {
        "id", "content_sha256"}


# --- 3. Ungueltige Eingaben: 413 / 422 ------------------------------------------------------


def _with(**changes):
    body = json.loads(json.dumps(STAFFEL_INPUT))
    for path, value in changes.items():
        target = body
        keys = path.split("__")
        for key in keys[:-1]:
            target = target[int(key)] if isinstance(target, list) else target[key]
        last = keys[-1]
        if isinstance(target, list):
            target[int(last)] = value
        elif path == "evidence__document_id" and "evidence__kind" not in changes:
            target[last] = value  # PK-33c: ein Dokument -> «unterzeichnete Vereinbarung»
            target["kind"] = "signed_agreement" if value else target["kind"]
        elif value is ...:
            target.pop(last, None)
        else:
            target[last] = value
    return body


INVALID = {
    "negativer Satz": _with(schedule__tiers__0__rate_percent="-1.00"),
    "negativer linearer Satz": _with(fees__custody_fee_bps="-0.10"),
    "drei Nachkommastellen": _with(schedule__tiers__1__rate_percent="0.805"),
    "ueber 100 %": _with(schedule__tiers__1__rate_percent="100.01"),
    "Zahl statt Text": _with(schedule__tiers__1__rate_percent=0.8),
    "Komma statt Punkt": _with(schedule__tiers__1__rate_percent="0,80"),
    "Exponent": _with(schedule__tiers__1__rate_percent="8e-1"),
    "Staffel nicht monoton": _with(schedule__tiers=[{"up_to_chf": "1000000", "rate_percent": "1.00"},
                                                    {"up_to_chf": "500000", "rate_percent": "0.90"},
                                                    {"up_to_chf": None, "rate_percent": "0.80"}]),
    "Staffel gleiche Grenze": _with(schedule__tiers=[{"up_to_chf": "1000000", "rate_percent": "1.00"},
                                                     {"up_to_chf": "1000000", "rate_percent": "0.90"},
                                                     {"up_to_chf": None, "rate_percent": "0.80"}]),
    "letzte Stufe begrenzt": _with(schedule__tiers__1__up_to_chf="2000000"),
    "negative Mindestgebuehr": _with(schedule__minimum_fee_chf="-5000"),
    "Gueltig bis vor ab": _with(valid_until="2026-12-31"),
    "Datum ungueltig": _with(valid_from="2027-02-30"),
    "Nachweis in der Zukunft": _with(evidence__date="2027-01-03"),
    # PK-33b (A1197 F1/F4): kein eingetippter Pruefwert, Dokument muss gebunden
    # sein, Gueltigkeit plausibel und nicht vor dem Nachweis.
    "Pruefwert eingetippt": _with(evidence__document_sha256="a" * 64),
    "Dokument unbekannt": _with(evidence__document_id="weg"),
    "Protokoll mit Dokument": _with(evidence__kind="meeting_minutes", evidence__document_id="weg"),
    "rueckdatiert": _with(valid_from="2026-12-19"),
    "vor 2000": _with(valid_from="1999-12-31", evidence__date="1999-12-31"),
    "ueber 10 Jahre": _with(valid_from="2037-01-03"),
    "Ende ueber 10 Jahre": _with(valid_until="2037-01-03"),
    "2099": _with(valid_from="2099-01-01"),
    "unbekanntes Feld": _with(contract_template="x"),
    "unvollstaendig": _with(fees={"management_fee_bps": "schedule"}),
    "Staffel auf Depotgebuehr": _with(fees={"custody_fee_bps": "schedule", "management_fee_bps": "0.50",
                                            **{k: "not_applicable" for k in NA if k != "custody_fee_bps"}}),
    "MWST inkl.": _with(vat_treatment="incl_vat"),
    "Erhebung unbekannt": _with(billing_frequency="weekly"),
    "Referenz fehlt": _with(evidence__reference=" "),
    **{f"Steuerzeichen U+{ord(ch):04X}": _with(evidence__reference=f"Ablage{ch}117")
       for ch in ("\u202e", "\u2066", "\u200f", "\u200b", "\u0007", "\u2028", "\u00ad", "\ufeff")},
    "Referenz zu lang": _with(evidence__reference="x" * 201),
}


@pytest.mark.parametrize("name", sorted(INVALID))
def test_invalid_input_is_422_and_nothing_is_written(env, name):
    resp = _create(env, INVALID[name])
    assert resp.status_code == 422, (name, resp.text)
    detail = resp.json()["detail"]
    assert detail["reason_code"].startswith("MFA_") and detail["message"]
    with env["sf"]() as s:
        assert s.query(MandateFeeAgreement).count() == 0


def test_boundary_inputs_are_accepted_exactly(env):
    body = _with(evidence__date="2027-01-02", valid_from="2027-01-02", valid_until="2037-01-02",
                 schedule__tiers__1__rate_percent="100", evidence__reference="x" * 200)
    resp = _create(env, body)
    assert resp.status_code == 201, resp.text
    assert resp.json()["fees"]["schedule"]["tiers"][1]["rate_percent"] == "100.00"


def test_oversized_body_is_413(env):
    big = _with(evidence__reference="x" * 20_000)
    resp = _create(env, big)
    assert resp.status_code == 413 and resp.json()["detail"]["reason_code"] == "MFA_BODY_TOO_LARGE"


def test_overlap_is_422_and_a_change_is_a_new_version(env):
    v1 = _create(env, _with(valid_from="2026-01-01", evidence__date="2025-12-20")).json()
    assert _act(env, v1["id"], "approve").status_code == 200
    overlap = _create(env, _with(valid_from="2027-03-01"))
    assert overlap.status_code == 422 and overlap.json()["detail"]["reason_code"] == "MFA_OVERLAP"
    same_start = _create(env, _with(valid_from="2026-01-01", evidence__date="2025-12-20", supersedes_version=1))
    assert same_start.status_code == 422 and same_start.json()["detail"]["reason_code"] == "MFA_SUPERSEDES"
    v2 = _create(env, _with(valid_from="2027-03-01", supersedes_version=1,
                            schedule__tiers__1__rate_percent="0.70"))
    assert v2.status_code == 201, v2.text
    assert v2.json()["supersedes_version"] == 1
    assert _act(env, v2.json()["id"], "approve").status_code == 200
    with env["sf"]() as s:
        from services.portfolio_engine_payload import mandate_fee_agreement_records

        records = mandate_fee_agreement_records(s, env["mids"]["own"])
    for day, version in (("2027-02-28", 1), ("2027-03-01", 2)):  # Abloesung +-1 Tag
        rec, reason = fa.select_active_mandate_agreement(records, day)
        assert rec["version"] == version and reason == "active", day
    # Die abgeloeste Fassung kann nicht ein zweites Mal ersetzt werden.
    again = _create(env, _with(valid_from="2027-06-01", supersedes_version=1))
    assert again.status_code == 422 and again.json()["detail"]["reason_code"] == "MFA_SUPERSEDES"


# --- 4. Mandantentrennung und Rollen ---------------------------------------------------------


def _routes(env, aid):
    m = env["mids"]["own"]
    return [("get", f"/mandates/{m}/fee-agreements", None), ("post", f"/mandates/{m}/fee-agreements", STAFFEL_INPUT),
            ("get", f"/mandates/{m}/fee-agreements/{aid}", None),
            ("post", f"/mandates/{m}/fee-agreements/{aid}/approve", None),
            ("post", f"/mandates/{m}/fee-agreements/{aid}/reject", {"reason": "x"}),
            ("post", f"/mandates/{m}/fee-agreements/{aid}/withdraw", {"reason": "x"})]


@pytest.mark.parametrize("who", ["f_admin", "f_adv", "adv2"])
def test_foreign_access_is_a_neutral_404_on_every_route(env, who):
    aid = _create(env).json()["id"]
    for method, url, body in _routes(env, aid):
        client = _as(env, who)
        resp = getattr(client, method)(url, json=body) if body is not None else getattr(client, method)(url)
        assert resp.status_code == 404, (who, url, resp.text)
        assert resp.json()["detail"] == "Mandat nicht gefunden", resp.text
    with env["sf"]() as s:
        assert s.get(MandateFeeAgreement, aid).status == "pending_approval"
        assert s.query(MandateFeeAgreement).count() == 1


def test_agreement_of_another_mandate_is_404(env):
    other = _create(env, mandate="other").json()["id"]
    m = env["mids"]["own"]
    for url in (f"/mandates/{m}/fee-agreements/{other}", f"/mandates/{m}/fee-agreements/{other}/approve"):
        client = _as(env, "admin")
        resp = client.get(url) if url.endswith(other) else client.post(url)
        assert resp.status_code == 404 and resp.json()["detail"]["reason_code"] == "MFA_NOT_FOUND"


def test_platform_role_is_blocked_on_every_route(env):
    aid = _create(env).json()["id"]
    for method, url, body in _routes(env, aid) + [("get", "/mandate-fee-agreements/terms", None)]:
        client = _as(env, "root")
        resp = getattr(client, method)(url, json=body) if body is not None else getattr(client, method)(url)
        assert resp.status_code == 403, (url, resp.text)
        assert resp.json()["detail"]["reason_code"] == "MFA_PLATFORM_ROLE"


def test_readonly_reads_but_never_writes(env):
    aid = _create(env).json()["id"]
    ro = _as(env, "ro")
    assert ro.get(f"/mandates/{env['mids']['own']}/fee-agreements").status_code == 200
    assert _create(env, who="ro").status_code == 403
    assert _act(env, aid, "approve", who="ro").status_code == 403
    assert _act(env, aid, "withdraw", who="ro").status_code == 403


def test_tenant_comes_from_the_token_and_must_match_the_mandate(env):
    """Der Mandant der Fassung ist der der Anmeldung; die Datenbank prueft ihn
    gegen das Mandat (INSERT-Guard): eine Zeile mit fremdem Mandanten scheitert."""
    aid = _create(env).json()["id"]
    with env["sf"]() as s:
        source = s.get(MandateFeeAgreement, aid)
        assert source.tenant_id == "main"
        values = {c.name: getattr(source, c.name) for c in MandateFeeAgreement.__table__.columns}
    with env["sf"]() as s, pytest.raises(Exception) as exc:
        s.add(MandateFeeAgreement(**dict(values, id=str(uuid.uuid4()), version=9, tenant_id="t2")))
        s.flush()
    assert "MANDATE_EVIDENCE_TENANT_MISMATCH" in str(exc.value)


# --- 5. Rechnung: Orakel (Fraction), Stichtag, Herkunft -------------------------------------


class _Policy:
    id, version, fee_model_json = "pol-1", 3, POLICY_JSON


def _oracle_fee(basis_chf: Fraction) -> Fraction:
    """Jahresgebuehr der Staffel unabhaengig: marginal 1 % / 0.8 %, Minimum 5'000."""
    tier = Fraction(1, 100) * min(basis_chf, 1_000_000) + Fraction(8, 1000) * max(basis_chf - 1_000_000, 0)
    return max(tier, Fraction(5_000))


def _round_half_up(x: Fraction) -> int:
    return int((x * 2 + 1) // 2)


@pytest.mark.parametrize("basis_chf,expected_bps", [(2_500_000, 88), (300_000, 167), (500_000, 100),
                                                    (499_999, 100), (1_000_000, 100), (1_000_001, 100)])
def test_forecast_basis_uses_the_agreed_schedule_exactly(env, basis_chf, expected_bps):
    from core.fee_schedule import annual_fee_rappen
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    fee = _oracle_fee(Fraction(basis_chf))
    assert _round_half_up(fee / basis_chf * 10_000) == expected_bps  # Orakel gegen Handrechnung
    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=basis_chf * 100,
                                            basis_currency="CHF")
    assert basis["status"] == fa.FORECAST_COST_NET and basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE
    assert basis["fee_schedule"]["effective_bps"] == expected_bps
    assert basis["annual_cost_bps"] == expected_bps
    assert basis["source"] == fa.MANDATE_AGREEMENT_SOURCE
    assert basis["agreement_record"] == {"kind": "mandate_fee_agreement", "id": row.id, "mandate_id": row.mandate_id,
                                         "version": 1, "record_sha256": row.content_sha256}
    assert basis["label"].startswith("nach Mandatsgebühren gemäss Vereinbarung (Mandat)")
    assert "zzgl. MWST 8.1 %" in basis["label"]
    agreement = fa.parse_fee_model_json(STAFFEL_JSON)
    assert annual_fee_rappen(agreement, basis_chf * 100) == _round_half_up(fee * 100)  # auf den Rappen


def test_flat_fee_and_whole_mode_oracle(env):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    flat = json.dumps({"management_fee_bps": None, "not_applicable": NA, "schedule": {
        "applies_to": "management_fee_bps", "currency": "CHF", "mode": "whole",
        "tiers": [[50_000_000, 60], [None, 50]], "minimum_fee_rappen": None, "flat_fee_rappen": 120_000}})
    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], flat)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        for chf, tier_pct in ((400_000, Fraction(60, 10_000)), (500_000, Fraction(60, 10_000)),
                              (500_001, Fraction(50, 10_000))):
            fee = tier_pct * chf + 1_200  # whole: ganzes Vermoegen zum Satz der Stufe, plus Pauschale
            basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=chf * 100,
                                                basis_currency="CHF")
            assert basis["fee_schedule"]["effective_bps"] == _round_half_up(fee / chf * 10_000), chf


@pytest.mark.parametrize("valid_from,valid_until,active", [
    ("2027-01-02", None, True), ("2027-01-03", None, False), ("2027-01-01", None, True),
    ("2026-01-01", "2027-01-01", False), ("2026-01-01", "2027-01-02", True), ("2026-01-01", "2027-01-03", True),
])
def test_validity_at_the_stichtag_plus_minus_one_day(env, valid_from, valid_until, active):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], STAFFEL_JSON, valid_from=valid_from, valid_until=valid_until)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=250_000_000, basis_currency="CHF")
    if active:
        assert basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE and basis["annual_cost_bps"] == 88
        assert "gilt am Stichtag" not in basis["note"]
    else:
        assert basis["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY and basis["annual_cost_bps"] == 120
        assert "agreement_record" not in basis
        reason = "gilt erst ab einem späteren Datum" if valid_from > "2027-01-02" else "ist abgelaufen"
        assert f"Die Gebührenvereinbarung des Mandats gilt am Stichtag 02.01.2027 nicht (die erfasste " \
               f"Gebührenvereinbarung {reason}); gerechnet ist mit der Firmenvorgabe." in basis["note"]
        assert "2027-01-02" not in basis["note"]  # nie ISO im Kundentext


def test_without_agreement_everything_is_bit_identical(env):
    from services.portfolio_engine_payload import (
        forecast_cost_basis_for_wealth, mandate_forecast_cost_basis, mandate_run_fee_fields, mandate_vat_setting,
    )

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        for basis_rappen in (None, 250_000_000):
            new = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=basis_rappen,
                                              basis_currency="CHF")
            old = forecast_cost_basis_for_wealth(POLICY_JSON, mandate_vat_setting(s, m),
                                                 fa.policy_basis_origin(POLICY_JSON), basis_rappen=basis_rappen,
                                                 basis_currency="CHF")
            assert json.dumps(new, sort_keys=True) == json.dumps(old, sort_keys=True)
        fields = mandate_run_fee_fields(s, m, _Policy(), STICHTAG)
    assert fields == {"fee_assumptions_json": POLICY_JSON, "fee_origin_json": fa.run_fee_origin_evidence(
        fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON, version=3)}


@pytest.mark.parametrize("status", ["pending_approval", "rejected", "withdrawn"])
def test_unapproved_versions_never_count(env, status):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], STAFFEL_JSON, status=status)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=250_000_000, basis_currency="CHF")
    assert basis["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY and "gilt am Stichtag" not in basis["note"]


def test_vat_treatment_must_match_the_firm(env):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], STAFFEL_JSON, vat_treatment="no_vat")
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=250_000_000, basis_currency="CHF")
        assert basis["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY
        # PK-33e (A1197d P2-1): im Kundentext die Tatsache, nie der interne Konfigurationsgrund.
        assert basis["note"].endswith("Die Gebührenvereinbarung des Mandats gilt am Stichtag 02.01.2027 nicht; "
                                      "gerechnet ist mit der Firmenvorgabe.")
        assert "MWST-Einstellung" not in basis["note"] and "MWST-Behandlung" not in basis["note"]
        s.execute(text("UPDATE tenants SET vat_liable = 0, vat_rate_bps = NULL WHERE id = 'main'"))
        s.commit()
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=250_000_000, basis_currency="CHF")
    assert basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE and basis["label"].endswith("0.88 % p.a.")


def test_run_origin_needs_the_approved_record_of_this_mandate(env):
    from types import SimpleNamespace

    from services.portfolio_engine_payload import mandate_run_fee_fields, run_fee_origin_for

    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        other = add_agreement(s, env["mids"]["other"], STAFFEL_JSON)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        fields = mandate_run_fee_fields(s, m, _Policy(), STICHTAG)
        assert fields["fee_assumptions_json"] == STAFFEL_JSON
        ev = json.loads(fields["fee_origin_json"])
        assert ev == {"v": 1, "kind": "mandate_fee_agreement", "id": row.id, "version": 1, "mandate_id": m.id,
                      "fee_agreement_sha256": fa.agreement_record_sha256(STAFFEL_JSON),
                      "record_sha256": row.content_sha256}

        def run(evidence, mandate_id=m.id):
            return SimpleNamespace(fee_origin_json=evidence, fee_assumptions_json=STAFFEL_JSON,
                                   mandate_id=mandate_id, policy_id="pol-1")

        assert run_fee_origin_for(s, run(fields["fee_origin_json"]), m.id) == fa.FEE_ORIGIN_AGREED_MANDATE
        # Beleg auf die Fassung eines anderen Mandats, fremdes Mandat, unbekannte Kennung.
        assert run_fee_origin_for(s, run(mandate_evidence(other)), m.id) == fa.FEE_ORIGIN_UNDOCUMENTED
        assert run_fee_origin_for(s, run(fields["fee_origin_json"]), env["mids"]["other"]) == \
            fa.FEE_ORIGIN_UNDOCUMENTED
        assert run_fee_origin_for(s, run(fields["fee_origin_json"].replace(row.id, "weg")), m.id) == \
            fa.FEE_ORIGIN_UNDOCUMENTED
        # Datensatz veraendert (Trigger umgangen): Pruefwert passt nicht mehr.
        s.execute(text("DROP TRIGGER trg_mandate_fee_agreements_immutable"))
        s.execute(text("UPDATE mandate_fee_agreements SET evidence_reference = 'manipuliert' WHERE id = :id"),
                  {"id": row.id})
        s.commit()
        # PK-33b (A1197 F2) / PK-33c (A1197b P1-1): fail-closed statt stillem Rueckfall,
        # auch beim Lesen der Lauf-Herkunft.
        from services.portfolio_engine_payload import MandateFeeAgreementIntegrityFailed

        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            run_fee_origin_for(s, run(fields["fee_origin_json"]), m.id)

        with pytest.raises(MandateFeeAgreementIntegrityFailed) as blocked:
            mandate_run_fee_fields(s, m, _Policy(), STICHTAG)
        assert blocked.value.status_code == 409 and blocked.value.detail["reason_code"] == "MFA_INTEGRITY_FAILED"


def test_strategy_basis_points_at_the_record_and_is_checked_on_read(env):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis, strategy_basis_origin_for

    with env["sf"]() as s:
        add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        basis = mandate_forecast_cost_basis(s, m, _Policy(), STICHTAG, basis_rappen=250_000_000, basis_currency="CHF")
        assert strategy_basis_origin_for(s, m.id, None, basis) == fa.FEE_ORIGIN_AGREED_MANDATE
        assert strategy_basis_origin_for(s, env["mids"]["other"], None, basis) == fa.FEE_ORIGIN_UNDOCUMENTED
        forged = dict(basis, agreement_record=dict(basis["agreement_record"], record_sha256="0" * 64))
        assert strategy_basis_origin_for(s, m.id, None, forged) == fa.FEE_ORIGIN_UNDOCUMENTED
        missing = dict(basis, agreement_record=dict(basis["agreement_record"], id="weg"))
        assert strategy_basis_origin_for(s, m.id, None, missing) == fa.FEE_ORIGIN_UNDOCUMENTED


def test_content_sha_covers_every_content_field():
    base = {k: f"v-{k}" for k in fa.MANDATE_AGREEMENT_CONTENT_FIELDS} | {"version": 1}
    sha = fa.mandate_agreement_content_sha256(base)
    assert sha == fa.mandate_agreement_content_sha256(dict(base))
    for key in fa.MANDATE_AGREEMENT_CONTENT_FIELDS:
        changed = dict(base, **{key: 2 if key == "version" else base[key] + "x"})
        assert fa.mandate_agreement_content_sha256(changed) != sha, key


def test_texts_come_from_customer_terms_only():
    terms = __import__("services.mandate_fee_agreements", fromlist=["terms_out"]).terms_out()
    assert terms["labels"] == ct.MANDATE_FEE_AGREEMENT_LABELS
    assert dict(terms["vat_treatments"]) == ct.MANDATE_FEE_VAT_LABELS
    assert set(ct.MANDATE_FEE_AGREEMENT_REASONS) == {fa.MANDATE_AGREEMENT_NONE, fa.MANDATE_AGREEMENT_NOT_YET_VALID,
                                                     fa.MANDATE_AGREEMENT_EXPIRED, fa.MANDATE_AGREEMENT_CONFLICT,
                                                     fa.MANDATE_AGREEMENT_VAT_CONFLICT,
                                                     fa.MANDATE_AGREEMENT_INTEGRITY_FAILED}
    for text_value in json.dumps(terms, ensure_ascii=False).split('"'):
        assert "ß" not in text_value and "Vertrag erstellen" not in text_value
    assert "erstellt keinen Vertrag" in ct.MANDATE_FEE_AGREEMENT_LABELS["intro"]


# --- 6. Veraltung: nur die Freigabe macht bisherige Entscheide STALE ------------------------


def _draft_envelope(env, mandate="own"):
    eid = f"env-{uuid.uuid4()}"
    with env["sf"]() as s:
        s.execute(text(
            "INSERT INTO advisory_decision_envelopes (id, tenant_id, mandate_id, schema_version, status, locale, "
            "base_currency, created_at, created_by, optimistic_version, freshness_status) VALUES "
            "(:id, 'main', :m, 'ares/advisory-envelope/2', 'DRAFT', 'de-CH', 'CHF', :n, 'pk33-advisor', 1, 'UNKNOWN')"),
            {"id": eid, "m": env["mids"][mandate], "n": _now()})
        s.commit()
    return eid


def _freshness(env, eid):
    with env["sf"]() as s:
        status = s.execute(text("SELECT freshness_status FROM advisory_decision_envelopes WHERE id = :id"),
                           {"id": eid}).scalar_one()
        kinds = [r[0] for r in s.execute(text(
            "SELECT source_kind FROM advisory_invalidation_events WHERE envelope_id = :id"), {"id": eid}).all()]
    return status, kinds


def test_capture_reject_withdraw_keep_decisions_fresh_and_approval_marks_stale(env):
    from core.fx_freshness import FRESHNESS_CAUSE_TEXTS

    own, other = _draft_envelope(env), _draft_envelope(env, "other")
    a = _create(env).json()
    assert _act(env, a["id"], "reject", reason="Protokoll fehlt").status_code == 200
    b = _create(env).json()
    assert _act(env, b["id"], "withdraw", who="adv").status_code == 200
    c = _create(env).json()
    assert _freshness(env, own) == ("UNKNOWN", [])  # Querschnitt: nichts davon rechnet (kein Ereignis)
    assert _act(env, c["id"], "approve").status_code == 200
    assert _freshness(env, own) == ("STALE", ["fee_agreement"])
    assert _freshness(env, other) == ("UNKNOWN", [])  # anderes Mandat unberuehrt
    assert FRESHNESS_CAUSE_TEXTS["fee_agreement"].startswith("Gebührenvereinbarung des Mandats freigegeben")


def test_vat_treatment_must_fit_the_firm_at_capture_and_approval(env):
    """G5-Befund: «zzgl. MWST» bei einer nicht steuerpflichtigen Firma rechnete nie
    (Ruecksprung auf die Firmenvorgabe). Jetzt: Vorbelegung passend zur Firma, 422
    beim Erfassen, erneute Pruefung bei der Freigabe."""
    m = env["mids"]["own"]
    assert _as(env, "adv").get(f"/mandates/{m}/fee-agreements").json()["vat_default"] == "plus_vat"
    wrong = _create(env, _with(vat_treatment="no_vat"))
    assert wrong.status_code == 422 and wrong.json()["detail"]["reason_code"] == "MFA_VAT_TREATMENT"
    assert "«zuzüglich MWST»" in wrong.json()["detail"]["message"]
    aid = _create(env).json()["id"]
    with env["sf"]() as s:
        s.execute(text("UPDATE tenants SET vat_liable = 0, vat_rate_bps = NULL WHERE id = 'main'"))
        s.commit()
    assert _as(env, "adv").get(f"/mandates/{m}/fee-agreements").json()["vat_default"] == "no_vat"
    late = _act(env, aid, "approve")
    assert late.status_code == 422 and late.json()["detail"]["reason_code"] == "MFA_VAT_TREATMENT"
    with env["sf"]() as s:
        assert s.get(MandateFeeAgreement, aid).status == "pending_approval"


@pytest.mark.parametrize("status", ["pending_approval", "rejected", "withdrawn"])
def test_run_origin_of_an_unapproved_record_is_undocumented(env, status):
    """Mutationsbefund M1: ein Beleg auf eine nicht freigegebene Fassung zaehlt nie
    als «gemäss Vereinbarung» (Lauf und Strategiebasis)."""
    from types import SimpleNamespace

    from services.portfolio_engine_payload import run_fee_origin_for, strategy_basis_origin_for

    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, status=status)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        run = SimpleNamespace(fee_origin_json=mandate_evidence(row), fee_assumptions_json=STAFFEL_JSON,
                              mandate_id=m.id, policy_id="pol-1")
        assert run_fee_origin_for(s, run, m.id) == fa.FEE_ORIGIN_UNDOCUMENTED
        basis = {"status": fa.FORECAST_COST_NET, "fee_agreement_sha256": fa.agreement_record_sha256(STAFFEL_JSON),
                 "agreement_record": fa.mandate_agreement_reference(record_of(row))}
        assert strategy_basis_origin_for(s, m.id, None, basis) != fa.FEE_ORIGIN_AGREED_MANDATE
