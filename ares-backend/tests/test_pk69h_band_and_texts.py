"""pk69h: Bandregel, Berichtssumme, Mandatstyp-Texte und Zuerich-Tag (A1182e).

P2-4  EINE Bandregel (``band_pct_texts``/``band_ist_texts``, Python = JS) fuer
      Bericht, Depotcheck, Drift-Tabelle, App und Publikation. Golden der Bandtexte
      (Python UND JS gegen dieselben Literale). Status aus bp; sieht die Anzeige
      anders aus als der Status -> 2 Nachkommastellen.
P3-5  Vermoegensverwaltung ohne «Beratungsgespräch», «Berater», «Beratungsvermögen».
P3-7  Punktband 305.0 == 305 (Python wie JS).
P3-8  Abweichungskasten unter der Tabelle oder auf der naechsten Inhaltsseite.
P3-9  «heute» im Vertragsformular = Zuercher Kalendertag.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"

#: Golden der Bandtexte: (Funktion, Argumente) -> erwartete Texte. Neu mit pk69h;
#: dieselben Literale fuer Python und JS.
BAND_GOLDEN = [
    (("pct", "3.0 %", 305, 305, 305), ["3.0 %", "3.0 %"]),
    (("pct", "3.0 %", "305.0", 305, "305"), ["3.0 %", "3.0 %"]),  # P3-7: 305.0 == 305
    (("pct", "3.1 %", 305, 305, 305), ["3.1 %", "3.1 %"]),
    (("pct", "50.0 %", 5000, 4000, 6000), ["40.0 %", "60.0 %"]),
    (("pct", "12.3 %", 1234, 1001, 1499), ["10.0 %", "15.0 %"]),  # aussen gerundet
    (("pct", "7.0 %", 700, None, 900), ["—", "—"]),
    (("ist", "50.2 %", 5021, "50.0 %", 5000, 4000, 5020, False),
     {"ist": "50.21 %", "min": "40.00 %", "max": "50.20 %", "precise": True}),  # Anzeige sagt «im Band»
    (("ist", "50.2 %", 5019, "50.0 %", 5000, 4000, 5020, True),
     {"ist": "50.2 %", "min": "40.0 %", "max": "50.2 %", "precise": False}),
    (("ist", "39.9 %", 3994, "45.0 %", 4500, 3995, 5000, False),  # aussen gerundet: 39.9 «im Band»
     {"ist": "39.94 %", "min": "39.95 %", "max": "50.00 %", "precise": True}),
    (("ist", "39.8 %", 3984, "45.0 %", 4500, 3995, 5000, False),
     {"ist": "39.8 %", "min": "39.9 %", "max": "50.0 %", "precise": False}),
    (("ist", "39.9 %", 3994, "45.0 %", 4500, 3991, 5000, False),
     {"ist": "39.94 %", "min": "39.91 %", "max": "50.00 %", "precise": True}),
    (("ist", "70.0 %", 7001, "65.0 %", 6500, 6000, 7000, False),
     {"ist": "70.01 %", "min": "60.00 %", "max": "70.00 %", "precise": True}),  # Lehre H-351
]


def _py(case):
    from core.presentation_rounding import band_ist_texts, band_pct_texts

    fn, *args = case
    if fn == "pct":
        return list(band_pct_texts(*args))
    return band_ist_texts(*args)


@pytest.mark.parametrize("case,expected", BAND_GOLDEN, ids=[str(i) for i in range(len(BAND_GOLDEN))])
def test_band_golden_python(case, expected):
    assert _py(case) == expected


def test_band_golden_javascript_equals_python():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        "const R=require(process.argv[1]);const cases=JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(cases.map(([c])=>{const [fn,...a]=c;"
        "if(fn==='pct')return R.bandPctTexts(a[0],a[1],a[2],a[3],1,{typography:'plain'});"
        "return R.bandIstTexts(a[0],a[1],a[2],a[3],a[4],a[5],a[6],1,{typography:'plain'});})));"
    )
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "presentation-rounding.js"),
                           json.dumps([[list(c)] for c, _ in BAND_GOLDEN])],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [e for _, e in BAND_GOLDEN]


def test_one_band_rule_in_every_channel():
    """Waechter: Bericht, Depotcheck, Drift-Tabelle, App und Publikation nutzen die
    eine Regel; keine eigene Bandformel (min/max einzeln formatiert) mehr."""
    backend = Path(__file__).resolve().parents[1]
    uses = {
        backend / "services/pdf/documents/advisory_report.py": "band_pct_texts(",
        backend / "services/pdf/components/depotcheck_soll.py": "band_ist_texts(",
        backend / "services/pdf/components/drift_table.py": "band_ist_texts(",
        FRONTEND / "ares-main-12.js": "AresRounding.bandIstTexts(",
        FRONTEND / "allocation-publication.js": "AresRounding.bandPctTexts(",
    }
    for path, needle in uses.items():
        assert needle in path.read_text(encoding="utf-8"), path.name
    pub = (FRONTEND / "allocation-publication.js").read_text(encoding="utf-8")
    assert "formatBpsPercent(b.band_min_bps)" not in pub
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "fmtPct(b.band_min_bps, 1) + ' – ' + fmtPct(b.band_max_bps, 1)" not in main


def test_report_building_block_targets_sum_to_100():
    """Bericht: Zielquoten der Bausteine apportioniert (Summe exakt 100.0 %), jede im
    angezeigten Band."""
    from core.presentation_rounding import allocation_pct_texts, band_pct_texts

    blocks = {"a": 3333, "b": 3333, "c": 3334}
    shown = allocation_pct_texts(blocks)
    assert sum(float(v.replace("%", "")) for v in shown.values()) == pytest.approx(100.0, abs=1e-9)
    for key, bps in blocks.items():
        lo, hi = band_pct_texts(shown[key], bps, bps - 500, bps + 500)
        assert float(lo.rstrip(" %")) <= float(shown[key].rstrip(" %")) <= float(hi.rstrip(" %"))


def test_report_table_uses_apportioned_targets():
    """pk69i (A1182f P2-B): am Render belegt (ein SOLL-Text je Klasse,
    tests/test_pk69i_a1182f.py::test_report_shows_one_soll_text_per_asset_class);
    hier die Zuordnung der einen Quelle fuer Tabelle und Compliance-Satz."""
    from services.pdf.documents.advisory_report import strategy_target_pct_texts

    blocks = [{"key": "a", "target_bps": 3333}, {"key": "b", "target_bps": 3333}, {"key": "c", "target_bps": 3334}]
    assert strategy_target_pct_texts(blocks) == {"a": "33.3 %", "b": "33.3 %", "c": "33.4 %"}


# ------------------------------------------------------------------ P3-5
@pytest.mark.parametrize("mandate_type,forbidden,required", [
    ("Vermögensverwaltung", ("Beratungsgespräch", "Beratungsvermögen", "Beratung verbal", "für Beratung,"),
     ("Vermögensverwalter", "Verwaltetes Vermögen", "im Gespräch übergebenen")),
    ("Anlageberatung", (), ("Berater", "Beratungsvermögen", "im Beratungsgespräch übergebenen")),
])
def test_role_texts_per_mandate_type(mandate_type, forbidden, required):
    from core.customer_terms import mandate_role_texts

    texts = " ".join(mandate_role_texts(mandate_type).values())
    for word in forbidden:
        assert word not in texts, word
    for word in required:
        assert word in texts, word
    assert "ß" not in texts


def test_components_take_role_texts_from_customer_terms():
    """Keine Rollen-Literale mehr in Deckblatt, Kopf, Vertrag und Beratungsentscheid."""
    backend = Path(__file__).resolve().parents[1]
    for rel, literals in {
        "services/pdf/components/single_report_disclaimer.py": ('["Berater", ctx.advisor_name', '"Beratungsvermögen"'),
        "services/pdf/components/header.py": ("'Beratungsvermögen ",),
        "services/pdf/documents/vertrag.py": ('"Beratungsvermögen",',),
        "services/pdf/documents/contract_signoff.py": ("im Beratungsgespräch übergebenen", "Beratung verbal",
                                                      "für Beratung, Dokumentation"),
    }.items():
        src = (backend / rel).read_text(encoding="utf-8")
        for literal in literals:
            assert literal not in src, (rel, literal)
        assert "mandate_role_texts" in src, rel


# ------------------------------------------------------------------ P3-9
def test_contract_form_today_is_the_zurich_day():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        "global.window=global;require(process.argv[1]);const L=global.AresLocalTime;"
        "console.log(JSON.stringify([L.isoDay(new Date('2026-12-31T23:30:00Z')),"
        "L.isoDay(new Date('2027-06-30T22:30:00Z')),L.isoDay(new Date('2027-01-02T10:00:00Z'))]));"
    )
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "local-time.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ["2027-01-01", "2027-07-01", "2027-01-02"]
    src = (FRONTEND / "advice-contract.js").read_text(encoding="utf-8")
    assert "AresLocalTime.isoDay()" in src and "toISOString().slice(0, 10)" not in src


# ------------------------------------------------------------------ P3-4 / P2-2 (App)
def test_document_versions_module_asks_before_a_new_version():
    """``document-versions.js``: 409 DOCUMENT_SIGNED_CONTENT_CHANGED -> neue Fassung
    nur nach Bestaetigung (neue_fassung=1); sonst kein zweiter Abruf. Hinweis des
    Servers URL-dekodiert."""
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = r"""
global.window = global; global.document = {readyState: 'complete', getElementById: () => null};
let answer = true, asked = [];
global.uiConfirm = async (o) => { asked.push(o); return answer; };
require(process.argv[1]);
const V = global.AresDocVersions, body = JSON.stringify({detail: {reason_code: 'DOCUMENT_SIGNED_CONTENT_CHANGED', message: 'Inhalt geändert'}});
(async () => {
  const out = [];
  out.push(await V.newVersionPath(409, body, '/m/1/reports/protokoll.pdf'));
  out.push(await V.newVersionPath(409, body, '/m/1/reports/x.pdf?a=1'));
  out.push(await V.newVersionPath(409, body, '/m/1/reports/x.pdf?neue_fassung=1'));
  out.push(await V.newVersionPath(409, JSON.stringify({detail: {reason_code: 'OTHER'}}), '/p'));
  out.push(await V.newVersionPath(500, body, '/p'));
  answer = false; out.push(await V.newVersionPath(409, body, '/p'));
  out.push(V.contractNotice({headers: {get: () => encodeURIComponent('Angaben seit der Unterzeichnung geändert')}}));
  out.push(asked.length, asked[0].okLabel, asked[0].message);
  console.log(JSON.stringify(out));
})();
"""
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "document-versions.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [
        "/m/1/reports/protokoll.pdf?neue_fassung=1", "/m/1/reports/x.pdf?a=1&neue_fassung=1", None, None, None, None,
        "Angaben seit der Unterzeichnung geändert", 3, "Neue Fassung erstellen", "Inhalt geändert"]
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "AresDocVersions.newVersionPath(res.status,_errBody,path)" in main
    assert "AresDocVersions.showNotice(res, show" in (FRONTEND / "advice-contract.js").read_text(encoding="utf-8")


def test_document_versions_module_marks_twin_forms_as_not_a_draft():
    """P3-6 (App): inhaltsgleiches Formular -> «Archivierten Vertrag öffnen» statt
    Vorschau; geaendertes Formular bei unterschriebener Fassung -> «Neue Fassung
    erstellen (PDF)». Der Vergleich kommt vom Server (contract-forms/state)."""
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = r"""
global.window = global; global.document = {readyState: 'complete', getElementById: () => null};
require(process.argv[1]);
function card(){ const btn = {attrs: {}, textContent: 'Vorschau (PDF)', setAttribute(k, v){ this.attrs[k] = v; }};
  const sub = {textContent: 'Beratungsvertrag / Entwurf'};
  return {btn, sub, querySelector: (q) => q.indexOf('advice-contract-preview') >= 0 ? btn : (q === '.rv-output-sub' ? sub : null)}; }
const cards = [card(), card(), card()], opened = [];
const grid = {querySelectorAll: () => cards};
const docs = [{id: 'twin', document_type: 'Beratungsvertrag'}, {id: 'other', document_type: 'Beratungsvertrag'},
              {id: 'head', document_type: 'Beratungsvertrag', has_pdf: true}];
(async () => {
  const st = await AresDocVersions.decorateContractForms(grid, docs, {mandateId: 'm1', docType: 'Beratungsvertrag',
    api: async (p) => { if (p !== '/mandates/m1/contract-forms/state') throw new Error(p);
      return {head_id: 'head', signed: true, equivalent_forms: ['twin']}; },
    openArchived: (id) => opened.push(id)});
  cards[0].btn.onclick({preventDefault(){}});
  console.log(JSON.stringify([st.head_id, cards[0].btn.textContent, cards[0].btn.attrs['data-doc-action'], cards[0].sub.textContent,
    cards[1].btn.textContent, cards[2].btn.textContent, opened]));
})();
"""
    proc = subprocess.run(["node", "-e", script, str(FRONTEND / "document-versions.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == [
        "head", "Archivierten Vertrag öffnen", "advice-contract-open-archived",
        "Beratungsvertrag / inhaltsgleich zur aktuellen Fassung", "Neue Fassung erstellen (PDF)", "Vorschau (PDF)", ["head"]]
