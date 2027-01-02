"""Sprint U-P16: Stress-Replay-Tabelle für Depot-Check-PDF.

Pro Szenario: Label | Zeitraum | Cumul-Return | Max-Drawdown | Recovery.
"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle
from reportlab.platypus.flowables import Flowable

from services.pdf.components.header import _esc
from core.customer_terms import HYPO_NOTE_CONTINUED, STRESS_RECOVERY_SHORT_LABEL, stress_recovery_text
from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct
from core.presentation_rounding import sign_tone  # A1201c-03, H-389 (eine Farbregel)
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_TABLE,
    FONT_SIZE_TABLE_HEADER,
    PAGE_SIZE,
)


LOSS_COLOR_HEX = "#7f1d1d"
COLOR_TEXT_HEX = "#111827"  # = styles.COLOR_TEXT


GAIN_COLOR_HEX = "#166534"


def _loss_color(text, otherwise: str, *, positive: str | None = None) -> str:
    """A1201c-03 / H-389: Farbe nach ``sign_tone`` des angezeigten Textes --
    rot nur negativ, gruen (``positive``, falls gesetzt) nur positiv,
    0.0 % und auf 0.0 % gerundete Werte neutral (``otherwise``)."""
    tone = sign_tone(text)
    if tone == "negative":
        return LOSS_COLOR_HEX
    return positive if (tone == "positive" and positive) else otherwise


def make_stress_table(scenarios: list) -> Table:
    """Returns Table mit Szenario | Zeitraum | Cumul | MaxDD | Recovery."""

    # H-292 BT-15 / D6: die Erholungsdauer ist ein Marktwert des
    # Referenzereignisses, kein Portfoliowert. H-317 (G5): kurzer Kopf, die
    # Definition steht im Hinweis zur Datengrundlage unter der Tabelle.
    rows = [["Szenario", "Zeitraum", "Rendite kumuliert", "Max. Verlust",
             Paragraph(_esc(STRESS_RECOVERY_SHORT_LABEL), _para_header())]]
    for s in scenarios:
        label = str(s.get("label", "—") or "—")
        period = str(s.get("period", "") or "—")
        cumul_bps = int(s.get("cumulative_return_bps", 0) or 0)
        max_dd_bps = int(s.get("max_drawdown_bps", 0) or 0)

        # A1201c-03: Farbe nach dem ANGEZEIGTEN Text (wie backtest_metrics):
        # rot nur, wenn der Wert negativ angezeigt wird; 0.0 % nie rot.
        cumul_text = format_bps_signed_pct(cumul_bps, decimals=1)
        loss_text = format_bps_loss_pct(max_dd_bps, decimals=1)
        cumul_color = _loss_color(cumul_text, COLOR_TEXT_HEX, positive=GAIN_COLOR_HEX)
        loss_color = _loss_color(loss_text, COLOR_TEXT_HEX)
        # H-294 (D6): nie «0 Mt.» -- «nicht anwendbar» / «bis Stichtag nicht erholt».
        recovery_text = stress_recovery_text(s)

        rows.append([
            Paragraph(f'<font name="{FONT_BOLD}">{_esc(label)}</font>', _para_compact()),
            Paragraph(f'<font color="#475569" size="9.5">{_esc(period)}</font>', _para_compact()),
            Paragraph(
                f'<para align="right"><font color="{cumul_color}"><b>{cumul_text}</b></font></para>',
                _para_compact(),
            ),
            Paragraph(
                f'<para align="right"><font color="{loss_color}"><b>{loss_text}</b></font></para>',
                _para_compact(),
            ),
            Paragraph(
                f'<para align="right"><font color="#475569">{recovery_text}</font></para>',
                _para_compact(),
            ),
        ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[
            table_width * 0.32,
            table_width * 0.30,
            table_width * 0.13,
            table_width * 0.13,
            table_width * 0.12,
        ],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _para_header():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "StressHeader",
        fontName=FONT_BOLD,
        fontSize=FONT_SIZE_TABLE_HEADER,
        leading=FONT_SIZE_TABLE_HEADER + 2,
        textColor=COLOR_TEXT_LIGHT,
        spaceAfter=0,
    )


def _para_compact():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "StressCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )


# --- H-314 W4-1: hypothetische Szenarien und Franken-Ereignisse ----------------
#
# Keine eigene Rechnung: Zellen (``betrag_text``/``prozent_text``,
# ``rendite_text``/``max_verlust_text``) und alle Saetze kommen fertig aus dem
# Depot-Check bzw. Stress-Replay. Ergebnis zuerst, Hinweise danach.

NO_VALUE = "—"
SIDE_LABELS = (("ist", "Heutiges Depot"), ("soll", "Vorschlag"))


def _style(name: str, *, bold: bool = False, size: float = FONT_SIZE_TABLE, color: str = "#111827",
           align: int = 0) -> ParagraphStyle:
    return ParagraphStyle(name, fontName=FONT_BOLD if bold else FONT_DEFAULT, fontSize=size,
                          leading=size + 2.5, textColor=color, alignment=align, spaceAfter=0)


def _cell(text: str, *, bold=False, color="#111827", align=0, size=FONT_SIZE_TABLE):
    return Paragraph(_esc(str(text)).replace(" %", "&nbsp;%"), _style("HypoCell", bold=bold, size=size,
                                                                       color=color, align=align))


def _head(text: str, align=0):
    return Paragraph(_esc(text), _style("HypoHead", bold=True, size=FONT_SIZE_TABLE_HEADER,
                                         color="#64748b", align=align))


def _table_style() -> TableStyle:
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ])


def visible_sides(block: dict) -> list[tuple[str, str]]:
    """Spalten der Tabelle: das heutige Depot nur, wenn es ein IST gibt bzw.
    sein Grund nicht «keine Strategie» ist; der Vorschlag immer."""
    return [(key, label) for key, label in SIDE_LABELS if key == "soll" or block.get("ist") is not None
            or block.get("ist_reason_code") not in (None, "STRESS_SOLL_NOT_AVAILABLE")]


def make_hypothetical_table(block: dict, width: float, sides=None) -> Table:
    """Szenario | je Seite: Wertänderung CHF, in % des Depots."""
    sides = sides or visible_sides(block)
    rows = [[_head("Szenario")] + [h for _key, label in sides
                                   for h in (_head(f"{label} ({block['referenzwaehrung']})", 2),
                                             _head("in %", 2))]]
    for row in block.get("zeilen") or []:
        line = [_cell(row["label"], bold=True)]
        for key, _label in sides:
            cell = row[key]
            shown = cell.get("status") == "berechnet"
            # A1201c-03: je Zelle nach dem angezeigten Text (rot nur bei «-»).
            for text, bold in ((cell["betrag_text"], False), (cell["prozent_text"], shown)):
                color = _loss_color(text, "#475569") if shown else "#475569"
                line.append(_cell(text if shown else NO_VALUE, color=color, align=2, bold=bold))
        rows.append(line)
    first = 0.34 if len(sides) == 2 else 0.5
    rest = (1 - first) / (2 * len(sides))
    widths = [width * first] + [width * rest * (1.25 if i % 2 == 0 else 0.75) for i in range(2 * len(sides))]
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(_table_style())
    return table


def make_chf_event_table(bundles: list[tuple[str, dict | None]], width: float) -> Table | None:
    """Ereignis | Zeitraum | je Seite: Rendite, max. Verlust (nur ausgewiesene)."""
    sides = [(label, b) for label, b in bundles if b is not None]
    if not sides:
        return None
    ids = []
    for _label, bundle in sides:
        for entry in list(bundle.get("scenarios") or []) + list(bundle.get("unavailable_scenarios") or []):
            if entry["id"] not in [i for i, _l, _p in ids]:
                ids.append((entry["id"], entry["label"], entry["period"]))
    if not ids:
        return None
    rows = [[_head("Ereignis"), _head("Zeitraum")] + [h for label, _b in sides
                                                     for h in (_head(f"{label}: Rendite", 2), _head("Max. Verlust", 2))]]
    for sid, label, period in sorted(ids):
        line = [_cell(label, bold=True), _cell(period, color="#475569", size=FONT_SIZE_TABLE - 0.5)]
        for _side, bundle in sides:
            found = next((s for s in bundle.get("scenarios") or [] if s["id"] == sid), None)
            if found is None:
                line += [_cell(NO_VALUE, color="#475569", align=2), _cell(NO_VALUE, color="#475569", align=2)]
                continue
            line.append(_cell(found["rendite_text"], bold=True, align=2,
                              color=_loss_color(found["rendite_text"], COLOR_TEXT_HEX, positive=GAIN_COLOR_HEX)))
            line.append(_cell(found["max_verlust_text"], align=2, color=_loss_color(found["max_verlust_text"], COLOR_TEXT_HEX)))
        rows.append(line)
    n = len(sides)
    first, second = (0.24, 0.20) if n == 2 else (0.30, 0.30)
    widths = [width * first, width * second] + [width * ((1 - first - second) / (2 * n))] * (2 * n)
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(_table_style())
    return table


def note_paragraphs(sections: list[tuple[str, list[str]]], *, size: float = 9, leading: float = 10.6,
                    font=FONT_DEFAULT, bold=FONT_BOLD) -> list:
    """Gegliederte Hinweise (H-322 P2): Ueberschrift je Abschnitt (haelt mit dem
    ersten Punkt zusammen), danach ein Stichpunkt je Satz, mindestens 9 pt."""
    heading_style = _style("HypoNoteHead", bold=True, size=size, color="#475569")
    heading_style.leading = leading
    heading_style.spaceBefore = 1.5 * mm
    heading_style.keepWithNext = 1
    bullet = _style("HypoNoteItem", size=size, color="#475569")
    bullet.leading = leading
    bullet.leftIndent = 3.5 * mm
    bullet.bulletIndent = 0.5 * mm
    bullet.bulletFontName = font
    bullet.fontName = font
    out = []
    for heading, items in sections:
        out.append(Paragraph(_esc(heading), heading_style))
        out.extend(Paragraph(_esc(item).replace(" %", "&nbsp;%"), bullet, bulletText="•") for item in items)
    return out


class NoteColumns(Flowable):
    """H-322 (Koordinator 27.12.): gegliederte Hinweise in zwei ausgeglichenen
    Spalten mit eigenem Seitenumbruch. Umbrochen wird nur, wenn der Block
    wirklich nicht mehr passt, und nur an einer Abschnittsgrenze oder mitten im
    Abschnitt mit mindestens zwei Punkten auf jeder Seite; der Rest beginnt
    immer mit einer Ueberschrift (mitten im Abschnitt mit «(Fortsetzung)»,
    auch ueber mehrere Seiten nur einmal). Eine Ueberschrift steht nie allein
    am Spaltenende.

    ``overflow`` (H-332, Koordinator 27.12.): eine Liste; passt der Block nicht
    mehr auf die Seite, bleibt der passende Teil hier und der Rest wird in
    ``overflow`` abgelegt statt auf die naechste Seite zu laufen --
    ``DeferredNotes`` zeigt ihn spaeter (nach dem Kopf des naechsten Kapitels).
    Ohne ``overflow`` laeuft der Rest wie gewohnt auf die naechste Seite."""

    MIN_ITEMS = 2

    def __init__(self, sections: list[tuple[str, list[str]]], *, gap: float = 6 * mm,
                 overflow: list | None = None):
        Flowable.__init__(self)
        self._sections = [(str(h), [str(i) for i in items]) for h, items in sections if items]
        self._gap = gap
        self._overflow = overflow
        self._deferred_split: list | None = None
        paras = iter(note_paragraphs(self._sections))
        self._entries = []  # (Absatz, Ueberschrift?, Abschnitt)
        for index, (_heading, items) in enumerate(self._sections):
            self._entries.append((next(paras), True, index))
            self._entries.extend((next(paras), False, index) for _ in items)
        self._cw = None
        self._h: list[float] = []
        self._cols: list[list[int]] = []

    def _measure(self, aW: float) -> None:
        cw = (aW - self._gap) / 2
        if cw != self._cw:
            self._h = [p.wrap(cw, 1e6)[1] for p, _head, _s in self._entries]
            self._cw = cw

    def _space(self, i: int, column: list[int]) -> float:
        p, head, _s = self._entries[i]
        return p.style.spaceBefore if head and column else 0

    def _pack(self, n: int, height: float):
        """Die ersten ``n`` Eintraege in zwei Spalten der Hoehe ``height``;
        ``None``, wenn sie nicht passen."""
        cols: list[list[int]] = [[]]
        used = 0.0
        i = 0
        while i < n:
            need = self._space(i, cols[-1]) + self._h[i]
            if self._entries[i][1]:  # Ueberschrift mit den ersten Punkten zusammen
                j = i + 1
                while j < n and j <= i + self.MIN_ITEMS and not self._entries[j][1]:
                    need += self._h[j]
                    j += 1
            if used + need > height + 0.01:
                if not cols[-1] or len(cols) == 2:
                    return None
                cols.append([])
                used = 0.0
                continue
            used += self._space(i, cols[-1]) + self._h[i]
            cols[-1].append(i)
            i += 1
        return cols

    def _balanced(self, n: int, cap: float | None = None) -> tuple[float, list[list[int]]]:
        """Kleinste Spaltenhoehe, bei der die Eintraege in zwei Spalten passen
        (auf 0.5 pt genau; passt ``cap``, nie hoeher als ``cap``)."""
        total = sum(self._h[:n]) + sum(p.style.spaceBefore for p, head, _s in self._entries[1:n] if head)
        low, high = max(total / 2, max(self._h[:n], default=0)) - 0.01, total + 0.01
        if cap is not None and self._pack(n, cap) is not None:
            high = min(high, cap)
        while high - low > 0.5:
            mid = (low + high) / 2
            low, high = (low, mid) if self._pack(n, mid) is not None else (mid, high)
        return high, self._pack(n, high)

    def wrap(self, aW, aH):
        self._measure(aW)
        self.width = aW
        self.height, self._cols = self._balanced(len(self._entries), cap=aH)
        return aW, self.height

    def _cut_ok(self, k: int) -> bool:
        _p, head, section = self._entries[k]
        if head:
            return True
        start = next(i for i, e in enumerate(self._entries) if e[2] == section)
        before = k - start - 1
        after = sum(1 for e in self._entries[k:] if e[2] == section)
        return before >= self.MIN_ITEMS and after >= self.MIN_ITEMS

    def _pieces(self, k: int) -> list:
        first, rest = [], []
        seen = 0
        for heading, items in self._sections:
            size = 1 + len(items)
            if seen + size <= k:
                first.append((heading, items))
            elif seen >= k:
                rest.append((heading, items))
            else:
                cut = k - seen - 1
                first.append((heading, items[:cut]))
                rest.append((_continued(heading), items[cut:]))
            seen += size
        return [NoteColumns(first, gap=self._gap), NoteColumns(rest, gap=self._gap)]

    def split(self, aW, aH):
        self._measure(aW)
        if self._pack(len(self._entries), aH) is not None:
            return [self]
        if self._overflow is not None:  # Rest spaeter zeigen, nie ueber den naechsten Kapitelkopf
            if self._deferred_split is None:
                self._deferred_split = self._defer(aH)
            return self._deferred_split
        frame = getattr(self, "_frame", None)
        at_top = bool(getattr(frame, "_atTop", 0))
        for strict in (True, False) if at_top else (True,):
            for k in range(len(self._entries) - 1, 0, -1):
                if (not strict or self._cut_ok(k)) and self._pack(k, aH) is not None:
                    return self._pieces(k)
        return []

    def _defer(self, aH) -> list:
        for k in range(len(self._entries) - 1, 0, -1):
            if self._cut_ok(k) and self._pack(k, aH) is not None:
                first, rest = self._pieces(k)
                self._overflow.append(rest._sections)
                return [first]
        self._overflow.append(self._sections)
        return [Spacer(1, 0)]

    def draw(self):
        for c, column in enumerate(self._cols):
            x = c * (self._cw + self._gap)
            y = self.height
            placed: list[int] = []
            for i in column:
                y -= self._space(i, placed) + self._h[i]
                self._entries[i][0].drawOn(self.canv, x, y)
                placed.append(i)


def _continued(heading: str) -> str:
    """«<Abschnitt> (Fortsetzung)» -- ein schon fortgesetzter Abschnitt bleibt so."""
    suffix = HYPO_NOTE_CONTINUED.format(heading="")
    base = heading[:-len(suffix)] if heading.endswith(suffix) else heading
    return HYPO_NOTE_CONTINUED.format(heading=base)


class DeferredNotes(Flowable):
    """H-332: zeigt an seiner Stelle den Rest eines ``NoteColumns`` mit
    ``overflow`` (unter ``head``, z. B. Abschnittstitel); ohne Rest nichts.
    Die Flowables werden beim Layout eingefuegt (``add_generated_content``),
    der Rest ist dann bekannt, weil er weiter vorne im Dokument entstand."""

    def __init__(self, overflow: list, head, *, gap: float = 6 * mm, after: float = 0):
        Flowable.__init__(self)
        self._overflow, self._head, self._gap, self._after = overflow, head, gap, after
        self._done = False

    def wrap(self, aW, aH):
        frame = self._doctemplateAttr("frame")
        if not self._done and self._overflow and frame is not None:
            self._done = True
            sections = [section for part in self._overflow for section in part]
            frame.add_generated_content(*self._head(), NoteColumns(sections, gap=self._gap),
                                        *([Spacer(1, self._after)] if self._after else []))
        return 0, 0

    def draw(self):
        pass
