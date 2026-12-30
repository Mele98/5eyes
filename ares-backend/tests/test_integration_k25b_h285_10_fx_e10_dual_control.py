"""Integration #1027 (K-25b, Kurs x10^10) x #1067 (H285-10 B6, Waehrungssperre).

B6 vergleicht bei der Ausfuehrung eines Vier-Augen-Antrags den gesperrten
Vorgaenger mit dem Kurs zum Antragszeitpunkt. Seit K-25b ist der Kurs exakt
x10^10 gespeichert; der Vergleich auf vier Dezimalen (``rate_x10000``) liess
eine Kursaenderung in der fuenften bis zehnten Dezimale durch (0.88001234 ->
0.88004321 sind beide 8800). Ohne den Integrationsfix ist
``test_finer_change_after_the_request_blocks_the_execution`` rot.

Kurse sind synthetische Testvektoren, Personen fiktiv.
"""
from __future__ import annotations

import json

import pytest

from tests.test_h285_10_fx_change_admin_four_eyes import NOW, _put, env  # noqa: F401 -- Fixture

FINE_AT_REQUEST = 0.88001234
FINE_LATER = 0.88004321


def _request(previous_e10: int | None):
    from models.integration import DualControlRequest
    from services.currency.fx_rates import canonical_rate_fields, legacy_rate_x10000

    payload = {"currency": "USD", **canonical_rate_fields(4400 * 1_000_000), "source": "Manual", "notes": None,
               "previous_rate_x10000": None if previous_e10 is None else legacy_rate_x10000(previous_e10)}
    if previous_e10 is not None and previous_e10 % 1_000_000:
        payload["previous_rate_e10"] = previous_e10
    return DualControlRequest(
        id="req-e10", tenant_id="t-a", action="fx_rate_change", subject_ref="fx_rate:USD",
        payload=json.dumps(payload), payload_sha256="0" * 64, status="approved",
        requested_by_user_id="adm-a", requested_person="a", requested_at=NOW, expires_at=2_000_000_000,
        decided_by_user_id="adm-b", decided_person="b", decided_at="2026-12-14T09:00:00.000Z"), payload


def _current_e10(factory):
    from models.fx_rate import FXRate
    from services.currency.fx_rates import row_rate_e10

    with factory() as db:
        rows = db.query(FXRate).filter(FXRate.currency == "USD", FXRate.is_current == 1).all()
        return [row_rate_e10(r) for r in rows]


def test_finer_change_after_the_request_blocks_the_execution(env):  # noqa: F811
    from core.reason_codes import DomainError
    from services.currency import fx_rate_change

    call, factory = env
    assert _put(call, "adm-a", "USD", FINE_LATER).status_code == 200
    stored = _current_e10(factory)
    assert stored == [8_800_432_100]
    with factory() as db:
        request, payload = _request(8_800_123_400)  # Antrag sah 0.88001234
        with pytest.raises(DomainError) as caught:
            fx_rate_change._execute_fx_rate_change(db, request, payload)
        db.rollback()
    assert str(caught.value.reason_code) == "DUAL_CONTROL_STATE_CHANGED"
    assert _current_e10(factory) == stored


def test_exact_predecessor_still_matching_applies_the_request(env):  # noqa: F811
    from services.currency import fx_rate_change

    call, factory = env
    assert _put(call, "adm-a", "USD", FINE_AT_REQUEST).status_code == 200
    with factory() as db:
        request, payload = _request(8_800_123_400)
        fx_rate_change._execute_fx_rate_change(db, request, payload)
        db.commit()
    assert _current_e10(factory) == [4_400_000_000]
