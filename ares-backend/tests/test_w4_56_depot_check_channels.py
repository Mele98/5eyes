"""H-314 W4-5 / W4-6: Kanalparitaet und Versionierung (DepotCheckAnalysisV3).

* API (gespeicherter und Live-Depot-Check), App (``dcRender`` ->
  ``dcRenderKennzahlen``) und PDF zeigen dieselben gespeicherten Saetze des
  Tracking Errors und der Bonitaet -- eine Rechenstelle (services/depot_check).
* V3 bindet die CMA des Tracking Errors (``inputs.cma_hash``,
  ``inputs.correlation_matrix_digest``); Manipulation -> Integritaetsfehler.
* Gespeicherte V1/V2 bleiben lesbar und zeigen beide Kennzahlen als «für
  diesen Depotcheck nicht berechnet» (nie nachgerechnet); Neurendern bitgleich.
* Reporting hat keine Depot-Check-Seite (festgehalten).
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import pytest

# pk69e (A1182b P3-6): Kunden-PDF zeigt den Satz in Kundensprache, App/API den gespeicherten.
from core.customer_terms import customer_term
from models.review import Product, RecommendationPosition
from routers.allocation import get_depot_check
from routers.pdf_reports import _build_depotcheck_data
from services import depot_check_snapshot as dca
from services.depot_check import _select_latest_run
from services.depot_snapshot import _sha256
from tests.stress_fx_helpers import seed_flat_stress_fx
from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
NOT_COMPUTED = "für diesen Depotcheck nicht berechnet"
RATINGS = ("AA", "BB", "NR", None)


def _rate_bonds(session, mandate):
    """Gemischte Ratings auf die Obligationen des Laufs (inkl. NR und leer)."""
    run = _select_latest_run(session, mandate)
    rated = 0
    for pos in session.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all():
        product = session.get(Product, pos.product_id)
        if str(product.asset_class or "").startswith("Obligationen"):
            product.credit_rating = RATINGS[rated % len(RATINGS)]
            rated += 1
    session.commit()
    return rated


def _stored(session):
    mandate, advisor = _seed_with_holdings(session)
    seed_flat_stress_fx(session)
    rated = _rate_bonds(session, mandate)
    _snapshot, created = _store_analysis(session, mandate, advisor)
    analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
    return mandate, advisor, created, analysis, rated


@pytest.fixture(scope="module")
def stored(tmp_path_factory):
    """Ein Foundation-Mandat fuer alle Tests (die Seed-Kette ist teuer): V3
    speichern, ueber API (gespeichert und live) und PDF lesen; dazu V2/V1 und
    eine geaenderte Live-CMA fuer den Stand-Hinweis."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base

    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('w456') / 'w456.db'}",
                           connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        with factory() as session:
            mandate, advisor, created, analysis, rated = _stored(session)
            payload = get_depot_check(mandate.id, analysis_snapshot_id=created["analysis_snapshot_id"],
                                      db=session, current_user=advisor)
            live = get_depot_check(mandate.id, analysis_snapshot_id=None, db=session, current_user=advisor)
            pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
            legacy = _as_v2(analysis)
            dca.verify_depot_check_analysis(legacy)
            v1 = {key: legacy[key] for key in dca._BODY_KEYS_V1}
            v1["analysis_version"] = "DepotCheckAnalysisV1"
            v1["analysis_hash"] = _sha256(v1)
            v1["analysis_snapshot_id"] = f"dca-{v1['analysis_hash'][:24]}"
            dca.verify_depot_check_analysis(v1)
            legacy_pdf = _build_depotcheck_data(mandate, session, analysis=legacy)
            real_binding = dca.cma_binding_of
            dca.cma_binding_of = lambda result: {"cma_hash": "f" * 64, "correlation_matrix_digest": "f" * 16}
            try:
                changed_pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
            finally:
                dca.cma_binding_of = real_binding
        yield {"analysis": analysis, "payload": payload, "live": live, "pdf": pdf, "rated": rated,
               "legacy": legacy, "legacy_payload": dca.public_depot_check_payload(legacy),
               "v1_payload": dca.public_depot_check_payload(v1), "legacy_pdf": legacy_pdf,
               "changed_pdf": changed_pdf}
    finally:
        engine.dispose()


class _FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ARG003 -- Signatur von datetime.now
        return cls(2026, 12, 25, 9, 30)


@pytest.fixture(autouse=True)
def _frozen_footer_clock(monkeypatch):
    """Der Fuss druckt "Erzeugt: JJJJ-MM-TT HH:MM"; ohne feste Uhr ist der
    Bytevergleich zweier Renderings ueber einen Minutenwechsel unzuverlaessig
    (CI-Shard 8, Lauf 51856871656)."""
    import services.pdf.components.footer as footer

    monkeypatch.setattr(footer, "datetime", _FrozenClock)


def _render_pdf(data) -> str:
    from pypdf import PdfReader

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Muster Mandat", advisor_name="Anna Beratung", advisor_org="Beratungshaus",
                     report_date=date(2026, 12, 25), audit_hash="dca-w456")
    pdf = ReportLabRenderer().render_depotcheck(ctx, data)
    return pdf, " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages).split())


def _render_app(payload: dict) -> list[str]:
    """dcRenderKennzahlen in node mit einem Mini-DOM; Ergebnis: alle Texte."""
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    module = (FRONTEND / "depot-check-kennzahlen.js").read_text(encoding="utf-8")
    dom = (
        "function N(t){this.tag=t;this.children=[];this.textContent='';this.firstChild=null;}"
        "N.prototype.setAttribute=function(){};"
        "N.prototype.appendChild=function(c){this.children.push(c);this.firstChild=this.children[0];return c;};"
        "N.prototype.removeChild=function(c){this.children.splice(this.children.indexOf(c),1);"
        "this.firstChild=this.children[0]||null;};"
        "var root=new N('div');var document={createElement:function(t){return new N(t);},"
        "getElementById:function(id){return id==='dc-kennzahlen'?root:null;}};var window={};"
        "function fmtPct(b,d){return (Number(b)/100).toFixed(d)+' %';}"
        "function texts(n,out){if(n.textContent)out.push(n.textContent);n.children.forEach(function(c){texts(c,out);});return out;}"
    )
    script = (dom + module + f"\nwindow.dcRenderKennzahlen({json.dumps(payload)});"
              "process.stdout.write(JSON.stringify(texts(root,[])));")
    res = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_v3_carries_both_blocks_and_binds_the_cma(stored):
    analysis, rated = stored["analysis"], stored["rated"]
    assert rated >= 2, "Foundation-Lauf ohne Obligationen"
    assert analysis["analysis_version"] == "DepotCheckAnalysisV3"
    te = analysis["result"]["tracking_error_exante"]
    credit = analysis["result"]["bond_credit_quality"]
    assert te["status"] == "berechnet", te
    assert credit["status"] == "berechnet", credit
    assert analysis["inputs"]["cma_hash"] == te["cma_hash"] and len(te["cma_hash"]) == 64
    assert analysis["inputs"]["correlation_matrix_digest"] == te["correlation_matrix_digest"]
    assert sum(credit["ist"]["klassen_bps"].values()) == 10000
    assert sum(te["beitraege_bps"].values()) == te["te_exante_bps"]


def test_api_app_and_pdf_show_the_same_stored_sentences(stored):
    analysis, payload, live, pdf = stored["analysis"], stored["payload"], stored["live"], stored["pdf"]
    for key in ("tracking_error_exante", "bond_credit_quality"):
        assert payload[key] == analysis["result"][key]
        assert getattr(pdf, key) == analysis["result"][key]
        # Live-Abfrage: dieselbe Rechenstelle, gleicher Bestand -> dieselben Saetze.
        assert live[key]["texte"] == analysis["result"][key]["texte"]
    te, credit = payload["tracking_error_exante"], payload["bond_credit_quality"]
    app = _render_app(payload)
    _bytes, flat = _render_pdf(pdf)
    expected = te["texte"] + [te["herkunft"]] + credit["texte"] + list(credit["hinweise"])
    for line in expected:
        assert line in app, line
        assert " ".join(customer_term(line).split()) in flat, line
    # Bonitaetstabelle: gleiche Zeilen und Anteile in App und PDF -- Codex
    # C-H333-07: die Serveranzeige (groesster Rest, Summe 100.0 %, ohne
    # Gruppen ohne Betrag), nicht einzeln gerundete bp.
    rows = credit["anzeige"]
    assert rows and sum(round(float(r["heute"].split()[0]) * 10) for r in rows) == 1000
    labels = {"Investment Grade (AAA bis BBB)", "High Yield (BB bis CCC)", "Ohne Rating (NR)", "Kein Rating erfasst"}
    for row in rows:
        assert row["label"] in app and row["label"] in flat
        assert row["heute"] in app and row["heute"] in flat
    for missing in labels - {r["label"] for r in rows}:
        assert missing not in app and missing not in flat, missing


def test_rating_column_in_app_and_pdf(stored):
    payload, pdf = stored["payload"], stored["pdf"]
    ratings = {p.get("credit_rating") for p in payload["top_positions"]}
    assert {"AA", "BB", "NR", "nicht_erfasst"} & ratings
    _bytes, flat = _render_pdf(pdf)
    assert "Rating" in flat and "nicht erfasst" in flat
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "'Rating:left'" in main and "p.credit_rating === 'nicht_erfasst' ? 'nicht erfasst'" in main
    assert "if(typeof dcRenderKennzahlen==='function') dcRenderKennzahlen(data, stress);" in main


def test_stored_v3_rerenders_bit_identically(stored):
    first, _ = _render_pdf(stored["pdf"])
    second, _ = _render_pdf(copy.deepcopy(stored["pdf"]))
    # [INT] 3e (#1172): invariant=1 an der Vorlage -- rohe Bytes gleich (vorher
    # ohne /ID, /CreationDate, /ModDate verglichen); die Fuss-Uhr bleibt eingefroren.
    assert first == second


def test_tampered_cma_binding_is_rejected(stored):
    forged = copy.deepcopy(stored["analysis"])
    forged["inputs"]["cma_hash"] = "0" * 64
    body = {key: forged[key] for key in dca._BODY_KEYS}
    forged["analysis_hash"] = _sha256(body)
    forged["analysis_snapshot_id"] = f"dca-{forged['analysis_hash'][:24]}"
    with pytest.raises(dca.DepotCheckAnalysisIntegrityError):
        dca.verify_depot_check_analysis(forged)


def _as_v2(analysis: dict) -> dict:
    legacy = copy.deepcopy(analysis)
    for key in ("tracking_error_exante", "bond_credit_quality", "hypothetical_stress"):  # H-314 W4-1
        legacy["result"].pop(key)
    legacy["result"].get("fund_characteristics", {}).pop("duration_coverage_bps", None)
    for row in legacy["result"]["top_positions"]:
        row.pop("credit_rating", None)
    # [INT] 3e: V3 bindet auch die Seitengebuehren (#1165) -- V2 hat keinen der
    # V3-Inputs, daher alle Nicht-V2-Schluessel entfernen.
    for key in set(legacy["inputs"]) - set(dca._INPUT_KEYS_V2):
        legacy["inputs"].pop(key)
    legacy["analysis_version"] = "DepotCheckAnalysisV2"
    legacy["result_hash"] = _sha256(legacy["result"])
    legacy["analysis_hash"] = _sha256({key: legacy[key] for key in dca._BODY_KEYS})
    legacy["analysis_snapshot_id"] = f"dca-{legacy['analysis_hash'][:24]}"
    return legacy


def test_v2_and_v1_stay_readable_and_say_not_computed(stored):
    legacy, pdf = stored["legacy"], stored["legacy_pdf"]
    assert "tracking_error_exante" not in legacy["result"]
    for data in (stored["legacy_payload"], stored["v1_payload"]):
        assert data["tracking_error_exante"]["texte"] == [f"Abweichung von der Strategie: {NOT_COMPUTED}."]
        assert data["bond_credit_quality"]["texte"] == [f"Bonität der Obligationen: {NOT_COMPUTED}."]
    assert pdf.tracking_error_exante is None and pdf.bond_credit_quality is None
    assert pdf.inputs_note is None  # V2 vergleicht keine CMA-Bindung
    first, flat = _render_pdf(pdf)
    assert f"Abweichung von der Strategie: {NOT_COMPUTED}." in flat
    assert f"Bonität der Obligationen: {NOT_COMPUTED}." in flat
    # [INT] 4a: #1167 zieht die Waehrungen vor die Positionen; die Positionstabelle
    # endet jetzt an der Seite «Fremdtitel und Stress» bzw. «Stress-Szenarien».
    positions = re.split(r"(?i)Fremdtitel und Stress im heutigen Depot|Stress-Szenarien für das heutige Depot",
                         flat.split("GRÖSSTE POSITIONEN IM DEPOT")[1])[0]
    assert "Position" in positions and "Rating" not in positions
    assert first == _render_pdf(copy.deepcopy(pdf))[0]  # [INT] 3e (#1172): rohe Bytes gleich
    app = _render_app(stored["legacy_payload"])
    assert f"Abweichung von der Strategie: {NOT_COMPUTED}." in app


def test_v3_pdf_notes_changed_cma_against_live(stored):
    note = stored["changed_pdf"].inputs_note
    assert note and "Kapitalmarktannahmen" in note
    assert stored["pdf"].inputs_note is None


def test_reporting_has_no_depot_check_page():
    """H-314 §6: das Reporting zeigt keinen Depot-Check (nur statische Seiten
    «Was wir im Depotcheck prüfen» / «Erkenntnisse») und liest die neuen
    Kennzahlen nicht -- Kanalparitaet gilt fuer API, App und PDF."""
    src = FRONTEND / "reporting" / "src"
    files = [p for p in src.rglob("*.ts*") if "generated" not in p.parts]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"tracking_error_exante|bond_credit_quality|/depot-check", text), path
