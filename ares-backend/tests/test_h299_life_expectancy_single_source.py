"""H-299 (Owner-Frage Q7, 21.12.2026): Lebensende-Horizont aus EINER Quelle.

Befund: Die Anzeige «Anlagehorizont auto» (Cashflow-/IST-Projektion) rechnete
flach Geburtsjahr + 83 (Herr) bzw. + 85 -- ohne Bezug zum heutigen Alter --,
und zwar doppelt (Browser: _lifeExpectancyEndYear/horizonLifeExpectancyAge,
Backend: services.planning_horizon). Monte Carlo, Solver und Bericht rechneten
gleichzeitig mit der BFS-Sterbetafel 2020-2022 (services.mortality.horizon).
Ein 80-jaehriger Herr bekam in der Anzeige 3 Jahre (BFS-Median: 9), ein
90-jaehriger gar keine.

Vertraege:
1. Ein 80-Jaehriger bekommt mehr als 5 Jahre (bedingte BFS-Restlebenserwartung).
2. Anzeige «auto» (GET /clients/{id}/cashflow-projection ohne horizon_years)
   und Engine (life_expectancy_year_from_mandate) liefern dasselbe Jahr --
   auch bei aktiver Mortalitaets-Simulation (80-%-Quantil).
3. Paar: Median des letzten Ueberlebenden (Codex-Auflage #1135; vorher das
   Maximum der beiden Einzelmediane).
4. Untergrenze: mindestens 1 Jahr Restlaufzeit, auch jenseits des Tafelendes.
5. Keine Tafel anwendbar -> typisierter Grund, kein still angenommenes +83/85.
6. Browser: keine eigene Formel; der Mandatshorizont-Vorschlag kommt vom
   Backend-Endpunkt /clients/life-expectancy-preview.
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
from types import SimpleNamespace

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
from services.mortality.horizon import life_expectancy_year_from_mandate  # noqa: E402
import services.planning_horizon as planning_horizon  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402
from test_optimizer_shadow_mode import _seed_realistic_mandate, session_factory  # noqa: E402,F401


def life_expectancy_year_for(**kwargs):
    return planning_horizon.life_expectancy_year_for(**kwargs)


def _client(**values):
    defaults = {
        "date_of_birth": None, "salutation": None,
        "partner_date_of_birth": None, "partner_salutation": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def _mandate(client=None, **values):
    defaults = {
        "client": client, "life_expectancy_year": None,
        "client_birth_year": None, "client_sex": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------- 1, 3, 4, 5

def test_80_year_old_gets_more_than_five_years():
    """Alt: 1946 + 83 = 2029 -> 3 Jahre ab 2026. BFS 2025 bedingt auf Alter 80:
    Median-Restlebenserwartung 10 Jahre -> 2036 (H-310; Naeherung 2035)."""
    with bound_valuation_date(date(2026, 1, 1)):
        year = life_expectancy_year_for(client=_client(date_of_birth="1946-03-20", salutation="Herr"))
    assert year - 2026 > 5
    assert year == 2036


@pytest.mark.parametrize(
    ("dob", "salutation", "expected"),
    [
        # H-310 (BFS 2025); in Klammern flach / Naeherung 2020-2022
        ("1998-09-12", "Herr", 2084),  # Owner-Fall: 28-jaehriger Herr (2081 / 2082)
        ("1996-06-01", "Herr", 2082),  # 30 M (2079 / 2080)
        ("1976-06-01", "Frau", 2066),  # 50 F (2061 / 2064)
        ("1961-06-01", "Herr", 2048),  # 65 M (2044 / 2046)
        ("1936-06-01", "Frau", 2031),  # 90 F (2021 in der Vergangenheit / 2031)
    ],
)
def test_bfs_conditional_year_by_age(dob, salutation, expected):
    with bound_valuation_date(date(2026, 12, 21)):
        assert life_expectancy_year_for(client=_client(date_of_birth=dob, salutation=salutation)) == expected


def test_couple_uses_last_survivor_median():
    """Codex-Auflage #1135: Mann 66 (Median 2047), Frau 71 (Median 2045).
    Letzter Ueberlebender unter Unabhaengigkeit: 2050, nicht max = 2047
    (H-310, BFS 2025; Naeherung 2046/2044/2049)."""
    client = _client(
        date_of_birth="1960-03-20", salutation="Herr",
        partner_date_of_birth="1955-04-10", partner_salutation="Frau",
    )
    with bound_valuation_date(date(2026, 1, 1)):
        man = life_expectancy_year_for(client=_client(date_of_birth="1960-03-20", salutation="Herr"))
        woman = life_expectancy_year_for(client=_client(date_of_birth="1955-04-10", salutation="Frau"))
        assert (man, woman) == (2047, 2045)
        assert life_expectancy_year_for(client=client) == 2050 > max(man, woman)


def test_floor_at_least_one_year_beyond_table_end():
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(client=_client(date_of_birth="1900-03-20", salutation="Frau")) == 2027


@pytest.mark.parametrize(
    ("client", "mandate_values", "reason"),
    [
        (_client(date_of_birth="1960-03-20"), {}, "LIFE_EXPECTANCY_SEX_UNKNOWN"),
        (_client(date_of_birth="1960-03-20", salutation="Herr"), {"jurisdiction": "DE"},
         "LIFE_EXPECTANCY_TABLE_UNAVAILABLE"),
    ],
)
def test_no_table_is_typed_not_plus_83(client, mandate_values, reason):
    with pytest.raises(planning_horizon.LifeExpectancyUnavailableError) as exc:
        life_expectancy_year_for(mandate=_mandate(client, **mandate_values))
    assert exc.value.reason_code == reason


def test_no_birth_year_means_no_life_year():
    assert life_expectancy_year_for(client=_client(salutation="Herr")) is None


# ---------------------------------------------------------------- 2 (API vs Engine)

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


@pytest.mark.parametrize("mortality_simulation", [0, 1])
@pytest.mark.parametrize(
    ("age", "partner"),
    # H300-03 (Codex H-300): Regression auch Alter 90 und Paare.
    [(80, None), (90, None), (90, (88, "Frau")), (65, (60, "Frau"))],
)
def test_ui_auto_horizon_and_engine_use_same_year(api, session_factory, mortality_simulation, age, partner):  # noqa: F811
    advisor_id, client_id, mandate_id, _a, _g = _seed_realistic_mandate(
        session_factory, suffix=f"h299-{uuid.uuid4().hex[:8]}",
    )
    birth_year = date.today().year - age
    with session_factory() as s:
        client = s.query(Client).filter(Client.id == client_id).one()
        client.date_of_birth = f"{birth_year}-03-20"
        client.salutation = "Herr"
        if partner:
            client.partner_date_of_birth = f"{date.today().year - partner[0]}-07-01"
            client.partner_salutation = partner[1]
        mandate = s.query(Mandate).filter(Mandate.id == mandate_id).one()
        mandate.use_mortality_simulation = mortality_simulation
        s.commit()
        engine_year = life_expectancy_year_from_mandate(mandate, client=mandate.client)
        advisor = s.query(User).filter(User.id == advisor_id).one()

    http, holder = api
    holder["user"] = advisor
    response = http.get(f"/clients/{client_id}/cashflow-projection?mandate_id={mandate_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert engine_year - date.today().year >= (5 if age < 90 else 1)
    assert body["life_expectancy_year"] == engine_year
    assert body["life_expectancy_basis"]["year"] == engine_year
    assert body["life_expectancy_basis"]["couple"] is bool(partner)
    # Der abgeleitete Horizont laeuft mindestens bis zum Lebensende-Jahr (inkl.).
    assert body["years"][-1]["year"] >= engine_year


def test_preview_endpoint_uses_same_source(api, session_factory):  # noqa: F811
    advisor_id, *_ = _seed_realistic_mandate(session_factory, suffix=f"h299p-{uuid.uuid4().hex[:8]}")
    with session_factory() as s:
        advisor = s.query(User).filter(User.id == advisor_id).one()
    http, holder = api
    holder["user"] = advisor
    dob = f"{date.today().year - 80}-03-20"
    ok = http.get(f"/clients/life-expectancy-preview?date_of_birth={dob}&salutation=Herr").json()
    assert ok["year"] == life_expectancy_year_for(client=_client(date_of_birth=dob, salutation="Herr"))
    typed = http.get(f"/clients/life-expectancy-preview?date_of_birth={dob}&salutation=Divers").json()
    assert typed["year"] is None and typed["reason_code"] == "LIFE_EXPECTANCY_SEX_UNKNOWN"


# ---------------------------------------------------------------- 6 (Browser)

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


def test_monolith_has_no_flat_life_expectancy_formula():
    src = read_monolith_bundle()
    for flat in ("isMale?83:85", "horizonLifeExpectancyAge", "'Mann bis Alter 83'"):
        assert flat not in src, flat
    assert "life_expectancy_year" in _extract_function(src, "_lifeExpectancyEndYear")


def test_mandate_horizon_suggestion_comes_from_backend():
    """Node fuehrt die echte Monolith-Funktion aus. Alt: sofort 1946+83 ->
    Ende 2029-03-20 ohne Backend-Aufruf. Neu: erst Backend-Abfrage, dann das
    gelieferte Jahr (Ende 31.12.)."""
    if shutil.which("node") is None:
        pytest.skip("node not available")
    src = read_monolith_bundle()
    cache = re.search(r"\nvar lifeExpectancyPreviewCache=[^\n]*;", src)
    script = "\n".join([
        cache.group(0) if cache else "",
        "function normalizeHouseholdValue(v){return v;}",
        "function isDemoClientId(id){return !id;}var currentClientId=null,currentMandateId=null,currentPersona=null;",  # H300-03: Demo/ohne Kunde
        "function activeMandateParam(){return '';}",
        "function todayIsoDateString(){return '2026-12-21';}",
        "function formatRiskDateLabel(v){return v;}",
        "function mandateHorizonYearsBetween(a,b){return parseInt(b,10)-parseInt(a,10);}",
        "var __calls=[];function syncStammdatenSuggestedHorizon(){}function applyGoalDerivedRiskHorizon(){}",
        "var API={get:function(u){__calls.push(u);return Promise.resolve({year:2035});}};",
        _extract_function(src, "deriveSuggestedMandateHorizonFromSource"),
        "var p={salutation:'Herr',date_of_birth:'1946-03-20',household_type:'Einzelperson'};",
        "var first=deriveSuggestedMandateHorizonFromSource(p);",
        "setTimeout(function(){var second=deriveSuggestedMandateHorizonFromSource(p);",
        "console.log(JSON.stringify({first:first,second:second,calls:__calls}));},0);",
    ])
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["calls"] and result["calls"][0].startswith("/clients/life-expectancy-preview?")
    assert "date_of_birth=1946-03-20" in result["calls"][0]
    assert result["first"] is None
    assert result["second"]["end"] == "2035-12-31"


# ---------------------------------------------------------------- H300-03 (Codex H-300)

def test_versioned_horizon_dataset_names_method_and_longer_quantile():
    """Codex H300-03: ein versionierter Horizontdatensatz (Bezugsjahr, Quelle,
    Methode, Quantil, Paarannahme, Override); der laengere 80-%-Horizont wird
    nur ausgewiesen, nicht still aufgeschlagen."""
    with bound_valuation_date(date(2026, 12, 21)):
        single = planning_horizon.life_expectancy_basis_for(
            client=_client(date_of_birth="1998-09-12", salutation="Herr"))
        couple = planning_horizon.life_expectancy_basis_for(client=_client(
            date_of_birth="1936-06-01", salutation="Herr",
            partner_date_of_birth="1936-06-01", partner_salutation="Frau"))
        override = planning_horizon.life_expectancy_basis_for(
            mandate=_mandate(_client(date_of_birth="1998-09-12", salutation="Herr"),
                             life_expectancy_year=2095))
    assert single["version"] and single["reference_year"] == 2026
    assert single["source"] == "BFS-Sterbetafel-2025-Periode.v1"
    assert (single["method"], single["quantile"], single["couple"]) == ("median_longer_living_person", 0.5, False)
    assert single["year"] == 2084 and single["longevity_year_p80"] == 2091  # H-310 (Naeherung 2082/2090)
    assert "Periodentafel" in single["text"] and "2091" in single["text"]
    # Alter 90, Paar (Codex-Auflage #1135): Median UND P80 des letzten
    # Ueberlebenden (vorher Median = laenger lebende Person = 2031).
    assert couple["couple"] is True and couple["year"] == 2033
    assert couple["method"] == "median_last_survivor" and couple["quantile"] == 0.5
    assert couple["longevity_year_p80"] == 2036
    assert couple["label"] == "Lebenserwartung Haushalt (letzter Überlebender, Median) Ende 2033"
    assert "F₁(t)·F₂(t)" in couple["text"] and "Unabhängigkeit" in couple["text"]
    assert "(80-%-Quantil, letzter Überlebender): Ende 2036" in couple["text"]
    assert single["label"] == "Ende 2084 (Lebenserwartung BFS-Sterbetafel)"
    assert override["override"] is True and override["year"] == 2095 and override["method"] == "override"
