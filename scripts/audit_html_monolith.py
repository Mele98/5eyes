"""Inventory snapshot generator for the ares.html monolith.

Sprint U-35: before splitting the large HTML file into modules, capture a
deterministic inventory of DOM ids, inline event handlers, JS declarations,
CSS selectors, modal structures, and section-like containers.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HTML = REPO_ROOT / "ares-desktop" / "frontend" / "ares.html"
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "audits" / "2026-06-02-monolith-inventory.json"

# H3/I-04: verhaltensneutral aus ares.html ausgelagerte Bloecke (Dateiname,
# Art) in Dokumentreihenfolge. Sie gehoeren fachlich weiter zum Monolithen;
# ihre CSS-Selektoren und JS-Deklarationen werden mit ``source`` = Dateiname
# (Zeilen relativ zur Datei) mitinventarisiert, damit das Sicherheitsnetz
# durch die Auslagerung nicht duenner wird.
# H6 (2026-11-07): aa-chart.css/aa-chart.js -- Asset-Allocation-Grafik (SOLL-
# Torte, Legende, SOLL-Quoten mit Bandbreite). Neue Darstellungslogik, die zum
# Monolithen gehoert; als Teil (statt eigenstaendiges Modul) gefuehrt, damit
# Bundle, Budget und die Verbots-Guards sie automatisch abdecken.
# H9 (2026-11-08): ist-projection-gate.js -- Vermoegensentwicklung (#ch-ist)
# zeigt die verbesserte Kurve nur mit gueltiger, nicht veralteter Strategie.
# H9 Nachtrag (2026-11-11): session-boundary.js -- frischer Start beim Logout
# bzw. Benutzerwechsel (N-892-02, kein Mandatszustand ueber die Sitzungsgrenze).
# H9 Nachtrag 2 (2026-11-12): ist-projection-basis.js -- eine CMA-Quelle fuer die
# IST-Vermoegensprojektion (Server-Basis, fail-closed ohne wirksame CMA).
# H9 Nachtrag 4 (N-892-06): unsaved-changes.js -- ungesicherte Eingaben der
# Kundenmasken (Logout-Rueckfrage, beforeunload, Hinweis nach Benutzerwechsel).
EXTRACTED_MONOLITH_PARTS: tuple[tuple[str, str], ...] = (
    ("ares.css", "css"),
    ("aa-chart.css", "css"),
    # H-226 B3c (AC-37): das bisherige Inline-JavaScript des Monolithen, unveraendert
    # und in Dokumentreihenfolge ausgelagert (Voraussetzung fuer eine CSP ohne
    # 'unsafe-inline' fuer Skripte).
    ("ares-main-01.js", "js"),
    # H-226 B3c (AC-37): Stile des Intros, bisher Inline-<style> im <body>.
    ("intro-screen.css", "css"),
    ("intro-sequence.js", "js"),
    ("aa-chart.js", "js"),
    ("ist-projection-gate.js", "js"),
    ("session-boundary.js", "js"),
    ("ist-projection-basis.js", "js"),
    ("unsaved-changes.js", "js"),
    ("ares-main-02.js", "js"),
    ("ares-main-03.js", "js"),
    ("ares-main-04.js", "js"),
    ("ares-main-05.js", "js"),
    ("ares-main-06.js", "js"),
    ("ares-main-07.js", "js"),
    ("ares-main-08.js", "js"),
    ("ares-main-09.js", "js"),
    ("ares-main-10.js", "js"),
    ("ares-main-11.js", "js"),
    ("ares-main-12.js", "js"),
    ("goal-review-runtime.js", "js"),
    # H8 (Compliance-Audit 2026-11-07): Kundeninformation, KYC-Bestaetigung,
    # Vertretung + Audit-Tabelle (renderAuditLogTable umgezogen, N-873-09).
    ("client-compliance.js", "js"),
    # C-890-01 Nachtrag 1: KYC-Wiedervorlage-Policy (Administration, Freigabe
    # durch eine zweite Person, Ansicht der Rolle compliance_reviewer);
    # adminUpdateNewUserRoleHint umgezogen.
    ("kyc-review-policy.js", "js"),
    # H-179 L2/L3: Vertragsschicht -- Owner-Inhalte (Vertragsklauseln,
    # Datenschutzabschnitt, W033, Zuwendungen der Depotbank) mit Vier-Augen-
    # Freigabe; Mandatspruefung mit Gruenden der Empfehlung und W033-Bestaetigung.
    ("owner-content.js", "js"),
    # L2b (H-190): Beratungsvertrag in der Classic-Vertragsmaske (Mandatstyp,
    # Ort Pflicht, Vorschau als Entwurf, deutsche Sperrgruende);
    # saveContractDocumentDraft umgezogen (Monolith-Budget).
    ("advice-contract.js", "js"),
    # H10 (DSG-Technikaudit 2026-11-11): Datenschutz-Governance (Verzeichnis,
    # Owner-Angaben, Betroffenenanfragen, Vorfaelle, Egress) +
    # renderAuditLogPagination (umgezogen, Monolith-Budget).
    ("privacy-governance.js", "js"),
    # CCX-P3-FX (2026-11-14): Vermoegenszufluesse (Waehrung je Zufluss) und
    # cashflowSummaryQuery, aus ares.html ausgelagert (Monolith-Budget). Vor
    # dem E2-Teil: sustainability-preferences.js bleibt der letzte Teil.
    ("wealth-inflows.js", "js"),
    # CCX-P4 (2026-11-14): Publikationsstatus der Soll-Allokation + "Portfolio
    # umsetzen" (syncPortfolioUmsetzenButtonVisibility/openPortfolioUmsetzenModal/
    # savePortfolioUmsetzen umgezogen, Monolith-Budget).
    ("allocation-publication.js", "js"),
    # CCX-P3 (N-909-07): Finalisierung mit Bestaetigung "Bewertung aktuell".
    ("finalize-attestation.js", "js"),
    # CCX-P3-FX (N-909-11): Wechselkurs-Editor (nur geaenderte bzw. als
    # geprueft bestaetigte Kurse werden gesendet; Ersatzkurse nur Platzhalter).
    ("fx-rates-editor.js", "js"),
    # K2 Kernkette CH (Dok. 115): Berater-Fuehrung bis "Portfolio generieren" --
    # Firma/Ein-Personen-Firma, Vier-Augen-Wegweiser, Waehrungsfeld, sichtbare
    # FX-Sperre mit Kurseditor, Finalisieren-Schritt, Musterprodukt-Warnung,
    # Verzehr-Kennzeichnung, Pensionierungsjahr. Haengt sich selbst ein.
    ("advisor-guidance.js", "js"),
    # KN-U Kernkette-Nachtrag (Dok. 117): mandatsgebundene Anzeigen -- Reset beim
    # Mandatswechsel, Banner unter der Kopfzeile, veraltete Soll-Allokation mit
    # Ursache, "Umrechnung offen" statt "keine Position", Verzehr-Kachel.
    ("mandate-view.js", "js"),
    # KN3-U Kernkette Runde 3 (Dok. 118): gemeinsame Bandlogik, Betraege nach Kurs-/
    # Vermoegensaenderung neu, KYC-Formular bleibt gefuellt, neues Mandat auffindbar,
    # kein "veraltet" ohne Strategie; aresTerm/Cashflow-HUD aus mandate-view.js und
    # reviewBandVisualHtml aus ares.html umgezogen (Budgets).
    ("kn3-ui.js", "js"),
    # KN4-U Kernkette Runde 4 (Dok. 119): ein Reset fuer Kundenwechsel und neues
    # Mandat, eine Rundungsquelle je Zahl, Portfolio bei veralteter Strategie,
    # fehlendes Ist nicht bewertbar; normalizeCashflowProjectionLabels umgezogen.
    ("kn4-ui.js", "js"),
    # KN5 (H-176-Pruefung): Review mit Reserve ausserhalb der Strategie (Ist-% und
    # Ist-CHF auf derselben Basis), Hinweis ohne Apportionierung;
    # allocationReserveBreakdown umgezogen.
    ("kn5-ui.js", "js"),
    # P5c (H-186): Zielstatus nur aus M-3 (goalStatusView) und keine stille
    # Neuberechnung bei Klicks mit anderer Absicht (loadStrategyOnly).
    ("p5c-ui.js", "js"),
    # L2d (H-194, N-938-01): Massnahme eines Interessenkonflikts als Auswahlliste
    # (Kategorie wie CHECK-Regel und API), kein Freitext.
    ("conflict-mitigation.js", "js"),
    # UX-L0 (Codex-UX-Audit 25.11.2026, UX-CH-02): Schrittanzeige current/visited/
    # complete; "OK" nur aus belegter Vollstaendigkeit, nie aus der Position.
    ("ux-step-states.js", "js"),
    # E2 Nachhaltigkeitspraeferenzen (Dok. 106): Kundenmaske nach dem Risikoprofil.
    ("sustainability-preferences.js", "js"),
)

# N-875-05: Bewusste, dokumentierte Liste der VOR H3 bereits eigen-
# staendigen Frontend-Module. Sie sind kein Teil des Monolithen (kein Bundle,
# kein Monolith-Budget) und haben je eigene Modul-Vertragstests. N-875-07:
# Die globalen Verbots-Guards (native Dialoge, Token-/Storage-Keys,
# Kundentexte, Claims, Fenstertitel, Reachability) lesen sie trotzdem mit
# (tests/monolith_source.read_frontend_sources) -- die Liste ist KEINE
# Freistellung vom Verbotsnetz. Jede
# weitere lokal von ares.html eingebundene Datei muss entweder hier (mit
# Begruendung) oder in EXTRACTED_MONOLITH_PARTS stehen -- sonst ist
# test_frontend_monolith_bundle_coverage rot. Vendor-Dateien (vendor/) sind
# Drittcode und ausgenommen.
STANDALONE_FRONTEND_MODULES: dict[str, str] = {
    "eligibility-overrides.js": "eigenes Modul, test_frontend_eligibility_overrides.py",
    "desktop-api.js": "Desktop-Bridge, test_desktop_bridge_contract.py",
    "ares-actions.js": "H-226 B3c Ereignis-Verteiler statt Inline-Handlern (AC-37), test_h226_b3c_csp.py",
    "trade-list-preview.js": "eigenes Modul, test_frontend_trade_list_preview.py",
    "goal-analysis-integrity.js": "eigenes Modul, test_frontend_goal_analysis_integrity.py",
    "advisory-log-finma.js": "eigenes Modul, test_monolith_advisory_log_finma_fields.py",
    "product-master-data.js": "eigenes Modul, test_audit_2026_11_p1_ui.py",
    "product-evidence.js": "C-COMP-02 Produktnachweise, test_c_comp_02_frontend.py",
    "presentation-rounding.js": "G7 Rundungsformatter (Policy ares-rounding/1), test_presentation_rounding_parity.py",
    "admin-house-policy.js": "H-206 Gebuehrenvereinbarung + IC-Freigabe (Referenzpakete), test_h206_frontend.py",
    "admin-fee-schedule.js": "H-324 P1-1 (d) Gebuehrenstaffel-Editor (Vorschau nur Server, vitest adminFeeSchedule.test.ts), test_h324_fee_schedule_paths.py",
    "dual-control.js": "C-H260-01 Vier-Augen-Entscheide (Administration), test_h226_b5g_dual_control_ui.py",
    "nav-import.js": "D1-6 NAV-Historie eigener Fonds (Administration), test_d1_6_nav_import_ui.py",
    "backup-recovery.js": "K-05 Wiederherstellungsschluessel (Administration), test_k05_frontend_backup_recovery.py",
    "fund-universe-admin.js": "K-46 Fondsuniversum: Freigabe-Dialog, Deaktivieren/Aktivieren, test_k46_fund_approve_deactivate.py",
    "local-time.js": "P2-7 Ortszeit Europe/Zurich fuer Zeitpunkte, test_p2_7_protocol_local_time.py",
    "user-messages.js": "P2-10 deutsche Fehlermeldungen statt Codes, test_p2_10_no_technical_codes.py",
    "backtest-view.js": "H-306 Backtest-Darstellung (Indexbasis, Waehrung, Kostenbasis), test_h306_bt08_index_basis.py",
    "side-fees.js": "H-316 VV-Gebuehr je Vergleichsseite (Depotcheck, Backtest, Prognose), test_h316_side_fees_frontend.py",
    "ist-projection-depletion.js": "A1216 IST-Verzehr (Finanzierungsluecke, Server-Textvorlagen) und Nachladen der Cashflow-Reihe, test_a1216_ist_depletion.py",
    "depot-check-kennzahlen.js": "H-314 W4-5/W4-6 Tracking Error und Bonitaet im Depot-Check, test_w4_56_depot_check_channels.py",
    "phase0-badge.css": "H-292 Test-Kennzeichen am Logo (nur Stylesheet), test_livetest_h292_phase0_badge_ui.py",
}

_JS_PATTERNS = (
    ("function", re.compile(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(")),
    (
        "const",
        re.compile(
            r"\bconst\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
            r"(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
        ),
    ),
    (
        "let",
        re.compile(
            r"\blet\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
            r"(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
        ),
    ),
    (
        "var",
        re.compile(
            r"\bvar\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
            r"(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
        ),
    ),
    (
        "window",
        re.compile(r"\bwindow\.([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?function\b"),
    ),
)


@dataclass(frozen=True)
class Element:
    tag: str
    attrs: dict[str, str]
    line: int
    col: int


class MonolithParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.elements: list[Element] = []
        self.style_blocks: list[dict[str, Any]] = []
        self.script_blocks: list[dict[str, Any]] = []
        self._current_raw_tag: str | None = None
        self._current_raw_start: tuple[int, int] | None = None
        self._current_raw_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line, col = self.getpos()
        normalized_attrs = {
            str(name).lower(): "" if value is None else str(value)
            for name, value in attrs
        }
        self.elements.append(Element(tag=str(tag).lower(), attrs=normalized_attrs, line=line, col=col))
        if tag.lower() in {"style", "script"}:
            self._current_raw_tag = tag.lower()
            self._current_raw_start = (line, col)
            self._current_raw_chunks = []

    def handle_endtag(self, tag: str) -> None:
        if self._current_raw_tag != tag.lower():
            return
        text = "".join(self._current_raw_chunks)
        line, col = self._current_raw_start or (0, 0)
        block = {"line": line, "col": col, "text": text}
        if self._current_raw_tag == "style":
            self.style_blocks.append(block)
        else:
            self.script_blocks.append(block)
        self._current_raw_tag = None
        self._current_raw_start = None
        self._current_raw_chunks = []

    def handle_data(self, data: str) -> None:
        if self._current_raw_tag:
            self._current_raw_chunks.append(data)


def build_inventory(html_path: Path = DEFAULT_HTML) -> dict[str, Any]:
    html_path = Path(html_path)
    text = html_path.read_text(encoding="utf-8")
    parser = MonolithParser()
    parser.feed(text)

    ids = _collect_ids(parser.elements)
    event_handlers = _collect_event_handlers(parser.elements)
    modal_structures = _collect_modal_structures(parser.elements)
    sub_sections = _collect_sub_sections(parser.elements)
    css_selectors = _collect_css_selectors(parser.style_blocks)
    js_functions = _collect_js_functions(parser.script_blocks)
    extracted_parts = []
    for name, kind in EXTRACTED_MONOLITH_PARTS:
        part_path = html_path.parent / name
        if not part_path.is_file():
            # N-875-05: fehlender Teil ist ein Fehler, kein stilles Ueberspringen.
            raise FileNotFoundError(f"ausgelagerter Monolith-Teil fehlt: {part_path}")
        part_text = part_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        block = [{"line": 1, "col": 0, "text": part_text}]
        rows = _collect_css_selectors(block) if kind == "css" else _collect_js_functions(block)
        for row in rows:
            row["source"] = name
        (css_selectors if kind == "css" else js_functions).extend(rows)
        extracted_parts.append({
            "path": _repo_relative(part_path),
            "kind": kind,
            "sha256": hashlib.sha256(part_text.encode("utf-8")).hexdigest(),
            "size_bytes": len(part_text.encode("utf-8")),
        })

    inventory = {
        "inventory_version": 1,
        "source_path": _repo_relative(html_path),
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "source_size_bytes": len(text.encode("utf-8")),
        "counts": {
            "ids": len(ids),
            "event_handlers": len(event_handlers),
            "js_functions": len(js_functions),
            "css_selectors": len(css_selectors),
            "modal_structures": len(modal_structures),
            "sub_sections": len(sub_sections),
            "style_blocks": len(parser.style_blocks),
            "script_blocks": len(parser.script_blocks),
        },
        "ids": ids,
        "event_handlers": event_handlers,
        "js_functions": js_functions,
        "css_selectors": css_selectors,
        "modal_structures": modal_structures,
        "sub_sections": sub_sections,
        "extracted_parts": extracted_parts,
    }
    return inventory


def _collect_ids(elements: list[Element]) -> list[dict[str, Any]]:
    rows = []
    for el in elements:
        element_id = el.attrs.get("id")
        if not element_id:
            continue
        rows.append({
            "id": element_id,
            "tag": el.tag,
            "class": el.attrs.get("class", ""),
            "line": el.line,
        })
    return sorted(rows, key=lambda row: (row["id"], row["line"], row["tag"]))


def _collect_event_handlers(elements: list[Element]) -> list[dict[str, Any]]:
    rows = []
    for el in elements:
        for attr, value in el.attrs.items():
            # H-226 B3c: Bedienelemente tragen x-<ereignis> (Ereignis-Verteiler
            # ares-actions.js); fruehere on<ereignis> zaehlen weiter mit.
            if attr.startswith("x-"):
                handler = "on" + attr[2:]
            elif attr.startswith("on"):
                handler = attr
            else:
                continue
            rows.append({
                "handler": handler,
                "tag": el.tag,
                "id": el.attrs.get("id", ""),
                "class": el.attrs.get("class", ""),
                "value": _compact(value),
                "line": el.line,
            })
    return sorted(rows, key=lambda row: (row["handler"], row["id"], row["line"], row["value"]))


def _collect_modal_structures(elements: list[Element]) -> list[dict[str, Any]]:
    rows = []
    for el in elements:
        element_id = el.attrs.get("id", "")
        class_name = el.attrs.get("class", "")
        role = el.attrs.get("role", "")
        is_modal = (
            "modal" in _tokens(class_name)
            or "modal" in element_id.lower()
            or element_id.lower().startswith("m-")
            or role.lower() == "dialog"
        )
        if not is_modal:
            continue
        rows.append({
            "id": element_id,
            "tag": el.tag,
            "class": class_name,
            "role": role,
            "line": el.line,
        })
    return sorted(rows, key=lambda row: (row["id"], row["line"], row["class"]))


def _collect_sub_sections(elements: list[Element]) -> list[dict[str, Any]]:
    rows = []
    for el in elements:
        element_id = el.attrs.get("id", "")
        class_name = el.attrs.get("class", "")
        class_tokens = _tokens(class_name)
        looks_like_section = (
            element_id.startswith(("sec-", "asec-", "subsec-", "admin-sec-"))
            or "sub-section" in class_tokens
            or "admin-section" in class_tokens
            or el.tag == "section"
        )
        if not looks_like_section:
            continue
        rows.append({
            "id": element_id,
            "tag": el.tag,
            "class": class_name,
            "line": el.line,
        })
    return sorted(rows, key=lambda row: (row["id"], row["line"], row["tag"]))


def _collect_css_selectors(style_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for block in style_blocks:
        css = _strip_css_comments(block["text"])
        offset_line = int(block["line"])
        for selector, rel_line in _iter_css_selectors(css):
            key = (selector, offset_line + rel_line)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"selector": selector, "line": offset_line + rel_line})
    return sorted(rows, key=lambda row: (row["selector"], row["line"]))


def _iter_css_selectors(css: str):
    depth = 0
    token_start = 0
    line = 0
    at_rule_stack: list[str] = []
    i = 0
    while i < len(css):
        ch = css[i]
        if ch == "\n":
            line += 1
        if ch == "{":
            prelude = css[token_start:i].strip()
            if prelude.startswith("@"):
                at_rule_stack.append(prelude.split(None, 1)[0].lower())
            elif depth == len(at_rule_stack):
                for selector in _split_selectors(prelude):
                    if selector:
                        yield selector, line
            depth += 1
            token_start = i + 1
        elif ch == "}":
            depth = max(0, depth - 1)
            if at_rule_stack and depth < len(at_rule_stack):
                at_rule_stack.pop()
            token_start = i + 1
        i += 1


def _split_selectors(prelude: str) -> list[str]:
    selectors = []
    current = []
    paren_depth = 0
    for ch in prelude:
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        if ch == "," and paren_depth == 0:
            selectors.append(" ".join("".join(current).split()))
            current = []
        else:
            current.append(ch)
    if current:
        selectors.append(" ".join("".join(current).split()))
    return [s for s in selectors if s and not s.startswith("@")]


def _collect_js_functions(script_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for block in script_blocks:
        text = block["text"]
        base_line = int(block["line"])
        for declaration_type, pattern in _JS_PATTERNS:
            for match in pattern.finditer(text):
                name = match.group(1)
                line = base_line + text[:match.start()].count("\n")
                key = (name, declaration_type, line)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({
                    "name": name,
                    "declaration": declaration_type,
                    "line": line,
                })
    return sorted(rows, key=lambda row: (row["name"], row["line"], row["declaration"]))


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _tokens(class_name: str) -> set[str]:
    return {token.strip().lower() for token in str(class_name or "").split() if token.strip()}


def _compact(value: str, limit: int = 240) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "..."


def _repo_relative(path: Path) -> str:
    return str(Path(path).resolve().relative_to(REPO_ROOT)).replace("\\", "/")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_HTML)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--stdout", action="store_true", help="Print JSON instead of writing the output file.")
    args = parser.parse_args(argv)

    inventory = build_inventory(args.input)
    rendered = json.dumps(inventory, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.stdout:
        print(rendered, end="")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(f"Wrote {_repo_relative(args.output)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
