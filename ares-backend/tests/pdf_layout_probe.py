"""pk69e (A1182b P2-3/P2-5): Layout-Waechter auf Flowable-Ebene fuer alle Kunden-PDFs.

Waehrend eines Renderns zeichnet die Sonde auf, welches Flowable auf welcher
Seite landet (``Frame.add``) und welche Tabelle die Seite wechselt
(``Frame.split``). Daraus zwei allgemeine Regeln:

* keine Seite endet mit einer Ueberschrift (``is_heading``: Titelstil oder
  ``keepWithNext``) -- Vertrag S. 1, Risikoprofil S. 2, Contract-Signoff S. 4
  «PORTFOLIOAUSRICHTUNG» standen vorher allein am Seitenende;
* eine Tabelle mit hoechstens ``SMALL_TABLE_MAX_ROWS`` Datenzeilen wird nie
  geteilt (Depot-Check «Vermögensverwaltungskosten heute und vorgeschlagen»
  stand 1/1 auf zwei Seiten).

Die Sonde liest nur; sie aendert kein Flowable und keinen Seitenfluss.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field

from reportlab.platypus import Spacer, Table
from reportlab.platypus.doctemplate import BaseDocTemplate
from reportlab.platypus.frames import Frame

from services.pdf.components.unterschrift import is_heading

#: Tabellen bis zu so vielen Datenzeilen (ohne Kopfzeile) werden nie geteilt.
SMALL_TABLE_MAX_ROWS = 3


def _text(flowable) -> str:
    getter = getattr(flowable, "getPlainText", None)
    try:
        return " ".join((getter() if getter else type(flowable).__name__).split())[:80]
    except Exception:  # noqa: BLE001 - nur Beschriftung der Meldung
        return type(flowable).__name__


@dataclass
class _Build:
    title: str
    placed: list = field(default_factory=list)  # (Seite, Flowable)
    split_small_tables: list = field(default_factory=list)  # (Seite, Zeilen, Text)


@dataclass
class LayoutProbe:
    builds: list = field(default_factory=list)

    def page_end_headings(self) -> list[str]:
        found = []
        for build in self.builds:
            last: dict[int, object] = {}
            for page, flowable in build.placed:
                if isinstance(flowable, Spacer) or getattr(flowable, "height", 1) == 0:
                    continue
                last[page] = flowable
            for page, flowable in sorted(last.items()):
                if is_heading(flowable):
                    found.append(f"{build.title} S. {page}: endet mit der Ueberschrift «{_text(flowable)}»")
        return found

    def split_small_tables(self) -> list[str]:
        return [f"{build.title} S. {page}: Tabelle mit {rows} Datenzeile(n) geteilt: {text}"
                for build in self.builds for page, rows, text in build.split_small_tables]


def _data_rows(table: Table) -> int:
    return int(getattr(table, "_nrows", 0) or 0) - int(getattr(table, "repeatRows", 0) or 0)


@contextlib.contextmanager
def layout_probe():
    """Zeichnet alle Builds im Block auf (auch verschachtelte, z. B. Mehrfach-Builds)."""
    probe = LayoutProbe()
    stack: list[_Build] = []
    orig_build, orig_add, orig_split = BaseDocTemplate.build, Frame.add, Frame.split

    def build(self, *args, **kwargs):
        stack.append(_Build(str(getattr(self, "title", "") or type(self).__name__)))
        try:
            return orig_build(self, *args, **kwargs)
        finally:
            probe.builds.append(stack.pop())

    def add(self, flowable, canv, trySplit=0):
        placed = orig_add(self, flowable, canv, trySplit=trySplit)
        if placed and stack:
            stack[-1].placed.append((canv.getPageNumber(), flowable))
        return placed

    def split(self, flowable, canv):
        parts = orig_split(self, flowable, canv)
        if stack and isinstance(flowable, Table) and len(parts or ()) > 1 \
                and 0 < _data_rows(flowable) <= SMALL_TABLE_MAX_ROWS:
            row = " | ".join(str(c)[:20] for c in (flowable._cellvalues[-1] if flowable._cellvalues else []))
            stack[-1].split_small_tables.append((canv.getPageNumber(), _data_rows(flowable), row))
        return parts

    BaseDocTemplate.build, Frame.add, Frame.split = build, add, split
    try:
        yield probe
    finally:
        BaseDocTemplate.build, Frame.add, Frame.split = orig_build, orig_add, orig_split
