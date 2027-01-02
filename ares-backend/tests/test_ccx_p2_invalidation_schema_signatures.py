"""CCX-P2 Invalidation und Staleness -- Teil: CCX-01/CCX-06-Adapter, Migration/Paritaet, Nachtraege N-908-01..06.

Aus ``test_ccx_p2_invalidation.py`` nach Themen abgeteilt (CI-1, H-344/H-346): die
Stammdatei lief wegen ``--dist loadfile`` ganz auf einem Worker und bestimmte
die Shard-Wandzeit. Tests unveraendert; gemeinsame Helfer kommen aus der
Stammdatei.
"""
from __future__ import annotations

import importlib.util
import sqlite3
import pytest
from sqlalchemy import text
from core.reason_codes import DomainError
from tests.test_ccx_p1_snapshot_hash import _finalizable_run, _finalize
from tests.test_optimizer_shadow_mode import session_factory  # noqa: F401
from tests.test_ccx_p2_invalidation import (  # noqa: F401  gemeinsame Helfer
    BACKEND,
    CCX_P1_REV,
    CCX_P2_REV,
    NOW,
    _envelope,
    _events,
    _gate,
    _ids,
    _mutate_cma,
    _mutate_goal,
)


# ── CCX-01 / CCX-06 Adapter ──────────────────────────────────────────────────


def test_ccx01_goal_binding_and_ccx06_benchmark_lineage():
    from services.advisory_decision_envelope import goal_binding_is_current
    from services.benchmark_evidence import benchmark_identity, is_benchmark_current

    assert goal_binding_is_current({"goal_schedule_hash": "old"}, "old") is True
    assert goal_binding_is_current({"goal_schedule_hash": "old"}, "new") is False
    assert goal_binding_is_current({}, "x") is False and goal_binding_is_current({"goals_hash": "x"}, None) is False
    assert is_benchmark_current("bench@1", "bench@1") is True
    assert is_benchmark_current("bench@1", "bench@2") is False
    assert is_benchmark_current(None, None) is False
    assert benchmark_identity("p", 1, "h") != benchmark_identity("p", 2, "h")
    assert benchmark_identity("p", None, "h") is None


def test_hook_kinds_cover_contract_dependency_groups():
    from models.snapshots import DEPENDENCY_KINDS, DEPENDENCY_SOURCES

    kinds = {source.kind for source in DEPENDENCY_SOURCES.values()}
    assert kinds <= set(DEPENDENCY_KINDS)
    # Ziele, Cashflows, Vermoegen, Risikoprofil, ESG, CMA/Policy, Benchmark,
    # Restriktionen, Mandats-/Kundendaten (Vertrag §5, Auftrag P2).
    for table in ("goals", "cashflows", "wealth_inflows", "wealth_positions", "risk_assessments",
                  "investment_preference_decisions", "capital_market_assumptions", "optimizer_policies",
                  "cma_policies", "house_matrix", "target_allocations", "mandates", "clients"):
        assert table in DEPENDENCY_SOURCES, table


# ── Migration und Paritaet ───────────────────────────────────────────────────


def _alembic_cfg(db_url):
    from alembic.config import Config

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    return cfg


P2_TABLES = ("advisory_dependency_edges", "advisory_invalidation_events")
ALL_TABLES = ("advisory_decision_envelopes", "advisory_envelope_bindings",
              "advisory_effective_input_manifests") + P2_TABLES
FRESHNESS_COLUMNS = ("freshness_status", "stale_at", "stale_reason_code")


def _schema(conn):
    columns = {t: [r[1] for r in conn.execute(f"PRAGMA table_info({t})")] for t in ALL_TABLES}
    names = ", ".join(f"'{t}'" for t in ALL_TABLES)
    triggers = {r[0]: r[1] for r in conn.execute(
        f"SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN ({names})")}
    indexes = {r[0] for r in conn.execute(
        f"SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name IN ({names}) "
        "AND name NOT LIKE 'sqlite_%'")}
    return columns, triggers, indexes


def _migration():
    path = BACKEND / "alembic" / "versions" / f"{CCX_P2_REV}_ccx_p2_invalidation_staleness.py"
    spec = importlib.util.spec_from_file_location("ccx_p2_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_alembic_single_head_and_upgrade_downgrade_upgrade(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(_alembic_cfg("sqlite://"))
    # Lineare Kette P1 -> P2 -> P3 -> ... (Integration CCX-P4); genau ein Head, P2 darin.
    heads = script.get_heads()
    assert len(heads) == 1
    assert CCX_P2_REV in {rev.revision for rev in script.walk_revisions("base", heads[0])}
    assert script.get_revision(CCX_P2_REV).down_revision == CCX_P1_REV
    url = f"sqlite:///{tmp_path / 'p2.db'}"
    cfg = _alembic_cfg(url)

    def state():
        with sqlite3.connect(tmp_path / "p2.db") as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            cols = [r[1] for r in conn.execute("PRAGMA table_info(advisory_decision_envelopes)")]
            guard = conn.execute("SELECT sql FROM sqlite_master WHERE name = "
                                 "'trg_advisory_decision_envelopes_update_guard'").fetchone()[0]
        return tables, cols, guard

    command.upgrade(cfg, "head")
    tables, cols, guard = state()
    assert set(P2_TABLES) <= tables and set(FRESHNESS_COLUMNS) <= set(cols) and "freshness_status" in guard
    command.downgrade(cfg, CCX_P1_REV)
    tables, cols, guard = state()
    assert not set(P2_TABLES) & tables and not set(FRESHNESS_COLUMNS) & set(cols)
    p1_url = f"sqlite:///{tmp_path / 'p1-only.db'}"
    command.upgrade(_alembic_cfg(p1_url), CCX_P1_REV)
    with sqlite3.connect(tmp_path / "p1-only.db") as conn:
        p1_guard = conn.execute("SELECT sql FROM sqlite_master WHERE name = "
                                "'trg_advisory_decision_envelopes_update_guard'").fetchone()[0]
    assert " ".join(guard.split()) == " ".join(p1_guard.split())  # P1-Stand exakt wiederhergestellt
    command.upgrade(cfg, "head")
    tables, cols, guard = state()
    assert set(P2_TABLES) <= tables and set(FRESHNESS_COLUMNS) <= set(cols) and "freshness_status" in guard


def test_orm_bootstrap_runtime_patch_and_alembic_are_identical(tmp_path, monkeypatch):
    from alembic import command
    from sqlalchemy import create_engine

    import database as db_module
    from database import ADVISORY_ENVELOPE_SQLITE_TRIGGERS, ADVISORY_FRESHNESS_SQLITE_TRIGGERS, Base

    orm_db = tmp_path / "orm.db"
    engine = create_engine(f"sqlite:///{orm_db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    with sqlite3.connect(orm_db) as conn:
        orm = _schema(conn)

    boot_db = tmp_path / "boot.db"
    db_module.bootstrap_sqlite_schema(db_path=boot_db, schema_path=BACKEND / "ares_schema.sql")
    with sqlite3.connect(boot_db) as conn:
        boot = _schema(conn)
    engine = create_engine(f"sqlite:///{boot_db}")
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.ensure_runtime_columns()
    engine.dispose()
    with sqlite3.connect(boot_db) as conn:
        patched = _schema(conn)

    # Bestands-DB auf P1-Stand (Alembic 2c62f9012c73): der Laufzeitpatch ergaenzt
    # Spalten, ersetzt den Update-Guard und legt Kanten/Ereignisse an.
    p1_db = tmp_path / "p1.db"
    command.upgrade(_alembic_cfg(f"sqlite:///{p1_db}"), CCX_P1_REV)
    engine = create_engine(f"sqlite:///{p1_db}")
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.ensure_runtime_columns()
    engine.dispose()
    with sqlite3.connect(p1_db) as conn:
        upgraded = _schema(conn)

    alembic_db = tmp_path / "alembic.db"
    command.upgrade(_alembic_cfg(f"sqlite:///{alembic_db}"), "head")
    with sqlite3.connect(alembic_db) as conn:
        migrated = _schema(conn)

    assert orm[0] == boot[0] == patched[0] == upgraded[0] == migrated[0]
    for table in ("advisory_decision_envelopes",):
        assert orm[0][table][-3:] == list(FRESHNESS_COLUMNS)
    assert set(orm[1]) == set(patched[1]) == set(upgraded[1]) == set(migrated[1])
    assert orm[2] == patched[2] == upgraded[2] == migrated[2]
    # gleiche Trigger-Texte (normalisiert) ueber alle Wege
    norm = {name: " ".join(sql.split()) for name, sql in migrated[1].items()}
    for other in (orm[1], patched[1], upgraded[1]):
        assert {name: " ".join(sql.split()) for name, sql in other.items()} == norm
    migration = _migration()
    assert migration.SQLITE_UPDATE_GUARD in ADVISORY_ENVELOPE_SQLITE_TRIGGERS
    assert migration.SQLITE_TRIGGERS == ADVISORY_FRESHNESS_SQLITE_TRIGGERS
    assert migration.revision == CCX_P2_REV and migration.down_revision == CCX_P1_REV


def test_bootstrap_sql_is_textually_identical_to_constants():
    from database import ADVISORY_FRESHNESS_SQLITE_TABLE_DDL, ADVISORY_FRESHNESS_SQLITE_TRIGGERS

    schema = (BACKEND / "ares_schema.sql").read_text(encoding="utf-8")
    for ddl in ADVISORY_FRESHNESS_SQLITE_TABLE_DDL + ADVISORY_FRESHNESS_SQLITE_TRIGGERS:
        assert ddl + ";" in schema


def test_no_float_in_new_columns():
    from models.snapshots import AdvisoryDependencyEdge, AdvisoryInvalidationEvent

    for model in (AdvisoryDependencyEdge, AdvisoryInvalidationEvent):
        for column in model.__table__.columns:
            assert column.type.python_type in (str, int), (model.__tablename__, column.name)


# ── Nachtrag 1: N-908-01/02, Entscheid unterzeichnete Entscheide, N-908-04 ───


def test_core_table_dml_via_session_triggers_the_hook(session_factory):
    """N-908-02 Umgehung 1: ``session.execute(update(Goal.__table__))`` lief
    am Massen-Hook vorbei (bind_mapper None) -- jetzt invalidiert sie."""
    from sqlalchemy import update

    from models.wealth import Goal

    ids = _ids(session_factory, "core-table")
    with session_factory() as db:
        db.execute(update(Goal.__table__).where(Goal.__table__.c.mandate_id == ids["mid"]).values(weight_bps=4100))
        db.commit()
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, ids["envelope"])} == {"goals"}
        assert db.execute(text("SELECT count(*) FROM goals WHERE weight_bps = 4100")).scalar() >= 1


def test_connection_level_core_dml_triggers_the_hook(session_factory):
    """N-908-02 Umgehung 2: ``db.connection().execute(update(Goal))`` und
    ``engine.begin()`` umgingen jeden Session-Hook -- jetzt loest der
    Laufzeitschutz (Engine ``before_execute``) den Hook auf Verbindungsebene
    aus: Ereignis + STALE im selben Commit (Actor ``system``)."""
    from sqlalchemy import update

    from models.wealth import Goal

    ids = _ids(session_factory, "core-conn")
    with session_factory() as db:
        db.connection().execute(update(Goal).where(Goal.mandate_id == ids["mid"]).values(weight_bps=4200))
        db.rollback()  # zurueckgerollt -> keine Spur
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"
        db.connection().execute(update(Goal).where(Goal.mandate_id == ids["mid"]).values(weight_bps=4200))
        db.commit()
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        events = _events(db, ids["envelope"])
        assert {e.source_kind for e in events} == {"goals"} and {e.created_by for e in events} == {"system"}
        engine = db.get_bind()
    other = _ids(session_factory, "core-engine")
    with engine.begin() as conn:
        conn.execute(Goal.__table__.delete().where(Goal.__table__.c.mandate_id == other["mid"]))
    with session_factory() as db:
        assert _envelope(db, other["envelope"]).freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, other["envelope"])} == {"goals"}


def _bypass_cma(db, ids):
    """Rohes SQL am Hook vorbei (simuliert z. B. eine globale CMA-Aenderung
    ausserhalb des Mandantenkontexts, N-908-01 (a)); der Status bleibt FRESH."""
    db.execute(text("UPDATE capital_market_assumptions SET notes = 'ausserhalb' WHERE id = :c"), {"c": ids["cma"]})
    db.commit()


def test_status_only_consumers_now_pull_the_edges(session_factory):
    """N-908-01: Veraltet-Hinweis, Cache-Scope und Dokumentarchiv lesen nicht
    nur den gespeicherten Status, sondern pruefen die Kanten."""
    from models.allocation import TargetAllocation
    from models.mandates import Mandate
    from models.users import User
    from routers.pdf_reports import _archive_final
    from services.advisory_decision_envelope import advisory_report_cache_scope
    from services.allocation_input_staleness import advisory_envelope_stale_reason, allocation_inputs_stale

    ids = _ids(session_factory, "pull-consumers")
    with session_factory() as db:
        fresh_scope = advisory_report_cache_scope(db, db.get(Mandate, ids["mid"]))
        _bypass_cma(db, ids)
    with session_factory() as db:
        mandate, ta = db.get(Mandate, ids["mid"]), db.get(TargetAllocation, ids["ta"])
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"  # Status allein: "frisch"
        assert advisory_envelope_stale_reason(db, mandate, ta) == "CCX_INPUT_STALE"
        assert allocation_inputs_stale(db, mandate, ta) is True
        assert advisory_report_cache_scope(db, mandate) != fresh_scope
        assert _events(db, ids["envelope"]) == []  # lesende Konsumenten schreiben nichts
        ctx = type("Ctx", (), {"watermark_mode": "none"})()
        with pytest.raises(DomainError) as caught:
            _archive_final(ctx, db, current_user=db.get(User, ids["advisor"]), mandate_id=ids["mid"],
                           document_type="Beratungsprotokoll", title="Beratungsprotokoll",
                           pdf_bytes=b"%PDF-1.4 test", content_hash="d" * 64, ip_address=None,
                           binding={"target_allocation_id": ids["ta"], "preferences_sha256": None})
        assert caught.value.reason_code == "CCX_INPUT_STALE"
    with session_factory() as db:  # das Archiv haelt die Abweichung fest
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        assert [(e.invalidation_sequence, e.source_kind) for e in _events(db, ids["envelope"])] == [(1, "cma")]


def _sign_decision(db, ids):
    """Kunde unterzeichnet GENAU diesen Entscheid (Dokument nach dem Siegel
    erzeugt und signiert, N-908-05)."""
    _document(db, ids, at=_ms_now())


def _new_current_cma(db, ids):
    from sqlalchemy import inspect as sa_inspect

    from database import new_uuid
    from models.allocation import CapitalMarketAssumption

    bound = db.get(CapitalMarketAssumption, ids["cma"])
    values = {attr.key: getattr(bound, attr.key) for attr in sa_inspect(CapitalMarketAssumption).column_attrs}
    values.update(id=new_uuid(), is_current=1, version=(bound.version or 1) + 1, notes="neue Hausmeinung")
    db.add(CapitalMarketAssumption(**values))


@pytest.mark.parametrize("signed", [False, True], ids=["unterzeichnet-nein", "unterzeichnet-ja"])
def test_new_house_view_stales_only_unsigned_decisions(session_factory, signed):
    """Entscheid (Owner-Vertretung, N-908): neue aktuelle CMA/Policy setzt nur
    NICHT unterzeichnete Entscheide STALE. Ein unterzeichneter Entscheid bleibt
    unveraendert -- weder Hook noch Pull-Pruefung markieren ihn wegen der
    Hausmeinung (Strategietreue: kein Rebalancing, keine Ueberwachung).
    Kundendaten-Aenderungen invalidieren ihn weiterhin."""
    ids = _ids(session_factory, f"house-view-{signed}")
    if signed:
        with session_factory() as db:
            _sign_decision(db, ids)
    with session_factory() as db:
        _new_current_cma(db, ids)  # neue aktuelle Version (Insert)
        db.commit()
    with session_factory() as db:
        _mutate_cma(db, ids)  # gebundene Version geaendert (Update)
        db.commit()
    with session_factory() as db:
        row = _envelope(db, ids["envelope"])
        if signed:
            assert (row.freshness_status, row.optimistic_version) == ("FRESH", 2)
            assert _events(db, ids["envelope"]) == []
            assert _gate(db, ids["mid"], ids["advisor"])["freshness_status"] == "FRESH"  # Pull ebenso
        else:
            assert row.freshness_status == "STALE"
            assert {e.source_kind for e in _events(db, ids["envelope"])} == {"cma"}
    if signed:
        with session_factory() as db:
            _mutate_goal(db, ids)  # Kundendaten wirken weiterhin
            db.commit()
        with session_factory() as db:
            assert _envelope(db, ids["envelope"]).freshness_status == "STALE"


def test_former_scope_only_tables_now_have_edges_for_the_pull(session_factory):
    """N-908-04: auch die zehn Tabellen, die der Hook bisher nur ueber die
    Reichweite traf, haben eine Kante; eine Aenderung am Hook vorbei faellt
    der Pull-Pruefung auf (hier: Planungsannahmen per rohem SQL)."""
    from models.snapshots import DEPENDENCY_SOURCES

    ids = _ids(session_factory, "edge-planning")
    with session_factory() as db:
        kinds = {r[0] for r in db.execute(text(
            "SELECT dependency_kind FROM advisory_dependency_edges WHERE envelope_id = :e"), {"e": ids["envelope"]})}
        for table in ("goal_revision_decisions", "goal_lifecycle_transitions", "planning_assumptions",
                      "risk_override_decisions", "risk_profile_signoffs", "risk_capacity_plausibility_evaluations",
                      "financial_coverage_attestations", "building_blocks", "cma_policy_components",
                      "cma_policy_approvals"):
            assert DEPENDENCY_SOURCES[table].kind in kinds, table
        db.execute(text(
            "INSERT INTO planning_assumptions (id, mandate_id, client_id, valid_from, version, is_current, created_at, "
            "updated_at) VALUES ('pa-bypass', :m, :c, '2026-01-01', 99, 0, :now, :now)"),
            {"m": ids["mid"], "c": ids["cid"], "now": NOW})
        db.commit()
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
        assert caught.value.reason_code == "CCX_INPUT_STALE"
    with session_factory() as db:
        assert "planning" in {e.source_kind for e in _events(db, ids["envelope"])}


# ── Nachtrag 2: N-908-05 (Unterschrift am Entscheid), Flush-Zaehler ──────────


def _ms_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _document(db, ids, *, at: str, signed_by_client: int = 1) -> str:
    from database import new_uuid
    from models.review import ContractDocument

    doc_id = new_uuid()
    db.add(ContractDocument(
        id=doc_id, mandate_id=ids["mid"], document_type="Anlagestrategie", title="Vertrag",
        status="Unterzeichnet" if signed_by_client else "Entwurf", signed_by_advisor=signed_by_client,
        signed_by_client=signed_by_client, signed_at=at if signed_by_client else None,
        signature_client_signed_at=at if signed_by_client else None,
        bound_target_allocation_id=ids["ta"], created_by=ids["advisor"], created_at=at, updated_at=at,
    ))
    db.commit()
    return doc_id


def _onsite_evidence(db, ids, doc_id: str, *, at: str, signer_role: str = "client") -> None:
    from database import Base, new_uuid

    table = Base.metadata.tables["onsite_signature_evidence"]
    values = {}
    for column in table.columns:
        if column.nullable or column.default is not None or column.server_default is not None:
            continue
        python_type = column.type.python_type
        length = getattr(column.type, "length", None)
        values[column.name] = 1 if python_type is int else ("e" * length if length else "x")
    values.update(id=new_uuid(), mandate_id=ids["mid"], client_id=ids["cid"], document_id=doc_id,
                  signer_role=signer_role, signed_at=at, advisor_id=ids["advisor"], created_at=at,
                  schema_version="OnsiteSignatureEvidenceV1",
                  tenant_id=db.execute(text("SELECT tenant_id FROM mandates WHERE id = :m"),
                                       {"m": ids["mid"]}).scalar())
    db.execute(table.insert(), values)
    db.commit()


def _house_view_change(session_factory, ids):
    with session_factory() as db:
        _new_current_cma(db, ids)
        db.commit()
    with session_factory() as db:
        _mutate_cma(db, ids)
        db.commit()


def test_signature_of_e1_does_not_exempt_e2_on_the_same_allocation(session_factory):
    """N-908-05: E1 unterzeichnet, E2 auf derselben Soll-Allokation neu
    finalisiert, neue Hausmeinung -> E2 STALE; E1 (abgeloest) unveraendert."""
    ids = _ids(session_factory, "sig-e1-e2")
    with session_factory() as db:
        _document(db, ids, at=_ms_now())  # E1 unterzeichnet (nach dessen Siegel)
    _a, _m, _x, run2 = _finalizable_run(session_factory, "sig-e1-e2", mandate=(ids["advisor"], ids["mid"], ids["aid"]))
    e2 = _finalize(session_factory, ids["advisor"], ids["mid"], run2).advisory_envelope_id
    with session_factory() as db:
        assert db.execute(text("SELECT target_allocation_id FROM recommendation_runs WHERE id = :r"),
                          {"r": run2}).scalar() == ids["ta"]  # wirklich dieselbe Allokation
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        e1_row, e2_row = _envelope(db, ids["envelope"]), _envelope(db, e2)
        assert (e1_row.status, e1_row.freshness_status) == ("SUPERSEDED", "FRESH")
        assert e2_row.freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, e2)} == {"cma"}


def test_signature_before_seal_does_not_count(session_factory):
    """Ein vor dem Siegel erzeugtes/signiertes Dokument gehoert nicht zu diesem
    Entscheid -> die neue Hausmeinung setzt ihn STALE."""
    ids = _ids(session_factory, "sig-before")
    with session_factory() as db:
        _document(db, ids, at="2026-01-01T00:00:00.000Z")
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"


def test_onsite_signature_counts_like_e_signing(session_factory):
    """Vor-Ort-Signatur (Evidenz signer_role = client) zaehlt gleichwertig,
    obwohl sie signed_by_client nicht setzt."""
    ids = _ids(session_factory, "sig-onsite")
    with session_factory() as db:
        now = _ms_now()
        doc_id = _document(db, ids, at=now, signed_by_client=0)
        _onsite_evidence(db, ids, doc_id, at=now)
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"
        assert _events(db, ids["envelope"]) == []
        assert _gate(db, ids["mid"], ids["advisor"])["freshness_status"] == "FRESH"


def test_flush_counter_is_reset_at_transaction_end(session_factory):
    """Ein Flush ohne Arbeit (``flush(objects=...)`` auf ein unveraendertes
    Objekt bei sonstigen offenen Aenderungen) kehrt ohne after_flush_postexec
    zurueck; spaetestens am Transaktionsende ist der Laufzeitschutz wieder
    scharf (naechste Core-DML am Hook vorbei loest den Hook aus)."""
    from sqlalchemy import update

    import models.snapshots as snapshots
    from models.clients import Client
    from models.users import User
    from models.wealth import Goal

    ids = _ids(session_factory, "flush-reset")
    # Rollback-Pfad.
    with session_factory() as db:
        goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
        db.get(Client, ids["cid"]).notes = "offen"  # sonstige offene Aenderung
        db.flush(objects=[goal])                    # keine Arbeit fuer goal
        db.rollback()
        assert snapshots._FLUSH_DEPTH.get() == 0
    # Commit-Pfad (Nachtrag 2, Gegenprobe): Flush ohne Arbeit, danach Commit
    # mit sonstiger Arbeit an einer Nicht-Abhaengigkeit (users). Ohne Reset am
    # Transaktionsende bliebe der Zaehler auf 1 und die folgende Core-DML am Hook
    # vorbei wuerde nicht erkannt (Entscheid bliebe FRESH).
    with session_factory() as db:
        goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
        db.get(User, ids["advisor"]).email = "flush-reset@example.invalid"
        db.flush(objects=[goal])
        assert snapshots._FLUSH_DEPTH.get() == 1  # Vorbedingung: das Leck tritt wirklich auf
        db.commit()
        assert snapshots._FLUSH_DEPTH.get() == 0
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"  # users ist keine Kante
        db.connection().execute(update(Goal).where(Goal.mandate_id == ids["mid"]).values(weight_bps=4300))
        db.commit()
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, ids["envelope"])} == {"goals"}


# ── Nachtrag 3: N-908-06 (Klauseln created_at und signer_role gepinnt) ──────
# Uebernommene Pruefer-Proben (H-161 Nachtrag 2, Pruefung e6e996de).


def _gate_code(db, ids) -> str:
    try:
        _gate(db, ids["mid"], ids["advisor"])
    except DomainError as exc:
        return exc.reason_code
    return "FRESH"


def _client_signs_later(session_factory, doc_id: str) -> None:
    from models.review import ContractDocument

    with session_factory() as db:
        doc = db.get(ContractDocument, doc_id)
        now = _ms_now()
        doc.signed_by_client, doc.signature_client_signed_at, doc.signed_at = 1, now, now
        db.commit()


def test_e1_document_signed_after_e2_seal_does_not_exempt_e2(session_factory):
    """Pflichtfall N-908-06 (Klausel ``cd.created_at >= sealed_at``): Dokument D1
    entsteht fuer E1 (vor dem Siegel von E2), der Kunde signiert D1 erst NACH dem
    Siegel von E2. Er hat den E1-Stand unterschrieben -- E2 darf nicht als
    unterzeichnet gelten und wird bei neuer Hausmeinung STALE."""
    ids = _ids(session_factory, "sig-e1-late")
    with session_factory() as db:
        doc_id = _document(db, ids, at=_ms_now(), signed_by_client=0)  # D1 fuer E1, unsigniert
    _a, _m, _x, run2 = _finalizable_run(session_factory, "sig-e1-late", mandate=(ids["advisor"], ids["mid"], ids["aid"]))
    e2 = _finalize(session_factory, ids["advisor"], ids["mid"], run2).advisory_envelope_id
    with session_factory() as db:
        assert db.execute(text("SELECT target_allocation_id FROM recommendation_runs WHERE id = :r"),
                          {"r": run2}).scalar() == ids["ta"]
        sealed_e2 = db.execute(text("SELECT sealed_at FROM advisory_decision_envelopes WHERE id = :e"),
                               {"e": e2}).scalar()
    _client_signs_later(session_factory, doc_id)  # Signatur nach dem Siegel von E2
    with session_factory() as db:
        from models.review import ContractDocument

        assert db.get(ContractDocument, doc_id).signature_client_signed_at[:23] >= sealed_e2[:23]
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, e2).freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, e2)} == {"cma"}
        assert _gate_code(db, ids) == "CCX_INPUT_STALE"


def test_document_created_before_seal_signed_after_does_not_count(session_factory):
    """N-908-06: vor dem Siegel erzeugt, nach dem Siegel vom Kunden signiert ->
    nicht dieser Entscheid (Klausel ``created_at``)."""
    ids = _ids(session_factory, "sig-created-before")
    with session_factory() as db:
        doc_id = _document(db, ids, at="2026-01-01T00:00:00.000Z", signed_by_client=0)
    _client_signs_later(session_factory, doc_id)
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"


def test_onsite_evidence_with_advisor_role_does_not_count(session_factory):
    """N-908-06 (Klausel ``signer_role = 'client'``): Vor-Ort-Evidenz des Beraters
    ist keine Kundenunterschrift."""
    ids = _ids(session_factory, "sig-onsite-adv")
    with session_factory() as db:
        now = _ms_now()
        doc_id = _document(db, ids, at=now, signed_by_client=0)
        _onsite_evidence(db, ids, doc_id, at=now, signer_role="advisor")
        assert db.execute(text("SELECT signer_role FROM onsite_signature_evidence WHERE document_id = :d"),
                          {"d": doc_id}).scalar() == "advisor"

    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"


def test_advisor_only_signature_does_not_count(session_factory):
    """Nur Berater signiert (``signed_by_client = 0``) -> nicht unterzeichnet."""
    from models.review import ContractDocument

    ids = _ids(session_factory, "sig-advisor-only")
    with session_factory() as db:
        doc_id = _document(db, ids, at=_ms_now(), signed_by_client=0)
        doc = db.get(ContractDocument, doc_id)
        doc.signed_by_advisor, doc.signed_at = 1, _ms_now()
        db.commit()
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"


def test_signature_after_stale_does_not_revive(session_factory):
    """Eine Unterschrift nach STALE macht den Entscheid nicht wieder FRESH."""
    ids = _ids(session_factory, "sig-after-stale")
    _house_view_change(session_factory, ids)
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        _document(db, ids, at=_ms_now())
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        assert _gate_code(db, ids) == "CCX_INPUT_STALE"
