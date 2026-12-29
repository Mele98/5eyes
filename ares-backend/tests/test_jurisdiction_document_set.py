"""X3 (OPTIMIZATION): DocumentSet fuer Rechts- und Pflichttexte.

Belegt:
- Vorher == nachher je Schluessel: ``BEFORE_DIGESTS`` wurde auf dem
  Ausgangs-SHA (X1, 2706c349) aus den damaligen Kernkonstanten bzw.
  -Literalen erzeugt (footer.FIDLEG_DISCLAIMER, Deckblatt-Literale von
  pdf/documents/cost_disclosure.py). Jeder Pack-Text muss
  diesen Digest byte-genau treffen, und es gibt keinen ungeprueften
  Schluessel.
- Footer und Kostenausweis-Deckblatt lesen zur Laufzeit ueber das
  DocumentSet; static_texts bleibt Kern-Konstante (kein Fan-out 0->1).
- DocumentSet-Conformance: jede Locale vollstaendig, keine leeren Texte,
  unbekannte Schluessel/Locales fail-closed, Loader weist ungueltige
  Dateien ab, Inhalts-Hash gepinnt.
- ``legal_basis`` ist ein reiner Lese-Alias; Antworten/OpenAPI unveraendert.
- Desktop-Bundle enthaelt jede YAML-Datei des Pakets.

Keine Datenbank, kein App-Start.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from jurisdictions.documents import (
    DocumentKeyError,
    PackDocumentSet,
    default_documents,
    document_paths,
    documents_for,
    load_document_set,
)
from jurisdictions.registry import PACKS_ROOT, PackRegistryError, default_registry

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BUILD_BACKEND_SCRIPT = BACKEND_ROOT.parent / "ares-desktop" / "scripts" / "build-backend.js"

# Erzeugt auf X1 (2706c349) aus den bisherigen Konstanten/Literalen:
# sha256 ueber json.dumps(wert, ensure_ascii=False, separators=(",", ":")),
# Tupel als Listen. Nie anpassen, um einen Test gruen zu machen: ein
# abweichender Digest ist eine Textaenderung.
BEFORE_DIGESTS = {
    "legal.footer.disclaimer": "sha256:08b31b18f1330ba1154981b0b71c6f0734adb8d77b3b1b59516107977916b876",
    "cost_disclosure.cover.title": "sha256:7c8051b8bf43178ae61344b0d6159b30467b99933987499186af79caa344485b",
    "cost_disclosure.cover.subtitle": "sha256:8de8dd79369239fdc7dac30ac43fcaf4774dcd3350e108bb336801a3d4d0e701",
    "cost_disclosure.cover.focus_points": "sha256:6b5ef1b1e47d3812287bf909a079d7620646e9e78640ef74b91f5ac323e0930a",
    # H7 N-884-03: neue Schluessel (Fusszeile je Mandatstyp); Erstfassung.
    "legal.footer.disclaimer.vermoegensverwaltung": "sha256:3f5335adcd97ffb7a338793b24752a7ff7845792d0925bdc17a8a9c59a9b08cc",
    "legal.footer.disclaimer.anlageberatung": "sha256:e400049f30a19b645ff37b286bccb56158548c6c48d7154228725f2c5e65b459",
    "legal.footer.disclaimer.finanzplanung": "sha256:0e67a630601486a6377ee9f0fe4f12b9f83bc334d72f52aabe0adb2a6f2c3f34",
    "legal.footer.disclaimer.reporting": "sha256:cc3a59375243c559e3e446797b3ebfede9e3e482af4bac5a948479bb39f225df",
    # H8 N-890-07: neue Fusszeile der Kundeninformation (eigener Dokumenttyp).
    "legal.footer.disclaimer.kundeninformation": "sha256:1e3d35d276e489a99ddfe6bca333770de94e389ca03278ed530214b07a09e71b",
}

# N-856-2 (Pruefrunde #856, Dok. 86): deklariertes Text-Aenderungsregister.
# BEFORE_DIGESTS bleibt der unveraenderte X1-Extraktionsbeweis; eine bewusste
# Textaenderung wird HIER mit Von-Digest (= BEFORE), Nach-Digest, Grund und
# Referenz eingetragen statt BEFORE zu ueberschreiben. Paket ist ``draft``
# (approvals: []), eingefrorene Dokumente referenzieren den Text-Hash nicht
# -> Paketversion bleibt 1.0.0.
DECLARED_TEXT_CHANGES = {
    "legal.footer.disclaimer": {
        "from": "sha256:08b31b18f1330ba1154981b0b71c6f0734adb8d77b3b1b59516107977916b876",
        "to": "sha256:8bd110ba5904aa063f84d1f13baac24c114c1519c5ec2b59cae70a2a49499145",
        "reason": (
            "H7 N-884-03: Fusszeile kennzeichnete jede Dienstleistung als "
            "'Anlageberatung' nach FIDLEG; jetzt neutral, Varianten je Mandatstyp "
            "unter footer.disclaimer.<typ>. Codex H-355 (Zusatz): 'der mit Ihnen "
            "vereinbarten Dienstleistung' ist eine Tatsachenbehauptung ohne "
            "Nachweis -> 'der Information im Rahmen der Beratung'"
        ),
        "ref": "H-147 / N-884-03; H-355",
    },
    "legal.footer.disclaimer.vermoegensverwaltung": {
        "from": "sha256:3f5335adcd97ffb7a338793b24752a7ff7845792d0925bdc17a8a9c59a9b08cc",
        "to": "sha256:4ac0e7b9269bf9d2ef9de4ecac454b48a62236f390840486e0a586614d3837d3",
        "reason": "Codex H-355 (Zusatz): 'im Rahmen des Vermögensverwaltungsauftrags' behauptet einen Auftrag ohne Nachweis -> 'im Rahmen der Vermögensverwaltung'",
        "ref": "H-355",
    },
    "legal.footer.disclaimer.anlageberatung": {
        "from": "sha256:e400049f30a19b645ff37b286bccb56158548c6c48d7154228725f2c5e65b459",
        "to": "sha256:e87559643e5d4b6a0c9d82979ff5cdf4770a93a5e0c82e47aec62bd2707bbc2f",
        "reason": "Codex H-355 (Zusatz): 'im Rahmen des Anlageberatungsauftrags' behauptet einen Auftrag ohne Nachweis -> 'im Rahmen der Anlageberatung'",
        "ref": "H-355",
    },
    "legal.footer.disclaimer.finanzplanung": {
        "from": "sha256:0e67a630601486a6377ee9f0fe4f12b9f83bc334d72f52aabe0adb2a6f2c3f34",
        "to": "sha256:a7b469fd58472b5e8bf7314ea990b20a52be2103a09e2ece9f0c02e93be41d16",
        "reason": "Codex H-355 (Zusatz): 'im Rahmen des Finanzplanungsauftrags' behauptet einen Auftrag ohne Nachweis -> 'im Rahmen der Finanzplanung'",
        "ref": "H-355",
    },
    "legal.footer.disclaimer.reporting": {
        "from": "sha256:cc3a59375243c559e3e446797b3ebfede9e3e482af4bac5a948479bb39f225df",
        "to": "sha256:d71e88f42692b7a5f4f94ee6e29ed2d869d6b1b735c9daec867815a0c0d643ce",
        "reason": "Codex H-355 (Zusatz): 'im Rahmen des Reporting-Auftrags' behauptet einen Auftrag ohne Nachweis -> 'im Rahmen des Reportings'",
        "ref": "H-355",
    },
    "cost_disclosure.cover.focus_points": {
        "from": "sha256:6b5ef1b1e47d3812287bf909a079d7620646e9e78640ef74b91f5ac323e0930a",
        "to": "sha256:1199fce45a7fcaf2b9e18f4e347d878d9d3d4fb56d20963b60e10f38785f9128",
        "reason": (
            "PO-17: Transaktionskosten auf den Umschlag; Deckblatt neutral "
            "'Transaktionen der Umsetzung bzw. Umschichtung' statt 'Erstumsetzung'. "
            "KN3-B / N-917R2-04: 'Depotgebühren' mit echtem Umlaut statt 'Depotgebuehren'"
        ),
        "ref": "H-120 / N-856-2; H-170 / N-917R2-04",
    },
}


def _expected_digest(key: str) -> str:
    change = DECLARED_TEXT_CHANGES.get(key)
    return change["to"] if change else BEFORE_DIGESTS[key]


# Gepinnter Inhalts-Hash aller CH-Texte (jede Textaenderung ist sichtbar).
# H-355 (Codex, Zusatz Fusszeilen): footer.disclaimer(.<typ>) neutral, siehe DECLARED_TEXT_CHANGES.
CH_DOCUMENTS_HASH = "sha256:38084802e2a07c191c834328d401808ecf2cfdc3ce7aa9543276c7940ceb055b"  # H7 N-884-03, H8 N-890-07, H-170 N-917R2-04, H-355

def _norm(value):
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    return value


def _digest(value) -> str:
    raw = json.dumps(_norm(value), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _type_name(value) -> str:
    if isinstance(value, list):
        return f"list[{type(value[0]).__name__}]"
    return type(value).__name__


# --------------------------------------------------------------------------
# Vorher == nachher
# --------------------------------------------------------------------------


def test_every_pack_text_is_byte_identical_to_the_previous_constant():
    docs = default_documents()
    assert set(docs.keys()) == set(BEFORE_DIGESTS), "jeder Pack-Schluessel braucht einen Vorher-Digest"
    for key in BEFORE_DIGESTS:
        assert _digest(docs.value(key)) == _expected_digest(key), key


def test_declared_text_changes_start_from_the_x1_digest():
    """Ein Registereintrag darf nur eine X1-Fassung ersetzen (keine Kette ohne
    Beleg) und braucht Grund und Referenz."""
    for key, change in DECLARED_TEXT_CHANGES.items():
        assert key in BEFORE_DIGESTS, key
        assert change["from"] == BEFORE_DIGESTS[key], key
        assert change["to"] != change["from"], key
        assert change["reason"].strip() and change["ref"].strip(), key


def test_ch_documents_hash_is_pinned():
    assert default_documents().documents_hash == CH_DOCUMENTS_HASH


def test_static_texts_stay_core_constants_without_pack_import():
    # Entscheid zu X3: static_texts bleibt Kern-Konstante (kein Fan-out 0->1),
    # deshalb keine Kopie der Texte im Pack (keine zweite Wahrheit).
    import ast

    source = (BACKEND_ROOT / "services" / "pdf" / "components" / "static_texts.py").read_text(encoding="utf-8")
    imported = [
        node.module for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and node.module
    ]
    assert not any(m.startswith("jurisdictions") for m in imported), imported
    assert not any(key.startswith("strategy_report.") or key.startswith("legal.disclaimer.") for key in default_documents().keys())


def test_footer_constant_and_runtime_text_come_from_the_document_set(monkeypatch):
    footer = importlib.import_module("services.pdf.components.footer")
    assert footer.FIDLEG_DISCLAIMER == default_documents().text("legal.footer.disclaimer")
    assert _digest(footer.FIDLEG_DISCLAIMER) == _expected_digest("legal.footer.disclaimer")

    class _Canvas:
        def __init__(self):
            self.strings = []

        def getPageNumber(self):
            return 1

        def drawString(self, _x, _y, text):
            self.strings.append(text)

        drawRightString = drawString

        def __getattr__(self, _name):
            return lambda *a, **k: None

    import datetime as _dt

    ctx = SimpleNamespace(audit_hash="ab" * 10, report_date=_dt.date(2026, 1, 15))
    expected = footer.FIDLEG_DISCLAIMER + " Erstellt am 15.01.2026."
    canvas = _Canvas()
    footer.make_footer_callback(ctx)(canvas, None)
    # Live-Test 2026-11: Pflichttext vollstaendig (umgebrochen, nie gekuerzt);
    # die Disclaimer-Zeilen stehen vor "Seite N".
    def _disclaimer(strings):
        return " ".join(strings[:next(i for i, t in enumerate(strings) if t.startswith("Seite "))])

    assert _disclaimer(canvas.strings) == expected

    # Laufzeit-Lookup ueber das DocumentSet (nicht ueber die Modulkonstante).
    stub = SimpleNamespace(text=lambda key: f"<{key}>")
    monkeypatch.setattr(footer, "default_documents", lambda: stub)
    canvas = _Canvas()
    footer.make_footer_callback(ctx)(canvas, None)
    assert _disclaimer(canvas.strings) == "<legal.footer.disclaimer> Erstellt am 15.01.2026."


def test_cost_disclosure_cover_reads_title_subtitle_and_articles_from_the_document_set(monkeypatch):
    module = importlib.import_module("services.pdf.documents.cost_disclosure")
    captured = {}

    def _cover(ctx, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(module, "make_single_report_cover", _cover)
    monkeypatch.setattr(module, "make_provisional_notice_flowables", lambda *a, **k: [])
    monkeypatch.setattr(module, "build_kostenausweis_flowables", lambda *a, **k: [])
    monkeypatch.setattr(module, "make_advisory_styles", lambda: {})
    ctx = SimpleNamespace(base_currency="CHF", provisional_notice=None)
    data = SimpleNamespace(advisory_wealth_rappen=0, mandate_number="M-1", payload={})
    module.build_cost_disclosure_flowables(ctx, data)

    assert _digest(captured["title"]) == BEFORE_DIGESTS["cost_disclosure.cover.title"]
    assert _digest(captured["subtitle"]) == BEFORE_DIGESTS["cost_disclosure.cover.subtitle"]
    assert _digest(captured["focus_points"]) == _expected_digest("cost_disclosure.cover.focus_points")
    assert isinstance(captured["focus_points"], list)


    # Quelle (Vorpruefung B-8): der Digest-Vergleich allein bliebe auch mit
    # wieder eingesetzten Literalen gruen. Mit Sentinel-Texten im DocumentSet
    # muss das Deckblatt genau diese Sentinels zeigen.
    sentinel = SimpleNamespace(
        text=lambda key: f"<{key}>",
        paragraphs=lambda key: (f"<{key}#1>", f"<{key}#2>"),
    )
    monkeypatch.setattr(module, "default_documents", lambda: sentinel)
    captured.clear()
    module.build_cost_disclosure_flowables(ctx, data)
    assert captured["title"] == "<cost_disclosure.cover.title>"
    assert captured["subtitle"] == "<cost_disclosure.cover.subtitle>"
    assert captured["focus_points"] == [
        "<cost_disclosure.cover.focus_points#1>",
        "<cost_disclosure.cover.focus_points#2>",
    ]


def test_x1_reference_fingerprint_is_unchanged():
    # Die X1-Referenzen (u.a. FIDLEG_DISCLAIMER, DISCLAIMER_TEXT) zeigen
    # weiterhin auf dieselben Werte; der X1-Fingerprint bleibt gueltig.
    x1 = importlib.import_module("tests.test_jurisdiction_pack_registry")
    references = importlib.import_module("jurisdictions.ch.references").REFERENCES
    from jurisdictions.registry import content_hash

    assert content_hash(references) == x1.CH_REFERENCES_FINGERPRINT


# --------------------------------------------------------------------------
# DocumentSet-Conformance
# --------------------------------------------------------------------------


@pytest.mark.parametrize("pack", default_registry().all(), ids=lambda p: f"{p.code}@{p.version}")
def test_every_registered_pack_has_complete_texts_for_each_locale(pack):
    docs = documents_for(pack.code, pack.version)
    assert isinstance(docs, PackDocumentSet)
    assert docs.locales == pack.locales
    reference = set(docs.keys(docs.locales[0]))
    for locale in docs.locales:
        assert set(docs.keys(locale)) == reference
        for key in docs.keys(locale):
            value = docs.value(key, locale)
            flat = [value] if isinstance(value, str) else [x for v in value for x in ([v] if isinstance(v, str) else v)]
            assert flat and all(isinstance(x, str) and x.strip() for x in flat), key
            assert not any(marker in x for x in flat for marker in ("TODO", "TBD")), key
    assert docs.locked_namespaces == {key.split(".", 1)[0] for key in reference}


def test_unknown_key_and_locale_fail_closed():
    docs = default_documents()
    with pytest.raises(DocumentKeyError):
        docs.text("legal.does_not_exist")
    with pytest.raises(DocumentKeyError):
        docs.text("legal.footer.disclaimer", "fr-CH")
    with pytest.raises(DocumentKeyError):
        docs.text("cost_disclosure.cover.focus_points")  # Liste, kein Einzeltext
    with pytest.raises(DocumentKeyError):
        docs.paragraphs("legal.footer.disclaimer")
    with pytest.raises(DocumentKeyError):
        docs.pairs("cost_disclosure.cover.focus_points")
    with pytest.raises(DocumentKeyError):
        documents_for("XX")
    with pytest.raises(NotImplementedError):
        docs.template("vertrag", "de-CH")


def test_text_parameters_are_formatted_only_when_given(tmp_path):
    pack, root = _copy_ch_pack(tmp_path)
    (root / "ch" / "documents" / "de-CH" / "extra.yaml").write_text(
        'namespace: extra\ntexts:\n  "greeting": "Guten Tag {name}"\n'
        '  "terms": [["A", "Erklaerung A"], ["B", "Erklaerung B"]]\n',
        encoding="utf-8",
    )
    docs = load_document_set(pack, root)
    assert docs.pairs("extra.terms") == (("A", "Erklaerung A"), ("B", "Erklaerung B"))
    assert docs.text("extra.greeting") == "Guten Tag {name}"
    assert docs.text("extra.greeting", name="Ares") == "Guten Tag Ares"


def _copy_ch_pack(tmp_path):
    root = tmp_path / "packs"
    shutil.copytree(PACKS_ROOT / "ch" / "documents", root / "ch" / "documents")
    return default_registry().latest("CH"), root


def _write(root, name, body):
    (root / "ch" / "documents" / "de-CH" / name).write_text(body, encoding="utf-8")


@pytest.mark.parametrize(
    "name, body, message",
    [
        ("other.yaml", 'namespace: legal\ntexts:\n  "x": "y"\n', "passt nicht zum Dateinamen"),
        ("empty.yaml", 'namespace: empty\ntexts:\n  "x": "  "\n', "leerer Text"),
        ("bad.yaml", 'namespace: bad\ntexts:\n  "x": 3\n', "Wert muss Text"),
        ("extra.yaml", 'namespace: extra\ntexts:\n  "x": "y"\nmore: 1\n', "Schluessel muessen genau"),
        ("none.yaml", "namespace: none\ntexts: {}\n", "nicht-leeres Mapping"),
    ],
)
def test_loader_rejects_invalid_text_files(tmp_path, name, body, message):
    pack, root = _copy_ch_pack(tmp_path)
    _write(root, name, body)
    with pytest.raises(PackRegistryError, match=message):
        load_document_set(pack, root)


def test_loader_requires_every_declared_locale_with_identical_keys(tmp_path):
    from dataclasses import replace

    pack, root = _copy_ch_pack(tmp_path)
    two_locales = replace(pack, locales=("de-CH", "fr-CH"))
    with pytest.raises(PackRegistryError, match="Locale 'fr-CH'"):
        load_document_set(two_locales, root)
    shutil.copytree(root / "ch" / "documents" / "de-CH", root / "ch" / "documents" / "fr-CH")
    assert load_document_set(two_locales, root).locales == ("de-CH", "fr-CH")
    (root / "ch" / "documents" / "fr-CH" / "legal.yaml").write_text(
        'namespace: legal\ntexts:\n  "footer.disclaimer": "x"\n  "only.in.fr": "y"\n', encoding="utf-8"
    )
    with pytest.raises(PackRegistryError, match="weicht in Schluesseln ab"):
        load_document_set(two_locales, root)


def test_documents_hash_ignores_yaml_formatting(tmp_path):
    pack, root = _copy_ch_pack(tmp_path)
    for path in (root / "ch" / "documents" / "de-CH").glob("*.yaml"):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        path.write_text("# anderer Kommentar\n" + yaml.safe_dump(raw, allow_unicode=True, width=60), encoding="utf-8")
    assert load_document_set(pack, root).documents_hash == default_documents().documents_hash


# --------------------------------------------------------------------------
# legal_basis-Alias, Importgrenzen, Desktop-Bundle
# --------------------------------------------------------------------------


def test_legal_basis_is_a_read_alias_that_is_not_serialized():
    from schemas.cost_disclosure import CostDisclosureResponse

    assert "legal_basis" not in CostDisclosureResponse.model_fields
    assert "legal_basis" not in json.dumps(CostDisclosureResponse.model_json_schema())
    assert CostDisclosureResponse.legal_basis.fget is not None
    probe = SimpleNamespace(fidleg_basis="Art. 8/9 FIDLEG; Art. 8/14 FIDLEV")
    assert CostDisclosureResponse.legal_basis.fget(probe) == probe.fidleg_basis


@pytest.fixture(scope="module")
def ratchet_gate():
    name = "check_architecture_ratchets_for_documents"
    spec = importlib.util.spec_from_file_location(name, BACKEND_ROOT / "scripts" / "check_architecture_ratchets.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
        yield mod
    finally:
        sys.modules.pop(name, None)


def test_document_set_imports_nothing_outside_the_package(ratchet_gate):
    fan_out = ratchet_gate.measure(ratchet_gate.scan_backend())["fan_out"]
    targets = fan_out.get("jurisdictions.documents", [])
    assert targets and all(t.startswith("jurisdictions") for t in targets), targets
    assert "jurisdictions.ch.references" not in targets


def test_desktop_bundle_ships_every_pack_yaml():
    script = BUILD_BACKEND_SCRIPT.read_text(encoding="utf-8")
    yaml_files = sorted(
        p for p in PACKS_ROOT.rglob("*.yaml") if not any(part.startswith(("_", ".")) for part in p.relative_to(PACKS_ROOT).parts)
    )
    assert set(document_paths()) <= set(yaml_files)
    listed = re.search(r"const jurisdictionPackManifests = \[(.*?)\];", script, re.DOTALL)
    assert listed, "Liste jurisdictionPackManifests fehlt in build-backend.js"
    for path in yaml_files:
        rel = path.relative_to(BACKEND_ROOT).as_posix()
        assert f"'{rel}'" in listed.group(1), f"{rel} fehlt als --add-data in build-backend.js"
