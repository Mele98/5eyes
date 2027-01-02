"""A1205b B1 / C-H372-03: Pruefwert der Systempruefung ueber ALLE Eingaben.

Die Systempruefung rechnet ohne Schreibsperre (R5 sqlock) und schreibt danach
in einer kurzen Transaktion. Dazwischen darf sich keine Eingabe der Rechnung
geaendert haben -- sonst loest eine veraltete Bewertung einen juengeren Alarm
auf («Unwissen ist keine Entwarnung»). Der Pruefwert ist der Inhalts-Hash
aller Zeilen, die die Rechenphase liest.

Eine Quelle der Wahrheit fuer «relevante Aenderung»: die Tabellen und
Spaltenregeln der Beratungs-Frische (``DEPENDENCY_SOURCES`` in
``models/snapshots.py``, derselbe Katalog, aus dem der Mutations-Hook
``CCX_INPUT_STALE`` ableitet). Jede Tabelle geht mit derselben Projektion ein:
``models.snapshots.freshness_projects_column`` (ohne ``volatile``-Spalten wie
``updated_at`` und die Positionsnotiz, ohne die als nicht beratungsrelevant
markierten Spalten wie Beruf, Notiz oder Benchmark-Gebuehr; A1205c N1). Die Reichweite folgt der Systempruefung statt eines Laufs:
Mandat, Kunde, alle Soll-Allokationen und Laeufe des Mandats sowie die
aktuellen und die referenzierten Referenzdaten (CMA, Policy, Hausmatrix,
Building Blocks).

Warum nicht der Manifest-Hash eines Laufs (``collect_dependency_parts``)?
Er ist an genau einen Lauf und dessen Referenzdaten gebunden. Die
Systempruefung liest aber die AKTUELLE Allokation, das AKTUELLE Risikoprofil
und die AKTUELLE Hausmeinung (``ensure_runtime_reference_data``); eine neue
aktuelle CMA oder ein neues Profil ohne neuen Lauf bliebe dort unsichtbar.
Deshalb derselbe Katalog mit der Reichweite der Systempruefung.

Zusaetzlich liest die Systempruefung Tabellen, die keine Beratungs-
Abhaengigkeit sind (``SYSTEM_REVIEW_EXTRA_SOURCES``, je mit Grund). Der
Waechter ``test_r5_sqlock_a1205b_inputs.py`` schneidet die Lesungen der
ECHTEN Rechenphase mit (ohne Stub) und verlangt: jede gelesene Tabelle steht
im Pruefwert oder begruendet in ``SYSTEM_REVIEW_READ_EXEMPT``. Eine neue
Eingabe (etwa die Gebuehrenvereinbarung aus #1197) wird so automatisch rot.

Reine Lesefunktion: keine Schreibwirkung, keine Sperre (die nimmt der
Aufrufer, ``services/review_engine.py::_lock_system_review_write``).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import MAX_PREC, Context, Decimal
from itertools import chain
from operator import itemgetter
from typing import Any, Callable

from sqlalchemy import Table, or_, select, union
from sqlalchemy.orm import Session

from core.customer_terms import SYSTEM_REVIEW_INPUTS_CHANGED_TEXT, SYSTEM_REVIEW_RETRY_ACTION_TEXT
from core.reason_codes import DomainError, ReasonCode
from database import Base
from models.snapshots import (
    DEPENDENCY_SOURCES,
    SCOPE_ASSESSMENT,
    SCOPE_CLIENT,
    SCOPE_EDGE,
    SCOPE_MANDATE,
    freshness_projects_column,
)
from models.wealth import WealthPosition
# A1205c N3: Stichtag der Pruefung = Zuercher Kalendertag (ein Helfer, derselbe
# wie im Beratungsprotokoll); Re-Export fuer services/review_engine.py.
from services.advisory_log_service import zurich_calendar_day
from schemas.review import ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES

#: Domaene des Pruefwerts (Versionswechsel = neuer Wert, nie still gleich).
INPUT_VERSION_DOMAIN = "ares/system-review-inputs/1"
#: Projektion ausserhalb des Frische-Katalogs: dieselbe Grundregel wie dort.
_EXTRA_VOLATILE = DEPENDENCY_SOURCES["mandates"].volatile


@dataclass(frozen=True)
class ExtraSource:
    """Gelesene Tabelle ausserhalb des Frische-Katalogs, mit Grund.
    ``volatile``: nicht projizierte Spalten (Standard wie im Katalog)."""

    reason: str
    volatile: frozenset[str] = _EXTRA_VOLATILE


#: Tabellen, die die Systempruefung liest, die aber keine Beratungs-
#: Abhaengigkeit (``DEPENDENCY_SOURCES``) sind.
SYSTEM_REVIEW_EXTRA_SOURCES: dict[str, ExtraSource] = {
    "advisory_log": ExtraSource(
        "Review-Anker (Jahresreview-Abschluss) bestimmt die Faelligkeit; nur die Anker-Eintragsarten."),
    "recommendation_runs": ExtraSource("Aktueller Lauf: Produktmenge der Preisqualitaet, Live-Rebalancing."),
    "recommendation_positions": ExtraSource("Produkte und Referenzkurse der Laeufe des Mandats."),
    "optimizer_runs": ExtraSource("Validierungsanker der Zielkennzahl (goal_metric_contract)."),
    "products": ExtraSource("Produktstamm der Laeufe (Preisqualitaet, Live-Bewertung)."),
    "price_history": ExtraSource(
        "Kurse/NAV der Laufprodukte; jede Zeile mit allen projizierten Spalten, je Produkt "
        "geordnet gehasht (C-H398-01)."),
    "fx_rates": ExtraSource("Wirksame Wechselkurse der Drift- und Zielbewertung (is_current)."),
    "tenants": ExtraSource(
        "Firmeneinstellungen der Rechnung (Planungsquantil der Lebensdauer, FX-/Bewertungsalter, MWST); "
        "ohne Schluesselmaterial.",
        volatile=_EXTRA_VOLATILE | frozenset({"encrypted_dek", "dek_version", "dek_rotated_at", "kek_version"}),
    ),
    "mandate_fee_agreements": ExtraSource(
        "#1197 Gebuehrenvereinbarung je Mandat (Kostenbasis der Zielbewertung); wirkt, sobald die "
        "Tabelle im Schema ist."),
}

#: Gelesen, aber bewusst nicht im Inhalts-Pruefwert.
SYSTEM_REVIEW_READ_EXEMPT: dict[str, str] = {
    "review_triggers": (
        "Eigener Vergleich: Generation und Loeschstand je System-Trigger, unter Zeilensperre "
        "(review_engine._lock_system_review_write)."),
}

#: Frische-Quellen, die die Systempruefung nicht liest (der Waechter haelt das fest).
SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES: dict[str, str] = {
    "product_evidence_items": (
        "Produktnachweise bindet nur die Versiegelung eines Beratungsentscheids; die "
        "Systempruefung liest sie nicht."),
}


def _table(name: str) -> Table | None:
    return Base.metadata.tables.get(name)


class _Scope:
    """Reichweite der Systempruefung eines Mandats (Core-Unterabfragen)."""

    def __init__(self, mandate: Any) -> None:
        self.mandate_id = str(mandate.id)
        self.client_id = str(mandate.client_id)
        self.tenant_id = getattr(mandate, "tenant_id", None)

    def _t(self, name: str) -> Table:
        return Base.metadata.tables[name]

    def runs(self):
        runs = self._t("recommendation_runs")
        return select(runs.c.id).where(runs.c.mandate_id == self.mandate_id)

    def assessments(self):
        ra = self._t("risk_assessments")
        return select(ra.c.id).where(ra.c.mandate_id == self.mandate_id)

    def _referenced(self, ta_column: str, run_column: str, reference: str):
        ta, runs, ref = self._t("target_allocations"), self._t("recommendation_runs"), self._t(reference)
        return union(
            select(ta.c[ta_column]).where(ta.c.mandate_id == self.mandate_id),
            select(runs.c[run_column]).where(runs.c.mandate_id == self.mandate_id),
            select(ref.c.id).where(ref.c.is_current == 1),
        )

    def policy_ids(self):
        return self._referenced("policy_id", "policy_id", "optimizer_policies")

    def cma_ids(self):
        return self._referenced("capital_market_assumptions_id", "capital_market_assumptions_id",
                                "capital_market_assumptions")

    def cma_policy_ids(self):
        runs = self._t("recommendation_runs")
        return select(runs.c.cma_policy_row_id).where(runs.c.mandate_id == self.mandate_id)

    def product_ids(self):
        pos, holdings = self._t("recommendation_positions"), self._t("recommendation_holdings")
        return union(
            select(pos.c.product_id).where(pos.c.run_id.in_(self.runs())),
            select(holdings.c.product_id).where(holdings.c.run_id.in_(self.runs())),
        )


# Reichweite der Kanten-Quellen (SCOPE_EDGE) fuer die Systempruefung.
_EDGE_SCOPES: dict[str, Callable[[Table, _Scope], Any]] = {
    "capital_market_assumptions": lambda t, sc: t.c.id.in_(sc.cma_ids()),
    "optimizer_policies": lambda t, sc: t.c.id.in_(sc.policy_ids()),
    "building_blocks": lambda t, sc: t.c.policy_id.in_(sc.policy_ids()),
    "house_matrix": lambda t, sc: t.c.policy_id.in_(sc.policy_ids()),
    "cma_policies": lambda t, sc: t.c.id.in_(sc.cma_policy_ids()),
    "cma_policy_components": lambda t, sc: t.c.policy_row_id.in_(sc.cma_policy_ids()),
    "cma_policy_approvals": lambda t, sc: t.c.policy_row_id.in_(sc.cma_policy_ids()),
    "recommendation_holdings": lambda t, sc: t.c.run_id.in_(sc.runs()),
}

_EXTRA_SCOPES: dict[str, Callable[[Table, _Scope], Any]] = {
    "advisory_log": lambda t, sc: (t.c.mandate_id == sc.mandate_id)
    & t.c.entry_type.in_(sorted(ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES)),
    "recommendation_runs": lambda t, sc: t.c.mandate_id == sc.mandate_id,
    "recommendation_positions": lambda t, sc: t.c.run_id.in_(sc.runs()),
    "optimizer_runs": lambda t, sc: t.c.mandate_id == sc.mandate_id,
    "products": lambda t, sc: t.c.id.in_(sc.product_ids()),
    "fx_rates": lambda t, sc: or_(t.c.is_current == 1, t.c.valid_until.is_(None)),
    "mandate_fee_agreements": lambda t, sc: t.c.mandate_id == sc.mandate_id,
    "tenants": lambda t, sc: t.c.id == sc.tenant_id,
}


def _dependency_where(name: str, table: Table, scope: _Scope):
    source = DEPENDENCY_SOURCES[name]
    key = table.c[source.key]
    if source.scope == SCOPE_MANDATE:
        return key == scope.mandate_id
    if source.scope == SCOPE_CLIENT:
        return key == scope.client_id
    if source.scope == SCOPE_ASSESSMENT:
        return key.in_(scope.assessments())
    if source.scope == SCOPE_EDGE:
        return _EDGE_SCOPES[name](table, scope)
    raise ValueError(f"Unbekannte Reichweite {source.scope!r} fuer {name}")


#: A1205e A4: Kontext ohne Rundung (volle Genauigkeit): ``normalize`` im
#: Standardkontext rundet auf 28 Stellen (10**28 + 1 -> 10**28). Exponentgrenzen
#: wie im Standardkontext (ausserhalb: Fehler, nie still gerundet).
_EXACT = Context(prec=MAX_PREC)


def _canonical(value: Any) -> Any:
    """Typgerecht und eindeutig: 0, None und "" unterscheidbar; 1 == 1.0.
    Zahlen exakt (A1205e A4): keine Rundung auf die Kontextgenauigkeit."""
    if value is None:
        return None
    # Schnellwege (C-H398-01, lange Kursreihen): exakt dieselbe Ausgabe wie
    # die allgemeine Regel unten, weil diese ohne Rundung normalisiert:
    # ``format(Decimal(n).normalize(_EXACT), "f") == str(n)`` fuer jede
    # Ganzzahl. ``type(...) is``, nicht ``isinstance``: bool (Unterklasse von
    # int) und Unterklassen von str/int laufen in die allgemeine Regel.
    kind = type(value)
    if kind is str:
        return ["s", value]
    if kind is int:
        return ["n", str(value)]
    if isinstance(value, bool):
        return ["n", str(int(value))]
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
        if not number.is_finite():
            return ["x", str(number)]
        return ["n", format(number.normalize(_EXACT), "f")]
    if isinstance(value, (datetime, date, time)):
        return ["t", value.isoformat()]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ["b", bytes(value).hex()]
    if isinstance(value, (dict, list, tuple)):
        return ["j", json.dumps(value, sort_keys=True, default=str, ensure_ascii=True)]
    return ["s", str(value)]


#: Ein Kodierer fuer alle Zeilen (wie ``json.dumps(..., ensure_ascii=True,
#: separators=(",", ":"))``, ohne je Zeile einen neuen zu bauen).
_encoded = json.JSONEncoder(ensure_ascii=True, separators=(",", ":")).encode


def _projection(table: Table, volatile: frozenset[str],
                key: tuple[str, ...] = ()) -> tuple[list, list[str], list[int]]:
    """Spalten der gemeinsamen Projektion, ihre Namen und die Ordnungsspalten.

    A1205c N1: dieselbe Spaltenregel wie die Frische (eine Funktion, keine
    zweite Liste). C-H398-01: geordnet wird in Python ueber die kanonischen
    Schluesselwerte (``key``, sonst Primaerschluessel, sonst ganze Zeile), nie
    ueber die Sortierfolge bzw. Kollation der DB. Der letzte Schluessel ist
    eindeutig (Primaerschluessel), auch bei gleichen Zeitstempeln."""
    columns = [column for column in table.columns if freshness_projects_column(column, volatile)]
    names = [column.key for column in columns]
    order = list(key) or [column.key for column in table.primary_key.columns]
    if order and not set(order) <= set(names):
        raise ValueError(f"Ordnungsschluessel {order} fuer {table.name} nicht in der Projektion")
    index = [names.index(name) for name in order] or list(range(len(names)))
    return columns, names, index


def _sort_key(index: list[int]) -> Callable[[list], list]:
    def sort_key(row: list) -> list:
        # Kanonische Werte sind None oder [Art, Text]: Vergleich nach Codepunkten, total.
        return [(0,) if row[i] is None else (1, *row[i]) for i in index]
    return sort_key


def _projected_rows(db: Session, table: Table, where: Any, volatile: frozenset[str],
                    key: tuple[str, ...] = ()) -> tuple[list[str], list[list]]:
    """Typisierte Zeilen in der gemeinsamen Projektion, deterministisch geordnet."""
    columns, names, index = _projection(table, volatile, key)
    rows = [[_canonical(v) for v in row] for row in db.execute(select(*columns).where(where))]
    rows.sort(key=_sort_key(index))
    return names, rows


def _rows_digest(db: Session, table: Table, where: Any, volatile: frozenset[str]) -> list:
    names, rows = _projected_rows(db, table, where, volatile)
    return [names, rows]


#: C-H398-01: Ordnung der Kurszeilen; ``id`` (Primaerschluessel) ist der
#: eindeutige letzte Schluessel neben (Produkt, Datum, Quelle).
_PRICE_ROW_ORDER = ("product_id", "price_date", "source", "id")

_escape = json.encoder.encode_basestring_ascii
#: Spaltenart -> (Vorlage, Umwandlung): dieselbe Ausgabe wie
#: ``_encoded(_canonical(v))`` fuer reine Texte bzw. Ganzzahlen (A1205e A1).
_PLAIN_COLUMN = {str: ('["s",%s]', _escape), int: ('["n","%s"]', str)}


def _canonical_json(value: Any) -> str:
    """``_encoded(_canonical(value))`` als Text (allgemeine Regel je Wert)."""
    return _encoded(_canonical(value))


def _ordered_price_lines(raw: list, index: list[int]) -> bytes:
    """Kurszeilen EINES Produkts in der kanonischen Ordnung: je Zeile
    ``_encoded([_canonical(v) for v in row])`` und ein Zeilenumbruch.

    Schnellweg (A1205e A1, lange Kursreihen): spaltenweise statt je Wert. Eine
    Spalte nur aus reinen Texten (``type is str``) bzw. reinen Ganzzahlen
    (``type is int``, nie bool) wird mit derselben Maskierung wie der Kodierer
    (``ensure_ascii``) geschrieben; jede andere Spalte Wert fuer Wert ueber die
    allgemeine Regel. Tragen alle Ordnungsspalten reine Texte, ist die
    kanonische Ordnung ``(1, "s", Text)`` die der Texte selbst; sonst wird
    ueber die kanonischen Werte geordnet. Beide Wege ergeben dieselben Bytes."""
    columns = list(zip(*raw))
    kinds = [set(map(type, column)) for column in columns]
    if all(kinds[i] == {str} for i in index):
        pieces, cells = [], []
        for column, kind in zip(columns, kinds):
            plain = _PLAIN_COLUMN.get(next(iter(kind))) if len(kind) == 1 else None
            template, convert = plain or ("%s", _canonical_json)
            pieces.append(template)
            cells.append(map(convert, column))
        lines = map(("[" + ",".join(pieces) + "]").__mod__, zip(*cells))
        keyed = sorted(zip(*(columns[i] for i in index), range(len(raw)), lines))
        text = "\n".join(map(itemgetter(-1), keyed))
    else:
        rows = [[_canonical(v) for v in row] for row in raw]
        rows.sort(key=_sort_key(index))
        text = "\n".join(map(_encoded, rows))
    return (text + "\n").encode("ascii")


def _price_history_digest(db: Session, table: Table, scope: _Scope) -> list:
    """C-H398-01 (Codex H-398): ALLE Kurszeilen der Laufprodukte, typisiert und
    mit allen Spalten der gemeinsamen Projektion (Datum, Quelle, Wert,
    Waehrung, Abruf, Kennung). Die Live-Bewertung liest den einzelnen
    juengsten Kurs; ein Aggregat (Anzahl, Spanne, Summe, letzter Abruf) liess
    gegenlaeufige Korrekturen wie 100/200 -> 101/199 unsichtbar.

    A1205e A1: je Produkt abgefragt, in Python geordnet und gehasht (SHA-256,
    eine Zeile je Eintrag). Im Speicher liegen nur die Zeilen EINES Produkts,
    nie die ganze Kursgeschichte. Ergebnis bitgleich zur frueheren Fassung
    (alle Zeilen geladen und gemeinsam geordnet): die Ordnung beginnt mit der
    Produktkennung, die Produkte werden nach demselben kanonischen Schluessel
    gereiht; ein Produkt ohne Kurszeile fehlt wie zuvor."""
    volatile = SYSTEM_REVIEW_EXTRA_SOURCES["price_history"].volatile
    columns, names, index = _projection(table, volatile, _PRICE_ROW_ORDER)
    product = names.index("product_id")
    header = hashlib.sha256(_encoded(names).encode("ascii") + b"\n")
    product_ids = [pid for pid in dict.fromkeys(db.execute(scope.product_ids()).scalars()) if pid is not None]
    out: list[list] = []
    for pid in product_ids:
        raw = db.execute(select(*columns).where(table.c.product_id == pid)).all()
        if not raw:
            continue
        if len(set(map(itemgetter(product), raw))) != 1:  # fail-closed (Kollation der DB)
            raise ValueError(f"Kurszeilen von {pid!r} tragen verschiedene Produktkennungen")
        first = _canonical(raw[0][product])
        digest = header.copy()
        digest.update(_ordered_price_lines(raw, index))
        out.append([first, _canonical(len(raw)), digest.hexdigest()])
    out.sort(key=lambda entry: (1, *entry[0]))
    for previous, entry in zip(out, out[1:]):
        if previous[0] == entry[0]:  # fail-closed: nie zwei Teilhashes fuer dieselbe Kennung
            raise ValueError(f"Produktkennung {entry[0][1]!r} doppelt in der Reichweite der Kurse")
    return [names, out]


def system_review_input_tables() -> dict[str, str]:
    """Tabellen im Pruefwert und ihre Herkunft (Frische-Katalog oder Zusatz)."""
    tables = {name: "dependency" for name in DEPENDENCY_SOURCES
              if name not in SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES}
    tables.update({name: "extra" for name in SYSTEM_REVIEW_EXTRA_SOURCES})
    return tables


def active_wealth_positions(db: Session, client_id: str) -> list:
    """Aktive, nicht geloeschte Vermoegenspositionen des Kunden (ORM-Objekte).

    Eingabe der Drift-Bewertung der Systempruefung; liegt hier, damit alle
    Lesungen der Pruefung an einer Stelle stehen (dieselbe Abfrage wie zuvor
    in ``review_engine._build_current_drift_buckets``)."""
    return db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
    ).all()


class SystemReviewInputsChanged(DomainError):
    """C-H372-03 (Codex H-372): Zwischen Berechnung und Schreibphase hat sich
    eine Eingabe der Rechnung (Pruefwert dieses Moduls),
    der Stichtag oder die Generation eines System-Triggers geaendert --
    einschliesslich der ersten Anlage durch einen anderen Vorgang. Die
    Pruefung ist veraltet: nichts wird geschrieben oder aufgeloest; der
    Aufrufer verwirft sie und fordert eine neue an.

    A1205b B6: ein typisierter 409 mit Kundentext und Aktion (kein 500), auch
    wenn ein direkter Aufrufer (Allokation, Empfehlungslauf) ihn nicht faengt."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(
            reason_code=ReasonCode.SYSTEM_REVIEW_INPUTS_CHANGED, message=SYSTEM_REVIEW_INPUTS_CHANGED_TEXT,
            http_status=409,
            extra={"retry_action_label": SYSTEM_REVIEW_RETRY_ACTION_TEXT},
        )
        self.internal_detail = detail


def system_review_input_components(db: Session, mandate: Any) -> dict[str, list]:
    """Inhalt je Tabelle (kanonisch), Grundlage des Pruefwerts."""
    scope = _Scope(mandate)
    out: dict[str, list] = {}
    for name in sorted(DEPENDENCY_SOURCES):
        if name in SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES:
            continue
        table = _table(name)
        if table is None:
            raise ValueError(f"Frische-Quelle {name} fehlt im Schema")
        out[name] = _rows_digest(db, table, _dependency_where(name, table, scope),
                                 DEPENDENCY_SOURCES[name].volatile)
    for name in sorted(SYSTEM_REVIEW_EXTRA_SOURCES):
        table = _table(name)
        if table is None:
            out[name] = ["absent"]  # Tabelle gibt es in diesem Schema (noch) nicht
        elif name == "price_history":
            out[name] = _price_history_digest(db, table, scope)
        else:
            out[name] = _rows_digest(db, table, _EXTRA_SCOPES[name](table, scope),
                                     SYSTEM_REVIEW_EXTRA_SOURCES[name].volatile)
    return out


def system_review_input_version(db: Session, mandate: Any) -> str:
    """Pruefwert (SHA-256) ueber alle Eingaben der Systempruefung."""
    body = json.dumps([INPUT_VERSION_DOMAIN, system_review_input_components(db, mandate)],
                      sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("ascii")).hexdigest()


__all__ = [
    "INPUT_VERSION_DOMAIN",
    "SYSTEM_REVIEW_EXTRA_SOURCES",
    "SYSTEM_REVIEW_READ_EXEMPT",
    "SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES",
    "SystemReviewInputsChanged",
    "active_wealth_positions",
    "system_review_input_components",
    "system_review_input_tables",
    "system_review_input_version",
    "zurich_calendar_day",
]
