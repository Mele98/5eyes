"""H285-03: ein mit identischem Wert neu bestaetigter Kurs ist keine Ursache
einer Veraltung.

Vorher wertete ``fx_rates_changed_since`` jede nach der Berechnung erfasste
Kurszeile als Kursaenderung, ohne den Wert zu vergleichen: USD 0.88 neu
bestaetigt, danach ein Depot erfasst -> Meldung "Wechselkurs USD seit der
Berechnung geaendert". Jetzt zaehlt nur ein abweichender Kurswert.

Kurse sind synthetische Testvektoren.
"""
from __future__ import annotations

from tests.test_e2e_thierry_goessi_walkthrough import (  # noqa: F401  (Fixtures)
    advisor_user,
    api,
    session_factory,
)
from tests.test_k1_e2e03_fx_freshness import _rate, _setup

CHF_DEPOT = {
    "label": "Depot CHF neu", "position_type": "Depot", "assignment": "Beratungsvermögen",
    "current_value_rappen": 50_000_00, "currency": "CHF", "data_classification": "synthetic",
    "alloc_equities_bps": 5000, "alloc_bonds_bps": 4000, "alloc_real_estate_bps": 0,
    "alloc_liquidity_bps": 1000, "alloc_alternatives_bps": 0,
}


def _client_of(api, mandate_id):
    resp = api.get(f"/mandates/{mandate_id}")
    assert resp.status_code == 200, resp.text[:300]
    return resp.json()["client_id"]


def test_reconfirmed_identical_rate_is_not_the_stale_reason(api, advisor_user):
    mandate_id = _setup(api, advisor_user, usd=True)
    _rate(api, "USD", 0.88)  # identischer Wert, nur neu bestaetigt
    assert api.get(f"/mandates/{mandate_id}/target-allocation/current/payload").status_code == 200
    client_id = _client_of(api, mandate_id)
    assert api.post(f"/clients/{client_id}/wealth-positions", json=CHF_DEPOT).status_code == 201
    stale = api.get(f"/mandates/{mandate_id}/target-allocation/current/payload")
    assert stale.status_code == 409, stale.text[:400]
    assert "Wechselkurs" not in stale.text, stale.text[:400]
    assert "Vermögen, Cashflows oder Ziele" in stale.text, stale.text[:400]


def test_changed_rate_after_identical_reconfirm_is_still_named(api, advisor_user):
    mandate_id = _setup(api, advisor_user, usd=True)
    _rate(api, "USD", 0.88)
    _rate(api, "USD", 0.91)
    stale = api.get(f"/mandates/{mandate_id}/target-allocation/current/payload")
    assert stale.status_code == 409, stale.text[:400]
    assert "Wechselkurs USD" in stale.text, stale.text[:400]


def test_rate_back_to_calculation_value_is_not_the_reason(api, advisor_user):
    mandate_id = _setup(api, advisor_user, usd=True)
    _rate(api, "USD", 0.91)
    _rate(api, "USD", 0.88)  # zurueck auf den Kurs der Berechnung
    client_id = _client_of(api, mandate_id)
    assert api.post(f"/clients/{client_id}/wealth-positions", json=CHF_DEPOT).status_code == 201
    stale = api.get(f"/mandates/{mandate_id}/target-allocation/current/payload")
    assert stale.status_code == 409, stale.text[:400]
    assert "Wechselkurs" not in stale.text, stale.text[:400]
