"""K-25c: Mehrwertsteuer im Kostenausweis (netto / MWST / brutto).

Befund (Käuferprüfung H-282): die MWST war weder erfassbar noch ausgewiesen.
Eine mehrwertsteuerpflichtige Firma zeigte ihre Honorare ohne Steuer.

Nachrechnung (unten als Test): Beratungsvermögen CHF 1'234'567.89,
Beratungsgebühr 0.75 % = CHF 9'259.26 netto, MWST 8.1 % = CHF 750.00, brutto
CHF 10'009.26; Einrichtungsgebühr 0.50 % = CHF 6'172.84 netto, MWST
CHF 500.00, brutto CHF 6'672.84.
"""
from __future__ import annotations

import datetime
import importlib.util
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, TESTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402,F401 -- registriert alle ORM-Modelle
from models.mandates import Mandate  # noqa: E402
from models.review import AuditLog, RecommendationRun  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from schemas.cost_disclosure import CostDisclosureResponse  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.cost_disclosure import (  # noqa: E402
    VAT_RATE_MISSING_NOTE,
    apply_service_vat,
    build_cost_disclosure,
    calculate_cost_disclosure,
    tenant_vat_setting,
    valid_vat_rate_bps,
    vat_amount_rappen,
    vat_rate_text,
)
from services.pdf.components.kostenausweis import build_vat_flowables  # noqa: E402
from tests.monolith_source import FRONTEND_DIR  # noqa: E402

WEALTH = 123_456_789  # CHF 1'234'567.89
FEES = {"default_advisory_fee_bps": 75, "onboarding_fee_bps": 50}
POSITIONS = [{"amount_rappen": 100_000_000, "weight_bps": 10000, "ter_bps": 20}]


def _calc(vat=None, **kw):
    return calculate_cost_disclosure(
        advisory_wealth_rappen=WEALTH, positions=POSITIONS, fee_model=dict(FEES, **kw),
        transaction_cost_bps=10, vat=vat,
        # H-310b A1: Transaktionskosten nur mit Basis; hier Neugeld (Erstumsetzung).
        turnover_basis={"status": "erstumsetzung", "quelle": "kein_depot_erfasst"},
    )


def _item(payload, key):
    return next(item for item in payload["cost_items"] if item["key"] == key)


# ------------------------------------------------------------ Nachrechnung ----


def test_vat_is_shown_net_vat_gross_to_the_rappen():
    payload = _calc({"liable": True, "rate_bps": 810})
    assert _item(payload, "default_advisory_fee_bps")["amount_rappen"] == 925_926   # CHF 9'259.26 netto
    assert _item(payload, "onboarding_fee_bps")["amount_rappen"] == 617_284         # CHF 6'172.84 netto
    assert payload["vat"] == {
        "liable": True, "rate_bps": 810, "complete": True,
        "annual": {"net_rappen": 925_926, "vat_rappen": 75_000, "gross_rappen": 1_000_926},
        "one_time": {"net_rappen": 617_284, "vat_rappen": 50_000, "gross_rappen": 667_284},
    }
    annual, once = _item(payload, "vat_annual"), _item(payload, "vat_one_time")
    assert (annual["amount_rappen"], annual["basis_rappen"], annual["rate_bps"]) == (75_000, 925_926, 810)
    assert (once["amount_rappen"], once["basis_rappen"], once["frequency"]) == (50_000, 617_284, "einmalig")
    assert annual["label"] == "Mehrwertsteuer 8.1 % auf Dienstleistungskosten"
    assert annual["category"] == "Mehrwertsteuer" and annual["included_in_total"] is True
    # Die Totale enthalten die Steuer: der Kunde zahlt brutto.
    ter, trade = 200_000, 100_000
    assert payload["totals"]["annual_rappen"] == 1_000_926 + ter
    assert payload["totals"]["one_time_rappen"] == 667_284 + trade
    assert payload["totals"]["first_year_rappen"] == 1_000_926 + ter + 667_284 + trade
    # MWST-Zeilen stehen direkt nach den Dienstleistungszeilen.
    assert [item["key"] for item in payload["cost_items"]][:4] == [
        "default_advisory_fee_bps", "onboarding_fee_bps", "vat_annual", "vat_one_time",
    ]


def test_a_firm_that_is_not_liable_gets_no_vat_and_an_unchanged_payload():
    plain = _calc()
    for vat in (None, {}, {"liable": False, "rate_bps": 810}, {"liable": 1, "rate_bps": 810}, {"rate_bps": 810}):
        assert _calc(vat) == plain
    assert "vat" not in plain
    assert not any(item["category"] == "Mehrwertsteuer" for item in plain["cost_items"])
    assert plain["totals"]["annual_rappen"] == 925_926 + 200_000


def test_product_and_transaction_costs_are_no_vat_base():
    payload = _calc({"liable": True, "rate_bps": 810}, custody_fee_bps=10)
    custody = _item(payload, "custody_fee_bps")["amount_rappen"]
    assert custody == 123_457
    net = 925_926 + custody
    assert payload["vat"]["annual"] == {
        "net_rappen": net, "vat_rappen": vat_amount_rappen(net, 810),
        "gross_rappen": net + vat_amount_rappen(net, 810),
    }
    assert vat_amount_rappen(net, 810) == 85_000  # 1'049'383 x 8.1 % = 85'000.02
    assert _item(payload, "product_ter")["amount_rappen"] == 200_000  # unveraendert, keine MWST-Zeile


def test_liable_without_a_usable_rate_never_guesses_a_tax():
    for rate in (None, 0, -1, 3001, True, 8.1, "810"):
        payload = _calc({"liable": True, "rate_bps": rate})
        assert payload["vat"] == {"liable": True, "rate_bps": None, "complete": False}
        assert VAT_RATE_MISSING_NOTE in payload["warnings"]
        assert payload["is_complete"] is False
        assert not any(item["category"] == "Mehrwertsteuer" for item in payload["cost_items"])
        assert payload["totals"] == _calc()["totals"]


def test_rounding_is_half_up_on_the_sum_in_integers():
    assert vat_amount_rappen(5_000, 1) == 1        # 0.5 Rappen -> 1
    assert vat_amount_rappen(4_999, 1) == 0
    assert vat_amount_rappen(925_926, 810) == 75_000
    assert vat_amount_rappen(10**15 + 1, 810) == 81_000_000_000_000  # keine Float-Rechnung
    assert [valid_vat_rate_bps(v) for v in (810, 1, 3000, 0, 3001, True, 8.1, None)] == [
        810, 1, 3000, None, None, None, None, None,
    ]
    assert [vat_rate_text(v) for v in (810, 2600, 775, 1900, 5)] == ["8.1 %", "26 %", "7.75 %", "19 %", "0.05 %"]
    # je Turnus EINE Rundung auf der Summe, nicht je Zeile
    items = [
        {"category": "Dienstleistungskosten", "frequency": "jährlich", "amount_rappen": 62},
        {"category": "Dienstleistungskosten", "frequency": "jährlich", "amount_rappen": 62},
        {"category": "Produktkosten", "frequency": "jährlich", "amount_rappen": 10_000},
    ]
    summary = apply_service_vat(items, [], {"liable": True, "rate_bps": 810})
    assert summary["annual"] == {"net_rappen": 124, "vat_rappen": 10, "gross_rappen": 134}  # 2 x 5 je Zeile waere auch 10; 124 x 8.1 % = 10.04
    assert summary["one_time"] == {"net_rappen": 0, "vat_rappen": 0, "gross_rappen": 0}
    assert [item["key"] for item in items[3:]] == ["vat_annual"]


def test_response_schema_and_pdf_carry_the_three_amounts():
    payload = _calc({"liable": True, "rate_bps": 810})
    dumped = CostDisclosureResponse(**payload).model_dump()
    assert dumped["vat"]["annual"] == {"net_rappen": 925_926, "vat_rappen": 75_000, "gross_rappen": 1_000_926}
    assert CostDisclosureResponse(**_calc()).model_dump()["vat"] is None

    from services.pdf.components.advisory_palette import make_advisory_styles as build_styles

    styles = build_styles()
    flowables = build_vat_flowables(payload, styles, currency="CHF")
    # H-324 P2-5: Titel, Tabelle und Hinweis stehen zusammen (KeepTogether).
    flat_flow = [inner for f in flowables for inner in (getattr(f, "_content", None) or [f])]
    table = next(f for f in flat_flow if hasattr(f, "_cellvalues"))
    text = [[getattr(cell, "text", cell) for cell in row] for row in table._cellvalues]
    assert text[0] == ["Dienstleistungskosten", "Netto (exkl. MWST)", "MWST 8.1 %", "Brutto (inkl. MWST)"]  # PK-33c (A1197b P3-4): ein MWST-Format
    flat = " | ".join(str(cell).replace("’", "'").replace(" ", " ").replace(" ", " ") for row in text[1:] for cell in row)
    for expected in ("9'259.26", "750.00", "10'009.26", "6'172.84", "500.00", "6'672.84"):
        assert expected in flat, (expected, flat)
    assert build_vat_flowables(_calc(), styles, currency="CHF") == []
    assert build_vat_flowables(_calc({"liable": True, "rate_bps": None}), styles, currency="CHF") == []


# --------------------------------------------------- Firmeneinstellung/API ----


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def api(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k25c.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with factory() as s:
        for tid, land in (("main", "CH"), ("t-de", "DE")):
            s.add(Tenant(id=tid, display_name="Firma " + tid, slug="firma-" + tid, home_jurisdiction=land,
                         created_at=_now(), updated_at=_now()))
        s.commit()
    user = User(id="adm-k25c", username="adm-k25c", password_hash="h", full_name="Admin", role="admin",
                is_active=1, tenant_id="main", created_at=_now(), updated_at=_now())

    def override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, factory, user
    app.dependency_overrides.clear()
    engine.dispose()


def test_default_is_not_liable_and_the_setting_is_audited(api):
    client, factory, _user = api
    me = client.get("/tenants/me").json()
    assert (me["vat_liable"], me["vat_rate_bps"]) == (0, None)
    with factory() as s:
        assert tenant_vat_setting(s, "main") is None
        assert tenant_vat_setting(s, None) is None
        assert tenant_vat_setting(s, "gibt-es-nicht") is None

    # S14-02 (Codex H-287): der Satz wird ausdruecklich erfasst (synthetisch 810).
    resp = client.put("/tenants/me", json={"vat_liable": True, "vat_rate_bps": 810})
    assert resp.status_code == 200, resp.text
    assert (resp.json()["vat_liable"], resp.json()["vat_rate_bps"]) == (1, 810)
    with factory() as s:
        assert tenant_vat_setting(s, "main") == {"liable": True, "rate_bps": 810}
        entry = s.query(AuditLog).filter(AuditLog.field_name == "tenant.vat").one()
        assert (entry.old_value, entry.new_value) == ("liable=0;rate_bps=None", "liable=1;rate_bps=810")

    assert client.put("/tenants/me", json={"vat_rate_bps": 260}).json()["vat_rate_bps"] == 260
    off = client.put("/tenants/me", json={"vat_liable": False}).json()
    assert (off["vat_liable"], off["vat_rate_bps"]) == (0, None)
    with factory() as s:
        assert tenant_vat_setting(s, "main") is None
        assert s.query(AuditLog).filter(AuditLog.field_name == "tenant.vat").count() == 3


def test_invalid_vat_settings_are_rejected(api):
    client, factory, user = api
    for body in ({"vat_rate_bps": 810}, {"vat_liable": False, "vat_rate_bps": 810},
                 {"vat_liable": True, "vat_rate_bps": 0}, {"vat_liable": True, "vat_rate_bps": 3001}):
        assert client.put("/tenants/me", json=body).status_code == 422, body
    # Kein angenommener Satz, weder fuer die Schweizer noch fuer eine andere Firma.
    assert client.put("/tenants/me", json={"vat_liable": True}).status_code == 422
    user.tenant_id = "t-de"
    assert client.put("/tenants/me", json={"vat_liable": True}).status_code == 422
    ok = client.put("/tenants/me", json={"vat_liable": True, "vat_rate_bps": 1900})
    assert ok.status_code == 200 and ok.json()["vat_rate_bps"] == 1900
    with factory() as s:
        assert tenant_vat_setting(s, "main") is None
        assert tenant_vat_setting(s, "t-de") == {"liable": True, "rate_bps": 1900}


# ------------------------------------------ Ende zu Ende mit Lauf und Nachweis


from retro_free_fixture import declare_all_products_retro_free  # noqa: E402
from routers.review import finalize_recommendation  # noqa: E402
from tests.sustainability_test_support import answer_question_one_for_all_mandates  # noqa: E402
from test_finalize_mandate_lock import (  # noqa: E402,F401
    _FakeRequest, _add_full_position, _allocation_policy_and_cma,
    _current_allocation_id, _make_run as _make_finalize_run,
)
from test_optimizer_shadow_mode import _seed_realistic_mandate, session_factory  # noqa: E402,F401


def _set_vat(session_factory, mandate_id, liable, rate):
    with session_factory() as db:
        tenant_id = db.query(Mandate).filter(Mandate.id == mandate_id).one().tenant_id or "main"
        tenant = db.get(Tenant, tenant_id)
        if tenant is None:
            tenant = Tenant(id=tenant_id, display_name="Firma", slug="firma-" + tenant_id,
                            created_at=_now(), updated_at=_now())
            db.add(tenant)
        tenant.vat_liable, tenant.vat_rate_bps = liable, rate
        db.commit()


def _live(session_factory, mandate_id):
    with session_factory() as db:
        return build_cost_disclosure(db, db.query(Mandate).filter(Mandate.id == mandate_id).one())


def test_run_cost_disclosure_uses_the_firm_setting_and_freezes_it(session_factory):
    advisor_id, _c, mandate_id, assessment_id, _g = _seed_realistic_mandate(session_factory, suffix="k25c")
    allocation_id = _current_allocation_id(session_factory, mandate_id, advisor_id)
    policy, cma = _allocation_policy_and_cma(session_factory, allocation_id)
    run_id = _make_finalize_run(session_factory, mandate_id, allocation_id, assessment_id, advisor_id, policy, cma)
    _add_full_position(session_factory, run_id)

    before = _live(session_factory, mandate_id)
    assert "vat" not in before
    service_net = sum(
        item["amount_rappen"] for item in before["cost_items"]
        if item["category"] == "Dienstleistungskosten" and item["frequency"] == "jährlich"
    )
    assert service_net > 0, "Fixture ohne jährliche Dienstleistungskosten prüft nichts"

    _set_vat(session_factory, mandate_id, 1, 810)
    liable = _live(session_factory, mandate_id)
    tax = vat_amount_rappen(service_net, 810)
    assert liable["vat"]["annual"] == {"net_rappen": service_net, "vat_rappen": tax, "gross_rappen": service_net + tax}
    assert liable["totals"]["annual_rappen"] == before["totals"]["annual_rappen"] + tax

    with session_factory() as db:
        declare_all_products_retro_free(db)
        answer_question_one_for_all_mandates(db)
        finalize_recommendation(
            mandate_id=mandate_id, run_id=run_id, request=_FakeRequest(), db=db,
            current_user=db.query(User).filter(User.id == advisor_id).one(),
            confirm_valuations_current=True,
        )
    # Der freigegebene Nachweis bleibt, auch wenn die Firma den Status spaeter aendert.
    _set_vat(session_factory, mandate_id, 0, None)
    frozen = _live(session_factory, mandate_id)
    assert frozen["evidence_frozen"] is True
    assert frozen["vat"]["annual"]["vat_rappen"] == tax
    assert frozen["totals"]["annual_rappen"] == liable["totals"]["annual_rappen"]
    with session_factory() as db:
        assert db.query(RecommendationRun).filter(RecommendationRun.id == run_id).one().cost_disclosure_snapshot_json


# -------------------------------------------------------------- Migration ----


def test_migration_adds_the_setting_with_a_not_liable_default(tmp_path):
    path = BACKEND_ROOT / "alembic" / "versions" / "c25e7a3d9b16_tenant_vat_setting.py"
    spec = importlib.util.spec_from_file_location("k25c_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (module.revision, module.down_revision) == ("c25e7a3d9b16", "b25f1e10a9c4")  # Integration: hinter K-25b
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE tenants (id TEXT PRIMARY KEY, display_name TEXT)"))
        conn.execute(sa.text("INSERT INTO tenants (id, display_name) VALUES ('main', 'Firma')"))
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        assert conn.execute(sa.text("SELECT vat_liable, vat_rate_bps FROM tenants")).fetchall() == [(0, None)]
        module.downgrade()
        columns = [r[1] for r in conn.execute(sa.text("PRAGMA table_info(tenants)")).fetchall()]
        assert columns == ["id", "display_name"]
    engine.dispose()
    source = (BACKEND_ROOT / "database.py").read_text(encoding="utf-8")
    assert "('vat_liable', 'INTEGER', 0)," in source and "('vat_rate_bps', 'INTEGER')," in source


# ------------------------------------------------------------------- App ----


def test_app_and_report_show_the_vat_block_and_the_firm_setting():
    master = (FRONTEND_DIR / "product-master-data.js").read_text(encoding="utf-8")
    assert "function costVatRows(data)" in master and "renderCostVat(data||{}, box);" in master
    for text in ("Netto (exkl. MWST)", "Brutto (inkl. MWST)", "Mehrwertsteuer auf Dienstleistungskosten"):
        assert text in master
    policy = (FRONTEND_DIR / "admin-house-policy.js").read_text(encoding="utf-8")
    assert "Unsere Firma ist mehrwertsteuerpflichtig" in policy
    assert "API.put('/tenants/me', body)" in policy and "vat_liable: true, vat_rate_bps: Number(raw)" in policy
    page = (FRONTEND_DIR / "reporting" / "src" / "pages" / "Kostenausweis.tsx").read_text(encoding="utf-8")
    assert "<VatBlock vat={data.vat} currency={currency} />" in page
