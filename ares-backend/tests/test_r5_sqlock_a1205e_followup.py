"""A1205e (Pruefer H-405, ACCEPTED mit Auflagen) zu C-H398-01.

A1 (P2): ``_price_history_digest`` lud und sortierte ALLE Kurszeilen des
Mandats im Speicher (100k Zeilen: 138 MB, 0.84 s je 100k unter der
Schreibsperre). Fix: je Produkt abfragen, in Python ordnen, hashen; Pruefwert
bitgleich zur Fassung 0bccf2f1 (Orakel unten: deren Verfahren woertlich).

A2 (P3): Die Leser der Holdings waehlten bei mehreren Kandidaten die zuletzt
geaenderte (``updated_at``). Ein PUT ohne Inhaltsaenderung setzt nur
``updated_at`` neu und konnte den gewaehlten Bestand tauschen, ohne dass sich
der Pruefwert aenderte. Fix: ``core.holdings_rule.holding_selection_order``
(Inhalt und Kennung) fuer alle Leser und fuer PUT/DELETE.

Alle Werte sind TESTWERTE; Datum eingefroren (2027-01-02).
"""
from __future__ import annotations

import gc
import hashlib
import json
import random
import sqlite3
import sys
import time
import tracemalloc
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import column, create_engine, event, select, table
from sqlalchemy.orm import Session

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

from test_r5_sqlock_refresh_concurrent_writes import (  # noqa: E402,F401
    TENANT, _frozen_day, _login_as, h, prod_client, prod_session_factory,
)
import services.system_review_inputs as sri  # noqa: E402
from database import Base  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.snapshots import freshness_projects_column  # noqa: E402
from services import portfolio_engine_live_rebalancing as live  # noqa: E402

PRICE_TABLE = Base.metadata.tables["price_history"]
ORDER = ("product_id", "price_date", "source", "id")
NOW = "2027-01-02T08:00:00.000Z"


# ---------------------------------------------------------------------------
# A1: Orakel = Verfahren von 0bccf2f1 (alle Zeilen laden, gemeinsam ordnen)
# ---------------------------------------------------------------------------

def _encode(obj) -> str:
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"))


def _oracle_digest(db: Session, product_ids_stmt) -> list:
    """Woertlich das Verfahren von 0bccf2f1 (``_projected_rows`` +
    ``_price_history_digest``): alle Zeilen, eine Ordnung, gruppiert gehasht."""
    volatile = sri.SYSTEM_REVIEW_EXTRA_SOURCES["price_history"].volatile
    columns = [c for c in PRICE_TABLE.columns if freshness_projects_column(c, volatile)]
    names = [c.key for c in columns]
    index = [names.index(name) for name in ORDER]
    rows = [[sri._canonical(v) for v in row]
            for row in db.execute(select(*columns).where(PRICE_TABLE.c.product_id.in_(product_ids_stmt)))]
    rows.sort(key=lambda row: [(0,) if row[i] is None else (1, *row[i]) for i in index])
    product = names.index("product_id")
    out: list[list] = []
    for row in rows:
        if not out or out[-1][0] != row[product]:
            out.append([row[product], 0, hashlib.sha256(_encode(names).encode("ascii") + b"\n")])
        out[-1][1] += 1
        out[-1][2].update(_encode(row).encode("ascii") + b"\n")
    return [names, [[pid, sri._canonical(count), digest.hexdigest()] for pid, count, digest in out]]


class _StubScope:
    """Reichweite aus einer Hilfstabelle (die echte Reichweite pruefen die
    Tests in test_r5_sqlock_h398_price_rows.py)."""

    def product_ids(self):
        return select(column("pid")).select_from(table("scope"))


def _price_db(path: Path) -> tuple[sqlite3.Connection, object]:
    """Kurstabelle ohne NOT NULL (auch None und Fremdarten moeglich), wie im
    Schema indiziert; Aenderungen ueber die rohe Verbindung."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE price_history (id TEXT PRIMARY KEY, product_id TEXT, price_date TEXT, "
                "price_rappen BIGINT, currency TEXT, source TEXT, fetched_at TEXT)")
    con.execute("CREATE INDEX ix_price_history_product_date ON price_history(product_id, price_date)")
    con.execute("CREATE TABLE scope (pid TEXT)")
    return con, create_engine(f"sqlite:///{path}")


_TRICKY = ('%s', '%%', '"\\', 'ä', 'é\u0301', '\U0001F600', '\x01', '', ' ', 'a,b]', '["s","x"]')


def _fill_tricky(con: sqlite3.Connection) -> None:
    rnd = random.Random(1205)
    rows = []
    for p, pid in enumerate(("p-b", "p-a", "p-\u00fc", "P-A", "p-out")):
        for i in range(40):
            day = f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}"
            rows.append((f"ph-{pid}-{i:03d}-{_TRICKY[i % len(_TRICKY)]}", pid, day,
                         (-1) ** i * (i * 997 + p) * (2 ** 40 if i % 7 == 0 else 1),
                         ("CHF", "EUR", _TRICKY[i % len(_TRICKY)])[i % 3],
                         ("yfinance", "nav_import", _TRICKY[(i + 3) % len(_TRICKY)])[i % 3],
                         f"{day}T18:00:00.000Z{_TRICKY[(i + 5) % len(_TRICKY)]}"))
    # gleiche (Produkt, Datum, Quelle) mit identischem Abruf: nur die Kennung trennt
    rows += [("ph-tie-2", "p-a", "2026-12-31", 5, "CHF", "q", "t"), ("ph-tie-1", "p-a", "2026-12-31", 6, "CHF", "q", "t")]
    # allgemeiner Weg: Fremdarten in Ordnungs- und Wertspalten (Blob, Gleitkomma, NULL)
    rows += [("ph-gen-1", "p-gen", "2026-12-30", 1.5, "CHF", b"\x00blob", "t"),
             ("ph-gen-2", "p-gen", None, 7, None, "yfinance", None),
             ("ph-gen-3", "p-gen", "2026-12-29", -0.0, "CHF", "yfinance", "t")]
    rnd.shuffle(rows)
    con.executemany("INSERT INTO price_history VALUES (?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO scope VALUES (?)",
                    [("p-a",), ("p-b",), ("p-\u00fc",), ("P-A",), ("p-gen",), ("p-leer",), (None,), ("p-a",)])
    con.commit()


def test_per_product_digest_is_bit_identical_to_the_full_sort(tmp_path):
    """A1: Produkte ohne Kurs, Gross/Klein, Umlaute, Maskierung (``%s``,
    Anfuehrungszeichen, Steuerzeichen, Nicht-BMP), Gleichstand bis auf die
    Kennung, Fremdarten (Blob, Gleitkomma, NULL) und umgekehrte Lesereihenfolge:
    derselbe Pruefwert wie das Verfahren von 0bccf2f1."""
    con, eng = _price_db(tmp_path / "ph.db")
    try:
        _fill_tricky(con)
        with Session(eng) as s:
            new = sri._price_history_digest(s, PRICE_TABLE, _StubScope())
            oracle = _oracle_digest(s, _StubScope().product_ids())
        assert new == oracle
        assert [entry[0][1] for entry in new[1]] == ["P-A", "p-a", "p-b", "p-gen", "p-\u00fc"]
        assert {entry[0][1]: entry[1] for entry in new[1]}["p-a"] == ["n", "42"]

        def reverse(dbapi_connection, _record):
            dbapi_connection.execute("PRAGMA reverse_unordered_selects = ON")

        eng.dispose()
        event.listen(eng, "connect", reverse)
        with Session(eng) as s:
            assert sri._price_history_digest(s, PRICE_TABLE, _StubScope()) == oracle
        # Positivkontrolle: eine Zeile anders -> anderer Teilhash genau dieses Produkts
        con.execute("UPDATE price_history SET price_rappen = price_rappen + 1 WHERE id = 'ph-tie-1'")
        con.commit()
        with Session(eng) as s:
            changed = sri._price_history_digest(s, PRICE_TABLE, _StubScope())
        assert [e[2] != o[2] for e, o in zip(changed[1], oracle[1])] == [False, True, False, False, False]
    finally:
        con.close()
        eng.dispose()


def test_ordered_price_lines_match_the_general_rule_on_both_paths():
    """Schnellweg (spaltenweise) und allgemeiner Weg ergeben dieselben Bytes wie
    ``_encoded`` ueber die kanonischen Zeilen -- auch fuer bool, Decimal, float,
    None und Unterklassen in einzelnen Spalten."""

    class Text(str):
        pass

    def oracle(raw, index):
        rows = [[sri._canonical(v) for v in row] for row in raw]
        rows.sort(key=lambda row: [(0,) if row[i] is None else (1, *row[i]) for i in index])
        return "".join(_encode(row) + "\n" for row in rows).encode("ascii")

    plain_keys = [("id-%d" % i, "p", "2026-12-%02d" % (31 - i % 30), v, c, "src%s" % (i % 2), f)
                  for i, (v, c, f) in enumerate([(True, "%s", None), (Decimal("1.50"), Text("CHF"), "x"),
                                                 (2 ** 70, "é", 1.0), (False, "\U0001F600", Decimal("-0")),
                                                 (0, "", "")])]
    generic_keys = [("id-1", "p", None, 1, "CHF", "a", "t"), ("id-0", "p", 5, 2, "CHF", "a", "t"),
                    ("id-2", "p", "2026-12-31", 3, "CHF", Text("a"), "t"), ("id-3", "p", b"\x01", 4, "CHF", "a", "t")]
    index = [0, 2, 5, 1]
    only_ints = [r[:3] + (7 + i,) + r[4:] for i, r in enumerate(plain_keys)]
    only_bools = [r[:3] + (i % 2 == 0,) + r[4:] for i, r in enumerate(plain_keys)]  # bool nie als int-Spalte
    bools_and_ints = [r[:3] + ((True, 1, False, 0, 2)[i],) + r[4:] for i, r in enumerate(plain_keys)]
    for raw in (plain_keys, generic_keys, only_ints, only_bools, bools_and_ints):
        assert sri._ordered_price_lines(list(raw), index) == oracle(raw, index)


def _bulk(con: sqlite3.Connection, products: int, days: int) -> int:
    rows = [(f"ph-{p:03d}-{i:05d}", f"prod-{p:03d}", f"{2000 + i // 250}-{1 + i // 21 % 12:02d}-{1 + i % 21:02d}",
             10_000 + p + i, "CHF", "yfinance", f"2026-12-31T18:00:{i % 60:02d}.000Z")
            for p in range(products) for i in range(days)]
    con.executemany("INSERT INTO price_history VALUES (?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO scope VALUES (?)", [(f"prod-{p:03d}",) for p in range(products)])
    con.commit()
    return len(rows)


def test_price_digest_memory_is_bounded_per_product_and_time_is_bounded(tmp_path):
    """A1: 100 800 Kurszeilen (40 Produkte x 2520 Tage). Speicherspitze nur fuer
    EIN Produkt (0bccf2f1: 138 MB fuer alle Zeilen), eine Abfrage je Produkt,
    Dauer (beste von 3) unter 1.0 s (lokal gemessen ~0.25 s; 700k Zeilen ~1.9 s,
    busy_timeout 5 s). Bitgleich zum Orakel."""
    con, eng = _price_db(tmp_path / "bulk.db")
    try:
        assert _bulk(con, 40, 2520) == 100_800
        statements: list[str] = []

        def record(conn, cursor, statement, params, context, executemany):
            if "price_history" in statement:
                statements.append(statement)

        event.listen(eng, "before_cursor_execute", record)
        with Session(eng) as s:
            gc.collect()
            tracemalloc.start()
            try:
                digest = sri._price_history_digest(s, PRICE_TABLE, _StubScope())
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            assert peak < 24 * 2 ** 20, f"Speicherspitze {peak / 2 ** 20:.1f} MiB"
            assert len(statements) == 40 and all("product_id = ?" in st for st in statements), statements[:2]
            event.remove(eng, "before_cursor_execute", record)
            timings = []
            for _ in range(3):
                t0 = time.perf_counter()
                again = sri._price_history_digest(s, PRICE_TABLE, _StubScope())
                timings.append(time.perf_counter() - t0)
            assert again == digest
            assert min(timings) < 1.0, timings
            assert digest == _oracle_digest(s, _StubScope().product_ids())
    finally:
        con.close()
        eng.dispose()


# ---------------------------------------------------------------------------
# A2: Auswahl der Holdings nach Inhalt und Kennung, nie nach updated_at
# ---------------------------------------------------------------------------

PRODUCT = "prod-a1205e-a2"


def _raw(SF) -> sqlite3.Connection:
    return sqlite3.connect(str(SF.kw["bind"].url.database))


def _insert(raw: sqlite3.Connection, table_name: str, values: dict) -> None:
    """Zeile ueber die rohe Verbindung; Pflichtspalten ohne Standard des echten
    Schemas bekommen einen neutralen TESTWERT (0 bzw. leerer Text)."""
    row = dict(values)
    for _cid, name, kind, notnull, default, pk in raw.execute(f"PRAGMA table_info({table_name})"):
        if notnull and default is None and not pk and name not in row:
            row[name] = 0 if "INT" in str(kind).upper() else ""
    raw.execute(f"INSERT INTO {table_name} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))


def _seed_holdings(SF, mandate_id: str, client_id: str) -> None:
    """Aktueller Lauf: drei Positionen desselben Produkts, zwei mit Holding
    (A: Stichtag 31.12., B: 30.12., B zuletzt geaendert), C ohne (Rueckfall je
    Produkt). Dazu Position D mit zwei Holdings (Nebenlaeufigkeit) und E mit
    einer aelteren gueltigen und einer neuer geaenderten geloeschten Holding.
    Frueherer Lauf mit zwei Holdings eines nicht uebernommenen Produkts."""
    raw = _raw(SF)
    try:
        for product in (PRODUCT, PRODUCT + "-old", PRODUCT + "-d", PRODUCT + "-e"):
            _insert(raw, "products", {"id": product, "product_name": "TESTWERT Fonds", "product_type": "ETF",
                                      "asset_class": "Aktien", "currency": "CHF", "is_active": 1, "tenant_id": TENANT,
                                      "created_at": NOW, "updated_at": NOW})
        for run_id, created in (("run-a2-old", "2026-12-01T08:00:00.000Z"), ("run-a2", "2026-12-20T08:00:00.000Z")):
            _insert(raw, "recommendation_runs", {
                "id": run_id, "mandate_id": mandate_id, "client_id": client_id, "policy_id": "policy-a2",
                "run_type": "Empfehlung", "result_status": "Draft", "created_by": "adv", "created_at": created,
                "updated_at": created, "tenant_id": TENANT})
        for pos, run_id, product in (("pos-a", "run-a2", PRODUCT), ("pos-b", "run-a2", PRODUCT),
                                     ("pos-c", "run-a2", PRODUCT), ("pos-d", "run-a2", PRODUCT + "-d"),
                                     ("pos-e", "run-a2", PRODUCT + "-e"), ("pos-old", "run-a2-old", PRODUCT + "-old")):
            _insert(raw, "recommendation_positions", {"id": pos, "run_id": run_id, "product_id": product,
                                                      "target_weight_bps": 1000, "created_at": NOW, "updated_at": NOW,
                                                      "tenant_id": TENANT})
        holdings = [
            ("hold-a", "run-a2", "pos-a", PRODUCT, "2026-12-31", 1_000, "2027-01-01T10:00:00.000Z", None),
            ("hold-b", "run-a2", "pos-b", PRODUCT, "2026-12-30", 2_000, "2027-01-01T11:00:00.000Z", None),
            ("hold-d2", "run-a2", "pos-d", PRODUCT + "-d", "2026-12-31", 3_000, "2027-01-01T09:00:00.000Z", None),
            ("hold-d1", "run-a2", "pos-d", PRODUCT + "-d", "2026-12-30", 4_000, "2027-01-01T12:00:00.000Z", None),
            ("hold-e1", "run-a2", "pos-e", PRODUCT + "-e", "2026-12-30", 5_000, "2027-01-01T08:00:00.000Z", None),
            ("hold-e2", "run-a2", "pos-e", PRODUCT + "-e", "2026-12-31", 6_000, "2027-01-01T13:00:00.000Z",
             "2027-01-01T13:00:00.000Z"),
            ("hold-old1", "run-a2-old", "pos-old", PRODUCT + "-old", "2026-11-30", 7_000, "2026-12-02T10:00:00.000Z",
             "2026-12-02T10:00:00.000Z"),
            ("hold-old2", "run-a2-old", "pos-old", PRODUCT + "-old", "2026-11-29", 8_000, "2026-12-01T10:00:00.000Z",
             None),
        ]
        for hid, run_id, pos, product, as_of, units, updated, deleted in holdings:
            _insert(raw, "recommendation_holdings", {
                "id": hid, "run_id": run_id, "recommendation_position_id": pos, "product_id": product,
                "as_of_date": as_of, "units_milli": units, "source": "manual", "created_at": NOW,
                "updated_at": updated, "deleted_at": deleted, "tenant_id": TENANT})
        raw.commit()
    finally:
        raw.close()


def _selection(SF, mandate_id: str) -> dict:
    with SF() as s:
        _run, current = live.current_run_holdings(s, mandate_id)
        return {
            "by_product": {k: v.id for k, v in live._latest_holdings_by_product_for_mandate(s, mandate_id).items()},
            "by_position": {k: v.id for k, v in live._holdings_snapshot_for_run(
                s, "run-a2", ["pos-a", "pos-b", "pos-c", "pos-d", "pos-e"]).items()},
            "current": sorted(row.id for row in current),
            "not_carried": [(e["product_id"], e["holding_id"]) for e in live.holdings_not_carried_over(s, mandate_id)],
        }


def _input_version(SF, mandate_id: str) -> str:
    with SF() as s:
        return sri.system_review_input_version(s, s.get(Mandate, mandate_id))


def test_unchanged_holding_put_never_swaps_the_selected_holding(prod_session_factory, prod_client):
    """A2 (G1): PUT ohne Inhaltsaenderung auf Holding A. Vorher gewann je
    Produkt die zuletzt geaenderte (B); nach dem PUT war es A -- ein Tausch bei
    unveraendertem Pruefwert. Jetzt gilt je Produkt der juengste Stichtag (A),
    vor und nach dem PUT; der Pruefwert bleibt gleich (Inhalt unveraendert).
    Der PUT bearbeitet dieselbe Holding, die die Leser waehlen."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205ea2", tenant_id=TENANT)
    _seed_holdings(SF, m["mandate_id"], m["client_id"])
    _login_as(m["advisor_id"])
    before, version = _selection(SF, m["mandate_id"]), _input_version(SF, m["mandate_id"])
    assert before["by_product"][PRODUCT] == "hold-a"
    # pos-d traegt zwei Holdings: der PUT bearbeitet die gewaehlte (d2), nie die zuletzt geaenderte (d1)
    for position, as_of, units in (("pos-a", "2026-12-31", 1_000), ("pos-b", "2026-12-30", 2_000),
                                   ("pos-d", "2026-12-31", 3_000)):
        r = prod_client.put(f"/mandates/{m['mandate_id']}/recommendations/run-a2/positions/{position}/holding",
                            json={"as_of_date": as_of, "units_milli": units, "source": "manual"})
        assert r.status_code == 200, r.text
        assert _input_version(SF, m["mandate_id"]) == version
        assert _selection(SF, m["mandate_id"]) == before, position


def test_every_holding_reader_ignores_updated_at(prod_session_factory):
    """A2: alle Leser (je Produkt, je Position inkl. geloeschter, aktueller Lauf,
    nicht uebernommene Bestaende) waehlen nach Inhalt und Kennung. Jede
    Holding bekommt nacheinander das juengste ``updated_at``: die Auswahl bleibt."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205ea2r", tenant_id=TENANT)
    _seed_holdings(SF, m["mandate_id"], m["client_id"])
    expected = {
        "by_product": {PRODUCT: "hold-a", PRODUCT + "-d": "hold-d2", PRODUCT + "-e": "hold-e1"},
        "by_position": {"pos-a": "hold-a", "pos-b": "hold-b", "pos-d": "hold-d2", "pos-e": "hold-e1"},
        "current": ["hold-a", "hold-b", "hold-d2", "hold-e1"],
        "not_carried": [(PRODUCT + "-old", "hold-old2")],
    }
    assert _selection(SF, m["mandate_id"]) == expected
    raw = _raw(SF)
    try:
        for minute, hid in enumerate(("hold-b", "hold-a", "hold-d1", "hold-d2", "hold-e1", "hold-e2",
                                      "hold-old1", "hold-old2")):
            raw.execute("UPDATE recommendation_holdings SET updated_at = ? WHERE id = ?",
                        (f"2027-01-02T0{minute}:30:00.000Z", hid))
            raw.commit()
            assert _selection(SF, m["mandate_id"]) == expected, hid
    finally:
        raw.close()


def test_holding_selection_order_is_content_then_id():
    """Reihenfolge: nicht geloescht vor geloescht, juengster Stichtag zuerst,
    ohne Stichtag zuletzt, dann Kennung aufsteigend; updated_at ohne Wirkung."""
    from types import SimpleNamespace as N

    from core.holdings_rule import holding_selection_order

    rows = [N(id="c", as_of_date="2026-12-31", deleted_at=None, updated_at="9"),
            N(id="b", as_of_date="2026-12-31", deleted_at=None, updated_at="1"),
            N(id="a", as_of_date=None, deleted_at=None, updated_at="9"),
            N(id="d", as_of_date="2026-12-30", deleted_at=None, updated_at="9"),
            N(id="e", as_of_date="2027-01-01", deleted_at="x", updated_at="9")]
    for seed in range(5):
        random.Random(seed).shuffle(rows)
        assert [r.id for r in holding_selection_order(rows)] == ["b", "c", "d", "a", "e"]
