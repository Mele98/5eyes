"""PK-06: zentrale Liste verbotener Muster in Kunden-PDFs.

Eine Quelle fuer alle Text-Guards (Fixture-Test ``test_pk69_customer_pdf_layout``
und Live-Guard ``test_livetest_kn3_b_customer_pdf_guard``). Die Liste wird nur
erweitert, nie gelockert: jeder Eintrag steht fuer einen Befund, der im
Kundendokument nicht mehr vorkommen darf (interne Kennung, Arbeitsanweisung an
den Berater, Rohformat, Fachjargon).
"""
from __future__ import annotations

import re

#: (Name, Muster, Begruendung). Muster gelten auf dem extrahierten Seitentext.
CUSTOMER_PDF_FORBIDDEN_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("audit-label", r"\bAudit:", "interner Prüfwert im Fuss («Audit: n/a» / Rohhash)"),
    ("unsealed-decision", r"keiner versiegelt", "interner Zustand des Beratungsentscheids"),
    ("not-deliverable", r"nicht auslieferbar", "interner Auslieferungsstatus"),
    ("admin-path", r"Admin\s*>", "Arbeitsanweisung an den Berater (Menüpfad)"),
    ("annual-returns", r"Annual-Returns", "interner Datenbegriff"),
    ("administration", r"\bAdministration\b", "Arbeitsanweisung an den Berater"),
    ("maintain-instruction", r"\bpflegen\b", "Arbeitsanweisung an den Berater («… pflegen»)"),
    ("create-entry", r"Eintrag anlegen", "Arbeitsanweisung an den Berater"),
    ("advisor-placeholder", r"zu ergänzen", "Platzhalter «vom Berater zu ergänzen»"),
    ("exposure", r"Exposure", "Fachjargon statt Kundensprache"),
    ("wealth-index", r"Wealth-", "interner Begriff «Wealth-Index/-Pfad/-Daten»"),
    ("dca-ref", r"dca-w\d", "interne Kennung"),
    ("fx-basis-hash", r"FX-Basis\s+[0-9a-f]{6,}", "interner Hash der Wechselkursbasis"),
    ("percent-without-space", r"\d%", "Rohformat «40.0%» statt «40.0 %»"),
    ("band-raw-format", r"\(Band:", "Rohformat «(Band: 60.0%-75.0%)»"),
    ("zero-start-capital", r"Startkapital:?\s*CHF 0\b", "gesperrter Backtest zeigt kein Startkapital CHF 0"),
    # Produkt-/Klassennamen wie «Obligationen Global Hedged» und die Anlageform
    # «Hedge-Fonds» / «Hedge Funds» sind Eigennamen, kein Beratungstext.
    ("hedging", r"Hedging|\bHedge\b(?!-Fonds| Funds)", "Fachjargon statt «Absicherung»"),
)

_COMPILED = tuple((name, re.compile(pattern), why) for name, pattern, why in CUSTOMER_PDF_FORBIDDEN_PATTERNS)


def forbidden_hits(text: str) -> list[str]:
    """Treffer als «name: …Ausschnitt… (Begruendung)», leer ohne Befund."""
    hits: list[str] = []
    flat = " ".join((text or "").split())
    for name, pattern, why in _COMPILED:
        for match in pattern.finditer(flat):
            start = max(0, match.start() - 40)
            hits.append(f"{name}: …{flat[start:match.end() + 40]}… ({why})")
    return hits
