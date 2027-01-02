"""C-H398-01 (Codex H-398, P1, REJECTED @5dfc4bc2): Kurse im Pruefwert der
Systempruefung als geordnete, typisierte Zeilen statt als Aggregat.

Befund: ``price_history`` ging nur mit Anzahl, Datumsspanne, Summe und
maximalem Abruf je Produkt in den Pruefwert ein. Gegenlaeufige Korrekturen
(100/200 -> 101/199 Rappen bei unveraendertem Abruf) liessen alle vier Werte
gleich; die Live-Bewertung (``services/portfolio_engine_live_rebalancing.py``)
liest aber den einzelnen juengsten Kurs. Fix: jede Kurszeile der Laufprodukte
mit allen Spalten der gemeinsamen Projektionsregel
(``models.snapshots.freshness_projects_column``), in Python nach
(Produkt, Datum, Quelle, Kennung) geordnet und je Produkt abgefragt und
gehasht (A1205e A1: nur die Zeilen eines Produkts im Speicher).

Gegenproben: Zeilentausch der Werte, Korrektur mit identischem Zeitstempel,
unveraenderte Zeilen in anderer Einfuege- bzw. Lesereihenfolge (SQLite
``reverse_unordered_selects``) ergeben denselben Pruefwert.

Echte Datei-DB mit Produktionskonfiguration, Aenderungen ueber eine zweite,
rohe Verbindung, Datum eingefroren (2027-01-02). Alle Werte sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import event

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_r5_sqlock_a1205b_inputs as base  # noqa: E402
from test_r5_sqlock_a1205b_inputs import foundation, prod_session_factory, _frozen_day  # noqa: E402,F401
import services.system_review_inputs as sri  # noqa: E402
from database import Base  # noqa: E402
from models.mandates import Mandate  # noqa: E402

OWN = "prod-a1205b-own"
DAYS = ("2026-12-29", "2026-12-30", "2026-12-31")


@pytest.fixture()
def own_funds(foundation):
    base._add_own_funds_persona(foundation["SF"], foundation)
    return foundation


def _version(world) -> str:
    with world["SF"]() as s:
        return sri.system_review_input_version(s, s.get(Mandate, world["mandate_id"]))


def _set_prices(world, values: dict[str, int]) -> None:
    """Kurse des Eigenfonds je Datum setzen; Abrufzeitpunkt bleibt unveraendert."""
    raw = base._raw(world["SF"])
    try:
        for day, rappen in values.items():
            assert raw.execute("UPDATE price_history SET price_rappen = ? WHERE product_id = ? AND price_date = ?",
                               (rappen, OWN, day)).rowcount == 1
        raw.commit()
    finally:
        raw.close()


def _rows(world) -> list[tuple]:
    raw = base._raw(world["SF"])
    try:
        return raw.execute("SELECT id, product_id, price_date, price_rappen, currency, source, fetched_at "
                           "FROM price_history WHERE product_id = ? ORDER BY price_date", (OWN,)).fetchall()
    finally:
        raw.close()


def test_opposing_corrections_between_calculation_and_write_force_a_new_check(foundation):
    """Codex-Rotprobe (H-398 Anhang #1205) als Produkttest: -1 Rappen im
    neuesten Kurs, dann +1 am Vortag, Abrufzeitpunkte unveraendert. Summe,
    Anzahl, Spanne und letzter Abruf sind wieder gleich; die Pruefung muss
    trotzdem vor jedem Schreiben abbrechen (typisierter 409)."""
    w = foundation
    base._add_own_funds_persona(w["SF"], w)
    s, m, plan = base._prepare(w)
    try:
        raw = base._raw(w["SF"])

        def shift(a, b):
            for d, v in [("2026-12-30", a), ("2026-12-31", b)]:
                assert raw.execute("UPDATE price_history SET price_rappen=price_rappen+? "
                                   "WHERE product_id=? AND price_date=?", (v, OWN, d)).rowcount == 1
            raw.commit()

        shift(0, -1)
        assert base.engine.capture_system_review_inputs(s, m) != plan.inputs
        s.commit()
        shift(1, 0)
        raw.close()
        triggers_before = base._system_triggers(w["SF"], w["mandate_id"])
        with pytest.raises(base.engine.SystemReviewInputsChanged) as err:
            base._apply(s, m, plan)
        assert err.value.http_status == 409
    finally:
        s.close()
    # nichts geschrieben: System-Trigger unveraendert (kein Schreiben der veralteten Pruefung)
    assert base._system_triggers(w["SF"], w["mandate_id"]) == triggers_before


def test_opposing_correction_100_200_to_101_199_changes_the_input_version(own_funds):
    """Kern der Rotprobe am Pruefwert: 100/200 -> 101/199 bei gleicher Abrufzeit."""
    _set_prices(own_funds, {"2026-12-30": 100, "2026-12-31": 200})
    before = _version(own_funds)
    _set_prices(own_funds, {"2026-12-30": 101, "2026-12-31": 199})
    assert _version(own_funds) != before
    _set_prices(own_funds, {"2026-12-30": 100, "2026-12-31": 200})
    assert _version(own_funds) == before  # Positivkontrolle: zurueck -> gleich


def test_swapping_values_between_rows_changes_the_input_version(own_funds):
    """Gegenprobe Zeilentausch: dieselben Werte, andere Tage (Summe gleich)."""
    _set_prices(own_funds, {"2026-12-30": 100, "2026-12-31": 200})
    before = _version(own_funds)
    _set_prices(own_funds, {"2026-12-30": 200, "2026-12-31": 100})
    assert _version(own_funds) != before


def test_correction_with_identical_timestamp_changes_the_input_version(own_funds):
    """Gegenprobe: Korrektur von Wert, Quelle oder Waehrung ohne neuen Abruf."""
    before = _version(own_funds)
    rows = {r[2]: r for r in _rows(own_funds)}
    fetched = rows["2026-12-31"][6]
    raw = base._raw(own_funds["SF"])
    try:
        for column, value in (("price_rappen", rows["2026-12-31"][3] + 1), ("source", "nav_import_korr"),
                              ("currency", "EUR")):
            raw.execute(f"UPDATE price_history SET {column} = ? WHERE id = ?", (value, rows["2026-12-31"][0]))
            raw.commit()
            assert raw.execute("SELECT fetched_at FROM price_history WHERE id = ?",
                               (rows["2026-12-31"][0],)).fetchone()[0] == fetched
            assert _version(own_funds) != before, column
            raw.execute(f"UPDATE price_history SET {column} = ? WHERE id = ?",
                        (rows["2026-12-31"][{"price_rappen": 3, "source": 5, "currency": 4}[column]],
                         rows["2026-12-31"][0]))
            raw.commit()
            assert _version(own_funds) == before, column
    finally:
        raw.close()


def test_second_source_on_the_same_day_and_timestamp_is_part_of_the_input_version(own_funds):
    """Gleicher Tag, gleicher Abruf, zweite Quelle: eindeutiger Schluessel
    (Produkt, Datum, Quelle, Kennung); Aenderung an nur dieser Zeile zaehlt."""
    row = {r[2]: r for r in _rows(own_funds)}["2026-12-31"]
    raw = base._raw(own_funds["SF"])
    try:
        raw.execute("INSERT INTO price_history (id, product_id, price_date, price_rappen, currency, source, fetched_at) "
                    "VALUES ('ph-h398-second', ?, ?, ?, 'CHF', 'yfinance', ?)", (OWN, row[2], row[3], row[6]))
        raw.commit()
        before = _version(own_funds)
        raw.execute("UPDATE price_history SET price_rappen = price_rappen + 1 WHERE id = 'ph-h398-second'")
        raw.commit()
        assert _version(own_funds) != before
    finally:
        raw.close()


def test_unchanged_rows_in_another_insert_order_give_the_same_input_version(own_funds):
    """Gegenprobe: dieselben Zeilen (gleiche Kennungen), umgekehrt eingefuegt."""
    before = _version(own_funds)
    rows = _rows(own_funds)
    raw = base._raw(own_funds["SF"])
    try:
        raw.execute("DELETE FROM price_history WHERE product_id = ?", (OWN,))
        for row in reversed(rows):
            raw.execute("INSERT INTO price_history (id, product_id, price_date, price_rappen, currency, source, "
                        "fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?)", row)
        raw.commit()
    finally:
        raw.close()
    assert _rows(own_funds) == rows
    assert _version(own_funds) == before


def test_input_version_does_not_depend_on_the_database_read_order(own_funds):
    """Die Reihenfolge der DB ist nicht Teil des Pruefwerts: SQLite liefert mit
    ``reverse_unordered_selects`` jede Abfrage ohne ORDER BY umgekehrt; der
    Pruefwert bleibt bitgleich (Ordnung in Python, nicht per DB-Kollation).
    Mit Gleichstand: zwei Quellen am selben Tag mit identischem Abruf."""
    row = {r[2]: r for r in _rows(own_funds)}["2026-12-31"]
    raw = base._raw(own_funds["SF"])
    try:
        raw.execute("INSERT INTO price_history (id, product_id, price_date, price_rappen, currency, source, fetched_at) "
                    "VALUES ('ph-h398-tie', ?, ?, ?, 'CHF', 'a-quelle', ?)", (OWN, row[2], row[3] + 3, row[6]))
        raw.commit()
    finally:
        raw.close()
    before = _version(own_funds)
    bind = own_funds["SF"].kw["bind"]

    def reverse(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA reverse_unordered_selects = ON")

    bind.dispose()
    event.listen(bind, "connect", reverse)
    try:
        with bind.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA reverse_unordered_selects").scalar() == 1
        assert _version(own_funds) == before
    finally:
        event.remove(bind, "connect", reverse)
        bind.dispose()


def test_price_rows_use_the_shared_column_rule(own_funds):
    """Keine zweite Spaltenregel: die Kurszeilen tragen genau die Spalten der
    gemeinsamen Projektion, je Produkt Anzahl und Zeilen-Hash."""
    from models.snapshots import freshness_projects_column

    with own_funds["SF"]() as s:
        part = sri.system_review_input_components(s, s.get(Mandate, own_funds["mandate_id"]))["price_history"]
    table = Base.metadata.tables["price_history"]
    volatile = sri.SYSTEM_REVIEW_EXTRA_SOURCES["price_history"].volatile
    assert part[0] == [c.key for c in table.columns if freshness_projects_column(c, volatile)]
    assert {"price_date", "price_rappen", "currency", "source", "fetched_at", "product_id"} <= set(part[0])
    per_product = {entry[0][1]: entry for entry in part[1]}
    assert per_product[OWN][1] == ["n", str(len(DAYS))]


def _general_rule(value):
    """Orakel: die Kanonisierung ohne Schnellwege, exakt (eigene Rechnung)."""
    from datetime import date, datetime, time
    from decimal import MAX_PREC, Context, Decimal

    if value is None:
        return None
    if isinstance(value, bool):
        return ["n", str(int(value))]
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
        if not number.is_finite():
            return ["x", str(number)]
        return ["n", format(number.normalize(Context(prec=MAX_PREC)), "f")]
    if isinstance(value, (datetime, date, time)):
        return ["t", value.isoformat()]
    if isinstance(value, str):
        return ["s", str(value)]
    raise AssertionError(f"Orakel kennt {type(value)!r} nicht")


def test_canonical_fast_paths_match_the_general_rule():
    """Schnellwege fuer int/str (lange Kursreihen) aendern die Kanonisierung
    nicht: 0, None und "" bleiben unterscheidbar, 1 == 1.0, Ganzzahlen wie
    ueber Decimal. A1205e A3: bool ist eine Unterklasse von int und darf den
    Schnellweg nie nehmen (True -> ["n", "1"], nie "True")."""
    from decimal import Decimal
    from enum import IntEnum

    class Level(IntEnum):
        HIGH = 3

    class Text(str):
        pass

    c = sri._canonical
    assert len({repr(c(0)), repr(c(None)), repr(c(""))}) == 3
    assert c(1) == c(1.0) == c(Decimal("1.00")) == ["n", "1"]
    assert c(True) == ["n", "1"] and c(False) == ["n", "0"]
    for value in (True, False, Decimal("1.00"), 1.0, None, "é", 0, -7, 100, -100, 10 ** 25, 2 ** 63 + 1,
                  10 ** 28 + 1, -(10 ** 30) - 1, Level.HIGH, Text("x"), float("inf"), Decimal("NaN")):
        assert c(value) == _general_rule(value), value
    assert c("100") == ["s", "100"] != c(100)


def test_general_rule_is_exact_beyond_28_digits():
    """A1205e A4: die allgemeine Regel rundete ueber ``Decimal.normalize()``
    im Standardkontext auf 28 Stellen (10**28 + 1 == 10**28). Jetzt exakt, auch
    fuer Decimal und Unterklassen von int (allgemeiner Weg)."""
    from decimal import Decimal

    class Big(int):
        pass

    c = sri._canonical
    for n in (10 ** 30, 10 ** 30 + 1, 10 ** 28 + 1, -(10 ** 40) + 7):
        assert c(Decimal(n)) == c(Big(n)) == c(n) == ["n", str(n)], n
    assert c(Decimal(10 ** 28 + 1)) != c(Decimal(10 ** 28))
    assert c(Decimal("1.0000000000000000000000000000001")) == ["n", "1.0000000000000000000000000000001"]
    assert c(Decimal("-12345678901234567890123456789.500")) == ["n", "-12345678901234567890123456789.5"]
