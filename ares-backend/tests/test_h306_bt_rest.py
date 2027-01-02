"""H-306 Restbefunde Backtest (Agent btrest), CIO-Massstab.

Je Abschnitt ein Befund aus der Merkliste btpres (H-284): rote Probe ohne Fix,
Mutationsnachweis im PR-Text.
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import re
import uuid as _uuid
from pathlib import Path

import pytest

from models.mandates import Mandate
from tests.stress_fx_helpers import mark_event_days_observed
from tests.test_h292_bt01_backtest_fx import _annual, _fx, _mandate, _run, sf  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
# d1chf2 (H-354 P2-D): Ein CHF-Mandat rechnet die Obligationen im Stress mit der
# Schweizer Reihe (ohne Jahreswert: Szenario «nicht berechnet»). Die Kurs-Tests
# fuer CHF nehmen deshalb Gewichte ohne Obligationen (Anteil in USD-Aktien),
# damit die Umrechnung weiter die Sperre bzw. die Zahl bestimmt.
BAL_FX = {"equities": 8000, "bonds": 0, "real_estate": 1000, "alternatives": 500, "liquidity": 500}

# ---------------------------------------------------------------------------
# Punkt 7: keine Drittindex-/Anbieternamen im Stress-Katalog (Markenregel).
# ---------------------------------------------------------------------------
_THIRD_PARTY_INDEX_NAMES = re.compile(
    r"MSCI|Bloomberg|HFRX|EPRA|NAREIT|\bSXI\b|S&P|FTSE|\bSPI\b|Euribor|SARON|Global[- ]Agg",
)


def test_stress_catalog_source_names_no_third_party_index():
    text = (BACKEND / "services" / "backtest_stress.py").read_text(encoding="utf-8")
    hits = sorted({m.group(0) for m in _THIRD_PARTY_INDEX_NAMES.finditer(text)})
    assert hits == [], f"Drittindex-Namen in backtest_stress.py: {hits}"


# d1chf3 (H-354 B-3, Owner-Entscheid 30.12.2026): Pflichtangaben zu
# Datenquellen (Indexanbieter SIX, Nationalbank SNB, Referenzsatz SARON) sind
# erlaubt -- die Markenregel gilt fuer Mitbewerber und Vorlagen. Der Waechter
# deckt auch die Kundentexte in core/customer_terms.py ab.
# h357b (Codex C-H357-04): keine allgemeine Markenfreigabe. Jede Nennung ist
# positionsgebunden (Konstante + Pruefwert ihrer Zeichenketten mit dem Namen)
# UND an das belegte Datenfeld samt Fassung gebunden (``_SOURCE_BINDINGS``):
# aendert sich der Text, das Datenfeld oder die Fassung, ist die Ausnahme neu
# zu pruefen. Keine Aussage ueber Nutzungsrechte (Owner-Liste: Lizenz).
_CUSTOMER_TERMS_NAMES = re.compile(
    _THIRD_PARTY_INDEX_NAMES.pattern + r"|\bSIX\b|\bSNB\b|Nareit|Morningstar|Ibbotson|Damodaran|Hartford",
)
_SOURCE_NAME_ALLOWLIST = {
    ("STRESS_REFERENCE_PROXY_SUFFIX", "SIX"): (
        "Quelle der veroeffentlichten Jahreswerte (Stress)",
        "ff208a57dc1cd0d08c408c7ea8d7fccbe6dcb09087b2c707b3c19b98c28b4ce7"),
    ("PROXY_KIND_SUFFIX", "SIX"): (
        "Quelle der veroeffentlichten Jahreswerte (Datenquelle je Reihe)",
        "ddf04c980b2dd9d9221f74bd24d4ca31f74e2112b937429bd95eea1809c841c1"),
    ("DATA_BASIS_KIND_SHORT", "SIX"): (
        "Quelle der veroeffentlichten Jahreswerte (Tabelle Datengrundlage)",
        "0d63493038d405093b342cb538a939dbfdc2db336a1b58d89fda621ebfe87949"),
    ("DATA_BASIS_MODEL_ACCRUAL_BY_SERIES", "SARON"): (
        "Referenzsatz der Liquiditaet CHF (Basis)",
        "d46ed96aafef974a4b231e8165640d9d55302e3ab387d336cef822dc62baee31"),
    ("REFERENCE_SERIES_MEASURE", "SARON"): (
        "Referenzsatz der Liquiditaet CHF (Sperr- und Kuerzungstext)",
        "65992fd0312ca2aee60cf1f1e41664d005d0a8622f2da47c2f156b4a64d71af6"),
    ("STRESS_REFERENCE_MODEL_SUFFIX", "SNB"): (
        "Quelle der Modellreihe Obligationen (Stress)",
        "5ad6626f819790e110a2f53c69b77edb0c7b6e457f7a6d4f703e139639127c69"),
    ("STRESS_BOND_MODEL_NOTE", "SNB"): (
        "Quelle der Modellreihe Obligationen (Stress-Hinweis)",
        "b69c848fcc66fef8cf14645c3fc05d8f2a8c5fd04bb51a88d339ced5eeaf85d8"),
    ("STRESS_BOND_MODEL_REST_NOTE", "SNB"): (
        "Quelle der Modellreihe Obligationen (Stress-Hinweis)",
        "a85c7c2b293e447b21d3de6028646fe793f7f0ce424bd007f18f9ad24b95c4af"),
    ("STRESS_BOND_MODEL_REST_NOTE", "SIX"): (
        "Quelle der veroeffentlichten Jahresrendite (Stress-Hinweis)",
        "a85c7c2b293e447b21d3de6028646fe793f7f0ce424bd007f18f9ad24b95c4af"),
}


def _bound_source_fields() -> dict[str, tuple[str, str]]:
    """Name -> (belegtes Datenfeld, Fassung) aus den versionierten Paketen."""
    from services.market_data.stress_bond_model import load_stress_bond_model
    from services.market_data.symbol_catalog import PROVIDER_SNB, SUB_ASSET_CATALOG, load_reference_package
    ref = load_reference_package()
    model = load_stress_bond_model()
    saron = next(ps for ps in SUB_ASSET_CATALOG["Liquiditaet_CHF"].provider_symbols if ps.provider == PROVIDER_SNB)
    return {
        "SIX": (ref["publisher"], ref["version"]),
        "SNB": (model["source"]["title"], model["version"]),
        "SARON": (SUB_ASSET_CATALOG["Liquiditaet_CHF"].notes, f"{saron.provider}:{saron.symbol}"),
    }


# Gebundene Fassung je Name; eine neue Fassung verlangt eine neue Pruefung.
_SOURCE_BINDINGS = {
    "SIX": "sbi-aaa-bbb-tr.2026-12-29.1",
    "SNB": "snb-rendoblid-d7.2026-12-30.2",
    "SARON": "snb:zirepo/D0(H0)",
}


def customer_terms_source_names(source: str) -> set[tuple[str, str]]:
    """(Konstante bzw. Funktion, Name) jeder Nennung in Zeichenketten."""
    return set(customer_terms_source_literals(source))


def customer_terms_source_literals(source: str) -> dict[tuple[str, str], str]:
    """(Konstante bzw. Funktion, Name) -> Pruefwert der Zeichenketten mit dem Namen."""
    import ast
    import hashlib

    found: dict[tuple[str, str], set[str]] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            owners = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            owners = [node.target.id]
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            owners = [node.name]
        else:
            owners = ["<modul>"]
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                for m in _CUSTOMER_TERMS_NAMES.finditer(sub.value):
                    for owner in owners:
                        found.setdefault((owner, m.group(0)), set()).add(sub.value)
    return {k: hashlib.sha256("\x00".join(sorted(v)).encode("utf-8")).hexdigest() for k, v in found.items()}


def test_customer_terms_name_only_allowlisted_data_sources():
    text = (BACKEND / "core" / "customer_terms.py").read_text(encoding="utf-8")
    found = customer_terms_source_names(text)
    assert found - set(_SOURCE_NAME_ALLOWLIST) == set(), "nicht freigegebene Drittnamen in Kundentexten"
    # Freigabe nur, solange die Nennung noch an dieser Stelle steht.
    assert set(_SOURCE_NAME_ALLOWLIST) - found == set()


def test_customer_terms_source_names_are_bound_to_text_field_and_version():
    """h357b: Position (Pruefwert des Textes), belegtes Datenfeld und Fassung."""
    text = (BACKEND / "core" / "customer_terms.py").read_text(encoding="utf-8")
    literals = customer_terms_source_literals(text)
    for key, (_why, digest) in _SOURCE_NAME_ALLOWLIST.items():
        assert literals[key] == digest, f"Text geaendert, Ausnahme neu pruefen: {key}"
    fields = _bound_source_fields()
    assert {name for _owner, name in _SOURCE_NAME_ALLOWLIST} == set(_SOURCE_BINDINGS) == set(fields)
    for name, (value, version) in fields.items():
        assert re.search(rf"\b{name}\b", value), f"{name} steht nicht im belegten Datenfeld"
        assert version == _SOURCE_BINDINGS[name], f"neue Fassung fuer {name}: Ausnahme neu pruefen"


def test_source_binding_catches_a_changed_text():
    changed = 'STRESS_REFERENCE_PROXY_SUFFIX = "Quelle: SIX, Jahreswerte, in {ccy}"\n'
    got = customer_terms_source_literals(changed)
    assert got[("STRESS_REFERENCE_PROXY_SUFFIX", "SIX")] != _SOURCE_NAME_ALLOWLIST[
        ("STRESS_REFERENCE_PROXY_SUFFIX", "SIX")][1]


@pytest.mark.parametrize("snippet", [
    'NOTICE_X = "Vergleich mit MSCI World"\n',
    'PROXY_KIND_SUFFIX_OLD = {"a": "Quelle: SIX"}\n',
    'def f():\n    return "Daten von Bloomberg"\n',
])
def test_customer_terms_guard_catches_unlisted_names(snippet):
    found = customer_terms_source_names(snippet)
    assert found and not found <= set(_SOURCE_NAME_ALLOWLIST)


# A1210-08 (H-380): der Waechter deckt alle Module, deren Zeichenketten in
# Kundenkanaele (PDF, App-Sichten Backtest/Stress/Depot-Check) fliessen, nicht
# nur core/customer_terms.py -- gross/klein egal, Unicode normalisiert (NFKC),
# Docstrings ausgenommen. Codes ohne Leerzeichen (Anbieter-IDs wie «snb»)
# sind keine Texte. Jede Nennung ist an Datei, Stelle und Textpruefwert gebunden.
_CHANNEL_SOURCE_NAMES = re.compile(rf"\b(?:{_CUSTOMER_TERMS_NAMES.pattern})\b", re.IGNORECASE)
# H-389 (A1210b-07): Regel des Waechters, an EINER Stelle.
#   1. Normalisieren: NFKC, danach alle unsichtbaren Formatzeichen (Unicode Cf:
#      Nullbreite, weiches Trennzeichen U+00AD, Wortverbinder, BOM) entfernen.
#   2. Treffer: der Name als ganzes Wort (gross/klein egal) ODER
#      zusammengeschrieben in Grossschreibung («SIXSwiss», «ÜberSNB», «SNBDaten»).
#   3. Zeichenketten ohne Leerraum sind Codes/IDs nur in Kleinschreibung
#      (``[a-z0-9_.@:/()-]+``: Anbieter «snb», Reihe «snb:zirepo»); sonst
#      zaehlen sie als Text (H-396, A1210c-04: «SNB», «SARON» als Anzeigewert).
#      Codes zaehlen nur zusammengeschrieben («SIXSwissExchange»).
#   1b. (H-396) Homoglyphen: kyrillische/griechische Doppelgaenger lateinischer
#      Buchstaben werden vor dem Vergleich auf Latein abgebildet (Skelett nach
#      UTS #39, beschraenkt auf diese Schriften).
#   1c. (H-396) Zusammengesetzte Texte: Python-Konkatenation (``"S" + "NB"``,
#      implizit, f-String-Teile) und JS-Konkatenation bzw. Template-Teile werden
#      vor der Pruefung zusammengefuegt; JS-Escapes ``\u{...}`` dekodiert.
#   4. SIX, SNB und SARON sind erlaubt, aber nur positionsgebunden:
#      Datei + Konstante/Funktion + Pruefwert der Texte (``_CHANNEL_ALLOWLIST``),
#      in core/customer_terms.py zusaetzlich an Datenfeld und Fassung
#      (``_SOURCE_BINDINGS``), im Frontend an den genauen Text
#      (``_FRONTEND_ALLOWLIST``). Jeder andere Drittname ist nie erlaubt, ausser
#      als interne Katalognotiz, die nie in einen Kundenkanal fliesst (ebenfalls
#      positionsgebunden, Grund im Eintrag).
#   5. Geltungsbereich: alle Kundenkanal-Module, services/pdf/**, der
#      Sub-Asset-Katalog, die NAV-Maske und alle Frontend-Texte
#      (ares-desktop/frontend/*.js und ares.html: Zeichenketten und Textknoten;
#      H-396: auch reporting/src/**/*.ts(x) ohne Tests).
_GLUED_SOURCE_NAMES = re.compile(
    rf"(?:{_CUSTOMER_TERMS_NAMES.pattern.replace(chr(92) + 'b', '')})(?=[A-ZÄÖÜ][a-zäöü])"
    rf"|(?<=[a-zäöü])(?:{_CUSTOMER_TERMS_NAMES.pattern.replace(chr(92) + 'b', '')})(?![a-zäöü])")


# Regel 1b: Doppelgaenger (Kyrillisch, Griechisch) -> Latein.
_CONFUSABLES = str.maketrans({
    **dict(zip("АВЕЅІЈКМНОРСТХУЁЇ", "ABESIJKMHOPCTXYEI")),
    **dict(zip("авеѕіјкмнорстхуёї", "abesijkmhopctxyei")),
    **dict(zip("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", "ABEZHIKMNOPTYX")),
    **dict(zip("αβεικνορτυχ", "abeiknoptux")),
})
_CODE = re.compile(r"[a-z0-9_.@:/()\-]+")


def _guard_text(text: str) -> str:
    import unicodedata
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return text.translate(_CONFUSABLES)


def guard_hits(raw: str) -> list[str]:
    """Namen (gross) in einer Zeichenkette nach der Regel oben."""
    text = _guard_text(raw)
    hits = list(_GLUED_SOURCE_NAMES.finditer(text))
    if not _CODE.fullmatch(text):
        hits += _CHANNEL_SOURCE_NAMES.finditer(text)
    return sorted({m.group(0).upper() for m in hits})


def _python_texts(tree) -> list:
    """Regel 1c: (Knoten, Text) fuer Konstanten UND zusammengesetzte Texte
    (``a + b`` aus Konstanten, f-String-Teile ohne Platzhalter)."""
    import ast

    def _fold(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = _fold(node.left), _fold(node.right)
            return None if left is None or right is None else left + right
        return None

    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append((node, node.value))
        elif isinstance(node, (ast.JoinedStr, ast.BinOp)):
            text = _fold(node)
            if text is not None:
                out.append((node, text))
    return out


_CUSTOMER_CHANNEL_MODULES = (
    "services/trading_calendar.py",            # VENUE_LABELS -> Meldungen
    "services/backtest_stress.py", "services/backtest_data.py", "services/backtest_strategy.py",
    "services/backtest_ab.py",
    "services/optimizer/stress_scenarios.py",
    "services/market_data/stress_bond_model.py",
    "routers/pdf_reports.py",
    "services/market_data/symbol_catalog.py",  # A1210b-07: Katalog (Notizen, Anzeigenamen)
    "routers/nav_history.py", "services/nav_history_import.py",  # A1210b-07: NAV-Maske
)
_CHANNEL_ALLOWLIST = {
    ("services/trading_calendar.py", "CALENDAR_YEAR_SOURCES", "SIX"): (
        "Fundstelle des Handelskalenders (Administration, Quellenbeleg)",
        "a3209032a1c1524643e899fba73cc4048ff34d12193e65093e8bdea3ed732a07"),
    ("services/backtest_data.py", "FX_SOURCE_PRIORITY_VERSION", "SNB"): (
        "Fassungskennung der Kursquellen-Rangfolge (Evidenz, kein Kundentext)",
        "dd3719b247d613e6d17d790edae4f5f83eeb6864a0e9f7214b430d4b808a20ff"),
    # H-396 (Regel 3 strenger): Reihenkennung in der Paketpruefung, kein Kundentext.
    ("services/market_data/stress_bond_model.py", "load_stress_bond_model", "SNB"): (
        "Reihenkennung der Quelle (Pruefung des Modellpakets, kein Kundentext)",
        "4060b71471babae179c0da934c39705a26c75cf0a034bbf1e72264ec839e0651"),
}
# A1210b-07: interne Katalognotizen des Sub-Asset-Katalogs (Herkunft der
# Reihe, Administration). Kundentexte nennen eine Reihe nur ueber
# return_provenance.SUB_ASSET_PROXY_NEUTRAL_NAMES; das prueft
# test_catalog_notes_never_reach_a_customer_channel. Pruefwerte: SUB_ASSET_PINS.
_CATALOG_NOTE_NAMES = ("BLOOMBERG", "MSCI", "SARON", "SNB", "SPI", "SXI")


def _channel_modules() -> list[str]:
    mods = list(_CUSTOMER_CHANNEL_MODULES)
    mods += sorted(str(p.relative_to(BACKEND)).replace("\\", "/")
                   for p in (BACKEND / "services" / "pdf").rglob("*.py"))
    return mods


def channel_source_literals(source: str, rel: str) -> dict[tuple[str, str, str], str]:
    """(Datei, Konstante bzw. Funktion, NAME) -> Pruefwert der Texte mit dem Namen."""
    import ast
    import hashlib

    tree = ast.parse(source)
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    found: dict[tuple[str, str, str], set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            owners = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            owners = [node.target.id]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owners = [node.name]
        else:
            owners = ["<modul>"]
        for sub, value in _python_texts(node):
            if id(sub) not in docstrings:
                for name in guard_hits(value):
                    for owner in owners:
                        found.setdefault((rel, owner, name), set()).add(value)
    return {k: hashlib.sha256("\x00".join(sorted(v)).encode("utf-8")).hexdigest() for k, v in found.items()}


_JS_LITERAL = re.compile(r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`", re.S)


def frontend_source_hits(source: str, rel: str) -> dict[tuple[str, int, str], str]:
    """(Datei, Zeile, NAME) -> Text fuer jede Zeichenkette im Frontend
    (Kommentare ausgenommen). Frontend-Texte kennen keine Ausnahme."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), source, flags=re.S)
    src = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    src = re.sub(r"(?m)(^|[\s;,(){}])//[^\n]*", r"\1", src)
    out: dict = {}
    literals = list(_JS_LITERAL.finditer(src))
    # Regel 1c: Template-Teile ohne Platzhalter zusammenfuegen (`S${''}NB`).
    pieces = [(m.start(), re.sub(r"\$\{[^{}]*\}", "", m.group(0)[1:-1]) if m.group(0)[0] == "`"
               else m.group(0)[1:-1]) for m in literals]
    # Regel 1c: Konkatenation 'S' + 'N' + 'B' (Literale nur durch + getrennt).
    chain_start, chain = None, ""
    for a, b in zip(literals, literals[1:]):
        if re.fullmatch(r"\s*\+\s*", src[a.end():b.start()]):
            chain_start = a.start() if chain_start is None else chain_start
            chain = (chain or a.group(0)[1:-1]) + b.group(0)[1:-1]
            pieces.append((chain_start, chain))
        else:
            chain_start, chain = None, ""
    if rel.endswith((".html", ".tsx")):  # Textknoten (sichtbarer Text ohne Anfuehrungszeichen)
        pieces += [(m.start(1), m.group(1)) for m in re.finditer(r">([^<>]+)<", src)]
    import html as _html
    for start, raw in pieces:
        # JS-Escapes (\\uXXXX, \\u{...}, \\xXX) und HTML-Entitaeten (&shy;, &#8203;) wie im Browser
        text = _html.unescape(re.sub(r"\\u([0-9a-fA-F]{4})|\\u\{([0-9a-fA-F]{1,6})\}|\\x([0-9a-fA-F]{2})",
                                     lambda e: chr(int(e.group(1) or e.group(2) or e.group(3), 16)), raw))
        for name in guard_hits(text):
            out[(rel, name, _guard_text(text).strip())] = src.count("\n", 0, start) + 1
    return out


# Frontend: (Datei, NAME, genauer Text) -> Grund. Eine Aenderung des Textes
# braucht eine neue Pruefung.
_FRONTEND_ALLOWLIST = {
    ("ares.html", "SARON", "SARON / variabel"): "Hypothekartyp (Referenzsatz als Produktart der Hypothek)",
    # H-396 (Regel 3 strenger): Code-Werte ohne Leerraum, kein sichtbarer Text.
    ("ares.html", "SARON", "SARON"): "Wert der Auswahl Hypothekartyp (value=, kein sichtbarer Text)",
    ("openapi.ts", "SARON", "SARON"): "Enum-Wert Hypothekartyp im generierten Schema (kein sichtbarer Text)",
}


def _frontend_files() -> list[Path]:
    front = BACKEND.parent / "ares-desktop" / "frontend"
    reporting = sorted(p for p in (front / "reporting" / "src").rglob("*.ts*")
                       if p.suffix in (".ts", ".tsx") and ".test." not in p.name and "test" not in p.parent.parts)
    return sorted(p for p in front.glob("*.js") if not p.name.endswith(".min.js")) + [front / "ares.html"] + reporting


def test_customer_channel_modules_name_only_allowlisted_sources():
    """A1210-08: SIX/SNB/SARON und Drittnamen in allen Kundenkanal-Modulen."""
    found: dict = {}
    for rel in _channel_modules():
        found.update(channel_source_literals((BACKEND / rel).read_text(encoding="utf-8"), rel))
    catalog = {k: v for k, v in found.items() if k[0] == "services/market_data/symbol_catalog.py"}
    rest = {k: v for k, v in found.items() if k not in catalog}
    assert set(rest) - set(_CHANNEL_ALLOWLIST) == set(), sorted(set(rest) - set(_CHANNEL_ALLOWLIST))
    assert set(_CHANNEL_ALLOWLIST) - set(rest) == set()
    for key, (_why, digest) in _CHANNEL_ALLOWLIST.items():
        assert found[key] == digest, f"Text geaendert, Ausnahme neu pruefen: {key}"
    # Katalog: nur interne Notizen in SUB_ASSET_CATALOG, Pruefwert je Name.
    assert {(owner, name) for _f, owner, name in catalog} == {("SUB_ASSET_CATALOG", n) for n in _CATALOG_NOTE_NAMES}
    assert {name: catalog[("services/market_data/symbol_catalog.py", "SUB_ASSET_CATALOG", name)]
            for name in _CATALOG_NOTE_NAMES} == SUB_ASSET_PINS, "Katalognotiz geaendert: Ausnahme neu pruefen"


SUB_ASSET_PINS = {
    "BLOOMBERG": "b2a29832f72cbf75eb9e47d9c71cf35e37ed6322a988f3c927764f21322771bf",
    "MSCI": "e01f7a86e67816cdbda30e818ad3aa336106227a80f89d63cab4f5c521859057",
    "SARON": "1636294e1e6104d30bc234ce8b99da538091c595e83147102ecc751f0d38d180",
    "SNB": "fb00128cfa5f37e496d314f53410afeb1f107bf5d410ad42cccad4f66e65bb4f",
    "SPI": "29fff6f077e294055351ad45aa17fb5f0fc948a50441f475f902e74ee1a1fa70",
    "SXI": "147583b2284a22cd14f7121c249814a4be8a48b5b537ab69842cc826959609f7",
}


def test_frontend_texts_name_no_data_source():
    """A1210b-07: das Frontend fuehrt keine Drittnamen; Klartexte mit Quelle
    kommen vom Server (z. B. NAV-Maske: terms.calendars). Ausnahme nur
    textgebunden (``_FRONTEND_ALLOWLIST``)."""
    hits: dict = {}
    for path in _frontend_files():
        hits.update(frontend_source_hits(path.read_text(encoding="utf-8"), path.name))
    assert set(hits) == set(_FRONTEND_ALLOWLIST), sorted(set(hits) ^ set(_FRONTEND_ALLOWLIST))[:10]


def test_nav_mask_calendar_labels_come_from_venue_labels():
    from core.customer_terms import NAV_CALENDAR_VENUE_LABEL
    from services.nav_history_import import calendar_choices
    from services.trading_calendar import VENUE_LABELS, VENUE_SIX
    from services.trading_calendar import (
        VALUATION_CALENDAR_DAYS, VENUE_LSE, VENUE_NYSE, VENUE_XETRA, is_known_calendar)
    got = dict(calendar_choices())
    # dieselbe Auswahl wie die fruehere Maskenliste, jede im Import bekannt
    assert list(got) == [VENUE_SIX, VENUE_XETRA, VENUE_LSE, VENUE_NYSE, VALUATION_CALENDAR_DAYS]
    assert all(is_known_calendar(c) for c in got)
    assert got[VENUE_SIX] == NAV_CALENDAR_VENUE_LABEL.format(venue=VENUE_LABELS[VENUE_SIX]) == "Börsentage Schweizer Börse"
    assert not any(guard_hits(v) for v in got.values())
    js = (BACKEND.parent / "ares-desktop" / "frontend" / "nav-import.js").read_text(encoding="utf-8")
    assert "select('calendar', terms.calendars, 'XSWX')" in js and "CALENDARS" not in js


def test_catalog_notes_never_reach_a_customer_channel():
    """A1210b-07: Anzeigename und Notiz des Katalogs liest kein Kundenkanal."""
    pattern = re.compile(r"\.(?:display_name|notes)\b")
    readers = []
    for rel in _channel_modules():
        if rel == "services/market_data/symbol_catalog.py":
            continue
        text = (BACKEND / rel).read_text(encoding="utf-8")
        if "SUB_ASSET_CATALOG" in text and pattern.search(text):
            readers.append(rel)
    assert readers == []


def test_venue_label_is_brand_neutral():
    """A1210-08: der Klartext je Platz (Meldungen in Administration und
    Beratung, trading_calendar.py:94) nennt die Schweizer Boerse ohne Marke."""
    from services.trading_calendar import VENUE_LABELS, VENUE_SIX, venue_label

    assert VENUE_LABELS[VENUE_SIX] == venue_label(VENUE_SIX) == "Schweizer Börse"
    assert not any(_CHANNEL_SOURCE_NAMES.search(v) for v in VENUE_LABELS.values())


@pytest.mark.parametrize("snippet", [
    'VENUE_LABELS = {"XSWX": "SIX Swiss Exchange"}\n',
    'X = "Quelle: six, Jahreswerte"\n',          # gross/klein
    'X = "Quelle: \uff33\uff2e\uff22 Daten"\n',  # Vollbreite -> NFKC
    'def f():\n    return f"Satz {1} SARON ueber Nacht"\n',
])
def test_channel_guard_catches_variants(snippet):
    assert channel_source_literals(snippet, "x.py")


def test_channel_guard_skips_docstrings_and_codes():
    assert channel_source_literals('"""Quelle SNB."""\nPROVIDER = "snb"\n', "x.py") == {}


@pytest.mark.parametrize("text, name", [
    ("Quelle: S\u200bN\u200bB Daten", "SNB"),        # Nullbreite
    ("Quelle: SA\u00adRON ueber Nacht", "SARON"),      # weiches Trennzeichen
    ("Quelle: S\u2060IX Jahreswerte", "SIX"),          # Wortverbinder
    ("Bankwerktage SIXSwiss Exchange", "SIX"),         # zusammengeschrieben
    ("Daten der SNBZentralbank", "SNB"),
    ("DatenSNB ab 1999", "SNB"),
    ("SIXSwissExchange", "SIX"),                       # ohne Leerraum, zusammengeschrieben
    ("Vergleich MSCI\ufeffWorld", "MSCI"),
])
def test_guard_normalizes_invisible_and_glued_forms(text, name):
    assert name in guard_hits(text)
    assert channel_source_literals(f"X = {text!r}\n", "x.py")
    assert frontend_source_hits(f"var x = {text!r};\n", "x.js")


@pytest.mark.parametrize("text", ["Spiel und Spitze", "Sixtus", "snb", "Abschnitt", "Bewertung",
                                  "snb:zirepo/D0(H0)".lower(), "epb@snb.rendoblid"])
def test_guard_keeps_ordinary_words(text):
    assert guard_hits(text) == []


# H-396 (A1210c-04): Luecken des Waechters (Probe des Pruefers).
@pytest.mark.parametrize("snippet", [
    'L = {"snb": "SNB"}\n',                          # Literal ohne Leerraum als Anzeigewert
    'X = "SARON"\n',
    'X = "Quelle: S" + "NB"\n',                      # zerlegt
    'X = ("Quelle: S"\n     "NB")\n',                # implizit verkettet
    'def f(x):\n    return f"Quelle: S{x}NB"\n',      # f-String-Teile
    'X = "Quelle: \u0405NB"\n',                      # kyrillisch S
    'X = "Quelle: S\u039dB"\n',                      # griechisch N
])
def test_channel_guard_closes_the_a1210c_gaps(snippet):
    assert channel_source_literals(snippet, "x.py"), snippet


@pytest.mark.parametrize("source", [
    "var q = 'Quelle: S' + 'NB';\n",
    "var q = 'Quelle: S' + 'N' + 'B';\n",
    "var q = `Quelle: S${''}NB`;\n",
    "var q = 'Quelle: \\u{53}NB';\n",
    "var q = 'SNB';\n",
    "var q = 'Quelle: \u0405NB';\n",
])
def test_frontend_guard_closes_the_a1210c_gaps(source):
    assert frontend_source_hits(source, "x.js"), source


def test_frontend_guard_reads_tsx_text_nodes_and_covers_reporting():
    assert frontend_source_hits("export const A = () => <p>Quelle SNB</p>;\n", "A.tsx")
    names = {p.suffix for p in _frontend_files()}
    assert ".tsx" in names and not any(".test." in p.name for p in _frontend_files())


def test_frontend_guard_catches_the_old_nav_calendar_text():
    old = "var CALENDARS = [['XSWX', 'Bankwerktage SIX Swiss Exchange']];  // Kommentar SNB\n"
    assert set(frontend_source_hits(old, "nav-import.js")) == {
        ("nav-import.js", "SIX", "Bankwerktage SIX Swiss Exchange")}
    html = '<option value="SARON">SARON / variabel</option><p>Quelle S&shy;NB</p>'
    assert set(frontend_source_hits(html, "x.html")) == {("x.html", "SARON", "SARON / variabel"),
                                                         ("x.html", "SARON", "SARON"),  # H-396: Regel 3
                                                         ("x.html", "SNB", "Quelle SNB")}


# ---------------------------------------------------------------------------
# Punkt 2: Zeitraum vor Datenbeginn bzw. nach Datenende -> typisiert abgelehnt
# (nie still gekuerzt); Schnellwahl nur bei vorhandenen Daten.
# ---------------------------------------------------------------------------
_DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")


def _years(SF, first, last, bps=500):
    for y in range(first, last + 1):
        _annual(SF, y, {de: bps for de in _DE}, currency="CHF")


@pytest.mark.parametrize("start,end", [(2000, None), (2000, 2024), (2015, 2026)])
def test_period_before_data_start_is_refused_not_shortened(sf, start, end):  # noqa: F811
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=start, end_year=end, production_mode=False)
    assert res["soll"] is None
    blocked = res["blocked"]
    assert blocked["reason_code"] == "BACKTEST_PERIOD_OUTSIDE_DATA"
    assert blocked["available_start_year"] == 2003 and blocked["available_end_year"] == 2024
    assert "2003–2024" in blocked["message"]
    assert res["available_years"][0] == 2003


def test_period_inside_data_still_runs(sf):  # noqa: F811
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=2008, production_mode=False)
    assert res["soll"] is not None and res["start_year"] == 2008 and res.get("blocked") is None


def test_daily_period_before_data_start_is_refused(sf):  # noqa: F811
    from models.snapshots import AssetClassPriceHistory

    t = _dt.datetime.now(_dt.UTC).isoformat()
    with sf() as s:
        d = _dt.date(2014, 12, 31)
        price = 10000
        while d <= _dt.date(2020, 12, 31):
            if d.weekday() < 5:
                for de in _DE:
                    s.add(AssetClassPriceHistory(id=str(_uuid.uuid4()), asset_class=de, price_date=d.isoformat(),
                                                 close_rappen=price, currency="CHF", source="t",
                                                 provider="test", symbol="SYN", return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",  # H-328: belegte Gesamtrendite
                                                 created_at=t, updated_at=t))
                price += 1
            d += _dt.timedelta(days=1)
        s.commit()
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=2010, resolution="daily", production_mode=False)
    assert res.get("blocked", {}).get("reason_code") == "BACKTEST_PERIOD_OUTSIDE_DATA", res.get("warnings")
    ok = _run(sf, mid, start_year=2016, resolution="daily", production_mode=False)
    assert ok.get("blocked") is None and ok["start_year"] == 2016


def test_app_presets_are_gated_by_available_years():
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    for year in ("2000", "2008"):
        tag = bundle[bundle.index(f"btSetHorizonPreset('{year}')"):]
        tag = tag[:tag.index(">")]
        assert f'data-bt-preset="{year}"' in tag and " disabled" in tag
    view = (BACKEND.parent / "ares-desktop" / "frontend" / "backtest-view.js").read_text(encoding="utf-8")
    assert "function btUpdatePresets(years)" in view and "Nicht verfügbar: Daten erst ab" in view
    body = bundle[bundle.index("function btRender(data){"):]
    body = body[:body.index("\n}\n")]
    assert "btAvailableRange(avail, data)" in body


# ---------------------------------------------------------------------------
# Punkt 1: Stresszahlen in der Referenzwaehrung des Mandats (Kurse des
# Stresszeitraums); ohne Kurse typisiert nicht ausgewiesen, nie ein Lokalwert.
# Orakel: eigene Rechnung aus den Katalog-Eingaben (Werte unten abgeschrieben
# aus der Katalogtabelle = Eingangsdaten) und den gesetzten Kursen.
# ---------------------------------------------------------------------------
# Katalogeingaben (bps) und Notierungswaehrung je Klasse
_GFC = [  # 2008, 2009 -- H-317: belegte Werte (vorher -4200/1000/-3700/-2300/200, 3000/700/3500/1600/50)
    {"equities": -4071, "bonds": 524, "real_estate": -3773, "alternatives": 432, "liquidity": 158},
    {"equities": 2999, "bonds": 593, "real_estate": 2799, "alternatives": 2504, "liquidity": 2},
]
_CCY = {"equities": "USD", "bonds": "USD", "real_estate": "USD", "alternatives": "USD", "liquidity": "CHF"}
# CHF je Einheit (synthetisch)
USD_CHF = {"2007-12-31": 1.1300, "2008-12-31": 1.0600, "2009-12-31": 1.0300,
           "2019-12-31": 0.9680, "2020-03-23": 0.9800, "2020-12-31": 0.8850,
           "2021-12-31": 0.9120, "2022-12-30": 0.9250}
EUR_CHF = {"2007-12-31": 1.6550, "2008-12-31": 1.4850, "2009-12-31": 1.4840,
           "2019-12-31": 1.0870, "2020-03-23": 1.0580, "2020-12-31": 1.0800,
           "2021-12-31": 1.0360, "2022-12-30": 0.9850}


def _seed_fx(SF):
    _fx(SF, "USD", [(d, int(round(r * 10000))) for d, r in USD_CHF.items()])
    _fx(SF, "EUR", [(d, int(round(r * 10000))) for d, r in EUR_CHF.items()])
    mark_event_days_observed(SF)  # A1199-01: Ereignistag beobachtet (wie der Kursabgleich)


def _chf_per(ccy, d):
    if ccy == "CHF":
        return 1.0
    table = USD_CHF if ccy == "USD" else EUR_CHF
    return table.get(d) or table[d.replace("-12-31", "-12-30")]


def _oracle(entries, windows, weights, ref):
    path, peak, mdd = 1.0, 1.0, 0.0
    for entry, (d0, d1) in zip(entries, windows):
        port = 0.0
        for b, w in weights.items():
            r = entry[b] / 1e4
            c = _CCY[b]
            if c != ref and w:
                fx0 = _chf_per(c, d0) / _chf_per(ref, d0)
                fx1 = _chf_per(c, d1) / _chf_per(ref, d1)
                r = (1 + r) * fx1 / fx0 - 1
            port += w / 1e4 * r
        path *= 1 + port
        peak = max(peak, path)
        mdd = max(mdd, (peak - path) / peak)
    return (path - 1) * 1e4, mdd * 1e4


def _replays(SF, mid):
    from services.backtest_stress import compute_stress_replays

    with SF() as s:
        return compute_stress_replays(s, s.get(Mandate, mid))


@pytest.mark.parametrize("ref", ["CHF", "EUR"])
def test_stress_gfc_is_converted_into_reference_currency(sf, ref):  # noqa: F811
    _seed_fx(sf)
    weights = BAL_FX if ref == "CHF" else BAL
    mid = _mandate(sf, base_currency=ref, weights=weights)
    out = _replays(sf, mid)
    gfc = {s["id"]: s for s in out["scenarios"]}["global_financial_crisis_2008"]
    cum, mdd = _oracle(_GFC, [("2007-12-31", "2008-12-31"), ("2008-12-31", "2009-12-31")], weights, ref)
    assert abs(gfc["cumulative_return_bps"] - cum) <= 1, (gfc["cumulative_return_bps"], cum)
    assert abs(gfc["max_drawdown_bps"] - mdd) <= 1, (gfc["max_drawdown_bps"], mdd)
    assert out["reference_currency"] == ref and out["currency_converted"] is True
    assert out["scenario_return_currency"] == "reference_currency_unhedged"
    assert f"in {ref} umgerechnet" in out["currency_note"]


def test_stress_covid_phases_use_phase_rates(sf):  # noqa: F811
    _seed_fx(sf)
    mid = _mandate(sf, base_currency="CHF", weights=BAL_FX)
    covid = {s["id"]: s for s in _replays(sf, mid)["scenarios"]}["covid_2020"]
    entries = [  # H-317: belegte Phasenwerte (exakt auf die Kursfenster)
        {"equities": -3178, "bonds": 66, "real_estate": -3819, "alternatives": 238, "liquidity": -16},
        {"equities": 6989, "bonds": 680, "real_estate": 4884, "alternatives": 2128, "liquidity": -54},
    ]
    cum, mdd = _oracle(entries, [("2019-12-31", "2020-03-23"), ("2020-03-23", "2020-12-31")], BAL_FX, "CHF")
    assert abs(covid["cumulative_return_bps"] - cum) <= 1
    assert abs(covid["max_drawdown_bps"] - mdd) <= 1


def test_stress_without_fx_for_period_is_typed_not_local(sf):  # noqa: F811
    _seed_fx(sf)  # keine Kurse vor 2007 -> Dotcom und 1973/74 nicht umrechenbar
    mid = _mandate(sf, base_currency="CHF", weights=BAL_FX)
    out = _replays(sf, mid)
    shown = {s["id"] for s in out["scenarios"]}
    missing = {u["id"]: u for u in out["unavailable_scenarios"]}
    assert shown == {"global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"}
    assert set(missing) == {"dotcom_2000_2002", "stagflation_1973_1974"}
    assert all(u["reason_code"] == "BACKTEST_FX_RATE_MISSING" and u["message"] for u in missing.values())
    assert "Nicht ausgewiesen: Dotcom-Crash 2000-2002 und Ölkrise + Stagflation 1973-1974" in out["currency_note"]


def test_stress_no_fx_at_all_gives_warning_not_numbers(sf):  # noqa: F811
    mid = _mandate(sf, base_currency="CHF", weights=BAL_FX)
    out = _replays(sf, mid)
    assert out["scenarios"] == [] and len(out["unavailable_scenarios"]) == 5
    assert {u["reason_code"] for u in out["unavailable_scenarios"]} == {"BACKTEST_FX_RATE_MISSING"}
    assert out["warning"] == out["currency_note"]


def test_stress_pure_reference_currency_needs_no_fx(sf):  # noqa: F811
    mid = _mandate(sf, base_currency="CHF", weights={"equities": 0, "bonds": 0, "real_estate": 0,
                                                     "alternatives": 0, "liquidity": 10000})
    out = _replays(sf, mid)
    assert len(out["scenarios"]) == 5 and out["unavailable_scenarios"] == []
    gfc = {s["id"]: s for s in out["scenarios"]}["global_financial_crisis_2008"]
    assert gfc["cumulative_return_bps"] == round(((1.0158 * 1.0002) - 1) * 1e4)  # H-317: Geldmarkt Schweiz belegt


def test_depotcheck_binds_and_prints_the_converted_note(sf):  # noqa: F811
    import inspect

    from services import depot_check_snapshot
    from services.pdf.documents import depotcheck

    src = inspect.getsource(depot_check_snapshot.capture_depot_check_inputs)
    assert '"currency_note": stress_full.get("currency_note")' in src
    assert '"unavailable_scenarios"' in src
    pdf_src = inspect.getsource(depotcheck)
    assert "data.stress_currency_note or stress_legacy_local_note(ctx.base_currency)" in pdf_src


def test_ab_stress_diff_never_fills_missing_side_with_zero():
    from services.backtest_ab import _stress_diff

    a = [{"id": "x", "label": "X", "period": "p", "cumulative_return_bps": -500, "max_drawdown_bps": 600}]
    assert _stress_diff(a, []) == []


def test_stress_stale_year_end_rate_is_not_carried_forward(sf):  # noqa: F811
    # USD-Kurs per Ende 2008 fehlt (letzte Beobachtung 30.11.) -> GFC nicht umrechenbar.
    _fx(sf, "USD", [("2007-12-31", 11300), ("2008-11-30", 10600), ("2009-12-31", 10300)])
    mid = _mandate(sf, base_currency="CHF", weights=BAL_FX)
    out = _replays(sf, mid)
    assert "global_financial_crisis_2008" in {u["id"] for u in out["unavailable_scenarios"]}
    assert "global_financial_crisis_2008" not in {s["id"] for s in out["scenarios"]}


# ---------------------------------------------------------------------------
# Punkt 3: Flachdaten zeigen «0.0 %», nie «-0.0 %» bzw. «+0.0 %» (zentrale
# Formatierung core.presentation_rounding.format_bps_loss_pct).
# ---------------------------------------------------------------------------
def _cell_texts(table) -> str:
    out = []
    for row in table._cellvalues:
        for cell in row:
            out.append(str(getattr(cell, "text", cell)))
    return " | ".join(out)


@pytest.mark.parametrize("bps,expected", [(0, "0.0 %"), (3, "0.0 %"), (4, "0.0 %"), (5, "-0.1 %"),
                                          (1287, "-12.9 %"), (None, "—")])
def test_loss_formatter_never_negative_zero(bps, expected):
    from core.presentation_rounding import format_bps_loss_pct

    assert format_bps_loss_pct(bps) == expected


def test_backtest_metrics_flat_drawdown_is_zero_without_sign():
    from services.pdf.components.backtest_metrics import make_backtest_metrics_table

    flat = {"cagr_bps": 0, "vol_bps": 0, "sharpe_x100": None, "max_drawdown_bps": 0,
            "best_year_bps": 0, "best_year_label": 2019, "worst_year_bps": 0, "worst_year_label": 2020,
            "win_rate_x100": 0, "positive_years": 0, "negative_years": 0, "total_return_bps": 0,
            "start_value_rappen": 100_00, "end_value_rappen": 100_00, "years_count": 5}
    text = _cell_texts(make_backtest_metrics_table(flat, value_basis="index"))
    assert "-0.0" not in text and "+0.0" not in text, text


def test_stress_table_flat_scenario_is_zero_without_sign():
    from services.pdf.components.stress_table import make_stress_table

    rows = [{"id": "x", "label": "Flach", "period": "2020", "cumulative_return_bps": 3,
             "max_drawdown_bps": 0, "recovery_months": None}]
    text = _cell_texts(make_stress_table(rows))
    assert "-0.0" not in text and "+0.0" not in text, text
    assert "0.0 %" in text


def test_depotcheck_negative_formatter_flat_zero():
    from services.pdf.components.depotcheck_soll import _fmt_negative_bps

    assert _fmt_negative_bps(0) == "0.0 %"


# ---------------------------------------------------------------------------
# Punkt 6: Gebuehrenannahme je Mandat (eingefrorene Vereinbarung des
# Empfehlungslaufs der aktuellen Soll-Allokation, wie im Kostenausweis); sonst
# die der Firma, ausdruecklich «nicht mandatsspezifisch».
# ---------------------------------------------------------------------------
_NA = ["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]


def _firm_fee(SF, advisory, custody):
    from models.allocation import OptimizerPolicy

    with SF() as s:
        for pol in s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
            pol.fee_model_json = _json.dumps({"default_advisory_fee_bps": advisory,
                                              "custody_fee_bps": custody, "not_applicable": _NA})
        s.commit()


def _mandate_run(SF, mid, advisory, custody, status="Final", evidence="mandate"):
    """fee6d: ``evidence`` = festgehaltene Herkunft des Laufs: "mandate"
    (Gebuehrenvereinbarung dieses Mandats), "policy" (Kopie der Policy) oder
    None (Altlauf ohne Herkunft)."""
    from core import fee_agreement as _fa
    from models.allocation import TargetAllocation
    from models.clients import Client
    from models.review import RecommendationRun

    t = _dt.datetime.now(_dt.UTC).isoformat()
    fees = _json.dumps({"default_advisory_fee_bps": advisory, "custody_fee_bps": custody, "not_applicable": _NA})
    with SF() as s:
        m = s.get(Mandate, mid)
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        origin = {"mandate": lambda: _fa.run_fee_origin_evidence(_fa.RUN_FEE_SOURCE_MANDATE, "vereinbarung-1", fees,
                                                                 mandate_id=mid),
                  "policy": lambda: _fa.run_fee_origin_evidence(_fa.RUN_FEE_SOURCE_POLICY, ta.policy_id, fees),
                  None: lambda: None}[evidence]()
        s.add(RecommendationRun(
            id=str(_uuid.uuid4()), mandate_id=mid, client_id=m.client_id, target_allocation_id=ta.id,
            policy_id=ta.policy_id, run_type="Initial", result_status=status, created_at=t, updated_at=t,
            created_by=s.get(Client, m.client_id).advisor_id, fee_assumptions_json=fees, fee_origin_json=origin,
        ))
        s.commit()


def _notice(res, key="costs"):
    return next(n["text"] for n in res["required_notices"] if n["key"] == key)


def test_fee_agreement_of_the_mandate_run_is_used(sf):  # noqa: F811
    _years(sf, 2015, 2024)
    a = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _mandate_run(sf, a, 50, 0)
    res = _run(sf, a, start_year=2015, end_year=2024, production_mode=False)
    assert res["strategy_fee_bps"] == 50 and res["fee_source"] == "mandate_recommendation_run"
    assert "Gebührenvereinbarung dieses Mandats" in _notice(res)
    assert "Beratungsgebühr 0.50 %" in _notice(res)


def test_fee_agreement_without_mandate_run_is_labelled_firm_wide(sf):  # noqa: F811
    _years(sf, 2015, 2024)
    b = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    res = _run(sf, b, start_year=2015, end_year=2024, production_mode=False)
    # H-318a F-1: ohne Lauf die Kostenbasis der Strategie (hier deren Policy-
    # Version, die zugleich die heutige ist), nie pauschal die heutige Policy.
    assert res["strategy_fee_bps"] == 120 and res["fee_source"] == "strategy_cost_basis"
    assert "nicht mandatsspezifisch" in _notice(res)


def test_fee_source_reaches_backtest_and_depotcheck_pdf_notices():
    from services.pdf.components.backtest_metrics import backtest_notices

    kw = dict(currency="CHF", resolution_used="annual", strategy_fee_bps=120, fee_basis="fee_agreement",
              benchmark_fee_bps=0, benchmark_present=False,
              fee_components=[{"key": "default_advisory_fee_bps", "label": "Beratungsgebühr", "bps": 120}],
              return_currency="CHF", converted_currencies=(), return_basis_series=None)
    mandate = " ".join(n["text"] for n in backtest_notices(**kw, fee_source="mandate_recommendation_run"))
    firm = " ".join(n["text"] for n in backtest_notices(**kw, fee_source="firm_current_policy"))
    assert "dieses Mandats" in mandate and "nicht mandatsspezifisch" in firm
    import inspect

    from services.pdf.documents import backtest as bt_pdf, depotcheck

    assert "fee_source=data.fee_source" in inspect.getsource(bt_pdf._notices)
    assert 'fee_source=performance.get("fee_source")' in inspect.getsource(depotcheck._performance_notices)


# ---------------------------------------------------------------------------
# Punkt 3 (Nachtrag): Drawdown-Diagramm und Beratungsbericht nutzen ebenfalls
# den zentralen Verlust-Formatierer; kein von Hand vorangestelltes Minus mehr.
# ---------------------------------------------------------------------------
def test_drawdown_chart_axis_label_rounds_to_unsigned_zero():
    from services.pdf.components.drawdown_chart import _fmt_neg_pct

    assert _fmt_neg_pct(30) == "0 %"
    assert _fmt_neg_pct(0) == "0 %"
    assert _fmt_neg_pct(-1500) == "-15 %"


def test_advisory_stress_cell_flat_drawdown_is_unsigned_zero():
    from services.pdf.documents.advisory_report import _stress_drawdown_cell
    from services.pdf.components.advisory_palette import make_advisory_styles

    cell = _stress_drawdown_cell(3, 3, make_advisory_styles())
    label = cell._cellvalues[0][0]
    assert label.text == "0.0 %", label.text


_HAND_MINUS = re.compile(r"""f["']-\{format_bps|["']-["']\s*\+\s*(?:_fmt_pct|format_bps)""")


def test_no_hand_built_minus_before_percent_in_pdf_sources():
    hits = []
    for path in [*(BACKEND / "services" / "pdf").rglob("*.py")]:
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _HAND_MINUS.search(line):
                hits.append(f"{path.relative_to(BACKEND)}:{no}: {line.strip()}")
    assert not hits, hits
