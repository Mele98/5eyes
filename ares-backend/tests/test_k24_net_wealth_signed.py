"""K-24 (H-282): Ueberschuldung wurde im Strategie-Ergebnis zu 0.

``total_wealth_rappen`` ist bewusst auf >= 0 gekappt: es ist die Basis fuer
Anteile (Beratungs- am Gesamtvermoegen) und Pfade. Die Maske zeigte bei einem
ueberschuldeten Kunden deshalb «Kein Gesamtvermögen verfügbar». Neu traegt
das Ergebnis ``net_wealth_rappen`` mit Vorzeichen (Aktiven - alle
Verbindlichkeiten), in Generate und im neu aufgebauten Payload gleich.

Nachrechnung: Depot 200'000, Kredit 500'000 -> Reinvermoegen -300'000.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main as _registry  # noqa: F401 - vollstaendige Metadaten
import services.portfolio_engine as pe
from database import Base
from models.clients import Client
from models.mandates import Mandate
from models.profiling import RiskAssessment
from models.users import User
from models.wealth import WealthPosition
from routers.allocation import get_current_allocation_payload
from tests.risk_fixture_helpers import (
    CURRENT_RISK_SCHEMA_MARKERS, add_current_risk_answers, derive_current_risk_fields,
)

RISK = dict(q_income_points=4, q_obligations_points=4, q_savings_points=9, q_wealth_points=9,
            investment_horizon_label="Mehr als 12 Jahre", q_investment_goal_points=3,
            q_risk_preference_points=3, q_risk_behavior_points=3)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def SF(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k24.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(autoflush=False, expire_on_commit=False, bind=engine)
    engine.dispose()


def _seed(SF, positions):
    n = _now(); c, m, a = (str(uuid.uuid4()) for _ in range(3))
    with SF() as s:
        s.add(User(id="adv-k24", username="adv-k24", password_hash="h", full_name="Adv", role="advisor",
                   is_active=1, created_at=n, updated_at=n))
        s.add(Client(id=c, client_number="C-" + c[:6], first_name="T", last_name="X", advisor_id="adv-k24",
                     created_at=n, updated_at=n))
        s.add(Mandate(id=m, client_id=c, mandate_number="M-" + m[:6], mandate_type="Anlageberatung",
                      opened_at=n, created_at=n, updated_at=n))
        for p in positions:
            s.add(WealthPosition(id=str(uuid.uuid4()), client_id=c, currency="CHF", is_active=1,
                                 created_at=n, updated_at=n, **p))
        s.add(RiskAssessment(id=a, mandate_id=m, version=1, is_current=1, valid_from=n[:10],
                             **derive_current_risk_fields(**RISK), is_overridden=0,
                             **CURRENT_RISK_SCHEMA_MARKERS, assessed_at=n, assessed_by="adv-k24",
                             created_at=n, updated_at=n))
        s.flush()
        add_current_risk_answers(s, a, n)
        s.commit()
        pe.ensure_runtime_reference_data(s, "adv-k24")
        s.commit()
    return m


def _depot(chf):
    return dict(label="Depot", position_type="Depot", assignment="Beratungsvermögen",
                current_value_rappen=chf * 100, alloc_equities_bps=5000, alloc_bonds_bps=3500,
                alloc_real_estate_bps=500, alloc_alternatives_bps=500, alloc_liquidity_bps=500)


def _credit(chf):
    return dict(label="Kredit", position_type="Custom", assignment="Verbindlichkeit", current_value_rappen=chf * 100)


def _generate_and_reload(SF, m):
    prefs = {k: {} for k in ("policy", "tilts", "product", "limits", "geo", "assetClasses")}
    prefs["simulation"] = {"monteCarloRuns": 100}
    with SF() as s:
        mandate = s.query(Mandate).filter(Mandate.id == m).one()
        result = pe.generate_target_allocation(s, mandate, "adv-k24", preferences=prefs)
        s.commit()
        payload = get_current_allocation_payload(mandate_id=m, db=s, current_user=s.get(User, "adv-k24"))
    return result, payload


def _field(payload, name):
    return payload[name] if isinstance(payload, dict) else getattr(payload, name)


def test_over_indebted_client_keeps_negative_net_wealth(SF):
    m = _seed(SF, [_depot(200_000), _credit(500_000)])
    result, payload = _generate_and_reload(SF, m)
    assert result["net_wealth_rappen"] == -300_000_00
    assert result["total_wealth_rappen"] == 0          # Basis bleibt gekappt
    assert _field(payload, "net_wealth_rappen") == -300_000_00
    assert _field(payload, "total_wealth_rappen") == 0


def test_solvent_client_net_wealth_equals_total_wealth(SF):
    m = _seed(SF, [_depot(500_000), _credit(200_000)])
    result, payload = _generate_and_reload(SF, m)
    assert result["net_wealth_rappen"] == result["total_wealth_rappen"] == 300_000_00
    assert _field(payload, "net_wealth_rappen") == 300_000_00


# --- Maske: Anteilstext ------------------------------------------------------

import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

_MODULE = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ist-projection-basis.js"


def _share(cases):
    if shutil.which("node") is None:
        pytest.fail("node fehlt: der Maskenvertrag ist nicht pruefbar")
    script = (
        "var AresRounding={formatPercent:function(v){return Math.round(v)+'%';}};"
        "function formatRappen(r){return 'CHF '+(r/100);}\n" + _MODULE.read_text("utf-8")
        + "\nprocess.stdout.write(JSON.stringify(" + json.dumps(cases)
        + ".map(function(c){return aresWealthShareText(c,'Reinvermögens','Kein Gesamtvermögen verfügbar');})));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_mask_names_over_indebtedness_instead_of_no_wealth():
    texts = _share([
        {"advisory_wealth_rappen": 200_000_00, "total_wealth_rappen": 0, "net_wealth_rappen": -300_000_00},
        {"advisory_wealth_rappen": 0, "total_wealth_rappen": 0, "net_wealth_rappen": 0},
        {"advisory_wealth_rappen": 150_000_00, "total_wealth_rappen": 300_000_00, "net_wealth_rappen": 300_000_00},
        {"advisory_wealth_rappen": 150_000_00, "total_wealth_rappen": 300_000_00},  # aelteres Payload ohne Feld
    ])
    assert texts == ["Überschuldet: Reinvermögen CHF -300000", "Kein Gesamtvermögen verfügbar",
                     "50% des Reinvermögens", "50% des Reinvermögens"]
