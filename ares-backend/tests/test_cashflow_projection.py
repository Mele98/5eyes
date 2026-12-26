from __future__ import annotations
import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture(autouse=True)
def _whole_first_year(monkeypatch):
    """H300-01: die Cashflow-Projektion zaehlt im Stichtagsjahr nur Zahlungen ab
    dem Bewertungsstichtag (wie die Engine, K-03/H285-01). Diese Tests pruefen
    Jahressummen, nicht den Stichtag -- der 01.01. laesst das ganze erste Jahr
    ausstehen (sonst nur im Januar gruen). Stichtagsgrenze:
    tests/test_h300_first_year_cutoff.py."""
    import datetime as _dt

    import services.cashflow_timeline as _timeline

    monkeypatch.setattr(_timeline, "valuation_date", lambda: _dt.date(_dt.date.today().year, 1, 1))

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db
from main import app
from models.clients import Client
from models.wealth import Cashflow, WealthInflow
from models.allocation import CapitalMarketAssumption
from models.users import User
from services.auth import get_current_user
import uuid, datetime, json


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test_cf_proj.db'}",
        connect_args={"check_same_thread": False},
    )
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield SF
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def advisor_user():
    return User(
        id="user-cfp-1", username="advisor", password_hash="h",
        full_name="Advisor", role="advisor", is_active=1,
        created_at="2026-04-02T00:00:00.000Z",
        updated_at="2026-04-02T00:00:00.000Z",
    )


@pytest.fixture()
def auth_client(session_factory, advisor_user):
    def override_db():
        with session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor_user
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _make_client(session_factory, advisor_id: str) -> str:
    cid = str(uuid.uuid4())
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Client(
            id=cid, client_number="CF-001", first_name="Hans", last_name="Muster",
            advisor_id=advisor_id, created_at=now, updated_at=now,
        ))
        s.commit()
    return cid


def _add_cashflow(session_factory, client_id: str, amount_rappen: int,
                  cf_type: str = "Income", frequency: str = "Jährlich") -> None:
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Cashflow(
            id=str(uuid.uuid4()), client_id=client_id,
            cashflow_type=cf_type, label="Test CF",
            amount_rappen=amount_rappen, frequency=frequency,
            is_active=1, created_at=now, updated_at=now,
        ))
        s.commit()


def test_cashflow_projection_returns_5_years(session_factory, auth_client, advisor_user):
    cid = _make_client(session_factory, advisor_user.id)
    _add_cashflow(session_factory, cid, 12_000_000)  # CHF 120k Income

    resp = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=5")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["years"]) == 5
    assert all(row["income_rappen"] == 12_000_000 for row in data["years"])
    assert all(row["recurring_income_rappen"] == 12_000_000 for row in data["years"])
    assert all(row["capital_inflow_rappen"] == 0 for row in data["years"])
    assert all(row["recurring_expense_rappen"] == 0 for row in data["years"])
    assert all(row["capital_outflow_rappen"] == 0 for row in data["years"])


def test_cashflow_projection_net_calculation(session_factory, auth_client, advisor_user):
    cid = _make_client(session_factory, advisor_user.id)
    _add_cashflow(session_factory, cid, 10_000_000, "Income")
    _add_cashflow(session_factory, cid, 4_000_000, "Expense")

    resp = auth_client.get(f"/clients/{cid}/cashflow-projection")

    assert resp.status_code == 200
    rows = resp.json()["years"]
    assert rows[0]["net_rappen"] == 6_000_000


def test_cashflow_projection_empty_client_returns_zeros(session_factory, auth_client, advisor_user):
    cid = _make_client(session_factory, advisor_user.id)

    resp = auth_client.get(f"/clients/{cid}/cashflow-projection")

    assert resp.status_code == 200
    rows = resp.json()["years"]
    assert all(r["net_rappen"] == 0 for r in rows)


def test_cashflow_projection_segments_one_off_flows(session_factory, auth_client, advisor_user):
    # Der Endpoint beginnt die Projektion beim laufenden Kalenderjahr
    # (``date.today().year`` in ``routers/clients.py``). Die Daten sind deshalb
    # relativ zu diesem Jahr: fest "2026/2028/2029" stimmte nur im Jahr 2026
    # (unter simulierter Wanduhr 2027-01-15 lag der 3a-Bezug in rows[1]).
    year0 = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Cashflow(
            id=str(uuid.uuid4()),
            client_id=cid,
            cashflow_type="Income",
            label="3a Bezug",
            amount_rappen=5_000_000,
            frequency="einmalig",
            nature="einmalig",
            valid_from=f"{year0 + 2}-01-01",
            valid_until=f"{year0 + 2}-01-01",
            is_active=1,
            created_at=now,
            updated_at=now,
        ))
        s.add(Cashflow(
            id=str(uuid.uuid4()),
            client_id=cid,
            cashflow_type="Expense",
            label="Leben",
            amount_rappen=2_000_000,
            frequency="jährlich",
            nature="wiederkehrend",
            valid_from=f"{year0}-01-01",
            valid_until=f"{year0 + 3}-12-31",
            is_active=1,
            created_at=now,
            updated_at=now,
        ))
        s.commit()

    resp = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=4")

    assert resp.status_code == 200
    rows = resp.json()["years"]
    assert [row["year"] for row in rows] == [year0, year0 + 1, year0 + 2, year0 + 3]
    assert rows[0]["recurring_income_rappen"] == 0
    assert rows[0]["capital_inflow_rappen"] == 0
    assert rows[0]["recurring_expense_rappen"] == 2_000_000
    assert rows[0]["capital_outflow_rappen"] == 0
    assert rows[2]["capital_inflow_rappen"] == 5_000_000
    assert rows[2]["net_rappen"] == 3_000_000


# ---------------------------------------------------------------------------
# Zeitraum-Fix (2026-06-12): Projektions-Horizont aus Stammdaten bis Lebensende,
# damit der Vermoegensverzehr nach Pensionierung sichtbar ist (statt hartes 40).
# ---------------------------------------------------------------------------

def _make_client_full(session_factory, advisor_id: str, **fields) -> str:
    cid = str(uuid.uuid4())
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Client(
            id=cid, client_number="CF-" + cid[:6], first_name="Leart", last_name="Test",
            advisor_id=advisor_id, created_at=now, updated_at=now, **fields,
        ))
        s.commit()
    return cid


def test_horizon_derives_to_life_end_from_birthdate(session_factory, auth_client, advisor_user):
    """Ohne Override, unbekannte Anrede: H-299 -- keine still angenommene
    Konstante (frueher Geburtsjahr +85 = 2055), sondern typisierter Grund;
    ohne weitere Quelle greift das Default 40."""
    cid = _make_client_full(
        session_factory,
        advisor_user.id,
        date_of_birth="1970-05-01",
    )
    body = auth_client.get(f"/clients/{cid}/cashflow-projection").json()
    assert body["life_expectancy_year"] is None
    assert body["life_expectancy_reason_code"] == "LIFE_EXPECTANCY_SEX_UNKNOWN"
    assert len(body["years"]) == 40


def test_horizon_for_couple_uses_later_calendar_life_expectancy(
    session_factory, auth_client, advisor_user,
):
    cid = _make_client_full(
        session_factory,
        advisor_user.id,
        date_of_birth="1960-03-20",
        salutation="Herr",
        partner_date_of_birth="1955-04-10",
        partner_salutation="Frau",
        household_type="Paar",
    )
    from types import SimpleNamespace

    from services.mortality.horizon import planning_life_expectancy_year

    body = auth_client.get(f"/clients/{cid}/cashflow-projection").json()
    # H-299: BFS-Sterbetafel bedingt auf das heutige Alter (frueher flach
    # Mann 2043 / Frau 2040). Codex-Auflage #1135: der Haushalt laeuft bis zum
    # Median des letzten Ueberlebenden -- nie kuerzer als das spaetere Einzeljahr.
    person = SimpleNamespace(date_of_birth="1960-03-20", salutation="Herr",
                             partner_date_of_birth=None, partner_salutation=None)
    partner = SimpleNamespace(date_of_birth="1955-04-10", salutation="Frau",
                              partner_date_of_birth=None, partner_salutation=None)
    couple = SimpleNamespace(date_of_birth="1960-03-20", salutation="Herr",
                             partner_date_of_birth="1955-04-10", partner_salutation="Frau")
    expected = planning_life_expectancy_year(client=couple)
    assert expected > max(planning_life_expectancy_year(client=person),
                          planning_life_expectancy_year(client=partner)) > 2043
    assert body["life_expectancy_year"] == expected
    assert body["years"][-1]["year"] == expected


def test_horizon_uses_investment_horizon_end_without_birthdate(session_factory, auth_client, advisor_user):
    """investment_horizon_end (Stammdatum) wird als Lebensende-Quelle genutzt."""
    cid = _make_client_full(session_factory, advisor_user.id, investment_horizon_end="2058-06-30")
    rows = auth_client.get(f"/clients/{cid}/cashflow-projection").json()["years"]
    assert rows[-1]["year"] == 2058


def test_explicit_override_beats_stammdaten(session_factory, auth_client, advisor_user):
    """Expliziter Berater-Override (?horizon_years=) hat Vorrang vor der Ableitung."""
    cid = _make_client_full(session_factory, advisor_user.id, date_of_birth="1970-01-01")
    rows = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=5").json()["years"]
    assert len(rows) == 5


def test_horizon_falls_back_to_40_without_stammdaten(session_factory, auth_client, advisor_user):
    """Ohne Geburtsdatum/Horizont-Ende/Mandat -> konservatives Default 40."""
    cid = _make_client(session_factory, advisor_user.id)
    rows = auth_client.get(f"/clients/{cid}/cashflow-projection").json()["years"]
    assert len(rows) == 40


def _add_cashflow_dated(session_factory, client_id, amount_rappen, cf_type,
                        valid_from, valid_until, frequency="jährlich"):
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Cashflow(
            id=str(uuid.uuid4()), client_id=client_id,
            cashflow_type=cf_type, label="Dated CF", nature="wiederkehrend",
            amount_rappen=amount_rappen, frequency=frequency,
            valid_from=valid_from, valid_until=valid_until,
            is_active=1, created_at=now, updated_at=now,
        ))
        s.commit()


def test_horizon_covers_all_cashflows_beyond_life_expectancy(session_factory, auth_client, advisor_user):
    """Leart-Szenario: AHV/Verzehr laufen via valid_until ueber die reine
    Lebenserwartung (Geburt+85) hinaus -> die Projektion MUSS bis zum letzten
    Cashflow-Jahr reichen, sonst wird der Vermoegensverzehr abgeschnitten."""
    cid = _make_client_full(session_factory, advisor_user.id, date_of_birth="1965-01-01")
    # Geburt 1965 + 85 = 2050; Cashflow laeuft aber bis 2060.
    _add_cashflow_dated(session_factory, cid, 3_500_000, "Income",
                        valid_from="2030-01-01", valid_until="2060-01-01")
    rows = auth_client.get(f"/clients/{cid}/cashflow-projection").json()["years"]
    assert rows[-1]["year"] == 2060


# ---------------------------------------------------------------------------
# CF-1/CF-2 (2026-07-16): Cashflow-Ansicht mit der Strategie-Engine angleichen —
# Inflation (is_inflation_linked), FX (Fremdwaehrung -> CHF), Wealth-Inflows.
# Sonst divergiert die dem Berater/Kunden gezeigte Tabelle von den Strategie-
# Zahlen (FIDLEG-Vertrauensrisiko).
# ---------------------------------------------------------------------------

def _add_current_cma(session_factory, advisor_id: str, inflation_bps_by_year: dict) -> None:
    """Legt eine aktuell gueltige CMA (is_current=1) mit Inflationspfad an."""
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(CapitalMarketAssumption(
            id=str(uuid.uuid4()),
            assumption_set_name="Test-CMA",
            version=1,
            valid_from="2026-01-01",
            is_current=1,
            inflation_path_json=json.dumps({str(k): int(v) for k, v in inflation_bps_by_year.items()}),
            created_by=advisor_id,
            created_at=now,
            updated_at=now,
        ))
        s.commit()


def _add_cashflow_flags(session_factory, client_id, amount_rappen, cf_type="Income",
                        frequency="jährlich", is_inflation_linked=0, currency="CHF"):
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(Cashflow(
            id=str(uuid.uuid4()), client_id=client_id,
            cashflow_type=cf_type, label="Flagged CF", nature="wiederkehrend",
            amount_rappen=amount_rappen, frequency=frequency,
            currency=currency, is_inflation_linked=is_inflation_linked,
            is_active=1, created_at=now, updated_at=now,
        ))
        s.commit()


def test_inflation_linked_cashflow_grows_over_years(session_factory, auth_client, advisor_user):
    """Ein is_inflation_linked=1 Cashflow erscheint im Startjahr nominal (Faktor 1.0)
    und in spaeteren Jahren aufgezinst — konsistent mit der Strategie-Engine."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})  # 2.0% p.a.
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income", is_inflation_linked=1)

    rows = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=15").json()["years"]

    # Startjahr (offset 0): nominal, kein Aufzinsen (User-Input ist Heute-Wert).
    assert rows[0]["recurring_income_rappen"] == 10_000_000
    # Jahr 10 (offset 9): kumuliert (1.02)^9 aufgezinst.
    expected_y10 = round(10_000_000 * (1.02 ** 9))
    assert rows[9]["recurring_income_rappen"] == expected_y10
    assert rows[9]["recurring_income_rappen"] > rows[0]["recurring_income_rappen"]
    # Monoton steigend ueber den Horizont.
    series = [r["recurring_income_rappen"] for r in rows]
    assert series == sorted(series)


def test_non_inflation_linked_cashflow_stays_nominal(session_factory, auth_client, advisor_user):
    """Kontrolle: is_inflation_linked=0 bleibt nominal, auch wenn eine CMA existiert."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income", is_inflation_linked=0)

    rows = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=15").json()["years"]
    assert all(r["recurring_income_rappen"] == 10_000_000 for r in rows)


def _add_fresh_fx(session_factory, currency, rate_x10000):
    """CCX-P3-FX: belegter, frischer Kurs (synthetischer Testvektor, keine Fachwerte)."""
    from models.fx_rate import FXRate

    now = _utc_now_iso()
    with session_factory() as s:
        s.add(FXRate(id=str(uuid.uuid4()), currency=currency, rate_x10000=rate_x10000, valid_from=now,
                     is_current=1, source="Manual", created_at=now, updated_at=now))
        s.commit()


def test_foreign_currency_cashflow_converted_to_chf(session_factory, auth_client, advisor_user):
    """Ein USD-Cashflow wird mit belegtem Kurs auf die explizite Zielwaehrung CHF
    konvertiert. CCX-P3-FX: ohne Zielwaehrung bleibt er in USD (nie still CHF),
    ohne belegten Kurs (nur Ersatzkurs DEFAULT_FX_RATES) wird gesperrt."""
    cid = _make_client(session_factory, advisor_user.id)
    # USD 100'000 (in Cents). is_inflation_linked=0 -> reiner FX-Effekt.
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income",
                        is_inflation_linked=0, currency="USD")

    native = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=3").json()
    assert native["amount_currency"] == "USD"
    assert native["years"][0]["recurring_income_rappen"] == 10_000_000
    blocked = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=3&target_currency=CHF")
    assert blocked.status_code == 409 and blocked.json()["detail"]["reason_code"] == "CCX_FX_BASIS_MISSING"

    _add_fresh_fx(session_factory, "USD", 8_800)
    rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=3&target_currency=CHF"
    ).json()["years"]
    # 10_000_000 * 0.88 = 8_800_000 CHF-Rappen.
    assert rows[0]["recurring_income_rappen"] == 8_800_000
    assert rows[0]["income_rappen"] == 8_800_000


def test_wealth_inflow_appears_in_projection(session_factory, auth_client, advisor_user):
    """Erwartete Vermoegenszufluesse (WealthInflow) erscheinen als Zufluss im
    Erwartungsjahr — analog zur Engine, die sie in die Projektion addiert."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(WealthInflow(currency="CHF",
            id=str(uuid.uuid4()), client_id=cid,
            label="Erbschaft", source_type="Erbschaft",
            amount_rappen=5_000_000, expected_year=start_year + 2,
            is_recurring=0, value_mode="nominal",
            is_active=1, created_at=now, updated_at=now,
        ))
        s.commit()

    rows = auth_client.get(f"/clients/{cid}/cashflow-projection?horizon_years=6").json()["years"]
    # Offset 2 = expected_year: Zufluss sichtbar.
    assert rows[2]["capital_inflow_rappen"] == 5_000_000
    assert rows[2]["income_rappen"] == 5_000_000
    assert rows[2]["net_rappen"] == 5_000_000
    # Andere Jahre: kein Zufluss.
    assert rows[0]["capital_inflow_rappen"] == 0
    assert rows[1]["capital_inflow_rappen"] == 0
    assert rows[3]["capital_inflow_rappen"] == 0


# ---------------------------------------------------------------------------
# Indexierungs-Schalter (2026-07-19, wie Referenzmethodik): Globaler Master-Toggle
# ?indexation=true|false. true (Default) = is_inflation_linked-Cashflows werden
# per CMA-Inflationspfad aufgezinst (heutiges Verhalten). false = alles nominal
# (keine Aufzinsung, auch nicht fuer Wealth-Inflows). FX bleibt unabhaengig aktiv.
# ---------------------------------------------------------------------------

def test_indexation_default_true_matches_explicit_true(session_factory, auth_client, advisor_user):
    """Default (kein Param) == ?indexation=true: Aufzinsung ist an."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income", is_inflation_linked=1)

    default_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15"
    ).json()["years"]
    true_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15&indexation=true"
    ).json()["years"]
    assert default_rows == true_rows


def test_indexation_false_keeps_inflation_linked_cashflow_nominal(
    session_factory, auth_client, advisor_user,
):
    """indexation=false: is_inflation_linked=1 bleibt in ALLEN Jahren nominal;
    indexation=true zinst die spaeteren Jahre auf -> true > false."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})  # 2.0% p.a.
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income", is_inflation_linked=1)

    off_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15&indexation=false"
    ).json()["years"]
    on_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15&indexation=true"
    ).json()["years"]

    # AUS: alle Jahre nominal (== Nominalwert), kein Aufzinsen.
    assert all(r["recurring_income_rappen"] == 10_000_000 for r in off_rows)
    # AN vs AUS: Startjahr identisch (Faktor 1.0), spaetere Jahre AN > AUS.
    assert on_rows[0]["recurring_income_rappen"] == off_rows[0]["recurring_income_rappen"]
    assert on_rows[9]["recurring_income_rappen"] > off_rows[9]["recurring_income_rappen"]
    assert on_rows[-1]["recurring_income_rappen"] > off_rows[-1]["recurring_income_rappen"]


def test_indexation_false_applies_to_expenses_too(session_factory, auth_client, advisor_user):
    """Der globale Schalter gilt auch fuer Ausgaben: is_inflation_linked=1 Expense
    bleibt bei indexation=false nominal, waechst bei true."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})
    _add_cashflow_flags(session_factory, cid, 4_000_000, "Expense", is_inflation_linked=1)

    off_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15&indexation=false"
    ).json()["years"]
    on_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=15&indexation=true"
    ).json()["years"]

    assert all(r["recurring_expense_rappen"] == 4_000_000 for r in off_rows)
    assert on_rows[9]["recurring_expense_rappen"] > off_rows[9]["recurring_expense_rappen"]


def test_indexation_false_keeps_fx_conversion_active(session_factory, auth_client, advisor_user):
    """FX ist keine Indexierung: ein USD-Cashflow wird auch bei indexation=false
    weiterhin zu CHF konvertiert."""
    cid = _make_client(session_factory, advisor_user.id)
    _add_cashflow_flags(session_factory, cid, 10_000_000, "Income",
                        is_inflation_linked=0, currency="USD")

    _add_fresh_fx(session_factory, "USD", 8_800)  # synthetischer Testvektor
    rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=3&indexation=false&target_currency=CHF"
    ).json()["years"]
    # FX bleibt aktiv: 10_000_000 * 0.88 = 8_800_000.
    assert rows[0]["recurring_income_rappen"] == 8_800_000


def test_indexation_false_wealth_inflow_nominal(session_factory, auth_client, advisor_user):
    """Wealth-Inflows mit value_mode='real' werden bei indexation=false NICHT
    aufgezinst (nominal); bei true zinst der CMA-Pfad sie auf -> true >= false."""
    start_year = datetime.date.today().year
    cid = _make_client(session_factory, advisor_user.id)
    _add_current_cma(session_factory, advisor_user.id, {start_year: 200})
    now = _utc_now_iso()
    with session_factory() as s:
        s.add(WealthInflow(currency="CHF",
            id=str(uuid.uuid4()), client_id=cid,
            label="Rente", source_type="Rente",
            amount_rappen=5_000_000, expected_year=start_year + 5,
            is_recurring=0, value_mode="real",
            is_active=1, created_at=now, updated_at=now,
        ))
        s.commit()

    off_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=10&indexation=false"
    ).json()["years"]
    on_rows = auth_client.get(
        f"/clients/{cid}/cashflow-projection?horizon_years=10&indexation=true"
    ).json()["years"]
    # Bei true wird der real-Zufluss per Inflationspfad hochskaliert -> >= nominal.
    assert on_rows[5]["capital_inflow_rappen"] >= off_rows[5]["capital_inflow_rappen"]
    assert off_rows[5]["capital_inflow_rappen"] == 5_000_000
