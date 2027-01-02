"""A1205c (Pruefer, ACCEPTED mit Auflagen @48465098): Folgeauftrag sqlock4.

N1  Projektion des Pruefwerts aus EINER Regel mit der Frische
    (``models.snapshots.freshness_projects_column``). Vorher filterte der
    Pruefwert nur ``volatile``: eine Notiz, der Beruf, die Benchmark-Gebuehr
    oder der Firmenname verwarfen die laufende Pruefung.
N2  ABA: Aenderungszaehler je Mandat (``mandates.input_generation``), nur vom
    bestehenden Frische-Hook erhoeht; gehoert zum Vergleich. Vorher wurde ein
    zwischenzeitlich geaenderter und zurueckgesetzter Stand (Inflation 150 ->
    600 -> 150) geschrieben.
N3  Stichtag = Zuercher Tag derselben Uhr (``review_engine.review_today``),
    nicht der Tag des Hosts (Server-Image in UTC).
N4  ``review_triggers.generation`` steigt bei jedem UPDATE, von der Datenbank
    erzwungen (kein Waechter ueber Schreibformen).
N5  Kundentext des 409 nennt alle Eingabearten, nur in customer_terms.
N6  App: Netzfehler-Satz aus customer_terms (gepinnt), alte Hinweise weg.
V1  Intervallwechsel wirkt auf die naechste Systempruefung (vorbestehend).

Echte Datei-DB mit Produktionskonfiguration, Datum eingefroren (2027-01-02;
der Jahreswechsel-Test friert selbst ein). Alle Werte sind TESTWERTE.
"""
from __future__ import annotations

import calendar
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import event, select, text, update

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

from test_r5_sqlock_a1205b_inputs import (  # noqa: E402,F401
    ADVISOR, _apply, _prepare, _raw, _seed_foundation, _system_triggers, foundation,
)
from test_r5_sqlock_refresh_concurrent_writes import (  # noqa: E402,F401
    TENANT, _frozen_day, _login_as, h, prod_client, prod_session_factory,
)
import services.review_engine as engine  # noqa: E402
import services.system_review_inputs as sri  # noqa: E402
from database import Base  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.wealth import PlanningAssumption  # noqa: E402
from models.review import ReviewTrigger  # noqa: E402
from models.snapshots import DEPENDENCY_SOURCES, _row_projection  # noqa: E402


# ---------------------------------------------------------------------------
# N1: eine Projektionsregel fuer Frische und Pruefwert
# ---------------------------------------------------------------------------

def _digest_columns(foundation) -> dict[str, set[str]]:
    with foundation["SF"]() as s:
        mandate = s.get(Mandate, foundation["mandate_id"])
        parts = sri.system_review_input_components(s, mandate)
    # C-H398-01: auch price_history traegt die Spalten der gemeinsamen Regel.
    return {name: set(part[0]) for name, part in parts.items() if part != ["absent"]}


def test_guard_every_column_the_freshness_excludes_the_input_version_excludes_and_vice_versa(foundation):
    """Waechter in beide Richtungen, am echten Pruefwert gemessen: fuer jede
    Katalogtabelle sind die Spalten des Pruefwerts genau die Spalten, die der
    Frische-Hook projiziert (``_row_projection``, Massenpfad; ``_old_new`` nutzt
    dieselbe Funktion). Zusatzquellen folgen derselben Funktion."""
    from models.snapshots import freshness_projects_column

    digest = _digest_columns(foundation)
    checked = 0
    for name, columns in digest.items():
        table = Base.metadata.tables[name]
        if name in DEPENDENCY_SOURCES:
            source = DEPENDENCY_SOURCES[name]
            hook = set(_row_projection(table, {c.key: 1 for c in table.columns}, source))
        else:
            volatile = sri.SYSTEM_REVIEW_EXTRA_SOURCES[name].volatile
            hook = {c.key for c in table.columns if freshness_projects_column(c, volatile)}
        assert columns == hook, (name, sorted(columns ^ hook))
        checked += 1
    assert checked >= 25, checked
    # die vom Pruefer genannten Spalten sind auf beiden Seiten aussen vor
    assert {"notes", "profession"}.isdisjoint(digest["clients"])
    assert {"benchmark_fee_json", "input_generation"}.isdisjoint(digest["mandates"])
    assert "display_name" not in digest["tenants"] and "longevity_planning_quantile_bps" in digest["tenants"]
    from models.snapshots import HASH_EXEMPT_INFO_KEY
    from models.tenant import _NOT_CALCULATION

    assert _NOT_CALCULATION == {HASH_EXEMPT_INFO_KEY: True}


def test_system_review_inputs_has_no_second_column_rule():
    """Keine zweite Liste: der Pruefwert waehlt Spalten nur ueber die Funktion
    der Frische (kein eigener ``_hash_exempt``-/``info``-Filter)."""
    source = (BACKEND_ROOT / "services" / "system_review_inputs.py").read_text(encoding="utf-8")
    assert "freshness_projects_column(column, volatile)" in source
    assert "advisory_hash_exempt" not in source and "_hash_exempt" not in source
    assert "column.key not in volatile" not in source


@pytest.mark.parametrize("table,column,value,where", [
    ("clients", "notes", "TESTWERT Notiz des Beraters", "id = :cid"),
    ("clients", "profession", "TESTWERT Beruf", "id = :cid"),
    ("mandates", "benchmark_fee_json", '{"fee_bps":17}', "id = :mid"),
    ("tenants", "display_name", "TESTWERT Firma Neu AG", "id = 'main'"),
])
def test_irrelevant_columns_never_discard_the_check(foundation, table, column, value, where):
    """Pruefer-Probe N1: Aenderung waehrend der Berechnung (zweite Verbindung)
    an einer Spalte ohne Rechenwirkung -> die Pruefung wird geschrieben."""
    world = foundation
    SF = world["SF"]
    s, mandate, plan = _prepare(world)
    raw = _raw(SF)
    try:
        params = {"cid": world["client_id"], "mid": world["mandate_id"], "v": value}
        assert raw.execute(f"UPDATE {table} SET {column} = :v WHERE {where}", params).rowcount == 1
        raw.commit()
    finally:
        raw.close()
    triggers = _apply(s, mandate, plan)
    s.close()
    assert any(t.trigger_name == engine.SYSTEM_TRIGGER_REVIEW for t in triggers)


def test_relevant_column_of_the_same_rows_still_discards_the_check(foundation):
    """Gegenprobe zu N1 (gleiche Zeilen, rechenrelevante Spalte)."""
    world = foundation
    SF = world["SF"]
    s, mandate, plan = _prepare(world)
    before = _system_triggers(SF, world["mandate_id"])
    raw = _raw(SF)
    try:
        raw.execute("UPDATE tenants SET longevity_planning_quantile_bps = 9000 WHERE id = 'main'")
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(s, mandate, plan)
    s.close()
    assert _system_triggers(SF, world["mandate_id"]) == before


# ---------------------------------------------------------------------------
# N2: ABA -- Aenderungszaehler aus dem Frische-Hook
# ---------------------------------------------------------------------------

def _set_inflation(SF, mandate_id: str, bps: int) -> None:
    with SF() as other:  # App-Weg: ORM-Session, also ueber den Frische-Hook
        row = other.query(PlanningAssumption).filter(PlanningAssumption.mandate_id == mandate_id).one()
        row.inflation_assumption_bps = bps
        other.commit()


def _generation(SF, mandate_id: str) -> int:
    with SF() as s:
        return s.execute(select(Mandate.__table__.c.input_generation)
                         .where(Mandate.__table__.c.id == mandate_id)).scalar_one()


def test_aba_inflation_150_600_150_during_the_calculation_is_never_written(foundation, monkeypatch):
    """Pruefer-Probe N2: nach der Erfassung setzt ein Berater die Inflation auf
    600 bps (die Rechnung liest 600), vor dem Schreiben zurueck auf 150. Der
    Inhalts-Pruefwert ist wieder gleich; der Zaehler nicht -> nichts geschrieben."""
    world = foundation
    SF = world["SF"]
    mid = world["mandate_id"]
    bind = SF.kw["bind"]
    state = {"captured": False, "done": False}
    real_capture = engine.capture_system_review_inputs

    def capture(db, mandate):
        try:
            return real_capture(db, mandate)
        finally:
            state["captured"] = True

    def during_calculation(conn, cursor, statement, params, context, executemany):
        # erste Lesung der Rechnung NACH der Erfassung (wie die Pruefer-Probe)
        if state["captured"] and not state["done"] and "FROM goals" in statement:
            state["done"] = True
            _set_inflation(SF, mid, 600)

    monkeypatch.setattr(engine, "capture_system_review_inputs", capture)

    before = _system_triggers(SF, mid)
    g0 = _generation(SF, mid)
    event.listen(bind, "before_cursor_execute", during_calculation)
    try:
        s, mandate, plan = _prepare(world)
    finally:
        event.remove(bind, "before_cursor_execute", during_calculation)
    assert state["done"]
    _set_inflation(SF, mid, 150)
    with SF() as probe:  # ABA: Inhalt wieder gleich, Zaehler zweimal erhoeht
        now_inputs = engine.capture_system_review_inputs(probe, probe.get(Mandate, mid))
    assert now_inputs.input_version == plan.inputs.input_version
    assert (plan.inputs.mandate_generation, now_inputs.mandate_generation) == (g0, g0 + 2)
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(s, mandate, plan)
    s.close()
    assert _system_triggers(SF, mid) == before


def test_counter_ignores_empty_and_irrelevant_changes(foundation):
    """Querschnitt: eine Leermutation (gleicher Wert) und eine Aenderung ohne
    Rechenwirkung (Notiz, ueber das ORM) erhoehen den Zaehler nicht; eine
    relevante Aenderung genau um 1."""
    from models.clients import Client

    SF = foundation["SF"]
    mid = foundation["mandate_id"]
    g0 = _generation(SF, mid)
    _set_inflation(SF, mid, 150)  # gleicher Wert
    with SF() as other:
        other.get(Client, foundation["client_id"]).notes = "TESTWERT Notiz"
        other.commit()
    assert _generation(SF, mid) == g0
    _set_inflation(SF, mid, 175)
    assert _generation(SF, mid) == g0 + 1


def test_reference_data_change_without_advisory_decision_does_not_raise_the_counter(foundation):
    """A1205e A2: dokumentierte Grenze des Zaehlers. Referenzdaten (hier CMA ueber
    das ORM) erreichen ein Mandat nur ueber die Kanten eines SEALED/DRAFT-
    Beratungsentscheids; ohne Entscheid bleibt der Zaehler stehen, es gilt nur der
    Inhalts-Pruefwert (``services/review_engine.py::SystemReviewInputVersion``)."""
    from models.allocation import CapitalMarketAssumption

    SF = foundation["SF"]
    mid = foundation["mandate_id"]
    raw = _raw(SF)
    envelopes = raw.execute("SELECT count(*) FROM advisory_decision_envelopes WHERE mandate_id = ?", (mid,)).fetchone()[0]
    raw.close()
    assert envelopes == 0
    g0 = _generation(SF, mid)
    with SF() as o:
        cma = o.query(CapitalMarketAssumption).filter(CapitalMarketAssumption.is_current == 1).first()
        col = next(c.key for c in CapitalMarketAssumption.__table__.columns
                   if "INT" in str(c.type).upper() and c.key != "is_current" and getattr(cma, c.key) not in (None, 0))
        setattr(cma, col, getattr(cma, col) + 123)
        o.commit()
    assert _generation(SF, mid) == g0


def test_counter_has_one_source_the_freshness_hook():
    """Keine zweite Aenderungserkennung: nur der Frische-Hook schreibt den Zaehler."""
    writers = []
    for path in BACKEND_ROOT.rglob("*.py"):
        rel = path.relative_to(BACKEND_ROOT).as_posix()
        if rel.startswith(("tests/", "alembic/")) or "node_modules" in rel:
            continue
        text_ = path.read_text(encoding="utf-8-sig")
        if "input_generation" in text_ and rel not in ("models/mandates.py", "database.py"):
            writers.append(rel)
    assert sorted(writers) == ["models/snapshots.py", "services/review_engine.py"], writers
    engine_src = (BACKEND_ROOT / "services" / "review_engine.py").read_text(encoding="utf-8")
    assert "input_generation=" not in engine_src  # die Engine liest nur


# ---------------------------------------------------------------------------
# N3: Zuercher Stichtag
# ---------------------------------------------------------------------------

_DAY_PROBE = (
    "import os, sys, time_machine\n"
    "from pathlib import Path\n"
    "db = Path(os.environ['DB_PATH']).resolve().as_posix().lower()\n"
    "home = Path.home().resolve().as_posix().lower()\n"
    "assert not any(db.startswith(p) for p in (home + '/ares', home + '/5eyes', 'c:/arestest')), db\n"
    "import services.review_engine as e\n"
    "fn = getattr(e, 'review_today', None) or getattr(e, '_today')\n"
    "for moment in sys.argv[1:]:\n"
    "    with time_machine.travel(moment, tick=False):\n"
    "        print(fn())\n"
)


@pytest.mark.parametrize("host_tz", ["UTC0", "EST5EDT"])
def test_review_day_is_the_zurich_day_on_any_host(host_tz, tmp_path):
    """31.12. 23:30 UTC ist in Zuerich der 1.1. -- auch auf einem Host in UTC
    (Server-Image) oder New York. Beide Seiten der Grenze, Winter und Sommer."""
    moments = ["2026-12-31T22:59:59Z", "2026-12-31T23:30:00Z", "2027-06-30T21:59:59Z", "2027-06-30T22:30:00Z"]
    # Isoliert VOR jedem Backend-Import: HOME, USERPROFILE und DB_PATH im Temp-Ordner.
    env = dict(os.environ, TZ=host_tz, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               DB_PATH=str(tmp_path / "probe.db"))
    out = subprocess.run([sys.executable, "-c", _DAY_PROBE, *moments], cwd=BACKEND_ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    days = out.stdout.split()[-4:]
    assert days == ["2026-12-31", "2027-01-01", "2027-06-30", "2027-07-01"], (host_tz, days)


def test_review_engine_and_resolve_use_one_zurich_clock():
    engine_src = (BACKEND_ROOT / "services" / "review_engine.py").read_text(encoding="utf-8")
    router_src = (BACKEND_ROOT / "routers" / "review.py").read_text(encoding="utf-8")
    day = engine_src[engine_src.index("def review_today()"):engine_src.index("def _parse_iso_date(")]
    assert day.rstrip().endswith("return zurich_calendar_day(_now())"), day
    assert "date.today()" not in engine_src.replace("``date.today()``", "").replace("`date.today()`", "")
    body = router_src[router_src.index("def resolve_trigger("):router_src.index("def update_trigger_frequency(")]
    assert "date.today()" not in body and "now[:10]" not in body
    # A1205e A4: EINE Uhrablesung -- Stichtag und ``resolved_at`` stammen aus demselben ``now``.
    assert body.count("_now()") == 1 and "review_today()" not in body, body.count("_now()")
    assert "zurich_calendar_day(now)" in body


# ---------------------------------------------------------------------------
# N4: Generation von der Datenbank erzwungen
# ---------------------------------------------------------------------------

def _trigger(SF, mandate_id: str, tid: str = "trig-a1205c") -> str:
    with SF() as s:
        s.add(ReviewTrigger(id=tid, mandate_id=mandate_id, trigger_type="Ereignis", trigger_name="TESTWERT",
                            status="Aktiv", calendar_exported=0, is_system=0, tenant_id=TENANT,
                            created_at="2027-01-02T08:00:00.000Z", updated_at="2027-01-02T08:00:00.000Z"))
        s.commit()
    return tid


def _gen(SF, tid):
    with SF() as s:
        return s.execute(text("SELECT generation FROM review_triggers WHERE id = :id"), {"id": tid}).scalar_one()


RT = ReviewTrigger  # Alias: der alte statische Waechter verpasste ihn
_FORMS = {
    "orm_attribute": lambda s, tid: setattr(s.get(ReviewTrigger, tid), "status", "Erledigt"),
    "bulk_update_mappings": lambda s, tid: s.bulk_update_mappings(ReviewTrigger, [{"id": tid, "status": "Erledigt"}]),
    "orm_bulk_by_pk": lambda s, tid: s.execute(update(ReviewTrigger), [{"id": tid, "status": "Erledigt"}]),
    "query_update": lambda s, tid: s.query(ReviewTrigger).filter(ReviewTrigger.id == tid).update(
        {"status": "Erledigt"}, synchronize_session=False),
    "core_update_table": lambda s, tid: s.execute(
        update(ReviewTrigger.__table__).where(ReviewTrigger.__table__.c.id == tid).values(status="Erledigt")),
    "alias": lambda s, tid: s.execute(update(RT).where(RT.id == tid).values(status="Erledigt")),
    "raw_lowercase": lambda s, tid: s.execute(text("update review_triggers set status = 'Erledigt' where id = :i"),
                                              {"i": tid}),
    "raw_fstring_comment": lambda s, tid: s.execute(text(
        f"UPDATE {'review_' + 'triggers'} SET status = 'Erledigt' -- generation\n WHERE id = :i"), {"i": tid}),
    "set_generation_to_itself": lambda s, tid: s.execute(text(
        "UPDATE review_triggers SET status = 'Erledigt', generation = generation WHERE id = :i"), {"i": tid}),
    "merge": lambda s, tid: s.merge(ReviewTrigger(id=tid, mandate_id=s.get(ReviewTrigger, tid).mandate_id,
                                                  status="Erledigt")),
}


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_every_write_form_raises_the_generation(prod_session_factory, form):
    """Jede Schreibform -- auch die vom Pruefer verpassten -- erhoeht die
    Generation genau um 1 (ORM-Weg: kein zweiter Schritt, keine Doppelzaehlung)."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix=f"a1205cg{form[:6]}", tenant_id=TENANT)
    tid = _trigger(SF, m["mandate_id"])
    g0 = _gen(SF, tid)
    with SF() as s:
        _FORMS[form](s, tid)
        s.commit()
    assert _gen(SF, tid) == g0 + 1, form


_BACKWARDS_FORMS = {
    "backwards_literal": "UPDATE review_triggers SET status = 'Erledigt', generation = 2 WHERE id = :i",
    "equal_to_itself": "UPDATE review_triggers SET status = 'Erledigt', generation = generation WHERE id = :i",
    "far_below": "UPDATE review_triggers SET status = 'Erledigt', generation = -9000000000000 WHERE id = :i",
    "no_generation": "UPDATE review_triggers SET status = 'Erledigt' WHERE id = :i",
}


def _five_steps(SF, tid: str) -> int:
    """Fuenf App-Schritte (ORM, ``updated_at`` wird wie im Produktionscode mitgesetzt)."""
    with SF() as s:
        for i in range(5):
            row = s.get(ReviewTrigger, tid)
            row.triggered_notes = f"n{i}"
            row.updated_at = f"2027-01-02T09:00:0{i}.000Z"
            s.commit()
    return _gen(SF, tid)


@pytest.mark.parametrize("form", sorted(_BACKWARDS_FORMS))
def test_generation_never_goes_backwards_or_stays_equal_on_create_all(prod_session_factory, form):
    """A1205e A3 (tot M6 ``COALESCE(NEW.generation,0)+1``): ein Rueckwaerts- oder
    Gleichsetzen erhoeht auf ``OLD + 1``; create_all-DB: genau +1."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix=f"a1205eb{form[:5]}", tenant_id=TENANT)
    tid = _trigger(SF, m["mandate_id"], tid=f"trig-back-{form}")
    g0 = _five_steps(SF, tid)
    assert g0 == 5
    with SF() as s:
        s.execute(text(_BACKWARDS_FORMS[form]), {"i": tid})
        s.commit()
    assert _gen(SF, tid) == g0 + 1, (form, _gen(SF, tid))


@pytest.mark.parametrize("form", sorted(_BACKWARDS_FORMS))
def test_generation_is_strictly_rising_in_the_production_schema(tmp_path, form):
    """A1205e A1: Produktions-DB (``ares_schema.sql`` + ``init_db``, samt
    ``trg_review_triggers_uat``). Garantie: streng steigend -- nie gleich, nie
    rueckwaerts. Genau +1 gilt dort nur fuer die App-Wege (mit gesetztem
    ``updated_at``); ein UPDATE ohne ``updated_at`` zaehlt +2, weil der
    uat-Trigger den Generations-Trigger ein zweites Mal ausloest."""
    import database
    from sqlalchemy.orm import sessionmaker
    from models.clients import Client
    from models.tenant import Tenant
    from models.users import User

    db = tmp_path / "prod_init.db"
    eng = database.create_app_engine(database_url=f"sqlite:///{db.as_posix()}", echo=False)
    try:
        database.bootstrap_sqlite_schema(db_path=str(db))
        database.init_db(eng)
        SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=eng)
        now = "2027-01-02T08:00:00.000Z"
        with SF() as s:
            names = {r[0] for r in s.execute(text(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'review_triggers'"))}
            assert {"trg_review_triggers_uat", "trg_review_triggers_generation"} <= names, names
            if s.get(Tenant, TENANT) is None:
                s.add(Tenant(id=TENANT, display_name=TENANT, slug=TENANT, created_at=now, updated_at=now))
            s.add(User(id="u-e", username="u-e", password_hash="h", full_name="B", role="advisor", is_active=1,
                       tenant_id=TENANT, created_at=now, updated_at=now))
            s.add(Client(id="c-e", client_number="C-e", first_name="T", last_name="M", advisor_id="u-e",
                         tenant_id=TENANT, created_at=now, updated_at=now))
            s.add(Mandate(id="m-e", client_id="c-e", mandate_number="M-e", mandate_type="Anlageberatung",
                          opened_at="2026-01-02", tenant_id=TENANT, created_at=now, updated_at=now))
            s.commit()
        tid = _trigger(SF, "m-e", tid=f"trig-prod-{form}")
        g_before = _gen(SF, tid)
        g0 = _five_steps(SF, tid)
        assert g0 - g_before == 5  # App-Weg mit updated_at: je genau +1, auch in der Produktions-DB
        with SF() as s:
            s.execute(text(_BACKWARDS_FORMS[form]), {"i": tid})
            s.commit()
        g1 = _gen(SF, tid)
        assert g0 < g1 <= g0 + 2, (form, g0, g1)
    finally:
        eng.dispose()


def test_resolve_base_without_previous_due_date_is_the_zurich_day_of_resolve(prod_session_factory, monkeypatch):
    """A1205e A3 (tot M9 ``resolved_at[:10]``): Resolve ohne vorherige Faelligkeit
    um 23:30 UTC (Zuerich: schon der 1.1.) rechnet ab dem Zuercher Tag -- 2027-04-01,
    nicht 2027-03-31 ab dem UTC-Tag. Der Anker allein (2026-08-31 + 3 = 2026-11-30)
    ist frueher und verliert."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205ez", tenant_id=TENANT)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    with SF() as s:
        s.get(Mandate, m["mandate_id"]).opened_at = "2026-08-31"
        s.add(ReviewTrigger(id="t-z", mandate_id=m["mandate_id"], trigger_type="Zeit",
                            trigger_name=engine.SYSTEM_TRIGGER_REVIEW, status="Aktiv", frequency="quartalsweise",
                            calendar_exported=0, is_system=1, tenant_id=TENANT, resolved_at="2026-12-31T23:30:00.000Z",
                            previous_next_due_at=None,
                            created_at="2026-08-31T08:00:00.000Z", updated_at="2026-08-31T08:00:00.000Z"))
        s.commit()
    assert _refresh(SF, m["mandate_id"], m["advisor_id"]).next_due_at == "2027-04-01"


def test_generation_trigger_ddl_is_one_text_in_runtime_and_migration():
    import database
    from importlib import util

    spec = util.spec_from_file_location(
        "mig_e3c8", BACKEND_ROOT / "alembic" / "versions" / "e3c8a1f6b2d9_mandate_input_generation.py")
    mig = util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert (mig._SQLITE_TRIGGER,) == database.REVIEW_TRIGGER_GENERATION_SQLITE_TRIGGERS
    assert mig._PG_FUNCTION == database.REVIEW_TRIGGER_GENERATION_PG_FUNCTION
    assert mig._PG_TRIGGER == database.REVIEW_TRIGGER_GENERATION_PG_TRIGGER
    assert mig.down_revision == "d9e4b7a2c6f1"


def test_runtime_patch_installs_the_trigger_on_an_existing_database(tmp_path):
    """Alt-DB ohne Trigger (nur Tabelle + Spalte): ensure_runtime_columns
    installiert ihn, danach erhoeht auch Roh-SQL die Generation."""
    from database import create_app_engine, ensure_runtime_columns

    eng = create_app_engine(database_url=f"sqlite:///{tmp_path / 'legacy.db'}", echo=False)
    try:
        Base.metadata.create_all(bind=eng)
        with eng.begin() as conn:
            conn.execute(text("DROP TRIGGER trg_review_triggers_generation"))
        ensure_runtime_columns(eng)
        with eng.begin() as conn:
            names = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'trigger'"))}
        assert "trg_review_triggers_generation" in names
    finally:
        eng.dispose()


# ---------------------------------------------------------------------------
# N5: Kundentext des 409
# ---------------------------------------------------------------------------

def test_409_text_names_every_kind_of_input_and_lives_only_in_customer_terms():
    from core.customer_terms import SYSTEM_REVIEW_INPUTS_CHANGED_TEXT as t

    assert t == ("Die Systemprüfung wurde nicht übernommen, weil sich während der Prüfung Eingaben "
                 "geändert haben, zum Beispiel Mandatsdaten, Referenzdaten oder der Stichtag. "
                 "Bitte die Prüfung erneut starten.")
    assert "ß" not in t and "(" not in t  # A1205e A5: Beispiele, keine abschliessende Klammerliste
    assert "mehrfach" not in t
    hits = [p.relative_to(REPO_ROOT).as_posix() for p in list((BACKEND_ROOT).rglob("*.py"))
            + list((REPO_ROOT / "ares-desktop" / "frontend").glob("*.js"))
            if "tests" not in p.parts and "node_modules" not in p.parts
            and "während der Prüfung Eingaben" in p.read_text(encoding="utf-8-sig", errors="ignore")]
    assert hits == ["ares-backend/core/customer_terms.py"], hits
    assert engine.SystemReviewInputsChanged().as_detail()["message"] == t


# ---------------------------------------------------------------------------
# N6: App -- Netzfehler-Satz gepinnt an customer_terms
# ---------------------------------------------------------------------------

def test_app_network_text_is_the_pinned_customer_terms_text_never_the_browser_text():
    from core.customer_terms import SYSTEM_REVIEW_RETRY_ACTION_TEXT, SYSTEM_REVIEW_UNREACHABLE_TEXT

    front = REPO_ROOT / "ares-desktop" / "frontend"
    module = (front / "review-refresh-notice.js").read_text(encoding="utf-8")
    assert f"var UNREACHABLE_TEXT = '{SYSTEM_REVIEW_UNREACHABLE_TEXT}';" in module
    assert f"var RETRY_ACTION_TEXT = '{SYSTEM_REVIEW_RETRY_ACTION_TEXT}';" in module
    assert "err.message" not in module and "AresUserMessages.isNetworkError(err)" in module
    main12 = (front / "ares-main-12.js").read_text(encoding="utf-8")
    body = main12[main12.index("async function refreshReviewUI(mid){"):main12.index("\nfunction buildTriggerPayload")]
    assert body.count("if(seq===refreshReviewUI.seq)AresReviewRefreshNotice.show(null);") == 2  # Verwerfen, catch
    assert "function(){refreshReviewUI(getActiveMandateId());}" in body and "refreshReviewUI(mid);}" not in body


# ---------------------------------------------------------------------------
# V1: Intervallwechsel wirkt auf die naechste Systempruefung
# ---------------------------------------------------------------------------

_MONTHS = {"monatlich": 1, "quartalsweise": 3, "halbjährlich": 6, "jährlich": 12}


def _oracle(anchor: str, months: int) -> str:
    """Unabhaengige Kalenderrechnung: gleicher Tag, sonst Monatsletzter."""
    y, m, d = (int(x) for x in anchor.split("-"))
    total = y * 12 + (m - 1) + months
    yy, mm = divmod(total, 12)
    return date(yy, mm + 1, min(d, calendar.monthrange(yy, mm + 1)[1])).isoformat()


def _refresh(SF, mandate_id: str, advisor_id: str) -> ReviewTrigger:
    with SF() as s:
        mandate = s.get(Mandate, mandate_id)
        _apply(s, mandate, engine.prepare_system_review_refresh(s, mandate, advisor_id))
    with SF() as s:
        return s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mandate_id,
                                             ReviewTrigger.trigger_type == "Zeit",
                                             ReviewTrigger.is_system == 1).one()


def test_oracle_itself():
    assert _oracle("2026-08-31", 6) == "2027-02-28" and _oracle("2027-08-31", 6) == "2028-02-29"
    assert _oracle("2027-01-02", 6) == "2027-07-02" and _oracle("2026-12-31", 1) == "2027-01-31"


@pytest.mark.parametrize("opened_at", ["2027-01-02", "2026-08-31", "2027-08-31"])
@pytest.mark.parametrize("frequency", sorted(_MONTHS))
def test_interval_change_sets_the_due_date_of_the_new_interval(prod_session_factory, prod_client, monkeypatch,
                                                                 frequency, opened_at):
    """Pruefer-Probe V1 (sequentiell, ohne Rennen): jaehrlich -> neues Intervall
    ueber den Endpunkt -> naechste Systempruefung: Anker + neues Intervall
    (halbjaehrlich ab 2027-01-02 = 2027-07-02; 31.08. + 6 Monate = Monatsende)."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix=f"a1205cv{_MONTHS[frequency]}{opened_at[5:7]}{opened_at[2:4]}", tenant_id=TENANT)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    with SF() as s:
        s.get(Mandate, m["mandate_id"]).opened_at = opened_at
        s.commit()
    first = _refresh(SF, m["mandate_id"], m["advisor_id"])
    assert (first.frequency, first.next_due_at) == ("jährlich", _oracle(opened_at, 12))
    _login_as(m["advisor_id"])
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/{first.id}/frequency", json={"frequency": frequency})
    assert r.status_code == 200, r.text
    second = _refresh(SF, m["mandate_id"], m["advisor_id"])
    assert (second.frequency, second.next_due_at) == (frequency, _oracle(opened_at, _MONTHS[frequency]))


def test_interval_change_after_resolve_uses_the_resolve_basis_with_the_new_interval(
        prod_session_factory, prod_client, monkeypatch):
    """Resolve-Zweig: faellig 2026-06-30 erledigt (naechste 2027-06-30), dann
    halbjaehrlich -> 2026-06-30 + 6 = 2026-12-30 (nicht 2027-06-30 des alten
    Intervalls, nicht der Anker 2025-12-30)."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205cvres", tenant_id=TENANT)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    with SF() as s:
        s.get(Mandate, m["mandate_id"]).opened_at = "2025-06-30"
        s.commit()
    first = _refresh(SF, m["mandate_id"], m["advisor_id"])
    assert first.next_due_at == "2026-06-30"
    _login_as(m["advisor_id"])
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/{first.id}/resolve",
                        json={"decision": "Kein Handlungsbedarf", "triggered_notes": "TESTWERT"})
    assert r.status_code == 200 and r.json()["next_due_at"] == "2027-06-30", r.text
    assert _refresh(SF, m["mandate_id"], m["advisor_id"]).next_due_at == "2027-06-30"  # Resolve bleibt
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/{first.id}/frequency",
                        json={"frequency": "halbjährlich"})
    assert r.status_code == 200, r.text
    assert _refresh(SF, m["mandate_id"], m["advisor_id"]).next_due_at == _oracle("2026-06-30", 6) == "2026-12-30"
