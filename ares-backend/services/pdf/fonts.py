"""Editorial font registration for ReportLab PDFs.

U-15 embeds the same editorial families used by the reporting sub-app:
Cormorant Garamond for serif headings and Inter for body text.
The module is intentionally defensive: missing TTF files downgrade to
ReportLab stock fonts instead of breaking PDF generation.

H1 / N-853-8 (2026-11-07): Ares-PDFs embed ONLY these fonts. Monospace uses
the embedded DM Mono (SIL OFL 1.1, see assets/fonts/FONT-LICENSES.txt)
instead of the non-embedded standard font Courier, and after a successful
registration the ReportLab defaults (graphics strings, chart labels and
legends, table cells without FONTNAME, paragraph styles, the canvas initial
font) point to the embedded Inter -- one central switch instead of a
fontName at every chart/table call site.
"""
from __future__ import annotations

import logging
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Table

logger = logging.getLogger(__name__)

# E-4 (Audit H-284, Lastprobe): ReportLab ist nicht threadsicher. Die
# registrierten TrueType-Schriften sind prozessweit EIN Objekt je Schrift; beim
# Einbetten (``TTFontFile.makeSubset`` am Ende von ``doc.build``) liest jedes
# Dokument die Glyphen ueber denselben Lesezeiger (``_pos``) dieses Objekts.
# Zwei PDF-Anfragen in zwei Threads des Webservers verstellten sich den Zeiger
# gegenseitig: live ein 500 (``IndexError`` in ``makeSubset``) bei 8
# gleichzeitigen Beratungsberichten -- oder, ohne Fehler, eine eingebettete
# Schrift mit Glyphen von der falschen Stelle der Schriftdatei. Jeder
# ReportLab-Bau laeuft deshalb unter dieser einen Sperre. Der Bau ist reine
# Python-Rechenzeit (GIL), die Sperre kostet keinen Durchsatz. RLock: ein Bau
# darf im selben Thread einen weiteren ausloesen.
_PDF_BUILD_LOCK = threading.RLock()


@contextmanager
def exclusive_pdf_build():
    """Hoechstens ein ReportLab-Dokumentenbau gleichzeitig je Prozess."""
    with _PDF_BUILD_LOCK:
        yield


FONT_DIR_RELATIVE = Path("assets") / "fonts"

FONT_FILES = {
    "CormorantGaramond": "CormorantGaramond-Regular.ttf",
    "CormorantGaramond-Italic": "CormorantGaramond-Italic.ttf",
    "CormorantGaramond-SemiBold": "CormorantGaramond-SemiBold.ttf",
    "Inter": "Inter-Regular.ttf",
    "Inter-Medium": "Inter-Medium.ttf",
    "Inter-SemiBold": "Inter-SemiBold.ttf",
    "DMMono": "DMMono-Regular.ttf",
}


@dataclass(frozen=True)
class EditorialFontNames:
    serif: str
    serif_bold: str
    serif_italic: str
    sans: str
    sans_medium: str
    sans_bold: str
    mono: str = "Courier"
    # R-00d (CIO 24.12.): Tabellenziffern der Grundschrift (Inter ``tnum``),
    # nicht Monospace -- die Stock-Helvetica hat ohnehin gleich breite Ziffern.
    sans_tabular: str = "Helvetica"
    sans_bold_tabular: str = "Helvetica-Bold"


_EDITORIAL_NAMES = EditorialFontNames(
    serif="CormorantGaramond",
    serif_bold="CormorantGaramond-SemiBold",
    serif_italic="CormorantGaramond-Italic",
    sans="Inter",
    sans_medium="Inter-Medium",
    sans_bold="Inter-SemiBold",
    mono="DMMono",
    sans_tabular="Inter-Tabular",
    sans_bold_tabular="Inter-SemiBold-Tabular",
)

_FALLBACK_NAMES = EditorialFontNames(
    serif="Times-Roman",
    serif_bold="Times-Bold",
    serif_italic="Times-Italic",
    sans="Helvetica",
    sans_medium="Helvetica",
    sans_bold="Helvetica-Bold",
)

_REGISTERED = False
_AVAILABLE = False


def resolve_font_asset_dir() -> Path:
    """Return the most likely font asset directory.

    In PyInstaller bundles, files may be unpacked below `sys._MEIPASS`; in the
    source tree they live in `ares-backend/assets/fonts`.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundle_root = Path(str(meipass))
        candidates = [
            bundle_root / "ares-backend" / FONT_DIR_RELATIVE,
            bundle_root / FONT_DIR_RELATIVE,
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate

    backend_root = Path(__file__).resolve().parents[2]
    return backend_root / FONT_DIR_RELATIVE


def editorial_font_names() -> EditorialFontNames:
    """Return registered editorial names or ReportLab stock fallbacks."""
    register_editorial_fonts()
    return _EDITORIAL_NAMES if _AVAILABLE else _FALLBACK_NAMES


def register_editorial_fonts(font_dir: str | Path | None = None) -> bool:
    """Register Cormorant Garamond and Inter with ReportLab.

    Returns True when all editorial fonts are available. If `font_dir` is
    provided, the check is isolated and does not mutate the process-wide
    availability flag; this keeps tests for degraded mode independent from the
    real registration state.
    """
    global _REGISTERED, _AVAILABLE

    if font_dir is None and _REGISTERED:
        return _AVAILABLE

    asset_dir = Path(font_dir) if font_dir is not None else resolve_font_asset_dir()
    missing = [
        filename
        for filename in FONT_FILES.values()
        if not (asset_dir / filename).exists()
    ]
    if missing:
        logger.warning(
            "Editorial PDF fonts missing in %s: %s. Falling back to stock fonts.",
            asset_dir,
            ", ".join(sorted(missing)),
        )
        if font_dir is None:
            _REGISTERED = True
            _AVAILABLE = False
        return False

    try:
        for font_name, filename in FONT_FILES.items():
            _register_ttf(font_name, asset_dir / filename)
        for font_name, base in TABULAR_FONTS.items():
            _register_tabular_ttf(font_name, asset_dir / FONT_FILES[base])
        pdfmetrics.registerFontFamily(
            "CormorantGaramond",
            normal="CormorantGaramond",
            bold="CormorantGaramond-SemiBold",
            italic="CormorantGaramond-Italic",
            boldItalic="CormorantGaramond-SemiBold",
        )
        pdfmetrics.registerFontFamily(
            "Inter",
            normal="Inter",
            bold="Inter-SemiBold",
            italic="Inter",
            boldItalic="Inter-SemiBold",
        )
    except Exception as exc:  # noqa: BLE001 - PDF generation must degrade
        logger.warning(
            "Editorial PDF font registration failed (%s). Falling back to stock fonts.",
            exc,
        )
        if font_dir is None:
            _REGISTERED = True
            _AVAILABLE = False
        return False

    if font_dir is None:
        _REGISTERED = True
        _AVAILABLE = True
        apply_reportlab_font_defaults(_EDITORIAL_NAMES)
    return True


def apply_reportlab_font_defaults(names: EditorialFontNames) -> None:
    """Point every ReportLab font default to an embedded editorial font.

    N-853-8: text drawn without an explicit fontName otherwise falls back to
    the non-embedded standard fonts -- ``reportlab.graphics`` strings, pie and
    legend labels (Times-Roman), table cells without ``FONTNAME`` and the
    canvas initial font (Helvetica). The defaults are module-level state in
    ReportLab; they are changed in place so objects created later (and the
    renderers, which read the shared dicts at draw time) pick them up.
    Only called after the editorial fonts are registered; the degraded
    stock-font mode keeps ReportLab's own defaults.
    """
    from reportlab import rl_config
    from reportlab.graphics import shapes
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import tables

    sans = names.sans
    shapes.STATE_DEFAULTS["fontName"] = sans
    rl_config.canvas_basefontname = sans
    rl_config.defaultGraphicsFontName = sans
    ParagraphStyle.defaults["fontName"] = sans
    ParagraphStyle.defaults["bulletFontName"] = sans
    tables.CellStyle.fontname = sans


def _register_ttf(font_name: str, path: Path) -> None:
    if font_name in pdfmetrics.getRegisteredFontNames():
        return
    pdfmetrics.registerFont(TTFont(font_name, str(path)))


# R-00d (CIO 24.12.): Zifferntabellen in der Grundschrift mit gleich breiten
# Ziffern. ReportLab wendet keine OpenType-Features an; die Tabellen-Variante
# zeigt deshalb die Ziffern 0-9 auf die Glyphen, die das ``tnum``-Feature der
# Schrift selbst vorsieht (GSUB, Einzelersetzung). Die Datei bleibt
# unveraendert (OFL: keine Aenderung, kein eigener Name einer Font-Datei);
# eingebettet wird wie bisher ein Subset derselben Datei.
TABULAR_FONTS = {"Inter-Tabular": "Inter", "Inter-SemiBold-Tabular": "Inter-SemiBold"}
_DIGITS = tuple(range(ord("0"), ord("9") + 1))


def _register_tabular_ttf(font_name: str, path: Path) -> None:
    if font_name in pdfmetrics.getRegisteredFontNames():
        return
    import copy

    font = TTFont(font_name, str(path))
    # ReportLab teilt das Face je Datei zwischen allen TTFont-Objekten; die
    # Tabellen-Variante bekommt eine eigene Kopie, die Grundschrift bleibt
    # unberuehrt (proportionale Ziffern im Fliesstext).
    face = copy.copy(font.face)
    face.charToGlyph = dict(face.charToGlyph)
    face.charWidths = dict(face.charWidths)
    # ReportLab legt Fonts gleichen Face-Namens zusammen (pdfmetrics.registerFont);
    # die Variante braucht einen eigenen internen Face-Namen.
    face.name = (face.name if isinstance(face.name, bytes) else str(face.name).encode("ascii")) + b"-tnum"
    font.face = face
    substitutes = tabular_digit_glyphs(face)
    if set(substitutes) != set(_DIGITS):
        raise ValueError(f"{path.name}: kein vollständiges tnum-Feature für 0-9")
    scale = 1000.0 / float(face.unitsPerEm)
    for code, glyph in substitutes.items():
        face.charToGlyph[code] = glyph
        face.charWidths[code] = face.hmetrics[glyph][0] * scale
    pdfmetrics.registerFont(font)


def tabular_digit_glyphs(face) -> dict[int, int]:
    """Zeichencode 0-9 -> Glyph-ID nach dem ``tnum``-Feature (GSUB Typ 1/7)."""
    import struct

    data = face.get_table("GSUB")

    def u16(offset: int) -> int:
        return struct.unpack(">H", data[offset:offset + 2])[0]

    feature_list, lookup_list = u16(6), u16(8)
    lookups: set[int] = set()
    for i in range(u16(feature_list)):
        record = feature_list + 2 + 6 * i
        if data[record:record + 4] == b"tnum":
            feature = feature_list + u16(record + 4)
            lookups.update(u16(feature + 4 + 2 * j) for j in range(u16(feature + 2)))
    mapping: dict[int, int] = {}
    for index in sorted(lookups):
        lookup = lookup_list + u16(lookup_list + 2 + 2 * index)
        for k in range(u16(lookup + 4)):
            sub = lookup + u16(lookup + 6 + 2 * k)
            kind = u16(lookup)
            if kind == 7:  # Extension
                kind = u16(sub + 2)
                sub += struct.unpack(">I", data[sub + 4:sub + 8])[0]
            if kind != 1:
                continue
            covered = _coverage(data, sub + u16(sub + 2), u16)
            if u16(sub) == 1:
                delta = struct.unpack(">h", data[sub + 4:sub + 6])[0]
                mapping.update({g: (g + delta) & 0xFFFF for g in covered})
            else:
                mapping.update({g: u16(sub + 6 + 2 * i) for i, g in enumerate(covered)})
    out = {}
    for code in _DIGITS:
        glyph = face.charToGlyph.get(code)
        if glyph in mapping:
            out[code] = mapping[glyph]
    return out


def _coverage(data: bytes, offset: int, u16) -> list[int]:
    if u16(offset) == 1:
        return [u16(offset + 4 + 2 * i) for i in range(u16(offset + 2))]
    glyphs: list[int] = []
    for i in range(u16(offset + 2)):
        start, end = u16(offset + 4 + 6 * i), u16(offset + 6 + 6 * i)
        glyphs.extend(range(start, end + 1))
    return glyphs


# ---- Dokumentvorlage (alle Ares-PDFs) ----
def make_doc_template(filename, **kwargs) -> SimpleDocTemplate:
    """``SimpleDocTemplate`` mit festem ``invariant=1`` (nicht ueberschreibbar).

    ``invariant=1`` MUSS an der Vorlage stehen: ``BaseDocTemplate.build`` reicht
    beim Anlegen des Canvas ``invariant=self.invariant`` durch und ueberschreibt
    damit jedes ``canvasmaker=partial(Canvas, invariant=1)``. Die Vorlage hat als
    Standard ``None`` und faellt dann auf ``rl_config.invariant`` (= 0) zurueck --
    jedes PDF trug echte ``/CreationDate``, ``/ModDate`` und ``/ID``.
    Betrifft nur unsichtbare Metadaten; der sichtbare Fuss ("Erzeugt: ...")
    bleibt die echte Erstellzeit. Jede PDF-Erzeugungsstelle geht ueber diese
    Fabrik (Waechter: tests/test_pdf_invariant_metadata.py).
    """
    if "invariant" in kwargs:
        raise TypeError("invariant wird zentral gesetzt (services/pdf/fonts.py)")
    return SimpleDocTemplate(filename, invariant=1, **kwargs)


# ---- Tabellen-Umbruch (H-325 N2) ----
MIN_ROWS_BEFORE_BREAK = 2


class HeadKeepingTable(Table):
    """``Table``, die am Seitenende nie mit nur einer Zeile beginnt oder endet.

    Bricht die Tabelle um, stehen auf der ersten Seite der Kopf und mindestens
    ``MIN_ROWS_BEFORE_BREAK`` Datenzeilen und auf der Folgeseite ebenso viele
    (Codex C-H333-05, mit ``repeatRows`` samt Kopf); sonst beginnt die ganze
    Tabelle auf der Folgeseite. Reine Umbruchregel (``Table.split``), keine Aenderung an
    Inhalt, Breiten oder Stil. Hier neben der Dokumentvorlage, weil jede
    PDF-Seite dieses Modul ohnehin laedt (keine neue Abhaengigkeit).
    """

    def split(self, availWidth, availHeight):  # noqa: N803 (ReportLab-Signatur)
        parts = super().split(availWidth, availHeight)
        if not parts:
            return parts
        head = getattr(self, "repeatRows", 0) or 0
        head = len(head) if isinstance(head, (tuple, list)) else int(head)
        data_rows = len(self._cellvalues) - head
        if self._on_fresh_frame():
            # H-330 R2: oben auf einer Seite hilft Aufschieben nicht mehr --
            # dann normal teilen statt eines LayoutError (sehr hohe Zeilen).
            return self._keep_tail(parts, availWidth, head, data_rows, postpone=False)
        first_rows = len(parts[0]._cellvalues) - head
        if first_rows < min(MIN_ROWS_BEFORE_BREAK, data_rows):
            return []
        return self._keep_tail(parts, availWidth, head, data_rows, postpone=True)

    def _keep_tail(self, parts, avail_width, head, data_rows, *, postpone):
        """Codex C-H333-05: auch der Rest auf der Folgeseite traegt mindestens
        ``MIN_ROWS_BEFORE_BREAK`` Datenzeilen (dort mit wiederholtem Kopf) --
        sonst wird frueher umgebrochen; reicht das nicht fuer beide Teile, beginnt
        die Tabelle (wenn moeglich) ganz auf der Folgeseite."""
        if len(parts) != 2 or data_rows <= MIN_ROWS_BEFORE_BREAK:
            return parts
        first_rows = len(parts[0]._cellvalues) - head
        if data_rows - first_rows >= MIN_ROWS_BEFORE_BREAK:
            return parts
        keep = data_rows - MIN_ROWS_BEFORE_BREAK
        if keep >= MIN_ROWS_BEFORE_BREAK or (keep >= 1 and not postpone):
            heights = getattr(self, "_rowHeights", None) or []
            if len(heights) >= head + keep:
                shorter = super().split(avail_width, sum(heights[:head + keep]) + 1e-6)
                if len(shorter) == 2 and len(shorter[0]._cellvalues) - head == keep:
                    return shorter
        return [] if postpone else parts

    def _on_fresh_frame(self) -> bool:
        """Steht die Tabelle oben im Rahmen (``Frame._atTop``) oder wurde sie
        schon einmal aufgeschoben (``_postponed`` von ReportLab)?"""
        if getattr(self, "_postponed", False):
            return True
        doc = getattr(getattr(self, "canv", None), "_doctemplate", None)
        return bool(getattr(getattr(doc, "frame", None), "_atTop", False))


# ---------------------------------------------------------------------------
# PK-09 (H-339): gemeinsamer Seitenbaustein «passt oder fliesst» (aus dem
# Depot-Check, #1167) fuer Depot-Check, Beratungsbericht und Anlagestrategie,
# dazu die Wortbreiten-Schriftgroesse (PK-06). HeadKeepingTable bleibt
# unveraendert (Endregel kommt mit #1169).
# ---------------------------------------------------------------------------
from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak  # noqa: E402
from reportlab.platypus.flowables import Flowable, KeepInFrame, Spacer  # noqa: E402


#: Reserve beim Einpassen: ReportLab bricht ein Wort schon bei Gleichstand
#: (Rundung) -- die Schrift laesst 2 % der Breite frei.
FIT_WORD_RESERVE = 0.98


def fit_word_font_size(text: str, font_name: str, size: float, width: float, *, min_size: float = 9.0) -> float:
    """PK-06: groesste Schrift <= ``size``, bei der jedes Wort von ``text`` in
    ``FIT_WORD_RESERVE * width`` passt (ein Etikett wie «Wachstumsorientiert»
    bricht nie mitten im Wort). Kleiner als ``min_size`` wird nicht; reicht
    auch ``min_size`` nicht, trennt ``fit_word_label`` an einer Silbengrenze."""
    words = str(text or "").split() or [""]
    widest = max(pdfmetrics.stringWidth(word, font_name, 1.0) for word in words)
    if widest <= 0:
        return float(size)
    return float(max(min_size, min(size, FIT_WORD_RESERVE * width / widest)))


# H-350 P3-1: deutsche Silbengrenzen fuer Etiketten, die auch in ``min_size``
# nicht passen. Zuerst Wortfugen bekannter Bestandteile (Kapitalerhaltungs-
# orientiert), sonst die Regel «ein Konsonant geht zur naechsten Silbe»
# (ch, ck, sch, ph, qu bleiben zusammen). Nie stumm mitten im Wort.
_WORD_JOINTS = ("orientiert", "erhaltung", "einkommen", "wachstum", "ertrag", "sicherheit",
                "vermögen", "strategie", "anlage", "profil", "rendite", "risiko")
_VOWELS = set("aeiouäöüyAEIOUÄÖÜY")
_KEEP_TOGETHER = ("sch", "ch", "ck", "ph", "qu")


def _syllable_breaks(word: str) -> list[int]:
    """Moegliche Trennstellen (Index vor dem zweiten Teil), je mindestens zwei
    Buchstaben links und rechts; Wortfugen zuerst."""
    lower = word.lower()
    joints = sorted({i for part in _WORD_JOINTS for i in _find_all(lower, part) if 2 <= i <= len(word) - 2})
    if joints:
        return joints
    breaks: list[int] = []
    i = 0
    while i < len(word):
        if word[i] in _VOWELS:
            j = i + 1
            while j < len(word) and word[j] in _VOWELS:
                j += 1
            k = j
            while k < len(word) and word[k] not in _VOWELS:
                k += 1
            if k < len(word) and k > j:  # Konsonanten zwischen zwei Vokalgruppen
                cut = k - 1
                for group in _KEEP_TOGETHER:
                    if lower[max(j, k - len(group)):k] == group and k - len(group) >= j:
                        cut = k - len(group)
                        break
                if 2 <= cut <= len(word) - 2:
                    breaks.append(cut)
            i = k
        else:
            i += 1
    return breaks


def _find_all(text: str, part: str) -> list[int]:
    out, start = [], text.find(part)
    while start >= 0:
        out.append(start)
        start = text.find(part, start + 1)
    return out


def _hyphenate(word: str, font_name: str, size: float, width: float) -> list[str]:
    """Wort in Silbenstuecke mit Trennstrich, jedes Stueck <= ``width``."""
    pieces: list[str] = []
    rest = word
    while pdfmetrics.stringWidth(rest, font_name, size) > width:
        fitting = [b for b in _syllable_breaks(rest)
                   if pdfmetrics.stringWidth(rest[:b] + "-", font_name, size) <= width]
        if not fitting:
            break  # keine Silbe passt: lieber breit als mitten im Wort getrennt
        cut = fitting[-1]
        pieces.append(rest[:cut] + "-")
        rest = rest[cut:]
    pieces.append(rest)
    return pieces


def fit_word_label(text: str, font_name: str, size: float, width: float, *, min_size: float = 9.0,
                   short_label: str | None = None) -> tuple[str, float]:
    """H-350 P3-1: Etikett und Schriftgroesse so, dass kein Wort mitten im Wort
    bricht. Passt jedes Wort ab ``min_size``: unveraendert. Sonst das
    ``short_label`` (falls es passt), sonst Trennung an einer Silbengrenze mit
    Trennstrich (Zeilenumbruch nach dem Strich)."""
    value = str(text or "")
    chosen = fit_word_font_size(value, font_name, size, width, min_size=min_size)
    usable = FIT_WORD_RESERVE * width
    words = value.split()
    if all(pdfmetrics.stringWidth(w, font_name, chosen) <= usable for w in words):
        return value, chosen
    if short_label:
        short_size = fit_word_font_size(short_label, font_name, size, width, min_size=min_size)
        if all(pdfmetrics.stringWidth(w, font_name, short_size) <= usable for w in short_label.split()):
            return short_label, short_size
    lines = [piece for word in words for piece in _hyphenate(word, font_name, chosen, usable)]
    return "\n".join(lines), chosen


class GapUnlessTop(Flowable):
    """H-350 P2-3: Abstand vor einem fliessenden Abschnitt -- oben auf einer
    Seite entfaellt er (kein Leerraum unter dem Seitenkopf)."""

    def __init__(self, height: float):
        super().__init__()
        self._gap = float(height)

    def wrap(self, aW, aH):
        doc = getattr(getattr(self, "canv", None), "_doctemplate", None)
        at_top = bool(getattr(getattr(doc, "frame", None), "_atTop", False))
        self.height = 0.0 if at_top else min(self._gap, max(0.0, aH))
        return aW, self.height

    def draw(self):
        pass


from reportlab.platypus.doctemplate import FrameActionFlowable  # noqa: E402

#: H-350 A5: unter diesem Belegungsanteil des Rahmens gilt eine Seite als
#: Rest (z. B. die letzten Zeilen einer langen Tabelle).
SPARSE_PAGE_USED = 0.25


class SectionPageBreak(FrameActionFlowable):
    """H-350 A5 (P2-5): Abschnittsbeginn auf neuer Seite wie ``PageBreak`` --
    ausser die laufende Seite ist erst zu weniger als ``SPARSE_PAGE_USED``
    belegt (Rest einer langen Tabelle) und bietet ``min_start`` Platz: dann
    beginnt der Abschnitt mit ``gap`` Abstand auf dieser Seite, statt eine
    Fuellseite zu hinterlassen. Sonst entsteht genau der bisherige Umbruch."""

    def __init__(self, gap: float, min_start: float):
        self._gap = float(gap)
        self._min_start = float(min_start)

    def sparse(self, frame) -> bool:
        if frame is None or frame._atTop or not frame._aH:  # noqa: SLF001 - ReportLab-Rahmen
            return False
        avail = frame._y - frame._y1p  # noqa: SLF001
        used = 1.0 - avail / frame._aH  # noqa: SLF001
        return used < SPARSE_PAGE_USED and avail - self._gap >= self._min_start

    def frameAction(self, frame):  # noqa: N802 - ReportLab-API
        if self.sparse(frame):
            frame.add_generated_content(Spacer(1, self._gap))
        else:
            frame.add_generated_content(PageBreak())


#: H-318b P2-5: um hoechstens so viel darf ein Seiteninhalt verkleinert
#: werden, damit ein knapper Ueberhang (eine Zeile, ein Absatz) nicht allein
#: eine fast leere Folgeseite fuellt. Groessere Inhalte brechen normal um.
_FIT_MIN_SCALE = 0.85


class FitOrFlow(Flowable):
    """Seiteninhalt als Einheit: passt er (allenfalls leicht verkleinert, ab
    ``_FIT_MIN_SCALE``) auf den Rest der Seite, steht er dort ganz; sonst
    fliesst er normal (Tabellen brechen mit wiederholtem Kopf um)."""

    def __init__(self, content: list, head=None, *, continued: bool = False):
        super().__init__()
        self._content = list(content)
        self._head = head
        #: Folgeteil direkt unter dem Seitenkopf: mehr Platz gibt es nicht.
        self._continued = continued
        # Fuer das Einpassen zaehlt der Inhalt: Einheiten (KeepTogether melden
        # beim Umbruch absichtlich eine Riesenhoehe) und Bedingungsumbrueche
        # werden aufgeloest -- auf einer Seite sind sie ohnehin erfuellt.
        self._fit = _flat_content(content)
        self._fit_box: KeepInFrame | None = None

    def _natural(self, aW) -> float:
        canv = getattr(self, "canv", None)
        return sum(f.wrapOn(canv, aW, 100_000)[1] + f.getSpaceBefore() + f.getSpaceAfter() for f in self._fit)

    def wrap(self, aW, aH):
        natural = self._natural(aW)
        if natural <= aH or (natural > 0 and aH / natural >= _FIT_MIN_SCALE):
            self._fit_box = KeepInFrame(aW, aH, self._fit, mode="shrink")
            self._fit_box.canv = getattr(self, "canv", None)
            return self._fit_box.wrap(aW, aH)
        self._fit_box = None
        return aW, natural

    def split(self, aW, aH):
        if self._fit_box is not None:
            return []
        if len(self._content) == 1:  # eine Einheit (KeepTogether): deren eigener Umbruch
            return self._content[0].splitOn(getattr(self, "canv", None), aW, aH)
        if self._head is not None:
            continued = self._split_with_head(aW, aH)
            if continued:
                return continued
        return self._flow_parts(aW, aH)

    def _flow_parts(self, aW, aH) -> list:
        """Normales Fliessen. ReportLab setzt das erste Teilstueck ohne weiteren
        Teilversuch -- passt das erste Element nicht (z. B. eine Positionstabelle
        mit dem Gruppentitel als Kopfzeile, H-350 P2-5), wird es hier geteilt;
        laesst es sich nicht teilen, beginnt die Einheit auf der Folgeseite."""
        items = list(self._content)
        first = items[0]
        if isinstance(first, (CondPageBreak, KeepTogether, FitOrFlow)):
            return items
        canv = getattr(self, "canv", None)
        _w, height = first.wrapOn(canv, aW, aH)
        if height + first.getSpaceBefore() <= aH:
            return items
        parts = first.splitOn(canv, aW, aH)
        return [*parts, *items[1:]] if parts else []

    def _split_with_head(self, aW, aH) -> list:
        """PK-09 (H-339 d): was auf diese Seite passt, steht hier; der Rest
        beginnt auf der Folgeseite mit dem Seitenkopf (nie eine Seite ohne Kopf)."""
        canv = getattr(self, "canv", None)
        used, prefix, rest = 0.0, [], []
        items = list(self._content)
        while items:
            item = items.pop(0)
            if isinstance(item, CondPageBreak):
                if aH - used < item.height:
                    rest = items
                    break
                continue
            space = item.getSpaceBefore() + item.getSpaceAfter()
            _w, height = item.wrapOn(canv, aW, aH - used)
            tolerance = 0.0
            if isinstance(item, KeepTogether):
                height = item._H  # noqa: SLF001 - KeepTogether meldet beim Umbruch 0xffffff
                tolerance = _SPLIT_TOLERANCE
            if used + height + space <= aH - tolerance:
                # Eine passende Einheit steht ganz hier; ReportLab setzt ein
                # KeepTogether nach einem Umbruch nie als erstes Teilstueck.
                prefix.extend(item._content if isinstance(item, KeepTogether) else [item])  # noqa: SLF001
                used += height + space
                continue
            if isinstance(item, FitOrFlow):
                items = [*item._content, *items]  # noqa: SLF001 - verschachtelte Seiteneinheit aufloesen
                continue
            parts = [] if isinstance(item, KeepTogether) else item.splitOn(canv, aW, aH - used - space)
            if not parts and self._continued and hasattr(item, "single_column"):
                # H-350 (G5): ein zweispaltiger Hinweisblock passt auch unter dem
                # Seitenkopf nicht (ein Eintrag hoeher als die Spalte) -- einspaltig
                # weiter, statt ohne Kopf auf die naechste Seite zu springen.
                items = [*item.single_column(), *items]
                continue
            if len(parts) == 1 and parts[0] is not item:
                # Der passende Teil steht hier, der Rest liegt anderswo (H-332:
                # NoteColumns mit ``overflow`` zeigt ihn nach dem naechsten
                # Kapitelkopf) -- keine Folgeseite fuer diesen Eintrag.
                piece = parts[0]
                prefix.append(piece)
                used += piece.wrapOn(canv, aW, aH - used)[1] + space
                continue
            if len(parts) >= 2 and not isinstance(parts[0], KeepTogether):
                prefix.append(parts[0])
                rest = [*parts[1:], *items]
            else:
                rest = [item, *items]
            break
        if not prefix:
            if self._continued or getattr(getattr(self, "_frame", None), "_atTop", 0):
                return []
            # Nichts passt mehr auf diese Seite (z. B. nach eingeschobenen
            # Stress-Hinweisen, H-332): die Einheit beginnt auf der Folgeseite
            # mit dem Seitenkopf, nie ohne Kopf.
            return [PageBreak(), *self._head(), FitOrFlow(self._content, head=self._head, continued=True)]
        if all(isinstance(x, Spacer) for x in rest):  # nur Abstand uebrig: keine Folgeseite nur mit Kopf
            return prefix
        return [*prefix, PageBreak(), *self._head(), FitOrFlow(rest, head=self._head, continued=True)]

    def draw(self):
        self._fit_box.drawOn(self.canv, 0, 0)


#: Sicherheitsabstand beim Aufteilen (Rundung der Rahmenhoehe in ReportLab).
_SPLIT_TOLERANCE = 2.0


def _flat_content(content) -> list:
    out: list = []
    for item in content:
        if isinstance(item, KeepTogether):
            out.extend(_flat_content(item._content))  # noqa: SLF001 - Inhalt der Einheit
        elif isinstance(item, FitOrFlow):
            out.extend(item._fit)  # noqa: SLF001
        elif not isinstance(item, CondPageBreak):
            out.append(item)
    return out
