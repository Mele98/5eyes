"""H285-02 (H-285 Low): Mindestreserve ueber dem Beratungsvermoegen.

Befund: Mindestreserve 2'000'000 bei Beratungsvermoegen 1'097'000 -> die
Strategiebasis ist 0, alle Soll-Betraege sind 0. Die Meldung
CONFLICT_DATA_INSUFFICIENT beschuldigte das Ziel «Pensionierung» («Zielbetrag,
Sparrate, Zeitrahmen»). Die Ursache ist die Reserve; die Meldung muss sie mit
beiden Betraegen nennen.
"""
from __future__ import annotations

from types import SimpleNamespace

from services.allocation_messages import (
    ALL_CODES,
    CONFLICT_DATA_INSUFFICIENT,
    MESSAGE_TEMPLATES,
    OK_COMFORTABLE,
    classify_messages,
)

# Als Literal: der Code ist Teil des API-Vertrags (Banner, PDF, Protokoll).
CONFLICT_RESERVE_EXCEEDS_WEALTH = "CONFLICT_RESERVE_EXCEEDS_WEALTH"


def test_code_is_registered_with_a_template():
    assert CONFLICT_RESERVE_EXCEEDS_WEALTH in ALL_CODES
    assert MESSAGE_TEMPLATES[CONFLICT_RESERVE_EXCEEDS_WEALTH]["severity"] == "conflict"


def _allocation(**overrides):
    base = {
        "limiting_factor": "liquiditaetsreserve",
        "optimization_status": "converged",
        "risky_fraction_bps_at_generation": 0,
        "risk_budget_bps_at_generation": 7000,
        "advisory_wealth_at_generation_rappen": 109_700_000,
        "reserve_needed_at_generation_rappen": 200_000_000,
        "external_reserve_at_generation_rappen": 109_700_000,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


_ASSESSMENT = SimpleNamespace(
    final_profile="Ausgewogen", is_overridden=0, override_score_x10=None,
    override_profile=None, override_reason=None,
)
_MANDATE = SimpleNamespace(base_currency="CHF")


def _goal(status="nicht_erreichbar", probability=0.0):
    return {
        "goal_id": "g1", "label": "Pensionierung", "probability": probability,
        "tau": 0.8, "status": status, "hardness": "hart",
    }


def _classify(allocation, rows):
    return classify_messages(allocation, rows, "converged", _MANDATE, _ASSESSMENT)


def test_reserve_above_wealth_names_the_reserve_not_the_goal():
    messages = _classify(_allocation(), [_goal()])
    assert [m["code"] for m in messages] == [CONFLICT_RESERVE_EXCEEDS_WEALTH]
    message = messages[0]
    assert message["severity"] == "conflict"
    assert message["title"] == "Liquiditätsreserve übersteigt das Beratungsvermögen"
    # Beide Betraege stehen im Beratertext; das Ziel wird nicht beschuldigt.
    assert "CHF 2'000'000" in message["body_advisor"]
    assert "CHF 1'097'000" in message["body_advisor"]
    assert "Ursache ist die Reserve" in message["body_advisor"]
    for text in (message["title"], message["body_advisor"], message["body_client"]):
        assert "Pensionierung" not in text
        assert "Zielbetrag" not in text and "Sparrate" not in text
    assert message["goal_id"] is None
    assert "Reserve" in message["body_client"]


def test_reserve_message_comes_first_and_without_goals():
    # Ohne Ziele: die Ursache wird trotzdem genannt.
    assert [m["code"] for m in _classify(_allocation(), [])] == [CONFLICT_RESERVE_EXCEEDS_WEALTH]
    # Erreichbare Ziele (z.B. aus Zahlungsstroemen gedeckt): Reserve-Konflikt zuerst.
    codes = [m["code"] for m in _classify(_allocation(), [_goal("erreichbar", 0.95)])]
    assert codes == [CONFLICT_RESERVE_EXCEEDS_WEALTH, OK_COMFORTABLE]


def test_goal_message_stays_when_a_strategy_base_remains():
    # Reserve 500'000 unter dem Beratungsvermoegen: Basis > 0 -> Zielmeldung wie bisher.
    allocation = _allocation(
        reserve_needed_at_generation_rappen=50_000_000,
        external_reserve_at_generation_rappen=40_000_000,
    )
    assert [m["code"] for m in _classify(allocation, [_goal(probability=0.2)])] == [CONFLICT_DATA_INSUFFICIENT]
    # Altbestand ohne gespeicherte Werte und Kunde ohne Vermoegen: keine Reserve-Meldung.
    legacy = _allocation(advisory_wealth_at_generation_rappen=None, external_reserve_at_generation_rappen=None)
    assert [m["code"] for m in _classify(legacy, [_goal(probability=0.2)])] == [CONFLICT_DATA_INSUFFICIENT]
    empty = _allocation(advisory_wealth_at_generation_rappen=0, external_reserve_at_generation_rappen=0)
    assert [m["code"] for m in _classify(empty, [_goal(probability=0.2)])] == [CONFLICT_DATA_INSUFFICIENT]


def test_amounts_use_the_mandate_currency():
    message = classify_messages(
        _allocation(), [_goal()], "converged", SimpleNamespace(base_currency="EUR"), _ASSESSMENT,
    )[0]
    assert "EUR 2'000'000" in message["body_advisor"] and "EUR 1'097'000" in message["body_advisor"]


def test_engine_reports_the_reserve_when_min_reserve_exceeds_advisory_wealth(session_factory, advisor_user):
    """Audit-Fall: Beratungsvermögen 1'097'000, Mindestreserve 2'000'000, Ziel
    «Pensionierung». Die Engine muss die Reserve als Ursache melden."""
    from tests.test_runtime_contracts import (
        Goal, Mandate, RiskAssessmentCreate, WealthPosition, _FakeSignRequest,
        complete_risk_questionnaire_answers, create_risk_assessment,
        generate_target_allocation, seed_client_and_mandate,
    )

    client_id, mandate_id = seed_client_and_mandate(session_factory, advisor_user)
    stamp = "2026-03-27T00:00:00.000Z"
    with session_factory() as session:
        create_risk_assessment(
            request=_FakeSignRequest(), mandate_id=mandate_id, db=session, current_user=advisor_user,
            body=RiskAssessmentCreate(
                q_income_points=4, q_obligations_points=4, q_savings_points=12, q_wealth_points=12,
                investment_horizon_label="Mehr als 12 Jahre", investment_horizon_years=15,
                q_investment_goal_points=4, q_risk_preference_points=4, q_risk_behavior_points=4,
                answers=complete_risk_questionnaire_answers(),
            ),
        )
        session.add(WealthPosition(
            id="depot-h285-02", client_id=client_id, label="Depot", position_type="Depot",
            assignment="Beratungsvermögen", current_value_rappen=109_700_000, currency="CHF",
            alloc_equities_bps=5000, alloc_bonds_bps=4000, alloc_real_estate_bps=0,
            alloc_liquidity_bps=1000, alloc_alternatives_bps=0, is_active=1, created_at=stamp, updated_at=stamp,
        ))
        session.add(Goal(
            id="goal-h285-02", mandate_id=mandate_id, client_id=client_id, goal_family="Vermoegen",
            goal_type="Vermögensziel", label="Pensionierung", rank=1, goal_scope="Beratungsvermögen",
            value_mode="nominal", target_wealth_rappen=180_000_000, horizon_years=9, hardness="Hart",
            is_active=1, created_at=stamp, updated_at=stamp,
        ))
        session.commit()
        mandate = session.query(Mandate).filter(Mandate.id == mandate_id).one()
        result = generate_target_allocation(
            db=session, mandate=mandate, user_id=advisor_user.id,
            preferences={"policy": {}, "tilts": {}, "product": {}, "limits": {"minReserve": "2000000"},
                         "geo": {}, "assetClasses": {}},
        )

    assert result["strategy_base_rappen"] == 0
    conflicts = [m for m in result["messages"] if m["severity"] == "conflict"]
    assert [m["code"] for m in conflicts] == [CONFLICT_RESERVE_EXCEEDS_WEALTH]
    assert "CHF 2'000'000" in conflicts[0]["body_advisor"]
    assert "CHF 1'097'000" in conflicts[0]["body_advisor"]
    assert all("Pensionierung" not in m["body_advisor"] for m in conflicts)


# -- B7 (Codex H-285/H-287): Gleichstand ist kein "uebersteigt" ----------------

CONFLICT_RESERVE_BINDS_ALL_WEALTH = "CONFLICT_RESERVE_BINDS_ALL_WEALTH"
_STRICT_WORDS = ("übersteigt", "höher als", "grösser als", "mehr als")


def _reserve_case(reserve_rappen, *, needed=..., wealth=1_000_000, mandate=_MANDATE):
    allocation = _allocation(
        advisory_wealth_at_generation_rappen=wealth,
        external_reserve_at_generation_rappen=min(reserve_rappen, wealth),
        reserve_needed_at_generation_rappen=reserve_rappen if needed is ... else needed,
    )
    return classify_messages(allocation, [_goal()], "converged", mandate, _ASSESSMENT)[0]


def test_b7_equal_reserve_binds_all_wealth_and_claims_no_excess():
    """Codex-Probe: Reserve = Vermoegen = CHF 10'000. Basis 0 bleibt gemeldet,
    aber weder Code noch Titel noch Texte behaupten "hoeher"."""
    message = _reserve_case(1_000_000)
    assert message["code"] == CONFLICT_RESERVE_BINDS_ALL_WEALTH
    assert message["severity"] == "conflict"
    assert message["title"] == "Liquiditätsreserve bindet das gesamte Beratungsvermögen"
    assert "bindet das gesamte Vermögen" in message["body_client"]
    assert "kein Betrag zum Anlegen" in message["body_client"]
    assert message["body_advisor"].count("CHF 10'000") == 2
    assert "Ursache ist die Reserve" in message["body_advisor"]
    for text in (message["title"], message["body_advisor"], message["body_client"]):
        for word in _STRICT_WORDS:
            assert word not in text, (word, text)
        assert "Pensionierung" not in text


def test_b7_boundary_one_rappen_below_equal_and_above():
    # Darunter (Basis 1 Rappen): keine Reserve-Meldung, Zielmeldung wie bisher.
    assert _reserve_case(999_999)["code"] == CONFLICT_DATA_INSUFFICIENT
    assert _reserve_case(1_000_000)["code"] == CONFLICT_RESERVE_BINDS_ALL_WEALTH
    above = _reserve_case(1_000_001)
    assert above["code"] == CONFLICT_RESERVE_EXCEEDS_WEALTH
    assert above["title"] == "Liquiditätsreserve übersteigt das Beratungsvermögen"
    assert "höher als" in above["body_client"] and "höher als" in above["body_advisor"]
    assert "bindet" not in above["title"] + above["body_client"]


def test_b7_wording_follows_the_displayed_reserve_not_the_capped_one():
    # Die Reserve ausserhalb der Allokation ist auf das Vermoegen gedeckelt;
    # verglichen wird der ANGEZEIGTE Betrag (Bedarf 20'000 > Vermoegen 10'000).
    assert _reserve_case(1_000_000, needed=2_000_000)["code"] == CONFLICT_RESERVE_EXCEEDS_WEALTH
    # Bedarf unbekannt oder kleiner: angezeigt wird die gebundene Reserve = Vermoegen.
    for needed in (None, 0, 400_000):
        assert _reserve_case(1_000_000, needed=needed)["code"] == CONFLICT_RESERVE_BINDS_ALL_WEALTH


def test_b7_both_templates_are_registered_and_parallel():
    for code in (CONFLICT_RESERVE_EXCEEDS_WEALTH, CONFLICT_RESERVE_BINDS_ALL_WEALTH):
        assert code in ALL_CODES
        assert MESSAGE_TEMPLATES[code]["severity"] == "conflict"
        assert MESSAGE_TEMPLATES[code]["actions"] == ("review_constraints",)
    exceeds = MESSAGE_TEMPLATES[CONFLICT_RESERVE_EXCEEDS_WEALTH]
    assert "nicht kleiner als" not in exceeds["body_advisor"]
    assert "höher als" in exceeds["body_advisor"] and "höher als" in exceeds["body_client"]


def test_b7_no_invented_currency_for_legacy_mandates():
    for legacy in (SimpleNamespace(base_currency=None), SimpleNamespace(base_currency=" "),
                   SimpleNamespace(), None):
        for reserve in (1_000_000, 2_000_000):
            message = _reserve_case(reserve, mandate=legacy)
            assert "CHF" not in message["body_advisor"], message["body_advisor"]
            assert "(10'000)" in message["body_advisor"]
    assert "(20'000)" in _reserve_case(2_000_000, mandate=None)["body_advisor"]
    # Vorhandene Mandatswaehrung bleibt stehen (normalisiert).
    eur = _reserve_case(1_000_000, mandate=SimpleNamespace(base_currency=" eur "))
    assert eur["body_advisor"].count("EUR 10'000") == 2


from tests.test_runtime_contracts import advisor_user, session_factory  # noqa: E402,F401
