"""H-206 S3: typisierte Gebuehrenvereinbarung je Firma (ohne Defaults).

Rot vor H-206: ``fee_model_json`` war ein untypisierter String (beliebige
Schluessel, Dezimalzahlen, Texte), und die Oberflaeche hatte kein Feld dafuer.

Belegt: Grenzwerte 0 und 10000 je Feld gruen; -1, 10001, Dezimalzahl, Text,
unbekannter Schluessel, Wert+«nicht anwendbar» rot; Editieren der aktiven
Policy erzeugt eine neue Entwurfsversion und laesst die aktive bytegleich;
die Aktivierung sperrt in Produktion bei unvollstaendiger Vereinbarung.
Gegenprobe: 0 bps ist bewusst erfasst (nicht fehlend); im Quellbetrieb bleibt
die Aktivierung ohne Vereinbarung wie bisher moeglich.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.fee_agreement import (  # noqa: E402
    FEE_KEYS,
    FeeAgreementInvalid,
    fee_agreement_gaps,
    parse_fee_model_json,
)
from schemas.allocation import FeeAgreementInput, OptimizerPolicyCreate, OptimizerPolicyUpdate  # noqa: E402
import services.optimizer_policy_lifecycle as lc  # noqa: E402
from tests.h206_support import svc  # noqa: E402

COMPLETE = {key: 0 for key in FEE_KEYS} | {"default_advisory_fee_bps": 80}


@pytest.mark.parametrize("key", FEE_KEYS)
@pytest.mark.parametrize("value", [0, 10000])
def test_bounds_are_accepted(key, value):
    agreement = FeeAgreementInput(**{key: value})
    assert json.loads(agreement.to_fee_model_json()) == {key: value}


@pytest.mark.parametrize("key", FEE_KEYS)
@pytest.mark.parametrize("value", [-1, 10001, 12.5, "80", True])
def test_out_of_range_or_wrong_type_is_refused(key, value):
    with pytest.raises(ValidationError):
        FeeAgreementInput(**{key: value})


def test_unknown_field_and_value_plus_not_applicable_are_refused():
    with pytest.raises(ValidationError):
        FeeAgreementInput(fee_bps=50)
    with pytest.raises(ValidationError):
        FeeAgreementInput(platform_fee_bps=10, not_applicable=["platform_fee_bps"])


@pytest.mark.parametrize("raw", [
    '{"fee_bps": 50}',
    '{"default_advisory_fee_bps": 75.5}',
    '{"default_advisory_fee_bps": "75"}',
    '{"advisory_fee_bps": 75}',  # Alias: nur beim Lesen bestehender Fassungen
    '[75]',
    'kein json',
])
def test_api_fee_model_json_is_strict(raw):
    with pytest.raises(ValidationError):
        OptimizerPolicyUpdate(fee_model_json=raw)


def test_api_fee_model_json_is_stored_canonically():
    body = OptimizerPolicyUpdate(fee_model_json='{ "custody_fee_bps" : 20, "default_advisory_fee_bps": 75 }')
    assert body.fee_model_json == '{"custody_fee_bps":20,"default_advisory_fee_bps":75}'


def test_typed_agreement_replaces_the_string_and_both_at_once_is_refused():
    body = OptimizerPolicyUpdate(fee_agreement={"default_advisory_fee_bps": 75, "not_applicable": ["entry_fee_bps"]})
    assert json.loads(body.fee_model_json) == {"default_advisory_fee_bps": 75, "not_applicable": ["entry_fee_bps"]}
    assert "fee_agreement" not in body.model_dump(exclude_none=True, exclude={"fee_agreement"})
    empty = OptimizerPolicyUpdate(fee_agreement={})
    assert empty.fee_model_json == "{}"  # bewusstes Leeren, nicht "unveraendert"
    with pytest.raises(ValidationError):
        OptimizerPolicyUpdate(fee_agreement={"default_advisory_fee_bps": 1}, fee_model_json='{"entry_fee_bps":1}')
    with pytest.raises(ValidationError):
        OptimizerPolicyCreate(policy_name="x", fee_model_json='{"fee_bps": 1}')


def test_legacy_aliases_are_read_but_never_written():
    agreement = parse_fee_model_json('{"advisory_fee_bps": 75, "depot_fee_bps": 15}', allow_legacy=True)
    assert agreement == {"rates": {"default_advisory_fee_bps": 75, "custody_fee_bps": 15}, "not_applicable": []}
    with pytest.raises(FeeAgreementInvalid):
        parse_fee_model_json('{"advisory_fee_bps": 75, "default_advisory_fee_bps": 70}', allow_legacy=True)


def test_completeness_zero_is_a_conscious_value_and_not_applicable_counts():
    assert fee_agreement_gaps(parse_fee_model_json(json.dumps(COMPLETE))) == []
    zeros = parse_fee_model_json(json.dumps({key: 0 for key in FEE_KEYS}))
    assert fee_agreement_gaps(zeros) == []  # 0 ist erfasst, nicht fehlend
    na = parse_fee_model_json(json.dumps({"management_fee_bps": 90, "not_applicable": [
        "default_advisory_fee_bps", "custody_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}))
    assert fee_agreement_gaps(na) == []
    only_na = parse_fee_model_json(json.dumps({"not_applicable": list(FEE_KEYS)}))
    assert fee_agreement_gaps(only_na)  # kein jaehrlicher Satz -> unvollstaendig
    partial = parse_fee_model_json('{"default_advisory_fee_bps": 80}')
    assert len(fee_agreement_gaps(partial)) == 5
    assert fee_agreement_gaps(None) == ["Es ist keine Gebührenvereinbarung erfasst."]


def test_activation_requires_complete_agreement_in_production_only():
    incomplete = SimpleNamespace(ic_release_ref=None, fee_model_json='{"default_advisory_fee_bps": 80}')
    svc.assert_policy_activatable(None, incomplete, production_mode=False)  # Quellbetrieb wie bisher
    svc.assert_policy_activatable(None, SimpleNamespace(ic_release_ref=None, fee_model_json=None), production_mode=False)
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.assert_policy_activatable(None, incomplete, production_mode=True)
    assert excinfo.value.reason_code == "FEE_AGREEMENT_INCOMPLETE"
    assert len(excinfo.value.extra["problems"]) == 5
    svc.assert_policy_activatable(
        None, SimpleNamespace(ic_release_ref=None, fee_model_json=json.dumps(COMPLETE)), production_mode=True)


def test_activation_refuses_unreadable_stored_agreement():
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.assert_policy_activatable(
            None, SimpleNamespace(ic_release_ref=None, fee_model_json='{"fee_bps": 50}'), production_mode=False)
    assert excinfo.value.reason_code == "FEE_AGREEMENT_INVALID"


def test_cost_disclosure_reads_the_same_canonical_keys():
    from services.cost_disclosure import _ANNUAL_RATE_KEYS, _ONE_TIME_RATE_KEYS
    from core.fee_agreement import ANNUAL_FEE_KEYS, LEGACY_ALIASES

    annual_first = [keys[0] for keys, _label in _ANNUAL_RATE_KEYS]
    one_time_first = [keys[0] for keys, _label in _ONE_TIME_RATE_KEYS]
    assert annual_first == list(ANNUAL_FEE_KEYS)
    assert annual_first + one_time_first == list(FEE_KEYS)
    aliases = {alias: keys[0] for keys, _label in (*_ANNUAL_RATE_KEYS, *_ONE_TIME_RATE_KEYS) for alias in keys[1:]}
    assert aliases == dict(LEGACY_ALIASES)


# --- HTTP: Editieren der aktiven Policy erzeugt eine Entwurfsversion ---------
def test_http_fee_edit_on_active_policy_creates_draft_and_keeps_active_bytes(tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base, get_db
    from main import app
    from models.allocation import OptimizerPolicy
    from models.users import User
    from services.auth import get_current_user
    from services.portfolio_engine import _ensure_runtime_reference_data_ch

    engine = create_engine(f"sqlite:///{tmp_path / 'fee.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = "2026-11-28T09:00:00.000Z"
    admin = User(id="admin-1", username="admin", password_hash="h", full_name="Admin", role="admin",
                 is_active=1, created_at=now, updated_at=now)
    with factory() as session:
        session.add(admin)
        session.commit()
        policy, _cma = _ensure_runtime_reference_data_ch(session, "admin-1")
        session.commit()
        active_id = policy.id
        before = {c.name: getattr(policy, c.name) for c in OptimizerPolicy.__table__.columns}

    def override_get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        with TestClient(app) as client:
            bad = client.put(f"/admin/optimizer-policies/{active_id}", json={"fee_agreement": {"fee_bps": 1}})
            assert bad.status_code == 422
            ok = client.put(f"/admin/optimizer-policies/{active_id}", json={"fee_agreement": COMPLETE})
            assert ok.status_code == 200, ok.text
            draft = ok.json()
            assert draft["id"] != active_id and draft["is_current"] == 0
            assert draft["fee_agreement"]["rates"]["default_advisory_fee_bps"] == 80
            listed = client.get("/admin/optimizer-policies?include_historic=true").json()
            assert {p["id"] for p in listed} >= {active_id, draft["id"]}
            activated = client.post(f"/admin/optimizer-policies/{draft['id']}/activate")
            assert activated.status_code == 200, activated.text
    finally:
        app.dependency_overrides.clear()
    with factory() as session:
        old = session.get(OptimizerPolicy, active_id)
        after = {c.name: getattr(old, c.name) for c in OptimizerPolicy.__table__.columns}
        changed = {k for k in before if before[k] != after[k]}
        assert changed <= {"is_current", "valid_to", "updated_at"}  # Inhalt der alten Fassung unveraendert
    engine.dispose()
