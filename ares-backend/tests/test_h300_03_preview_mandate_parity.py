"""H300-03 (Probelauf 3b, 23.12.2026): eine Horizontquelle fuer Stammdaten
und Cashflow-/IST-Seite.

Befund (Tester-DB-Kopie, tester/2026-12-22b @90d30f30): Kundin ohne Anrede,
Geschlecht nur im Mandat (``client_sex``). Die Cashflow-Seite zeigte
«Anlagehorizont bis 2060 (35 J.) auto» (Server faellt in
_person_birth_year_and_sex auf mandate.client_sex zurueck), die Stammdaten
«—», weil ``/clients/life-expectancy-preview`` das Mandat nicht kannte und
LIFE_EXPECTANCY_SEX_UNKNOWN lieferte.

Vertraege:
1. Vorschau mit ``client_id`` (bzw. ``mandate_id``) = Server-Horizont der
   Cashflow-Projektion = Engine (life_expectancy_year_from_mandate) fuer
   (a) Anrede gesetzt, (b) nur Geschlecht/Geburtsjahr im Mandat, (c) nichts,
   (d) Paar -- mit und ohne Mortalitaets-Simulation.
2. (c): beide Ansichten nennen denselben Grund, kein Jahr.
3. Mandantentrennung: Kunde/Mandat einer fremden Firma -> 404; Mandat eines
   anderen Kunden -> 404.
4. Browser: die Vorschau schickt die client_id mit und zeigt bei fehlendem
   Geschlecht «nicht ableitbar – Anrede/Geschlecht fehlt» (Stammdaten wie
   Cashflow-Seite).
5. Codex-Auflage #1135: Paare 90/88, 65/60 und gleich alt -- Vorschau =
   Server = Engine = Monte-Carlo-Horizont = Orakel des letzten Ueberlebenden
   (Median bzw. P80 bei aktiver Mortalitaets-Simulation), dieselbe
   Anzeigezeile «Lebenserwartung Haushalt (letzter Überlebender, …) Ende JJJJ»;
   Partner ohne Geschlecht: Einzelperson, Grund im Hinweis.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.monolith_source import read_monolith_bundle

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.mortality.horizon import life_expectancy_year_from_mandate, mandate_reference_year  # noqa: E402
from services.portfolio_engine_mc_simulation import _simulation_horizon_derivation  # noqa: E402
from test_1135_couple_last_survivor_horizon import oracle_offset  # noqa: E402
from test_optimizer_shadow_mode import _now, _seed_realistic_mandate, session_factory  # noqa: E402,F401

SEX_UNKNOWN = "LIFE_EXPECTANCY_SEX_UNKNOWN"


@pytest.fixture()
def api(session_factory):  # noqa: F811
    def override_db():
        with session_factory() as session:
            yield session

    holder: dict = {}
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    with TestClient(app) as client:
        yield client, holder
    app.dependency_overrides.clear()


def _seed(session_factory, *, client_values: dict, mandate_values: dict):  # noqa: F811
    advisor_id, client_id, mandate_id, _a, _g = _seed_realistic_mandate(
        session_factory, suffix=f"h30003-{uuid.uuid4().hex[:8]}",
    )
    with session_factory() as s:
        client = s.query(Client).filter(Client.id == client_id).one()
        for key, value in client_values.items():
            setattr(client, key, value)
        client.tenant_id = "firm-a"
        mandate = s.query(Mandate).filter(Mandate.id == mandate_id).one()
        for key, value in mandate_values.items():
            setattr(mandate, key, value)
        mandate.tenant_id = "firm-a"
        advisor = s.query(User).filter(User.id == advisor_id).one()
        advisor.tenant_id = "firm-a"
        s.commit()
        engine_year = life_expectancy_year_from_mandate(mandate, client=mandate.client)
        if engine_year is not None:
            # #1135: der Monte-Carlo-Horizont liest dieselbe Quelle (inkl. Endjahr).
            derivation = _simulation_horizon_derivation([], mandate)
            assert derivation["components"]["life_expectancy"] == engine_year - mandate_reference_year(mandate) + 1
        s.refresh(advisor)
    return advisor, client_id, mandate_id, engine_year


def _preview_query(client_values: dict) -> str:
    """Was der Browser schickt: die Stammdaten der Person (wie currentPersona)."""
    parts = []
    for key in ("date_of_birth", "salutation", "partner_date_of_birth", "partner_salutation"):
        parts.append(f"{key}={client_values.get(key) or ''}")
    return "&".join(parts)


CASE_NAMES = ("anrede", "nichts", "nur_mandat_geburtsjahr", "nur_mandat_geschlecht", "paar",
              "paar_90_88", "paar_65_60", "paar_gleich_alt", "paar_partner_ohne_geschlecht")
# #1135: (Alter Mann, Alter Frau) der vollstaendigen Paare fuer das Orakel.
COUPLE_AGES = {"paar": (75, 60), "paar_90_88": (90, 88), "paar_65_60": (65, 60), "paar_gleich_alt": (70, 70)}


def _couple_case(age_man: int, age_woman, year: int) -> tuple[dict, dict]:
    client = {"date_of_birth": f"{year - age_man}-01-15", "salutation": "Herr",
              "partner_date_of_birth": f"{year - age_woman}-07-01" if age_woman else None,
              "partner_salutation": "Frau" if age_woman else None,
              "household_type": "Paar", "partner_first_name": "P", "partner_last_name": "Q"}
    if not age_woman:  # Partner ohne Geschlecht: Geburtsdatum ja, Anrede nein
        client["partner_date_of_birth"] = f"{year - 60}-07-01"
    return client, {"client_sex": "M", "client_birth_year": year - age_man}


def _cases() -> dict:
    """Erst zur Laufzeit gelesen (KN6-Waechter: keine Uhr beim Import)."""
    YEAR = date.today().year
    return {
        # (a) Anrede gesetzt: Anrede schlaegt Mandats-Geschlecht.
        "anrede": ({"date_of_birth": f"{YEAR - 62}-04-02", "salutation": "Frau"},
                   {"client_sex": "M", "client_birth_year": YEAR - 62}),
        # (b) Befund: keine Anrede, Geschlecht nur im Mandat.
        "nur_mandat_geschlecht": ({"date_of_birth": f"{YEAR - 62}-04-02", "salutation": None},
                                  {"client_sex": "F", "client_birth_year": YEAR - 62}),
        # (b') auch das Geburtsjahr nur im Mandat.
        "nur_mandat_geburtsjahr": ({"date_of_birth": None, "salutation": None},
                                   {"client_sex": "M", "client_birth_year": YEAR - 70}),
        # (c) nichts: weder Anrede noch Mandats-Geschlecht.
        "nichts": ({"date_of_birth": f"{YEAR - 62}-04-02", "salutation": None},
                   {"client_sex": None, "client_birth_year": YEAR - 62}),
        # (d) Paar: Hauptperson ohne Anrede (Mandats-Geschlecht), Partnerin mit Anrede.
        "paar": ({"date_of_birth": f"{YEAR - 75}-01-15", "salutation": None,
                  "partner_date_of_birth": f"{YEAR - 60}-09-01", "partner_salutation": "Frau",
                  "household_type": "Paar", "partner_first_name": "P", "partner_last_name": "Q"},
                 {"client_sex": "M", "client_birth_year": YEAR - 75}),
        "paar_90_88": _couple_case(90, 88, YEAR),
        "paar_65_60": _couple_case(65, 60, YEAR),
        "paar_gleich_alt": _couple_case(70, 70, YEAR),
        "paar_partner_ohne_geschlecht": _couple_case(65, None, YEAR),
    }


@pytest.mark.parametrize("mortality_simulation", [0, 1])
@pytest.mark.parametrize("case", CASE_NAMES)
def test_preview_equals_server_horizon(api, session_factory, case, mortality_simulation):  # noqa: F811
    client_values, mandate_values = _cases()[case]
    advisor, client_id, mandate_id, engine_year = _seed(
        session_factory, client_values=client_values,
        mandate_values={**mandate_values, "use_mortality_simulation": mortality_simulation},
    )
    http, holder = api
    holder["user"] = advisor
    projection = http.get(f"/clients/{client_id}/cashflow-projection")
    assert projection.status_code == 200, projection.text
    projection = projection.json()
    query = _preview_query(client_values)
    by_client = http.get(f"/clients/life-expectancy-preview?{query}&client_id={client_id}")
    by_mandate = http.get(f"/clients/life-expectancy-preview?{query}&mandate_id={mandate_id}")
    assert by_client.status_code == 200 and by_mandate.status_code == 200, by_client.text
    for preview in (by_client.json(), by_mandate.json()):
        assert preview["year"] == projection["life_expectancy_year"] == engine_year, case
        assert preview["reason_code"] == projection["life_expectancy_reason_code"], case
        assert preview["note"] == projection["life_expectancy_note"], case
    if case in COUPLE_AGES:
        man, woman = COUPLE_AGES[case]
        quantile = 0.8 if mortality_simulation else 0.5
        assert engine_year == date.today().year + oracle_offset([(man, "M"), (woman, "F")], quantile), case
        basis = projection["life_expectancy_basis"]
        assert basis["couple"] is True and basis["year"] == engine_year
        label = ("Lebenserwartung Haushalt (letzter Überlebender, "
                 + ("80-%-Quantil" if mortality_simulation else "Median") + f") Ende {engine_year}")
        assert basis["label"] == label
        assert by_client.json()["label"] == by_mandate.json()["label"] == label
        assert basis["longevity_year_p80"] == date.today().year + oracle_offset([(man, "M"), (woman, "F")], 0.8)
    if case == "paar_partner_ohne_geschlecht":
        single = date.today().year + oracle_offset([(65, "M")], 0.5)
        assert engine_year == (single if not mortality_simulation
                               else date.today().year + oracle_offset([(65, "M")], 0.8))
        assert projection["life_expectancy_basis"]["couple"] is False
        assert projection["life_expectancy_note"].endswith("ohne Partner gerechnet.")
    if case == "nichts":
        assert engine_year is None
        assert projection["life_expectancy_reason_code"] == SEX_UNKNOWN
        assert projection["life_expectancy_note"].startswith("Anrede/Geschlecht fehlt")
    else:
        assert engine_year and engine_year > date.today().year, case


def test_preview_without_client_stays_pure_calculation(api, session_factory):  # noqa: F811
    """Ohne client_id/mandate_id rechnet die Vorschau wie bisher nur aus den Eingaben."""
    advisor, *_ = _seed(session_factory, client_values={}, mandate_values={})
    http, holder = api
    holder["user"] = advisor
    body = http.get(f"/clients/life-expectancy-preview?date_of_birth={date.today().year - 62}-04-02").json()
    assert body["year"] is None and body["reason_code"] == SEX_UNKNOWN


def test_preview_is_tenant_scoped(api, session_factory):  # noqa: F811
    advisor, client_id, mandate_id, _ = _seed(
        session_factory, client_values=_cases()["nur_mandat_geschlecht"][0],
        mandate_values=_cases()["nur_mandat_geschlecht"][1],
    )
    other_advisor, other_client_id, other_mandate_id, _ = _seed(
        session_factory, client_values={}, mandate_values={},
    )
    now = _now()
    with session_factory() as s:
        stranger = User(id=f"adm-{uuid.uuid4().hex[:8]}", username=f"adm-b-{uuid.uuid4().hex[:6]}",
                        password_hash="h", full_name="Admin Firma B", role="admin", is_active=1,
                        tenant_id="firm-b", created_at=now, updated_at=now)
        s.add(stranger)
        s.commit()
        s.refresh(stranger)
    http, holder = api
    holder["user"] = stranger
    assert http.get(f"/clients/life-expectancy-preview?client_id={client_id}").status_code == 404
    assert http.get(f"/clients/life-expectancy-preview?mandate_id={mandate_id}").status_code == 404
    holder["user"] = advisor
    # Mandat eines anderen Kunden (anderer Berater) bzw. nicht passendes Paar client/mandate.
    assert http.get(f"/clients/life-expectancy-preview?mandate_id={other_mandate_id}").status_code == 404
    assert http.get(
        f"/clients/life-expectancy-preview?client_id={client_id}&mandate_id={other_mandate_id}"
    ).status_code == 404
    holder["user"] = other_advisor
    assert http.get(
        f"/clients/life-expectancy-preview?client_id={client_id}&mandate_id={mandate_id}"
    ).status_code == 404
    assert http.get(f"/clients/life-expectancy-preview?client_id={other_client_id}").status_code == 200


def test_active_mandate_decides_when_client_has_two_mandates(api, session_factory):  # noqa: F811
    """Nachtrag H300-03: Kunde mit zwei Mandaten (verschiedenes Geschlecht und
    Geburtsjahr). Mit der mandate_id des aktiven Mandats nennen Projektion,
    Vorschau und Engine dasselbe Jahr -- das des aktiven Mandats, nicht das des
    juengsten. Ohne mandate_id bleibt der Rueckfall «juengstes Mandat»."""
    year = date.today().year
    client_values = {"date_of_birth": None, "salutation": None}
    advisor, client_id, active_id, _ = _seed(
        session_factory, client_values=client_values,
        mandate_values={"client_sex": "F", "client_birth_year": year - 50,
                        "created_at": "2020-01-01T00:00:00.000Z"},
    )
    newer_id = str(uuid.uuid4())
    with session_factory() as s:
        s.add(Mandate(id=newer_id, client_id=client_id, mandate_number=f"M-{newer_id[:6]}",
                      mandate_type="Anlageberatung", opened_at=_now(), status="Inaktiv",
                      client_sex="M", client_birth_year=year - 80, tenant_id="firm-a",
                      created_at="2026-01-01T00:00:00.000Z", updated_at=_now()))
        s.commit()
        active = s.query(Mandate).filter(Mandate.id == active_id).one()
        newer = s.query(Mandate).filter(Mandate.id == newer_id).one()
        active_year = life_expectancy_year_from_mandate(active, client=active.client)
        newer_year = life_expectancy_year_from_mandate(newer, client=newer.client)
    assert active_year and newer_year and active_year != newer_year
    http, holder = api
    holder["user"] = advisor
    query = _preview_query(client_values)
    projection = http.get(f"/clients/{client_id}/cashflow-projection?mandate_id={active_id}").json()
    preview = http.get(
        f"/clients/life-expectancy-preview?{query}&client_id={client_id}&mandate_id={active_id}").json()
    assert projection["life_expectancy_year"] == preview["year"] == active_year
    assert preview["note"] == projection["life_expectancy_note"]
    # Rueckfall ohne mandate_id: juengstes Mandat (unveraendert), fuer beide gleich.
    fallback = http.get(f"/clients/{client_id}/cashflow-projection").json()
    fallback_preview = http.get(f"/clients/life-expectancy-preview?{query}&client_id={client_id}").json()
    assert fallback["life_expectancy_year"] == fallback_preview["year"] == newer_year
    # Fremdes bzw. geloeschtes Mandat: 404 statt still ein anderes Mandat.
    _, other_client, other_mandate, _ = _seed(session_factory, client_values={}, mandate_values={})
    assert http.get(f"/clients/{client_id}/cashflow-projection?mandate_id={other_mandate}").status_code == 404
    with session_factory() as s:
        s.query(Mandate).filter(Mandate.id == newer_id).one().deleted_at = _now()
        s.commit()
    assert http.get(f"/clients/{client_id}/cashflow-projection?mandate_id={newer_id}").status_code == 404
    assert http.get(
        f"/clients/life-expectancy-preview?client_id={client_id}&mandate_id={newer_id}").status_code == 404


# ---------------------------------------------------------------- Browser (Node)

def _extract_function(src: str, name: str) -> str:
    match = re.search(r"\nfunction " + re.escape(name) + r"\(", src)
    assert match, f"Monolith-Funktion {name} nicht gefunden"
    start = match.start() + 1
    i = src.index("{", start)
    depth, j = 1, i + 1
    while depth:
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        j += 1
    return src[start:j]


def _run_node(lines: list[str]) -> dict:
    out = subprocess.run(["node", "-e", "\n".join(lines)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_browser_preview_sends_client_and_names_missing_sex():
    """Echte Monolith-Funktionen: die Vorschau schickt client_id mit (auch ohne
    Geburtsdatum im Kunden -- Geburtsjahr im Mandat), Stammdaten und
    Cashflow-Seite zeigen bei fehlendem Geschlecht denselben Grund."""
    src = read_monolith_bundle()
    cache = re.search(r"\nvar lifeExpectancyPreviewCache=[^\n]*;", src)
    result = _run_node([
        cache.group(0) if cache else "",
        "function normalizeHouseholdValue(v){return v;}",
        "function isDemoClientId(id){return !id;}",
        "var currentClientId='c-1',currentMandateId='m-1',cashflowIndexationOn=true;",
        "function isDemoMandateId(id){return !id;}function effectiveCashflowProjectionHorizon(){return null;}",
        _extract_function(src, "activeMandateParam"),
        _extract_function(src, "cashflowProjectionQuery"),
        "function todayIsoDateString(){return '2026-12-23';}",
        "function formatRiskDateLabel(v){return v;}",
        "function mandateHorizonYearsBetween(a,b){return parseInt(b,10)-parseInt(a,10);}",
        "var __calls=[];function syncStammdatenSuggestedHorizon(){}function applyGoalDerivedRiskHorizon(){}"
        "function renderHouseholdGridFromCurrentPersona(){}",
        "var API={get:function(u){__calls.push(u);return Promise.resolve("
        "u.indexOf('?date_of_birth=&')>=0?{year:2060}:"
        "{reason_code:'LIFE_EXPECTANCY_SEX_UNKNOWN',note:'Anrede/Geschlecht fehlt; x'});}};",
        "var currentPersona={date_of_birth:'1964-04-02',household_type:'Einzelperson'};",
        "function loadIstHorizonOverride(){return null;}",
        "var currentCashflowProjection={years:[{year:2026},{year:2065}],"
        "life_expectancy_reason_code:'LIFE_EXPECTANCY_SEX_UNKNOWN',life_expectancy_note:'n'};",
        "var __el={};var document={getElementById:function(){return __el;}};",
        _extract_function(src, "lifeExpectancyNa"),
        _extract_function(src, "deriveSuggestedMandateHorizonFromSource"),
        _extract_function(src, "currentMandateHorizonRange"),
        _extract_function(src, "updateHorizonEffectiveLabel"),
        "deriveSuggestedMandateHorizonFromSource({household_type:'Einzelperson'});",
        "currentMandateHorizonRange();",
        "setTimeout(function(){",
        "var noDob=deriveSuggestedMandateHorizonFromSource({household_type:'Einzelperson'});",
        "var range=currentMandateHorizonRange();updateHorizonEffectiveLabel();",
        "console.log(JSON.stringify({calls:__calls,noDob:noDob,range:range,cf:__el.textContent,"
        "q:cashflowProjectionQuery(),qLoad:cashflowProjectionQuery('m-2'),qNone:cashflowProjectionQuery(null)}));},0);",
    ])
    assert len(result["calls"]) == 2
    assert all("client_id=c-1" in call for call in result["calls"])
    # Nachtrag: aktives Mandat der App an Vorschau und Cashflow-Projektion.
    assert all("mandate_id=m-1" in call for call in result["calls"])
    assert result["q"] == "?mandate_id=m-1" and result["qLoad"] == "?mandate_id=m-2"
    assert result["qNone"] == ""
    # Geburtsjahr nur im Mandat: trotzdem Backend-Abfrage, Jahr aus dem Server.
    assert result["noDob"]["end"] == "2060-12-31"
    na = "nicht ableitbar – Anrede/Geschlecht fehlt"
    assert result["range"]["label"] == na
    assert result["range"]["basis"].startswith("Anrede/Geschlecht fehlt")
    assert result["cf"] == "= bis 2065 (2 J.) · Lebensende " + na
