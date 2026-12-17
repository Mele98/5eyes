"""H285-10: firmenweite Wechselkurse aendert nur ein Admin; grosse Spruenge
nur mit Vier-Augen-Entscheid.

Audit: ein einzelner Berater setzte USD 0.88 -> 0.44 (HTTP 200); das
Beratungsvermoegen eines Kunden fiel um CHF 88'000, alle Strategien mit USD
wurden veraltet. Jetzt:

* Berater: nur einen bestehenden Kurs unveraendert bestaetigen
  (``FX_RATE_CHANGE_ADMIN_ONLY`` sonst);
* Admin: Aenderung bis 10 % direkt (auditiert: alt/neu/Person), darueber
  ``FX_RATE_DUAL_CONTROL_REQUIRED``;
* Vier-Augen-Aktion ``fx_rate_change``: Antrag Admin A, Freigabe Admin B,
  an den Kurs zum Antragszeitpunkt gebunden.

Kurse sind synthetische Testvektoren, Personen fiktiv.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.fx_rate import FXRate  # noqa: E402
from models.review import AuditLog  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402

NOW = "2026-12-14T08:00:00.000Z"
POLICY = json.dumps({"request_ttl_seconds": 3600, "roles": {"fx_rate_change": ["admin"]}})
PEOPLE = {
    "adm-a": "admin", "adm-b": "admin", "adv": "advisor", "pm": "portfolio_management",
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'h285_10.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with factory() as db:
        for uid, role in PEOPLE.items():
            db.add(User(id=uid, tenant_id="t-a", username=uid, password_hash="x", full_name=f"Person {uid}",
                        role=role, is_active=1, created_at=NOW, updated_at=NOW))
        db.commit()
    acting = {"uid": "adv"}

    def override_db():
        with factory() as session:
            yield session

    def override_user():
        with factory() as session:
            return session.get(User, acting["uid"])

    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    with TestClient(app) as client:
        def call(uid, method, path, body=None):
            acting["uid"] = uid
            return client.request(method, path, json=body)
        yield call, factory
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _put(call, uid, currency, rate, confirm=True):
    return call(uid, "PUT", "/fx-rates", {"rates": [{
        "currency": currency, "rate": rate, "source": "Manual", "confirm_current": confirm}]})


def _current(factory, currency):
    with factory() as db:
        rows = db.query(FXRate).filter(FXRate.currency == currency, FXRate.is_current == 1).all()
    return [r.rate_x10000 for r in rows]


def _reason(response):
    return response.json()["detail"]["reason_code"]


def test_advisor_cannot_change_a_firm_wide_rate(env):
    call, factory = env
    response = _put(call, "adv", "USD", 0.44)
    assert response.status_code == 403, response.text
    assert _reason(response) == "FX_RATE_CHANGE_ADMIN_ONLY"
    assert "nur von einem Firmen-Admin geändert" in response.json()["detail"]["message"]
    assert _current(factory, "USD") == []
    # auch eine kleine Aenderung (0.88 -> 0.89) und der erste belegte Kurs
    assert _reason(_put(call, "adv", "USD", 0.89)) == "FX_RATE_CHANGE_ADMIN_ONLY"
    assert _reason(_put(call, "adv", "USD", 0.88)) == "FX_RATE_CHANGE_ADMIN_ONLY"


def test_advisor_may_confirm_an_existing_rate_unchanged(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    confirmed = _put(call, "adv", "USD", 0.88)
    assert confirmed.status_code == 200, confirmed.text
    assert _current(factory, "USD") == [8800]
    with factory() as db:
        last = db.query(AuditLog).filter(AuditLog.table_name == "fx_rates").order_by(AuditLog.sequence.desc()).first()
    assert (last.user_id, last.action) == ("adv", "APPROVE")


def test_admin_changes_within_the_band_with_audit(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    changed = _put(call, "adm-a", "USD", 0.95, confirm=False)  # +7.95 %
    assert changed.status_code == 200, changed.text
    assert _current(factory, "USD") == [9500]
    with factory() as db:
        last = db.query(AuditLog).filter(AuditLog.table_name == "fx_rates").order_by(AuditLog.sequence.desc()).first()
    assert (last.user_id, last.action, last.field_name, last.old_value, last.new_value) == (
        "adm-a", "UPSERT", "USD", "0.8800", "0.9500")


def test_admin_large_jump_needs_four_eyes(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    jump = _put(call, "adm-a", "USD", 0.44)
    assert jump.status_code == 409, jump.text
    detail = jump.json()["detail"]
    assert detail["reason_code"] == "FX_RATE_DUAL_CONTROL_REQUIRED"
    assert detail["previous_rate"] == "0.8800" and detail["rate"] == "0.4400"
    assert "weicht um 50,0 %" in detail["message"] and "Vier-Augen" in detail["message"]
    assert _current(factory, "USD") == [8800]
    # Grenze exakt 10 % ist noch direkt zulaessig, 10.01 % nicht.
    assert _put(call, "adm-a", "USD", 0.968, confirm=False).status_code == 200
    assert _reason(_put(call, "adm-a", "USD", 0.8711, confirm=False)) == "FX_RATE_DUAL_CONTROL_REQUIRED"


def test_first_attested_rate_has_no_band_but_the_next_jump_is_bounded(env):
    call, factory = env
    # Ein Ersatzkurs ist kein belegter Kurs und kein Massstab (N-909-01); den
    # ersten belegten Kurs erfasst nur ein Admin (auditiert).
    assert _put(call, "adm-a", "USD", 0.80).status_code == 200
    assert _current(factory, "USD") == [8000]
    assert _reason(_put(call, "adm-a", "USD", 0.44)) == "FX_RATE_DUAL_CONTROL_REQUIRED"
    assert _current(factory, "USD") == [8000]


def test_four_eyes_request_and_approval_apply_the_rate(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    created = call("adm-a", "POST", "/admin/dual-control/requests", {
        "action": "fx_rate_change", "params": {"currency": "usd", "rate": "0.44", "source": "", "notes": "Test"}})
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    assert created.json()["params"]["previous_rate_x10000"] == 8800
    assert _current(factory, "USD") == [8800]  # Antrag wirkt noch nicht
    same = call("adm-a", "POST", f"/admin/dual-control/requests/{request_id}/approve")
    assert same.status_code == 403 and _reason(same) == "DUAL_CONTROL_SAME_PERSON"
    approved = call("adm-b", "POST", f"/admin/dual-control/requests/{request_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["result"] == {"currency": "USD", "rate": "0.4400", "previous_rate": "0.8800"}
    assert _current(factory, "USD") == [4400]
    with factory() as db:
        row = (db.query(AuditLog).filter(AuditLog.table_name == "fx_rates", AuditLog.field_name == "USD")
               .order_by(AuditLog.sequence.desc()).first())
    assert (row.user_id, row.old_value) == ("adm-b", "0.8800")
    assert row.new_value.startswith("0.4400 (Vier-Augen ") and "beantragt von adm-a" in row.new_value


def test_four_eyes_request_is_bound_to_the_rate_at_request_time(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    created = call("adm-a", "POST", "/admin/dual-control/requests", {
        "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.44}})
    assert created.status_code == 201, created.text
    assert _put(call, "adm-a", "USD", 0.90, confirm=False).status_code == 200  # Stand aendert sich
    approved = call("adm-b", "POST", f"/admin/dual-control/requests/{created.json()['id']}/approve")
    assert approved.status_code == 409 and _reason(approved) == "DUAL_CONTROL_STATE_CHANGED"
    assert _current(factory, "USD") == [9000]


def test_advisor_cannot_file_a_four_eyes_request(env):
    call, _factory = env
    response = call("adv", "POST", "/admin/dual-control/requests", {
        "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.44}})
    assert response.status_code == 403


# --- Auflagen der unabhaengigen Abnahme 15.12.2026 ---------------------------------


def _history(factory, currency, scaled, *, ended_days_ago, source="Manual"):
    """Fruehere (nicht aktuelle) Kurszeile, die vor ``ended_days_ago`` Tagen abgeloest wurde."""
    end = datetime.now(timezone.utc) - timedelta(days=ended_days_ago)
    stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
    with factory() as db:
        db.add(FXRate(id=f"hist-{currency}-{scaled}-{ended_days_ago}", currency=currency, rate_x10000=scaled,
                      valid_from=stamp(end - timedelta(days=5)), valid_until=stamp(end), is_current=0,
                      source=source, created_at=stamp(end), updated_at=stamp(end), created_by="adm-a"))
        db.commit()


@pytest.mark.parametrize("actor", ["adm-a", "pm"])
def test_band_cannot_be_walked_in_steps_by_one_person(env, actor):
    """Reproducer der Abnahme: 0.88 -> 0.44 in 7 Schritten von je <= 10 %."""
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    rate, statuses = 8800, []
    while rate > 4400:
        rate = max(4400, rate - rate // 10)
        response = _put(call, actor, "USD", rate / 10000, confirm=False)
        statuses.append(response.status_code)
        if response.status_code != 200:
            break
    # Schritt 1 (0.7920 = exakt 10 %) ist zulaessig, Schritt 2 (0.7128) liegt
    # 19 % unter dem belegten Kurs 0.8800 der letzten 30 Tage.
    assert statuses == [200, 409], statuses
    detail = response.json()["detail"]
    assert detail["reason_code"] == "FX_RATE_DUAL_CONTROL_REQUIRED"
    assert detail["previous_rate"] == "0.8800" and detail["rate"] == "0.7128"
    assert "weicht um 19,0 % vom belegten Kurs 0.8800 der letzten 30 Tage ab" in detail["message"]
    assert _current(factory, "USD") == [7920]
    # auch der Weg zurueck nach oben ist an beide Massstaebe gebunden
    assert _put(call, actor, "USD", 0.87, confirm=False).status_code == 200      # +9.8 % / -1.1 %
    assert _put(call, actor, "USD", 0.80, confirm=False).status_code == 200      # alle drei Massstaebe <= 10 %
    assert _reason(_put(call, actor, "USD", 0.96, confirm=False)) == "FX_RATE_DUAL_CONTROL_REQUIRED"  # +21 % zu 0.7920


def test_band_reference_window_is_thirty_days_and_ignores_substitute_rows(env):
    call, factory = env
    _history(factory, "USD", 5000, ended_days_ago=40)                    # belegt, aber aelter als 30 Tage
    _history(factory, "USD", 6000, ended_days_ago=10, source="Default")  # Ersatzkurs: kein Massstab
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200  # keine aktuelle Zeile, kein Massstab im Fenster
    assert _put(call, "adm-a", "USD", 0.95, confirm=False).status_code == 200
    _history(factory, "EUR", 8000, ended_days_ago=29)                    # belegt, im Fenster
    with factory() as db:
        db.add(FXRate(id="eur-now", currency="EUR", rate_x10000=8800, valid_from=NOW, is_current=1,
                      source="Manual", created_at=NOW, updated_at=NOW, created_by="adm-a"))
        db.commit()
    blocked = _put(call, "adm-a", "EUR", 0.94, confirm=False)  # +6.8 % zu 0.88, +17.5 % zu 0.80
    assert blocked.status_code == 409 and blocked.json()["detail"]["previous_rate"] == "0.8000"
    assert _put(call, "adm-a", "EUR", 0.87, confirm=False).status_code == 200  # +8.75 % / -1.1 %


def test_four_eyes_decision_resets_the_reference(env):
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    created = call("adm-a", "POST", "/admin/dual-control/requests", {
        "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.44}})
    assert call("adm-b", "POST", f"/admin/dual-control/requests/{created.json()['id']}/approve").status_code == 200
    # Zwei Personen haben 0.44 bestaetigt: 0.88 ist kein Massstab mehr.
    assert _put(call, "adm-a", "USD", 0.45, confirm=False).status_code == 200
    assert _reason(_put(call, "adm-a", "USD", 0.50, confirm=False)) == "FX_RATE_DUAL_CONTROL_REQUIRED"  # 0.44 zaehlt
    assert _reason(_put(call, "adm-a", "USD", 0.87, confirm=False)) == "FX_RATE_DUAL_CONTROL_REQUIRED"


def test_advisor_cannot_rewrite_the_source_of_an_attested_rate(env):
    """Reproducer der Abnahme: gleicher Wert, andere Quelle."""
    call, factory = env
    assert _put(call, "adm-a", "USD", 0.80).status_code == 200  # belegt, Quelle Manual
    for source, confirm in (("Default", False), ("Irgendwas", False), ("Irgendwas", True), ("Default", True)):
        body = {"currency": "USD", "rate": 0.80, "source": source}
        if confirm:
            body["confirm_current"] = True
        response = call("adv", "PUT", "/fx-rates", {"rates": [body]})
        assert response.status_code == 403, (source, confirm, response.text)
        assert _reason(response) == "FX_RATE_CHANGE_ADMIN_ONLY"
        assert "gleicher Wert, gleiche Quelle" in response.json()["detail"]["message"]
    with factory() as db:
        rows = db.query(FXRate).filter(FXRate.currency == "USD").all()
    assert [(r.source, r.created_by, r.is_current) for r in rows] == [("Manual", "adm-a", 1)]
    # Bestaetigen mit gleicher Quelle bleibt moeglich; die Quelle wird zeichengleich fortgeschrieben.
    confirmed = call("adv", "PUT", "/fx-rates", {"rates": [
        {"currency": "USD", "rate": 0.80, "source": " manual ", "confirm_current": True}]})
    assert confirmed.status_code == 200, confirmed.text
    with factory() as db:
        row = db.query(FXRate).filter(FXRate.currency == "USD", FXRate.is_current == 1).one()
    assert (row.source, row.created_by, row.rate_x10000) == ("Manual", "adv", 8000)


@pytest.mark.parametrize("policy", ["", json.dumps({"request_ttl_seconds": 600, "roles": {"field_authority": ["admin"]}})])
def test_built_in_rule_applies_when_the_institute_rule_does_not_name_the_action(env, monkeypatch, policy):
    """Auslieferungszustand: ohne Installationsregel ist ein Sprung ueber 10 %
    mit zwei Admins moeglich; die Selbstfreigabe bleibt gesperrt."""
    call, factory = env
    monkeypatch.setattr(settings, "dual_control_policy", policy, raising=False)
    assert _put(call, "adm-a", "USD", 0.88).status_code == 200
    blocked = _put(call, "adm-a", "USD", 0.44)
    assert blocked.status_code == 409
    assert "zweites Admin-Konto für eine zweite Person" in blocked.json()["detail"]["message"]
    created = call("adm-a", "POST", "/admin/dual-control/requests", {
        "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.44}})
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    same = call("adm-a", "POST", f"/admin/dual-control/requests/{request_id}/approve")
    assert same.status_code == 403 and _reason(same) == "DUAL_CONTROL_SAME_PERSON"
    assert "Administration › Benutzer & Zugriff › Neuer Benutzer ein zweites Admin-Konto" in same.json()["detail"]["message"]
    assert call("adv", "POST", f"/admin/dual-control/requests/{request_id}/approve").status_code == 403
    assert _current(factory, "USD") == [8800]
    approved = call("adm-b", "POST", f"/admin/dual-control/requests/{request_id}/approve")
    assert approved.status_code == 200, approved.text
    assert _current(factory, "USD") == [4400]


def test_built_in_rule_is_limited_to_the_fx_action_and_stays_fail_closed(env, monkeypatch):
    call, factory = env
    # Andere Vier-Augen-Aktionen bleiben ohne Regel gesperrt.
    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    for action in ("webhook_reactivate", "machine_client_register", "machine_client_reactivate", "webhook_subscribe"):
        other = call("adm-a", "POST", "/admin/dual-control/requests", {"action": action, "params": {}})
        assert other.status_code == 503 and _reason(other) == "DUAL_CONTROL_POLICY_MISSING", other.text
    key = call("adm-a", "POST", "/admin/dual-control/requests", {"action": "kek_version_register", "params": {}})
    assert key.status_code == 503 and _reason(key) == "KEY_DUAL_CONTROL_UNDEFINED", key.text
    # Eine unlesbare Regel, eine unbrauchbare Gueltigkeit oder eine fuer die
    # Aktion unzulaessige Rolle sperren auch den Wechselkurs.
    for broken in ("{kein json", json.dumps({"request_ttl_seconds": 0, "roles": {}}),
                   json.dumps({"request_ttl_seconds": 600, "roles": {"fx_rate_change": ["advisor"]}}),
                   json.dumps({"request_ttl_seconds": 600, "roles": {"fx_rate_change": []}})):
        monkeypatch.setattr(settings, "dual_control_policy", broken, raising=False)
        response = call("adm-a", "POST", "/admin/dual-control/requests", {
            "action": "fx_rate_change", "params": {"currency": "USD", "rate": 0.44}})
        assert response.status_code == 503 and _reason(response) == "DUAL_CONTROL_POLICY_MISSING", broken
    assert _current(factory, "USD") == []
