"""H285-15: Eingabepruefung beim Schreiben von Vermoegen, Zahlungsstroemen und Zielen.

Im Audit angenommen (HTTP 201): Waehrung "XXX"/"chf", leere Bezeichnung,
Zahlungsstrom 10^16 Rappen, Renditeziel 500 %, Ziel-Horizont 500 Jahre
(generische Datenbankmeldung). Jetzt: 422 mit deutscher Meldung. Zukuenftiges
Bewertungsdatum und Hypothekarzins bis 100 % bleiben zulaessig (bestehende
Fachentscheide PROPERTY-VALUATION-001 / MORTGAGE-TERMS-001, User 2026-09-16). Alte Zeilen mit solchen Werten bleiben
lesbar und bearbeitbar: ein Update prueft die Regeln nur auf Feldern, deren
Wert sich gegenueber der gespeicherten Zeile aendert -- die Masken senden beim
Speichern immer alle Felder (Auflage der unabhaengigen Abnahme 15.12.2026).

Alle Werte sind synthetische Testwerte.
"""
from __future__ import annotations

from models.wealth import Cashflow, Goal, WealthPosition
from tests.test_e2e_thierry_goessi_walkthrough import (  # noqa: F401  (Fixtures)
    advisor_user,
    api,
    session_factory,
)
from tests.test_g7_full_api_path_parity import _create_client_and_mandate

NOW = "2026-12-14T09:00:00.000Z"

DEPOT = {
    "label": "Depot Testbank", "position_type": "Depot", "assignment": "Beratungsvermögen",
    "current_value_rappen": 100_000_00, "currency": "CHF", "data_classification": "synthetic",
    "alloc_equities_bps": 6000, "alloc_bonds_bps": 3000, "alloc_liquidity_bps": 1000,
}
MORTGAGE = {
    "label": "Hypothek Testbank", "position_type": "Hypothek", "assignment": "Verbindlichkeit",
    "current_value_rappen": 500_000_00, "currency": "CHF", "data_classification": "synthetic",
    "mortgage_type": "Festhypothek", "mortgage_interest_rate_bps": 185,
}
CASHFLOW = {
    "cashflow_type": "Income", "label": "Lohn", "amount_rappen": 120_000_00, "currency": "CHF",
    "frequency": "jährlich", "nature": "wiederkehrend", "valid_from": "2026-01-01",
    "data_classification": "synthetic",
}
RETURN_GOAL = {
    "goal_family": "Rendite", "goal_type": "Renditeziel", "label": "Rendite 4 %", "rank": 1,
    "target_return_bps": 400, "horizon_years": 20, "hardness": "Primär",
}


def _ids(api, advisor_user):
    return _create_client_and_mandate(api, advisor_user, "CHF")


def _msg(resp) -> str:
    detail = resp.json().get("detail")
    if isinstance(detail, list):
        return " | ".join(str(item.get("msg")) for item in detail)
    return str(detail)


def _assert_422(resp, needle):
    assert resp.status_code == 422, resp.text[:400]
    text = _msg(resp)
    assert needle in text, text
    assert "Value error" not in text and "IntegrityError" not in text and "CHECK" not in text, text


def test_position_currency_must_be_offered_iso_code(api, advisor_user):
    client_id, _ = _ids(api, advisor_user)
    _assert_422(api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "currency": "XXX"}),
                "Die Währung XXX ist in Ares nicht erfasst")
    _assert_422(api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "currency": "chf"}),
                "Grossbuchstaben")
    ok = api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "currency": "USD"})
    assert ok.status_code == 201, ok.text[:300]
    _assert_422(api.put(f"/clients/{client_id}/wealth-positions/{ok.json()['id']}", json={"currency": "XXX"}),
                "nicht erfasst")


def test_currency_without_recorded_rate_outside_iso_table_is_rejected(api, advisor_user):
    """SGD hat nur einen Ersatzkurs (kein belegter Kurs, nicht in der
    Rundungstabelle) -> erst nach Erfassung eines Kurses zulaessig."""
    client_id, _ = _ids(api, advisor_user)
    _assert_422(api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "currency": "SGD"}),
                "nicht erfasst")


def test_currency_with_recorded_rate_is_accepted(api, advisor_user, session_factory):
    from models.fx_rate import FXRate

    with session_factory() as db:
        db.add(FXRate(id="fx-zar", currency="ZAR", rate_x10000=480, valid_from=NOW, is_current=1,
                      source="Manual", created_at=NOW, updated_at=NOW))
        db.commit()
    client_id, _ = _ids(api, advisor_user)
    resp = api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "currency": "ZAR"})
    assert resp.status_code == 201, resp.text[:300]


def test_empty_label_is_rejected_everywhere(api, advisor_user):
    client_id, mandate_id = _ids(api, advisor_user)
    _assert_422(api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "label": "   "}),
                "Bitte eine Bezeichnung eingeben.")
    _assert_422(api.post(f"/clients/{client_id}/cashflows", json={**CASHFLOW, "label": ""}),
                "Bitte eine Bezeichnung eingeben.")
    _assert_422(api.post(f"/mandates/{mandate_id}/goals", json={**RETURN_GOAL, "label": " "}),
                "Bitte eine Bezeichnung eingeben.")
    pos = api.post(f"/clients/{client_id}/wealth-positions", json={**DEPOT, "label": "  Depot B  "})
    assert pos.status_code == 201 and pos.json()["label"] == "Depot B", pos.text[:300]
    _assert_422(api.put(f"/clients/{client_id}/wealth-positions/{pos.json()['id']}", json={"label": ""}),
                "Bezeichnung")


def test_cashflow_amount_currency_and_label(api, advisor_user):
    client_id, _ = _ids(api, advisor_user)
    _assert_422(api.post(f"/clients/{client_id}/cashflows", json={**CASHFLOW, "amount_rappen": 10 ** 16}),
                "Der Betrag darf höchstens 100 Milliarden betragen.")
    _assert_422(api.post(f"/clients/{client_id}/cashflows", json={**CASHFLOW, "currency": "chf"}),
                "Grossbuchstaben")
    _assert_422(api.post(f"/clients/{client_id}/cashflows", json={**CASHFLOW, "currency": "XXX"}),
                "nicht erfasst")
    ok = api.post(f"/clients/{client_id}/cashflows", json=CASHFLOW)
    assert ok.status_code == 201, ok.text[:300]
    _assert_422(api.put(f"/clients/{client_id}/cashflows/{ok.json()['id']}", json={"amount_rappen": 10 ** 16}),
                "100 Milliarden")


def test_return_goal_and_horizon_bounds(api, advisor_user):
    _, mandate_id = _ids(api, advisor_user)
    _assert_422(api.post(f"/mandates/{mandate_id}/goals", json={**RETURN_GOAL, "target_return_bps": 50_000}),
                "Die Zielrendite darf höchstens 20 % p.a. betragen.")
    _assert_422(api.post(f"/mandates/{mandate_id}/goals", json={**RETURN_GOAL, "horizon_years": 500}),
                "Der Zeithorizont darf höchstens 100 Jahre betragen.")
    far = {"goal_family": "Vermögen", "goal_type": "Vermoegensziel", "label": "Fernziel", "rank": 1,
           "target_wealth_rappen": 100_000_00, "target_date": "2400-01-01", "hardness": "Primär"}
    _assert_422(api.post(f"/mandates/{mandate_id}/goals", json=far), "höchstens 100 Jahre")
    ok = api.post(f"/mandates/{mandate_id}/goals", json=RETURN_GOAL)
    assert ok.status_code == 201, ok.text[:300]
    _assert_422(api.put(f"/mandates/{mandate_id}/goals/{ok.json()['id']}", json={"target_return_bps": 50_000}),
                "20 %")


def test_legacy_rows_with_such_values_still_load_and_stay_editable(api, advisor_user, session_factory):
    """Pruefung nur beim Schreiben: bestehende Zeilen mit alten Werten laden."""
    client_id, mandate_id = _ids(api, advisor_user)
    with session_factory() as db:
        db.add(WealthPosition(
            id="wp-legacy", client_id=client_id, label="", position_type="Hypothek",
            assignment="Verbindlichkeit", current_value_rappen=100_000_00, currency="XXX",
            is_active=1,
            created_at=NOW, updated_at=NOW,
        ))
        db.add(Cashflow(
            id="cf-legacy", client_id=client_id, cashflow_type="Income", label="",
            amount_rappen=10 ** 16, currency="chf", frequency="jährlich", nature="wiederkehrend",
            is_active=1, created_at=NOW, updated_at=NOW,
        ))
        db.add(Goal(
            id="goal-legacy", mandate_id=mandate_id, client_id=client_id, goal_family="Rendite",
            goal_type="Renditeziel", label="Altziel", rank=5, target_return_bps=50_000,
            horizon_years=20, hardness="Primär", goal_scope="Beratungsvermögen", value_mode="nominal",
            is_active=1, is_ongoing=0, probability_pct=100, created_at=NOW, updated_at=NOW,
        ))
        db.commit()
    positions = api.get(f"/clients/{client_id}/wealth-positions")
    assert positions.status_code == 200, positions.text[:300]
    assert any(p["id"] == "wp-legacy" and p["currency"] == "XXX" for p in positions.json())
    cashflows = api.get(f"/clients/{client_id}/cashflows")
    assert cashflows.status_code == 200, cashflows.text[:300]
    assert any(c["id"] == "cf-legacy" for c in cashflows.json())
    goals = api.get(f"/mandates/{mandate_id}/goals")
    assert goals.status_code == 200, goals.text[:300]
    assert any(g["id"] == "goal-legacy" and g["target_return_bps"] == 50_000 for g in goals.json())
    # Nur die Bezeichnung aendern: die alten Werte der anderen Felder sperren nicht.
    renamed = api.put(f"/mandates/{mandate_id}/goals/goal-legacy", json={"label": "Altziel neu"})
    assert renamed.status_code == 200, renamed.text[:300]
    relabeled = api.put(f"/clients/{client_id}/wealth-positions/wp-legacy", json={"label": "Hypothek alt"})
    assert relabeled.status_code == 200, relabeled.text[:300]


def _legacy_rows(session_factory, client_id, mandate_id):
    with session_factory() as db:
        db.add(WealthPosition(
            id="wp-hkd", client_id=client_id, label="Depot HK", position_type="Depot",
            assignment="Anderes Vermögen", current_value_rappen=100_000_00, currency="HKD",
            is_active=1, created_at=NOW, updated_at=NOW,
        ))
        db.add(WealthPosition(
            id="wp-cny", client_id=client_id, label="", position_type="Depot",
            assignment="Anderes Vermögen", current_value_rappen=50_000_00, currency="CNY",
            is_active=1, created_at=NOW, updated_at=NOW,
        ))
        db.add(Cashflow(
            id="cf-sgd", client_id=client_id, cashflow_type="Income", label="Miete SG",
            amount_rappen=10_000_00, currency="SGD", frequency="jährlich", nature="wiederkehrend",
            is_active=1, created_at=NOW, updated_at=NOW,
        ))
        db.add(Cashflow(
            id="cf-huge", client_id=client_id, cashflow_type="Income", label="Altbetrag",
            amount_rappen=10 ** 16, currency="chf", frequency="jährlich", nature="wiederkehrend",
            is_active=1, created_at=NOW, updated_at=NOW,
        ))
        db.add(Goal(
            id="goal-legacy", mandate_id=mandate_id, client_id=client_id, goal_family="Rendite",
            goal_type="Renditeziel", label="Altziel", rank=5, target_return_bps=50_000,
            horizon_years=20, hardness="Primär", goal_scope="Beratungsvermögen", value_mode="nominal",
            is_active=1, is_ongoing=0, probability_pct=100, created_at=NOW, updated_at=NOW,
        ))
        db.commit()


def test_mask_payload_with_unchanged_legacy_currency_saves(api, advisor_user, session_factory):
    """Reproducer der Abnahme: die Maske sendet die (unveraenderte) Waehrung
    der Altzeile bei jedem Speichern mit -- neuer Betrag ergibt 200, nicht 422."""
    client_id, mandate_id = _ids(api, advisor_user)
    _legacy_rows(session_factory, client_id, mandate_id)
    position = api.put(f"/clients/{client_id}/wealth-positions/wp-hkd", json={
        "label": "Depot HK", "position_type": "Depot", "assignment": "Anderes Vermögen",
        "currency": "HKD", "current_value_rappen": 120_000_00, "notes": None})
    assert position.status_code == 200, position.text[:400]
    assert (position.json()["currency"], position.json()["current_value_rappen"]) == ("HKD", 120_000_00)
    cashflow = api.put(f"/clients/{client_id}/cashflows/cf-sgd", json={
        "cashflow_type": "Income", "label": "Miete SG", "amount_rappen": 11_000_00,
        "gross_amount_rappen": None, "tax_amount_rappen": None, "currency": "SGD",
        "frequency": "jährlich", "nature": "wiederkehrend", "valid_from": None, "valid_until": None})
    assert cashflow.status_code == 200, cashflow.text[:400]
    assert (cashflow.json()["currency"], cashflow.json()["amount_rappen"]) == ("SGD", 11_000_00)
    # Leere Alt-Bezeichnung plus Altwaehrung: nur der Betrag aendert.
    unnamed = api.put(f"/clients/{client_id}/wealth-positions/wp-cny", json={
        "label": "", "currency": "CNY", "current_value_rappen": 60_000_00})
    assert unnamed.status_code == 200, unnamed.text[:400]


def test_mask_payload_with_other_unchanged_legacy_values_saves(api, advisor_user, session_factory):
    """Gleiches Muster fuer die uebrigen Regeln dieses PR: Altbetrag, Altschreibweise
    der Waehrung und Alt-Zielrendite sperren nicht, solange sie unveraendert mitkommen."""
    client_id, mandate_id = _ids(api, advisor_user)
    _legacy_rows(session_factory, client_id, mandate_id)
    cashflow = api.put(f"/clients/{client_id}/cashflows/cf-huge", json={
        "cashflow_type": "Income", "label": "Altbetrag umbenannt", "amount_rappen": 10 ** 16,
        "currency": "chf", "frequency": "jährlich", "nature": "wiederkehrend"})
    assert cashflow.status_code == 200, cashflow.text[:400]
    assert cashflow.json()["label"] == "Altbetrag umbenannt"
    goal = api.put(f"/mandates/{mandate_id}/goals/goal-legacy", json={
        "goal_family": "Rendite", "goal_type": "Renditeziel", "label": "Altziel neu",
        "target_return_bps": 50_000, "horizon_years": 20, "hardness": "Primär"})
    assert goal.status_code == 200, goal.text[:400]
    assert (goal.json()["label"], goal.json()["target_return_bps"]) == ("Altziel neu", 50_000)


def test_changed_values_on_legacy_rows_are_still_checked(api, advisor_user, session_factory):
    """Die Lockerung gilt nur fuer unveraenderte Werte: jede Aenderung auf einen
    unzulaessigen Wert bleibt gesperrt (auch von einem Altwert aus)."""
    client_id, mandate_id = _ids(api, advisor_user)
    _legacy_rows(session_factory, client_id, mandate_id)
    _assert_422(api.put(f"/clients/{client_id}/wealth-positions/wp-hkd", json={"currency": "SGD"}), "nicht erfasst")
    _assert_422(api.put(f"/clients/{client_id}/wealth-positions/wp-hkd", json={"currency": "hkd"}), "Grossbuchstaben")
    _assert_422(api.put(f"/clients/{client_id}/wealth-positions/wp-hkd", json={"label": "  "}), "Bezeichnung")
    _assert_422(api.put(f"/clients/{client_id}/cashflows/cf-sgd", json={"currency": "HKD"}), "nicht erfasst")
    _assert_422(api.put(f"/clients/{client_id}/cashflows/cf-sgd", json={"label": ""}), "Bezeichnung")
    _assert_422(api.put(f"/clients/{client_id}/cashflows/cf-huge", json={"amount_rappen": 10 ** 16 + 1}),
                "100 Milliarden")
    _assert_422(api.put(f"/clients/{client_id}/cashflows/cf-huge", json={"currency": "Chf"}), "Grossbuchstaben")
    _assert_422(api.put(f"/mandates/{mandate_id}/goals/goal-legacy", json={"target_return_bps": 60_000}), "20 %")
    _assert_422(api.put(f"/mandates/{mandate_id}/goals/goal-legacy", json={"horizon_years": 500}), "100 Jahre")
    _assert_422(api.put(f"/mandates/{mandate_id}/goals/goal-legacy", json={"label": " "}), "Bezeichnung")
    # Wechsel auf eine gefuehrte Waehrung bleibt moeglich.
    assert api.put(f"/clients/{client_id}/wealth-positions/wp-hkd", json={"currency": "USD"}).status_code == 200
