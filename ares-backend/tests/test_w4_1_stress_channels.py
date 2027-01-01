"""H-314 W4-1: CHF-Ereignisse E1/E2, Versionierung (V3), Kanalparitaet.

* E1/E2: Tageskurse genau an den Stichtagen (eine Quelle je Szenario, nie
  ein aelterer Kurs als Ersatz); Beta auf die lokale Aktienrendite VOR der
  Umrechnung; ohne Kurs bzw. bei Nicht-CHF-Mandat nicht ausgewiesen mit Grund.
  Orakel: Fraction, unabhaengig von der Float-Rechnung des Dienstes.
* V3 bindet Katalog- und Fenster-Hash; Manipulation -> Integritaetsfehler.
  V2/V1: «für diesen Depotcheck nicht berechnet (Stand vor 2026-12)».
* API = App = PDF (Zellen und Saetze zeichengleich); keine zweite Formel in
  Frontend oder services/pdf; Reporting hat keine Stressseite.
* Ergebnis zuerst: im Depotcheck-PDF und im Beratungsbericht stehen die
  Tabellen vor den Hinweisen, kein Hinweis geht verloren.
"""
from __future__ import annotations

import copy
import datetime
import re
import uuid
from fractions import Fraction
from pathlib import Path

import pytest

from core.customer_terms import hypothetical_note_sections
from core.stress_chf_events import CHF_EVENT_WINDOWS, chf_event_dates
from services.backtest_stress import chf_event_windows_hash, compute_chf_event_bundle
from services.depot_check import hypothetical_stress_catalog_hash
from services.depot_snapshot import _sha256
from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
BACKEND = Path(__file__).resolve().parents[1]


class _Fx:
    """Kurse ``ccy -> CHF`` je Stichtag; fehlt einer: KeyError wie im Dienst."""

    def __init__(self, rates):
        self.rates = rates
        self.used = {}

    def window(self, _dates):
        return self

    def to_chf(self, ccy, iso):
        from services.backtest_stress import _EventDataMissing

        if ccy == "CHF":
            return 1.0
        if (ccy, iso) not in self.rates:
            raise _EventDataMissing(f"{ccy} {iso}")
        self.used[(ccy, iso)] = {"currency": ccy, "date": iso, "rate_to_chf": self.rates[(ccy, iso)]}
        return self.rates[(ccy, iso)]


# Synthetische Kurse (keine historischen Werte): Aktien in EUR, Obligationen in CHF.
EQ = {"2011-06-30": 1000, "2011-08-10": 850, "2011-09-06": 935,
      "2015-01-14": 1000, "2015-01-16": 900}
BD = {d: 1000 for d in EQ}
BD["2011-08-10"] = 1020
FX = {("EUR", "2011-06-30"): 1.2071, ("EUR", "2011-08-10"): 1.0451, ("EUR", "2011-09-06"): 1.2036,
      ("EUR", "2015-01-14"): 1.2010, ("EUR", "2015-01-16"): 1.0128}
WEIGHTS = {"equities": 6000, "bonds": 4000}
# w41b (C-H351-04): Ereigniskurse zaehlen nur beobachtet und mit Herkunft (Gesamtrendite).
PRICE_OBS = {"provider": "yfinance", "return_basis": "TR", "observation": "observed"}
FX_OBS = {"observation": "observed"}


def _prices(eq=EQ, bd=BD):
    return {"equities": {"source": "test", "currency": "EUR", "closes": dict(eq)},
            "bonds": {"source": "test", "currency": "CHF", "closes": dict(bd)}}


def _oracle(beta=Fraction(1)):
    """Fraction-Orakel: je Phase sum w * ((1 + beta * r_lokal) * FX_e / FX_s - 1)."""
    out = {}
    for window in CHF_EVENT_WINDOWS:
        cum, peak, dd = Fraction(1), Fraction(1), Fraction(0)
        for phase in window["phases"]:
            s, e = phase["start"], phase["end"]
            r_eq = Fraction(EQ[e], EQ[s]) - 1
            fx = Fraction(str(FX[("EUR", e)])) / Fraction(str(FX[("EUR", s)]))
            r = Fraction(6, 10) * ((1 + beta * r_eq) * fx - 1) + Fraction(4, 10) * (Fraction(BD[e], BD[s]) - 1)
            cum *= 1 + r
            peak = max(peak, cum)
            dd = max(dd, (peak - cum) / peak)
        out[window["id"]] = (round((cum - 1) * 10000), round(dd * 10000))
    return out


def test_windows_are_the_sourced_dates():
    assert list(chf_event_dates()) == sorted(EQ)
    assert [w["id"] for w in CHF_EVENT_WINDOWS] == ["E1", "E2"]
    # Spec-Korrektur: Tiefpunkt EUR/CHF war der 10.8.2011 (EZB 1.0451), nicht der 9.8.
    assert CHF_EVENT_WINDOWS[0]["phases"][0]["end"] == "2011-08-10"
    assert len(chf_event_windows_hash()) == 64


def test_e1_e2_match_the_fraction_oracle():
    got = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    oracle = _oracle()
    assert [s["id"] for s in got["scenarios"]] == ["E1", "E2"] and not got["unavailable_scenarios"]
    for s in got["scenarios"]:
        assert (s["cumulative_return_bps"], s["max_drawdown_bps"]) == oracle[s["id"]], s
    e2 = got["scenarios"][1]
    # Handrechnung E2: 0.6 * (0.9 * 1.0128/1.2010 - 1) = -0.14463 -> -1446 bp.
    assert e2["cumulative_return_bps"] == -1446 and e2["rendite_text"] == "-14.5 %"
    assert e2["max_verlust_text"] == "-14.5 %"
    assert got["equity_beta_origin"] == "anlageklasse"
    assert {(f["currency"], f["date"]) for f in got["fx_basis"]} == set(FX)


def test_beta_applies_to_local_equity_return_before_fx():
    got = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF",
                                   equity_beta_x10000=12000)
    oracle = _oracle(Fraction(12, 10))
    for s in got["scenarios"]:
        assert (s["cumulative_return_bps"], s["max_drawdown_bps"]) == oracle[s["id"]]
    # Handrechnung E2: 0.6 * ((1 - 0.12) * 1.0128/1.2010 - 1) = -0.15474 -> -1547 bp.
    assert got["scenarios"][1]["cumulative_return_bps"] == -1547
    assert got["equity_beta_origin"] == "depot"
    assert ("Aktien mit dem Aktienfaktor (Beta) 1.20 der Zielbeträge des Vorschlags (wie die "
            "hypothetischen Szenarien) gerechnet.") in got["texte"]


def test_missing_exact_date_is_not_replaced():
    fx = dict(FX)
    fx.pop(("EUR", "2015-01-16"))
    fx[("EUR", "2015-01-15")] = 1.0280  # Vortag vorhanden -- darf nicht einspringen
    got = compute_chf_event_bundle(WEIGHTS, _Fx(fx), _prices(), reference_currency="CHF")
    assert [s["id"] for s in got["scenarios"]] == ["E1"]
    (missing,) = got["unavailable_scenarios"]
    assert missing["id"] == "E2" and missing["reason_code"] == "STRESS_HISTORY_DATA_MISSING"
    assert f"{missing['label']}: {missing['grund']}." in got["texte"]
    eq = dict(EQ)
    eq.pop("2011-09-06")
    got = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(eq=eq), reference_currency="CHF")
    assert [s["id"] for s in got["scenarios"]] == ["E2"]
    assert not any(p["date"] == "2011-06-30" for p in got["price_basis"])  # nur ausgewiesene Fenster


def test_eur_mandate_is_not_applicable():
    got = compute_chf_event_bundle(WEIGHTS, None, None, reference_currency="EUR")
    assert got["scenarios"] == []
    assert {u["reason_code"] for u in got["unavailable_scenarios"]} == {"STRESS_HYPO_REFERENCE_CURRENCY_UNSUPPORTED"}


def test_db_series_exact_date_and_one_source(session_factory):
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from services.backtest_stress import chf_event_bundle_for

    now = datetime.datetime.now(datetime.UTC).isoformat()
    with session_factory() as s:
        for d, close in EQ.items():
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date=d,
                                         close_rappen=close * 100, currency="EUR", source="yfinance:test", updated_at=now,
                                         created_at=now, **PRICE_OBS))
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Obligationen", price_date=d,
                                         close_rappen=BD[d] * 100, currency="CHF", source="yfinance:test", updated_at=now,
                                         created_at=now, **PRICE_OBS))
        for (ccy, d), rate in FX.items():
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                      rate_to_chf_x10000=round(rate * 10000), source="ecb:test",
                                      created_at=now, updated_at=now, **FX_OBS))
        s.commit()
        got = chf_event_bundle_for(s, WEIGHTS, "CHF")
        assert [(x["id"], x["cumulative_return_bps"]) for x in got["scenarios"]] == [
            ("E1", _oracle()["E1"][0]), ("E2", -1446)]
        assert {p["source"] for p in got["fx_basis"]} == {"ecb:test"}
        s.query(AssetClassFxHistory).filter(AssetClassFxHistory.price_date == "2015-01-16").delete()
        s.commit()
        got = chf_event_bundle_for(s, WEIGHTS, "CHF")
        assert [x["id"] for x in got["scenarios"]] == ["E1"]
        assert got["unavailable_scenarios"][0]["reason_code"] == "STRESS_HISTORY_DATA_MISSING"


def all_lines(block, events=(), sides=("ist", "soll")):
    """Alle Saetze und Szenarien, die ein Kanal zeigen muss."""
    lines = [line for _h, items in hypothetical_note_sections(block, events, sides=sides) for line in items]
    return lines + [row["label"] for row in (block or {}).get("zeilen") or []]


# --- Versionierung, Kanaele ---------------------------------------------------

def _set_equity_beta(session, mandate):
    """H-322 P1-4: Kanal-Fixture mit Beta != 1 -- das erste Aktienprodukt des
    Laufs mit erfasstem Beta 1.30 (Produktdaten), die übrigen breiten Fonds
    mit 1.00; das mittlere Beta liegt damit sicher nicht bei 1.00."""
    from models.review import Product, RecommendationPosition
    from services.depot_check import _bucket_key_from_product, _select_latest_run

    run = _select_latest_run(session, mandate)
    rows = (session.query(RecommendationPosition, Product)
            .join(Product, Product.id == RecommendationPosition.product_id)
            .filter(RecommendationPosition.run_id == run.id).order_by(RecommendationPosition.id).all())
    equities = [prod for _pos, prod in rows if _bucket_key_from_product(prod) == "equities"]
    assert len(equities) >= 2, "Fixture braucht mindestens zwei Aktienprodukte"
    equities[0].equity_beta_x100 = 130
    equities[0].beta_source = "Factsheet Anbieter"
    equities[0].beta_as_of = "2026-11-30"
    session.commit()
    return equities[0].id


@pytest.fixture(scope="module")
def stored(tmp_path_factory):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from routers.allocation import get_depot_check
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.stress_fx_helpers import seed_flat_stress_fx
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis
    from tests.test_w4_56_depot_check_channels import _as_v2

    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('w41') / 'w41.db'}",
                           connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        with factory() as session:
            mandate, advisor = _seed_with_holdings(session)
            beta_product = _set_equity_beta(session, mandate)
            seed_flat_stress_fx(session)
            snapshot, created = _store_analysis(session, mandate, advisor)
            analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
            payload = get_depot_check(mandate.id, analysis_snapshot_id=created["analysis_snapshot_id"],
                                      db=session, current_user=advisor)
            live = get_depot_check(mandate.id, analysis_snapshot_id=None, db=session, current_user=advisor)
            pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
            legacy = _as_v2(analysis)
            dca.verify_depot_check_analysis(legacy)
            legacy_pdf = _build_depotcheck_data(mandate, session, analysis=legacy)
        yield {"analysis": analysis, "payload": payload, "live": live, "pdf": pdf, "legacy": legacy,
               "legacy_payload": dca.public_depot_check_payload(legacy), "legacy_pdf": legacy_pdf,
               "factory": factory, "mandate_id": mandate.id, "advisor_id": advisor.id,
               "snapshot": snapshot, "analysis_id": created["analysis_snapshot_id"],
               "beta_product": beta_product}
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _frozen_footer_clock(monkeypatch):
    import services.pdf.components.footer as footer
    from tests.test_w4_56_depot_check_channels import _FrozenClock

    monkeypatch.setattr(footer, "datetime", _FrozenClock)


def _render_pdf(data):
    from tests.test_w4_56_depot_check_channels import _render_pdf as render

    return render(data)


def _render_app(payload, stress=None):
    import json
    import shutil
    import subprocess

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
    script = (dom + module + f"\nwindow.dcRenderKennzahlen({json.dumps(payload)}, {json.dumps(stress)});"
              "process.stdout.write(JSON.stringify(texts(root,[])));")
    res = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _hypo(stored):
    return stored["analysis"]["result"]["hypothetical_stress"]


def test_v3_binds_catalog_and_windows(stored):
    from services import depot_check_snapshot as dca

    analysis = stored["analysis"]
    assert analysis["analysis_version"] == "DepotCheckAnalysisV3"
    assert analysis["inputs"]["hypothetical_stress_catalog_hash"] == hypothetical_stress_catalog_hash()
    assert analysis["inputs"]["chf_event_windows_hash"] == chf_event_windows_hash()
    assert _hypo(stored)["katalog_hash"] == hypothetical_stress_catalog_hash()
    assert _hypo(stored)["status"] == "berechnet"
    fc = analysis["result"]["fund_characteristics"]
    assert "duration_coverage_bps" in fc
    for key, value in (("hypothetical_stress_catalog_hash", "0" * 64), ("chf_event_windows_hash", "1" * 64)):
        forged = copy.deepcopy(analysis)
        forged["inputs"][key] = value
        forged["analysis_hash"] = _sha256({k: forged[k] for k in dca._BODY_KEYS})
        forged["analysis_snapshot_id"] = f"dca-{forged['analysis_hash'][:24]}"
        with pytest.raises(dca.DepotCheckAnalysisIntegrityError):
            dca.verify_depot_check_analysis(forged)


def test_v2_says_not_computed_in_api_app_and_pdf(stored):
    line = "Hypothetische Szenarien (sofortiger Schock, Annahmen): für diesen Depotcheck nicht berechnet (Stand vor 2026-12)."
    assert stored["legacy_payload"]["hypothetical_stress"]["texte"] == [line]
    assert stored["legacy_pdf"].hypothetical_stress is None
    first, flat = _render_pdf(stored["legacy_pdf"])
    assert line in flat
    assert "HYPOTHETISCHE SZENARIEN (SOFORTIGER SCHOCK" not in flat  # kein Abschnitt, nur der Satz
    assert first == _render_pdf(copy.deepcopy(stored["legacy_pdf"]))[0]
    assert line in _render_app(stored["legacy_payload"])


def test_api_app_pdf_same_cells_and_sentences(stored):

    hypo, payload, pdf = _hypo(stored), stored["payload"], stored["pdf"]
    assert payload["hypothetical_stress"] == hypo
    assert pdf.hypothetical_stress == hypo
    assert stored["live"]["hypothetical_stress"]["zeilen"] == hypo["zeilen"]  # eine Rechenstelle
    app = _render_app(payload)
    _bytes, flat = _render_pdf(pdf)
    for row in hypo["zeilen"]:
        assert row["label"] in app and row["label"] in flat
        for side in ("ist", "soll"):
            cell = row[side]
            if cell["status"] == "berechnet":
                for text in (cell["betrag_text"], cell["prozent_text"]):
                    assert text in app, (row["id"], side, text)
                    assert text in flat, (row["id"], side, text)
    lines = all_lines(hypo, [])
    assert lines
    for line in lines:
        assert " ".join(line.split()) in flat, line  # kein Hinweis geht verloren
        assert any(line in t for t in app), line
    assert not any(row["id"] == "H7" for row in hypo["zeilen"])


def test_depotcheck_pdf_results_before_notes(stored):
    """Im Fluss nach dem historischen Stress: Tabellen zuerst, Hinweise danach,
    kein Hinweis geht verloren. Reichen die Hinweise ueber die Seite, folgt der
    Rest nach dem Kopf des naechsten Kapitels (H-332)."""
    from io import BytesIO

    from pypdf import PdfReader


    raw, _flat = _render_pdf(stored["pdf"])
    # Fusszeile je Seite weg: ein Hinweis darf über die Seite weiterlaufen (zwei Spalten).
    footer = re.compile(r"^(Dieses Dokument dient|Ergebnisse\. Erstellt am|Seite \d+$|Audit:|Beratungsentscheid:|Erzeugt:)")
    pages = [" ".join(" ".join(line for line in (p.extract_text() or "").splitlines()
                               if not footer.match(line.strip())).split())
             for p in PdfReader(BytesIO(raw)).pages]
    hypo = _hypo(stored)
    title = hypo["titel"].upper()
    (start,) = [i for i, p in enumerate(pages) if title in p]
    # H-332: ein Rest der Hinweise folgt erst nach dem Kopf des naechsten Kapitels.
    text = " ".join(pages[start:])
    text = text[text.index(title):]  # «Grenzen» steht auch beim historischen Stress davor
    first_row, last_row = text.index(hypo["zeilen"][0]["label"]), text.index(hypo["zeilen"][-1]["label"])
    assert text.index(title) < first_row < last_row < text.index("Abdeckung") < text.index("Grenzen")
    for line in all_lines(hypo, [("Heutiges Depot", stored["pdf"].chf_events_ist),
                                 ("Vorschlag", stored["pdf"].chf_events_soll)]):
        if line == hypo["freigabe_text"]:  # Freigabevermerk direkt unter der Tabelle
            assert last_row < text.index(line) < text.index("Abdeckung"), line
        elif line != hypo["einleitung"] and line not in {row["label"] for row in hypo["zeilen"]}:
            assert " ".join(line.split()) in text[text.index("Abdeckung"):], line
        assert " ".join(line.split()) in text, line


def test_advisory_section_17_results_first_and_no_note_lost():
    from services.pdf.documents.advisory_report import _build_stress_replay_flowables, make_advisory_styles
    from services.backtest_stress import stress_currency_context
    from services.depot_check import factor_stress_block, position_without_product

    soll = [position_without_product("a", "Aktien Welt", 6_000_000, "equities", {"USD": 10000}),
            position_without_product("b", "Obligationen CHF", 4_000_000, "bonds", {"CHF": 10000})]
    hypo = factor_stress_block(None, soll, reference_currency="CHF", ist_reason="STRESS_EXPOSURE_NOT_VALUED")
    events = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    sr = {"scenarios": [{"label": "Finanzkrise", "period": "2008-2009", "cumulative_return_bps": -1831,
                         "max_drawdown_bps": 2400, "recovery_text": "28 Monate"}],
          "note": "", "currency_note": stress_currency_context("CHF", [])["currency_note"],
          "hypothetical": hypo, "chf_events": events}
    text = _flowable_text(_build_stress_replay_flowables(sr, make_advisory_styles()))
    assert text.index("Finanzkrise") < text.index(hypo["zeilen"][0]["label"]) < text.index(events["scenarios"][0]["label"])
    notes_start = text.index("Was gezeigt wird")
    assert text.index(events["scenarios"][-1]["label"]) < notes_start
    lines = all_lines(hypo, [("Vorschlag", events)], sides=("soll",))
    assert not any(line.startswith("Heutiges Depot") for line in lines)  # nur die gezeigte Spalte
    for line in lines:
        assert " ".join(line.split()) in text, line


def _flowable_text(flowables) -> str:
    from reportlab.platypus import KeepTogether, Paragraph, Table

    out = []

    def walk(f):
        if isinstance(f, Paragraph):
            out.append(re.sub(r"<[^>]+>", "", f.text).replace("&nbsp;", " ").replace("&bull;", "•"))
        elif isinstance(f, KeepTogether):
            for c in f._content:
                walk(c)
        elif isinstance(f, Table):
            for row in f._cellvalues:
                for cell in row:
                    walk(cell) if not isinstance(cell, str) else out.append(cell)
        elif isinstance(f, (list, tuple)):
            for c in f:
                walk(c)
        elif hasattr(f, "_entries"):  # NoteColumns / Hinweisblock des Beratungsberichts
            for entry in f._entries:
                walk(entry[0])
    for f in flowables:
        walk(f)
    return " ".join(" ".join(out).replace("&amp;", "&").split())


def test_no_second_formula_in_frontend_or_pdf():
    """Eine Rechenstelle: services/depot_check.py (Faktorschocks H1-H6) und
    services/backtest_stress.py (E1/E2). App und PDF zeigen nur fertige Texte."""
    js = (FRONTEND / "depot-check-kennzahlen.js").read_text(encoding="utf-8")
    hypo_js = js[js.index("H-314 W4-1"):]
    assert not re.search(r"loss_rappen|loss_bps|_bps\s*/|\*\s*\d|duration|beta_x|toFixed", hypo_js), "Formel im Frontend"
    for path in (BACKEND / "services" / "pdf").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"compute_factor_stress|compute_chf_event_bundle|factor_stress_block|"
                             r"spread_widening_bps|sector_beta_x100|HYPOTHETICAL_STRESS_CATALOG|shock_bps", text), path
    for name in ("stress_table.py",):
        text = (BACKEND / "services" / "pdf" / "components" / name).read_text(encoding="utf-8")
        hypo_part = text[text.index("H-314 W4-1"):]
        assert "format_bps" not in hypo_part and "10000" not in hypo_part
    advisory = (BACKEND / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    part = advisory[advisory.index("def _hypothetical_flowables"):advisory.index("def _hypothetical_notes")]
    assert "format_bps" not in part and "10000" not in part


def test_reporting_has_no_stress_page():
    src = FRONTEND / "reporting" / "src"
    files = [p for p in src.rglob("*.ts*") if "generated" not in p.parts]
    assert files
    for path in files:
        assert not re.search(r"hypothetical_stress|chf_events|stress-replays", path.read_text(encoding="utf-8")), path


def test_advisory_passes_the_soll_beta_to_the_chf_events(monkeypatch):
    """E1/E2 des Vorschlags im Beratungsbericht mit dem Beta der Zielbetraege
    (dieselbe Rechenstelle wie H5), nicht still mit 1.00 der Anlageklasse."""
    from types import SimpleNamespace

    import services.advisory_report as ar
    import services.backtest_stress as bs

    seen = {}

    def fake_replays(db, mandate, *, current_ta=None, event_basis=None):
        seen["beta"] = (event_basis or {}).get("equity_beta_x10000")
        seen["weights"] = (event_basis or {}).get("weights_bps")
        return {"scenarios": [], "warning": "x"}

    monkeypatch.setattr(ar, "backtest_customer_release", lambda: True)
    monkeypatch.setattr(ar, "_cached_projection_gate", lambda db, m: SimpleNamespace(note=""))
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda db, m: False)
    monkeypatch.setattr(ar, "_cached_current_ta", lambda db, m: None)
    monkeypatch.setattr(bs, "compute_stress_replays", fake_replays)
    dc = {"hypothetical_stress": {"status": "berechnet", "soll": {"coverage": {
        "equity_beta_x10000": 11500, "bucket_weights_bps": {"equities": 6000, "bonds": 4000}}}}}
    out = ar._build_stress_replay(None, SimpleNamespace(id="m"), dc=dc)
    # H-322 P2: dieselbe Grundlage wie H1-H6 (Zielbetraege des Laufs).
    assert seen["beta"] == 11500 and seen["weights"] == {"equities": 6000, "bonds": 4000}
    assert out["hypothetical"]["soll"]["coverage"]["equity_beta_x10000"] == 11500
    # Ohne Kundenfreigabe (H-294): weder Faktorschocks noch E1/E2 im Kundendokument.
    monkeypatch.setattr(ar, "backtest_customer_release", lambda: False)
    withheld = ar._build_stress_replay(None, SimpleNamespace(id="m"), dc=dc)
    assert not withheld.get("hypothetical") and not withheld.get("chf_events")


# --- H-322: Beta gebunden und in jedem Kanal dasselbe ---------------------------

def _scope_beta(stored, side):
    return _hypo(stored)[side]["coverage"]["equity_beta_x10000"]


def test_fixture_beta_is_not_one(stored):
    for side in ("ist", "soll"):
        beta = _scope_beta(stored, side)
        assert beta is not None and beta != 10000, (side, beta)


def test_analysis_capture_binds_the_soll_beta_and_weights(stored):
    """M2: der gebundene Stress-Input rechnet E1/E2 mit Beta und Gewichten der
    Zielbeträge (dieselben Zahlen wie H1-H6)."""
    events = stored["analysis"]["inputs"]["stress"]["chf_events"]
    cov = _hypo(stored)["soll"]["coverage"]
    assert events["equity_beta_x10000"] == cov["equity_beta_x10000"]
    assert events["weights_bps"] == cov["bucket_weights_bps"]
    assert events["basis"] == "zielbetraege"


def test_app_endpoint_uses_the_soll_beta(stored, monkeypatch):
    """M1: GET /backtest/stress-replays (App) mit dem Beta der Zielbeträge."""
    import routers.allocation as alloc
    from models.users import User

    monkeypatch.setattr(alloc, "require_backtest_customer_release", lambda: None)
    with stored["factory"]() as s:
        advisor = s.query(User).filter(User.id == stored["advisor_id"]).one()
        out = alloc.get_backtest_stress_replays(stored["mandate_id"], db=s, current_user=advisor)
    assert out["chf_events"]["equity_beta_x10000"] == _scope_beta(stored, "soll")


def test_ist_snapshot_uses_the_ist_beta(stored):
    """M5: IST-Stress eines Snapshots (POST /depot-snapshots, GET .../stress-replays)
    rechnet E1/E2 mit dem Beta des Bestands -- dieselbe Zahl wie die Abdeckung."""
    from services.depot_snapshot import StressFx, compute_ist_stress

    with stored["factory"]() as s:
        out = compute_ist_stress(stored["snapshot"], StressFx(s, stored["snapshot"]["currency"]), db=s)
    assert out["chf_events"]["equity_beta_x10000"] == _scope_beta(stored, "ist")
    assert out["chf_events"]["side"] == "ist"


def test_stored_analysis_is_bit_identical_after_product_beta_changes(stored):
    """P1-3: das IST- und SOLL-Beta ist in der Analyse gebunden; ändert sich das
    Produkt-Beta später, rendert die gespeicherte Analyse bitgleich."""
    from models.mandates import Mandate
    from models.review import Product
    from models.users import User
    from routers.allocation import get_depot_check
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca

    with stored["factory"]() as s:
        advisor = s.query(User).filter(User.id == stored["advisor_id"]).one()
        mandate = s.query(Mandate).filter(Mandate.id == stored["mandate_id"]).one()
        analysis = dca.load_depot_check_analysis(s, mandate, stored["analysis_id"])
        before_ist = dca.analysis_ist_stress(s, mandate, analysis)["chf_events"]
        before_pdf = _render_pdf(_build_depotcheck_data(mandate, s, analysis=analysis))[0]
        product = s.query(Product).filter(Product.id == stored["beta_product"]).one()
        old = (product.equity_beta_x100, product.beta_source, product.beta_as_of)
        try:
            product.equity_beta_x100, product.beta_as_of = 250, "2026-12-20"
            s.commit()
            analysis = dca.load_depot_check_analysis(s, mandate, stored["analysis_id"])
            after_ist = dca.analysis_ist_stress(s, mandate, analysis)["chf_events"]
            payload = get_depot_check(mandate.id, analysis_snapshot_id=stored["analysis_id"],
                                      db=s, current_user=advisor)
            after_pdf = _render_pdf(_build_depotcheck_data(mandate, s, analysis=analysis))[0]
            live = get_depot_check(mandate.id, analysis_snapshot_id=None, db=s, current_user=advisor)
        finally:
            product.equity_beta_x100, product.beta_source, product.beta_as_of = old
            s.commit()
    assert after_ist == before_ist
    assert after_ist["equity_beta_x10000"] == _scope_beta(stored, "ist")
    assert payload["hypothetical_stress"] == _hypo(stored)
    assert after_pdf == before_pdf
    # Gegenprobe: die Live-Rechnung sieht das neue Beta (der Test misst etwas).
    assert live["hypothetical_stress"]["ist"]["coverage"]["equity_beta_x10000"] != _scope_beta(stored, "ist")


def test_limits_name_the_actual_beta_origin(stored):
    """P2-3: der Grenzen-Satz nennt die tatsächliche Herkunft mit Anteil, Quelle
    und Stand; nie «Branchenwerte», wenn keine Branchenwerte im Spiel sind."""
    hypo = _hypo(stored)
    (limits,) = [n for n in hypo["hinweise"] if n["titel"] == "Grenzen der hypothetischen Szenarien"]
    beta_lines = [p for p in limits["punkte"] if "Aktienfaktor (Beta) im Durchschnitt" in p]
    assert len(beta_lines) == 2  # IST und Vorschlag mit verschiedenem Anteil
    assert beta_lines[0].startswith(f"Heutiges Depot: Aktienfaktor (Beta) im Durchschnitt "
                                    f"{_scope_beta(stored, 'ist') / 10000:.2f}; ")
    for line in beta_lines:
        assert "aus Produktdaten (Factsheet Anbieter, ältester Stand 30.11.2026)" in line, line
        assert "breite Fonds mit 1.00" in line, line
        assert "Branchenwerten" not in line, line
    assert not any("Branchenwerten" in p for p in limits["punkte"])


def test_mixed_fx_sources_are_not_combined(session_factory):
    """P1-2: je Ereignis und Währung EINE Quelle für alle Stichtage. Trägt keine
    Quelle alle Stichtage (yahoo hier, ecb dort), wird das Ereignis nicht
    ausgewiesen; trägt eine Quelle alle, gilt nur sie."""
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from services.backtest_stress import chf_event_bundle_for

    now = datetime.datetime.now(datetime.UTC).isoformat()
    e2 = ("2015-01-14", "2015-01-16")
    with session_factory() as s:
        for d, close in EQ.items():
            for ac, value, ccy in (("Aktien", close, "EUR"), ("Obligationen", BD[d], "CHF")):
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=ac, price_date=d,
                                             close_rappen=value * 100, currency=ccy, source="yfinance:test",
                                             updated_at=now, created_at=now, **PRICE_OBS))
        for (ccy, d), rate in FX.items():
            # E1 vollständig bei der EZB; E2 gemischt: 14.1. nur yahoo, 16.1. nur EZB.
            src = "yahoo:test" if d == "2015-01-14" else "ecb:test"
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                      rate_to_chf_x10000=round(rate * 10000), source=src,
                                      created_at=now, updated_at=now, **FX_OBS))
        s.commit()
        got = chf_event_bundle_for(s, WEIGHTS, "CHF")
        assert [x["id"] for x in got["scenarios"]] == ["E1"]
        (missing,) = got["unavailable_scenarios"]
        assert missing["id"] == "E2" and missing["reason_code"] == "STRESS_HISTORY_DATA_MISSING"
        assert {p["source"] for p in got["fx_basis"]} == {"ecb:test"}
        # Eine zweite, vollständige Quelle für E2: dann nur sie, nie ein Mix.
        for d in e2:
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="EUR", price_date=d,
                                      rate_to_chf_x10000=round(FX[("EUR", d)] * 10000) + 7, source="daily:test",
                                      created_at=now, updated_at=now, **FX_OBS))
        s.commit()
        got = chf_event_bundle_for(s, WEIGHTS, "CHF")
        assert [x["id"] for x in got["scenarios"]] == ["E1", "E2"]
        e2_sources = {p["source"] for p in got["fx_basis"] if p["date"] in e2}
        assert e2_sources == {"daily:test"}


def test_event_closes_load_only_the_window_dates(session_factory):
    """P2-7: der Lader liest nur Stichtage, Quellenwahl aber über die ganze Reihe."""
    from models.snapshots import AssetClassPriceHistory
    from services.backtest_data import load_event_closes

    now = datetime.datetime.now(datetime.UTC).isoformat()
    with session_factory() as s:
        for i, d in enumerate(["2011-06-29", "2011-06-30", "2011-07-01", "2015-01-16"]):
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date=d,
                                         close_rappen=1000 + i, currency="EUR", source="yfinance:z",
                                         updated_at=now, created_at=now, **PRICE_OBS))
        # Kürzere Reihe einer gleichrangigen Quelle (alphabetisch vorne): verliert,
        # weil sie weniger Beobachtungen hat.
        s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date="2011-06-30",
                                     close_rappen=5, currency="EUR", source="yfinance:a",
                                     updated_at=now, created_at=now, **PRICE_OBS))
        s.commit()
        got = load_event_closes(s, chf_event_dates())
    assert got["equities"]["source"] == "yfinance:z"
    assert got["equities"]["closes"] == {"2011-06-30": 1001, "2015-01-16": 1003}


def test_proposal_without_product_run_has_each_sentence_once():
    """P1-1: Vorschlag ohne Produktlauf -- der Grund steht einmal, jeder Hinweis
    genau einmal (nie ein doppelter Block)."""
    from services.backtest_stress import stress_currency_context
    from services.depot_check import factor_stress_block
    from services.pdf.documents.advisory_report import _build_stress_replay_flowables, make_advisory_styles

    hypo = factor_stress_block(None, None, reference_currency="CHF", ist_reason="STRESS_EXPOSURE_NOT_VALUED",
                               soll_reason="STRESS_SOLL_NOT_AVAILABLE")
    events = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF", basis="strategie")
    sr = {"scenarios": [{"label": "Finanzkrise", "period": "2008-2009", "cumulative_return_bps": -1831,
                         "max_drawdown_bps": 2400, "recovery_text": "28 Monate"}],
          "note": "", "currency_note": stress_currency_context("CHF", [])["currency_note"],
          "hypothetical": hypo, "chf_events": events}
    text = _flowable_text(_build_stress_replay_flowables(sr, make_advisory_styles()))
    lines = [line for _h, items in hypothetical_note_sections(hypo, [("Vorschlag", events)], sides=("soll",))
             for line in items]
    assert lines
    for line in lines:
        assert text.count(" ".join(line.split())) == 1, line
    assert not any(row["label"] in text for row in hypo["zeilen"])  # keine leere Tabelle
    assert "Heutiges Depot und Vorschlag" not in text
    assert "ohne aktuellen Produktlauf auf die Gewichte der Strategie" in text


def test_proposal_only_channel_never_names_both_sides():
    """P2-4: ohne IST-Spalte nennt kein Satz «Heutiges Depot und Vorschlag»."""
    from services.depot_check import factor_stress_block, position_without_product

    pos = [position_without_product("a", "Aktien Welt", 6_000_000, "equities", {"USD": 10000}),
           position_without_product("b", "Obligationen", 4_000_000, "bonds", {"CHF": 10000})]
    hypo = factor_stress_block(pos, pos, reference_currency="CHF")
    both = [line for _h, items in hypothetical_note_sections(hypo, []) for line in items]
    assert any("Heutiges Depot und Vorschlag" in line for line in both)  # Gegenprobe
    soll = [line for _h, items in hypothetical_note_sections(hypo, [], sides=("soll",)) for line in items]
    assert soll and not any("Heutiges Depot" in line for line in soll)
    assert any(line.startswith("Vorschlag: Aktienfaktor (Beta) im Durchschnitt") for line in soll)


def test_event_texts_name_hedging_and_basis():
    """P2-1/P2-2: Absicherung ist genannt, die Grundlage ist eindeutig."""
    from core.customer_terms import CHF_EVENT_BASIS_TEXTS, CHF_EVENT_HEDGE_TEXT

    got = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF",
                                   equity_beta_x10000=12000, basis="zielbetraege")
    assert CHF_EVENT_HEDGE_TEXT in got["texte"]
    assert any("Zielbeträge des Vorschlags (wie die hypothetischen" in t for t in got["texte"])
    # Ohne ein gezeigtes Ereignis steht nur der Grund (ein Satz für beide), keine Methodensätze.
    eur = compute_chf_event_bundle(WEIGHTS, None, None, reference_currency="EUR", basis="zielbetraege")
    assert len(eur["texte"]) == 1 and " und " in eur["texte"][0] and "nicht anwendbar" in eur["texte"][0]
    # Ohne Aktien (kein Beta-Satz mit Depot-Beta) steht die Grundlage als eigener Satz.
    no_eq = compute_chf_event_bundle({"bonds": 10000}, _Fx(FX), _prices(), reference_currency="CHF",
                                     basis="zielbetraege")
    assert CHF_EVENT_BASIS_TEXTS["zielbetraege"] in no_eq["texte"]
    ist = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF",
                                   equity_beta_x10000=12000, side="ist")
    assert "Aktien mit dem Aktienfaktor (Beta) 1.20 des heutigen Depots gerechnet." in ist["texte"]
    assert not any(t in ist["texte"] for t in CHF_EVENT_BASIS_TEXTS.values())


def test_advisory_numeric_headers_are_right_aligned():
    """P2-5: Kopfzellen über Zahlen rechtsbündig."""
    from reportlab.lib.enums import TA_RIGHT

    from services.depot_check import factor_stress_block, position_without_product
    from services.pdf.documents.advisory_report import _chf_event_table, _hypothetical_table, make_advisory_styles

    styles = make_advisory_styles()
    pos = [position_without_product("a", "Aktien Welt", 6_000_000, "equities", {"USD": 10000})]
    hypo = factor_stress_block(None, pos, reference_currency="CHF", ist_reason="STRESS_EXPOSURE_NOT_VALUED")
    events = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    for table, numeric in ((_hypothetical_table(hypo, styles), (1, 2)), (_chf_event_table(events, styles), (2, 3))):
        header = table._cellvalues[0]
        for i, cell in enumerate(header):
            assert (cell.style.alignment == TA_RIGHT) == (i in numeric), (i, cell.text)


def test_depotcheck_notes_are_structured_and_readable():
    """P2-6: Hinweise mindestens 9 pt, ein Stichpunkt je Satz."""
    from services.pdf.components.stress_table import note_paragraphs

    paras = note_paragraphs([("Abdeckung", ["Satz eins.", "Satz zwei."]), ("Grenzen", ["Satz drei."])])
    assert [p.text for p in paras] == ["Abdeckung", "Satz eins.", "Satz zwei.", "Grenzen", "Satz drei."]
    assert all(p.style.fontSize >= 9 for p in paras)
    assert [bool(p.bulletText) for p in paras] == [False, True, True, False, True]


def test_note_columns_break_only_with_heading_and_two_points():
    """Koordinator 27.12.: die Hinweise brechen nur um, wenn sie wirklich nicht
    mehr passen, und dann mit einem sinnvollen Block -- jedes Teilstueck beginnt
    mit einer Ueberschrift, kein Abschnittsteil hat weniger als zwei Punkte
    (ausser der Abschnitt ist kuerzer), kein Satz geht verloren oder doppelt."""
    from core.customer_terms import HYPO_NOTE_CONTINUED
    from services.pdf.components.stress_table import NoteColumns

    sections = [("Abdeckung", [f"Abdeckung {i}: ein Satz, der in der Spalte sicher umbricht und Platz braucht."
                               for i in range(6)]),
                ("Grenzen", ["Grenzen kurz."]),
                ("Franken-Ereignisse", [f"Ereignis {i}: noch ein Satz mit etwas Text." for i in range(5)])]
    sizes = {heading: len(items) for heading, items in sections}
    every = [item for _h, items in sections for item in items]
    notes = NoteColumns(sections)
    _w, full = notes.wrap(500, 10_000)
    seen_split = 0
    for avail in range(10, int(full) + 12, 2):
        parts = notes.split(500, avail)
        if parts == [notes]:
            assert full <= avail
            continue
        assert full > avail  # nie umbrechen, solange es passt
        if not parts:
            continue  # ganzer Block auf die naechste Seite
        seen_split += 1
        first, rest = parts
        assert first.wrap(500, avail)[1] <= avail + 0.01
        for piece in parts:
            assert piece._entries[0][1], "Teilstueck beginnt ohne Ueberschrift"
            for heading, items in piece._sections:
                base = heading.removesuffix(HYPO_NOTE_CONTINUED.format(heading=""))
                assert len(items) >= min(2, sizes[base]), (avail, heading, items)
        assert [i for _h, items in first._sections + rest._sections for i in items] == every
        cont = rest._sections[0][0]
        assert cont in sizes or cont == HYPO_NOTE_CONTINUED.format(heading=cont.split(" (")[0])
    assert seen_split >= 3


@pytest.fixture(scope="module")
def gap_pdf(tmp_path_factory):
    """Datenluecken-Fall mit Franken-Ereignissen: keine Duration, kein Rating,
    synthetische Ereigniskurse fuer alle Anlageklassen (keine historischen
    Werte) -- die Hinweise reichen ueber die Seite."""
    yield from _gap_pdf_build(tmp_path_factory)


def _gap_pdf_build(tmp_path_factory):
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis

    factory, engine = _gap_factory(tmp_path_factory.mktemp('w41gap') / 'gap.db')
    try:
        with factory() as session:
            mandate, advisor = _seed_with_holdings(session)
            _seed_gap_market(session)
            _snapshot, created = _store_analysis(session, mandate, advisor)
            analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
            yield {"analysis": analysis, "pdf": _build_depotcheck_data(mandate, session, analysis=analysis)}
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def gap_pdf_full_stress(tmp_path_factory):
    """Wie ``gap_pdf``, aber mit allen fuenf Stresszeilen je Tabelle (Layout-Fall
    «Hinweise reichen ueber die Seite»). d1chf2 (H-354 P2-D): Seit die CHF-
    Obligationen im Stress die Schweizer Anleihenreihe nutzen, zeigt dieser
    Bestand nur noch 2022 -- die Hinweise passen dann auf die Seite. Fuer die
    Seitenumbruch-Probe rechnet der Stress hier ohne Referenzreihe (Katalog)."""
    from services import backtest_stress

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(backtest_stress, "STRESS_REFERENCE_BUCKETS", ())
        yield from _gap_pdf_build(tmp_path_factory)


def test_gap_pdf_chf_bonds_show_only_the_backed_scenario(gap_pdf):
    """d1chf2: derselbe Bestand im Standardfall -- 2022 berechnet, Szenarien ohne
    Schweizer Reihe «nicht berechnet» mit Grund in den Grenzen. d1chf3 (B-1):
    2008/09 und Covid mit der Modellreihe, beschriftet mit Quelle. h357b (Codex
    C-H357-04): ohne Freigabe der Modellreihe sind 2008/09 und Covid «Nicht
    berechnet: Modell nicht freigegeben»; kein Modellhinweis, keine SNB-Quelle."""
    data = gap_pdf["pdf"]
    _raw, text = _render_pdf(data)
    flat = " ".join(text.split())
    assert "Nicht berechnet: Dotcom-Crash 2000-2002 und Ölkrise + Stagflation 1973-1974." in flat
    assert "Modell nicht freigegeben, deshalb nicht berechnet: Globale Finanzkrise 2008" in flat
    assert "Quelle: SIX, veröffentlichte Jahreswerte, in CHF" in flat
    assert "modelliert aus Renditen von CHF-Anleihen" not in flat and "Quelle: SNB" not in flat


def test_soll_events_use_target_amounts_not_strategy_weights(gap_pdf, monkeypatch):
    """H-332 (Basis «Vorschlag», Mutante MH): E1/E2 des Vorschlags rechnen auf
    die Gewichte der Zielbeträge des Laufs (wie H1-H6), nicht auf die
    Strategie-Gewichte. Integration: Ereignisgewichte = Abdeckung des SOLL-Blocks;
    Einheit: weichen Strategie und Zielbeträge ab, gelten die Zielbeträge."""
    from types import SimpleNamespace

    from services import backtest_stress as bs

    hypo = gap_pdf["analysis"]["result"]["hypothetical_stress"]
    events = gap_pdf["pdf"].chf_events_soll
    target = hypo["soll"]["coverage"]["bucket_weights_bps"]
    assert events["basis"] == "zielbetraege" and events["weights_bps"] == target
    assert events["equity_beta_x10000"] == hypo["soll"]["coverage"]["equity_beta_x10000"]

    seen = {}

    def fake_bundle(_db, weights, ccy, *, equity_beta_x10000, side, basis):
        seen.update(weights=dict(weights), beta=equity_beta_x10000, side=side, basis=basis)
        return {}

    monkeypatch.setattr(bs, "chf_event_bundle_for", fake_bundle)
    monkeypatch.setattr(bs, "StressFx", lambda *_a, **_k: None)
    monkeypatch.setattr(bs, "compute_stress_bundle", lambda *_a, **_k: {"scenarios": [], "unavailable_scenarios": []})
    ta = SimpleNamespace(target_equities_bps=5000, target_bonds_bps=4000, target_real_estate_bps=500,
                         target_alternatives_bps=0, target_liquidity_bps=500)
    mandate = SimpleNamespace(id="m", base_currency="CHF")
    basis = {"weights_bps": {"equities": 7000, "bonds": 3000}, "equity_beta_x10000": 11500}
    bs.compute_stress_replays(None, mandate, current_ta=ta, event_basis=basis)
    assert seen == {"weights": {"equities": 7000, "bonds": 3000}, "beta": 11500, "side": "soll",
                    "basis": "zielbetraege"}
    bs.compute_stress_replays(None, mandate, current_ta=ta, event_basis=None)  # ohne Lauf: Strategie
    assert seen["weights"]["equities"] == 5000 and seen["basis"] == "strategie" and seen["beta"] is None


def _gap_factory(path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base

    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine), engine


def _seed_gap_market(session) -> None:
    """Synthetische Ereigniskurse aller Anlageklassen (keine historischen Werte)."""
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from tests.stress_fx_helpers import seed_flat_stress_fx

    now = datetime.datetime.now(datetime.UTC).isoformat()
    seed_flat_stress_fx(session)
    for asset_class, ccy in (("Aktien", "EUR"), ("Obligationen", "CHF"), ("Immobilien", "CHF"),
                             ("Liquiditaet", "CHF"), ("Alternative", "USD")):
        for d in EQ:
            session.add(AssetClassPriceHistory(
                id=str(uuid.uuid4()), asset_class=asset_class, price_date=d,
                close_rappen=(EQ[d] if asset_class == "Aktien" else 1000) * 100, currency=ccy,
                source="yfinance:test", created_at=now, updated_at=now, **PRICE_OBS))
    for ccy, rates in (("EUR", (12071, 10451, 12036, 12010, 10128)), ("USD", (8410, 7274, 7920, 8528, 8571))):
        for d, rate in zip(EQ, rates):
            session.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                            rate_to_chf_x10000=rate, source="ecb:test",
                                            created_at=now, updated_at=now, **FX_OBS))
    session.commit()


def test_stored_analysis_binds_event_prices(tmp_path):
    """H-332 (Koordinator 27.12.): ein gespeicherter Depot-Check rechnet E1/E2
    nie mit spaeteren Kursen nach. Nach einer Kursaenderung im Speicher bleiben
    IST und Vorschlag, deren Kursbasis (mit Quelle) und die PDF-Seiten gleich;
    eine neue Speicherung sieht die neuen Kurse."""
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis

    factory, engine = _gap_factory(tmp_path / "bind.db")
    try:
        with factory() as session:
            mandate, advisor = _seed_with_holdings(session)
            _seed_gap_market(session)
            _snapshot, created = _store_analysis(session, mandate, advisor)
            sid = created["analysis_snapshot_id"]

            def render():
                analysis = dca.load_depot_check_analysis(session, mandate, sid)
                data = _build_depotcheck_data(mandate, session, analysis=analysis)
                raw, _flat = _render_pdf(data)
                pages = [[t for _y, _x, t in spots] for spots in _pdf_spots(raw)]
                return data, pages

            before, pages_before = render()
            for side in (before.chf_events_ist, before.chf_events_soll):
                assert side and side["scenarios"] and side["price_basis"] and side["fx_basis"]
                assert {entry["source"] for entry in side["price_basis"]} == {"yfinance:test"}
            for row in session.query(AssetClassPriceHistory).filter_by(asset_class="Aktien", price_date="2015-01-16"):
                row.close_rappen = 700 * 100
            for row in session.query(AssetClassFxHistory).filter_by(currency="EUR", price_date="2011-08-10"):
                row.rate_to_chf_x10000 = 9000
            session.commit()
            after, pages_after = render()
            assert after.chf_events_ist == before.chf_events_ist
            assert after.chf_events_soll == before.chf_events_soll
            strip = re.compile(r"^(Erzeugt:|Audit:).*")
            assert [[t for t in p if not strip.match(t)] for p in pages_after] == \
                [[t for t in p if not strip.match(t)] for p in pages_before]
            # Gegenprobe: neu gespeichert -> neue Kurse.
            _snapshot, fresh = _store_analysis(session, mandate, advisor)
            fresh_data = _build_depotcheck_data(
                mandate, session, analysis=dca.load_depot_check_analysis(session, mandate, fresh["analysis_snapshot_id"]))
            assert fresh_data.chf_events_ist["scenarios"] != before.chf_events_ist["scenarios"]
            assert fresh_data.chf_events_soll["scenarios"] != before.chf_events_soll["scenarios"]
    finally:
        engine.dispose()


def _pdf_spots(raw: bytes) -> list[list[tuple[float, float, str]]]:
    """Je Seite die Textstuecke (y, x, Text) ohne Fusszeile (pypdf)."""
    from io import BytesIO

    from pypdf import PdfReader

    footer = re.compile(r"^(Dieses Dokument dient|Ergebnisse\. Erstellt am|Seite \d+$|Audit:|Beratungsentscheid:|Erzeugt:)")
    pages = []
    for page in PdfReader(BytesIO(raw)).pages:
        spots: list[tuple[float, float, str]] = []

        def visit(text, cm, tm, _font, _size, spots=spots):
            if text.strip() and not footer.match(text.strip()):
                spots.append((tm[4] * cm[1] + tm[5] * cm[3] + cm[5], tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
                              text.strip()))

        page.extract_text(visitor_text=visit)
        pages.append(spots)
    return pages


def _top(spots) -> str:
    """Oberste Zeile, linke Spalte."""
    return min(spots, key=lambda s: (-round(s[0]), s[1]))[2] if spots else ""


def test_depotcheck_data_gaps_keep_notes_below_the_next_chapter_head(gap_pdf_full_stress):
    """Koordinator 27.12. (H-332): Datenluecken (keine Duration, kein Rating,
    mit Franken-Ereignissen). Passen die Hinweise nicht auf die Stressseite,
    folgt ihr Rest nach dem Kopf des naechsten Kapitels -- nie darueber und
    nie als eigene, duenne Seite; jeder Satz genau einmal, «(Fortsetzung)»
    hoechstens einmal; keine Seite traegt nur Hinweise bei unter 25 % Fuellung."""
    from reportlab.lib.units import mm

    from core.customer_terms import CHF_EVENTS_TITLE, STRESS_NOTES_CONTINUED_TITLE
    from services.pdf.styles import MARGIN_BOTTOM, MARGIN_TOP, PAGE_SIZE

    hypo = gap_pdf_full_stress["analysis"]["result"]["hypothetical_stress"]
    data = gap_pdf_full_stress["pdf"]
    events = [("Heutiges Depot", data.chf_events_ist), ("Vorschlag", data.chf_events_soll)]
    assert all(bundle and bundle.get("scenarios") for _side, bundle in events)  # Ereignistabelle gezeigt
    sections = hypothetical_note_sections(hypo, events, with_intro=False, with_release=False)
    joined_lines = " ".join(line for _h, items in sections for line in items)
    assert "keine Duration erfasst" in joined_lines and "kein Rating erfasst" in joined_lines  # Datenluecken
    raw, _flat = _render_pdf(data)
    pages = _pdf_spots(raw)
    flat = [" ".join(" ".join(t for _y, _x, t in spots).split()) for spots in pages]
    (start,) = [i for i, text in enumerate(flat) if hypo["titel"].upper() in text]
    cont_title = STRESS_NOTES_CONTINUED_TITLE.upper()
    (cont,) = [i for i, text in enumerate(flat) if cont_title in text]
    assert cont == start + 1, "der Rest folgt auf der naechsten Seite, im naechsten Kapitel"
    banner_y = max(y for y, _x, t in pages[cont] if t == "Depot-Check")
    cont_y = max(y for y, _x, t in pages[cont] if cont_title in t)
    assert banner_y > cont_y, "der Rest steht unter dem Kapitelkopf, nie darueber"
    assert _top(pages[cont]) != "" and not _top(pages[cont]).startswith(("•", *[h for h, _ in sections]))
    text = " ".join(flat[start:])
    for line in (" ".join(line.split()) for _h, items in sections for line in items):
        assert text.count(line) == 1, line
    assert text.count("(Fortsetzung)") <= 1
    inner = PAGE_SIZE[1] - MARGIN_TOP - MARGIN_BOTTOM - 12 * mm
    titles = ("Depot-Check", hypo["titel"].upper(), CHF_EVENTS_TITLE.upper(), cont_title)
    for number, spots in enumerate(pages):
        if not spots or not _top(spots).startswith(("•", *[h for h, _ in sections])) or any(
                t in flat[number] for t in titles):
            continue  # Seite mit Banner oder Abschnittstitel
        ys = [y for y, _x, _t in spots]
        fill = (max(ys) - min(ys) + 12) / inner
        assert fill >= 0.25, f"Seite {number + 1}: nur Hinweise, {fill:.0%} gefüllt: {flat[number][:300]}"


def _fx_from(by_source):
    from services.backtest_stress import ChfEventFx

    fx = ChfEventFx.__new__(ChfEventFx)
    fx._by_source = {"EUR": by_source}
    return fx


E2_DATES = ("2015-01-14", "2015-01-16")


@pytest.mark.parametrize("sources,expected", [
    # backfill vor daily vor anderen (wie die Tagesreihe des Backtests)
    ({"daily:b": {"2015-01-14": 12010, "2015-01-16": 10128},
      "backfill:a": {"2015-01-14": 12011, "2015-01-16": 10129}}, "backfill:a"),
    ({"ecb:x": {"2015-01-14": 12010, "2015-01-16": 10128},
      "daily:y": {"2015-01-14": 12011, "2015-01-16": 10129}}, "daily:y"),
    # gleicher Rang: mehr Beobachtungen, dann alphabetisch
    ({"daily:a": {"2015-01-14": 12010, "2015-01-16": 10128},
      "daily:b": {"2011-06-30": 12071, "2015-01-14": 12011, "2015-01-16": 10129}}, "daily:b"),
    ({"daily:b": {"2015-01-14": 12010, "2015-01-16": 10128},
      "daily:a": {"2015-01-14": 12011, "2015-01-16": 10129}}, "daily:a"),
    # eine Quelle mit konstantem Kurs gewinnt nie, auch nicht mit hoeherem Rang
    ({"backfill:flat": {"2011-06-30": 10000, "2015-01-14": 10000, "2015-01-16": 10000},
      "ecb:real": {"2015-01-14": 12010, "2015-01-16": 10128}}, "ecb:real"),
])
def test_event_fx_source_priority(sources, expected):
    """H-332: Quellenwahl je Ereignis und Waehrung nach
    ``CHF_EVENT_FX_PRIORITY_VERSION`` -- offengelegt, versioniert, getestet."""
    assert _fx_from(sources).source_for("EUR", E2_DATES) == expected


def test_constant_event_fx_source_makes_the_event_unavailable():
    """Traegt nur eine Quelle mit konstantem Kurs (z. B. 1.0000) die Stichtage,
    entfaellt das Ereignis mit Grund -- nie ein Ergebnis auf Platzhalterkursen."""
    from core import customer_terms as terms
    from services.backtest_stress import _EventDataMissing

    flat = {"2011-06-30": 10000, "2011-08-10": 10000, "2011-09-06": 10000,
            "2015-01-14": 10000, "2015-01-16": 10000}
    with pytest.raises(_EventDataMissing, match="konstantem Kurs"):
        _fx_from({"backfill:flat": flat}).source_for("EUR", E2_DATES)
    fx = _fx_from({"backfill:flat": flat})
    got = compute_chf_event_bundle(WEIGHTS, fx, _prices(), reference_currency="CHF")
    assert got["scenarios"] == [] and {u["id"] for u in got["unavailable_scenarios"]} == {"E1", "E2"}
    assert got["fx_basis"] == []
    assert "unplausibel konstant" in terms.HYPO_STRESS_REASON_TEXTS["STRESS_HISTORY_DATA_MISSING"]
    # Eine einzelne Beobachtung ist nicht «konstant» (keine Aussage moeglich).
    from services.backtest_stress import _constant_rate
    assert not _constant_rate({"2015-01-14": 10000}) and _constant_rate({"a": 5, "b": 5})


def test_event_bundle_discloses_both_source_priorities():
    from services.backtest_data import PRICE_SOURCE_PRIORITY_VERSION
    from services.backtest_stress import CHF_EVENT_FX_PRIORITY_VERSION

    got = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    assert got["price_source_priority"] == PRICE_SOURCE_PRIORITY_VERSION
    assert got["fx_source_priority"] == CHF_EVENT_FX_PRIORITY_VERSION
    # w41b (C-H351-04): v3 -- nur beobachtete Kurse, Widerspruch sperrt.
    assert CHF_EVENT_FX_PRIORITY_VERSION.startswith("fx-event-source-priority.v3:observed-only")
    assert "constant-on-event-dates-excluded" in CHF_EVENT_FX_PRIORITY_VERSION


def test_note_texts_have_one_colon_and_no_depotcheck(gap_pdf):
    """H-332 N-P2-8: kein doppelter Doppelpunkt («…: nicht ausgewiesen: …»), kein
    «Depotcheck» in den Saetzen, die auch der Beratungsbericht zeigt, und eine
    eigene Ueberschrift fuer die Grenzen der hypothetischen Szenarien."""
    from core.customer_terms import HYPO_NOTE_HEADINGS, HYPO_STRESS_REASON_TEXTS, STRESS_NOTE_HEADINGS

    hypo = gap_pdf["analysis"]["result"]["hypothetical_stress"]
    data = gap_pdf["pdf"]
    events = [("Heutiges Depot", data.chf_events_ist), ("Vorschlag", data.chf_events_soll)]
    sections = hypothetical_note_sections(hypo, events, with_intro=True, with_release=False)
    lines = [line for _h, items in sections for line in items]
    assert any("nicht ausgewiesen, weil" in line for line in lines)  # Grundsatz im Fall enthalten
    for line in lines:
        assert line.count(": ") <= 1, line
        assert "Depotcheck" not in line, line
    assert not any(":" in text for text in HYPO_STRESS_REASON_TEXTS.values())
    assert not set(HYPO_NOTE_HEADINGS) & set(STRESS_NOTE_HEADINGS)
    side_lines = [p for n in hypo["hinweise"] for p in n["punkte"] if "nicht berechnet" in p]
    assert all("Depotcheck" not in p for p in side_lines)


def test_event_source_text_matches_the_asset_class_series():
    """Der Quellensatz beschreibt die tatsaechliche Wahl: je Anlageklasse dieselbe
    Reihe wie im Backtest (``price_source_key``), je Ereignis und Waehrung ein
    Wechselkurs aus einer Quelle, nie eine konstante Quelle."""
    from core.customer_terms import CHF_EVENT_SOURCE_TEXT

    assert "je Anlageklasse dieselbe Reihe wie im Backtest" in CHF_EVENT_SOURCE_TEXT
    assert "je Ereignis und Währung ein Wechselkurs aus einer einzigen Quelle" in CHF_EVENT_SOURCE_TEXT
    assert "nie aus einer Quelle mit konstantem Kurs" in CHF_EVENT_SOURCE_TEXT
    assert "fehlt einer dieser Kurse, entfällt das Ereignis" in CHF_EVENT_SOURCE_TEXT


def test_fx_basis_lists_only_shown_events():
    """H-332 N-P2-8: ``fx_basis`` fuehrt nur Kurse ausgewiesener Ereignisse.
    E2 entfaellt (Obligationenkurs am 16.1.2015 fehlt), nachdem sein EUR-Kurs
    schon gelesen war -- dieser Kurs steht nicht in der Kursbasis."""
    fx = _fx_from({"ecb:test": {d: rate for (_c, d), rate in FX.items()}})
    bd = {d: v for d, v in BD.items() if d != "2015-01-16"}
    got = compute_chf_event_bundle(WEIGHTS, fx, _prices(bd=bd), reference_currency="CHF")
    assert [s["id"] for s in got["scenarios"]] == ["E1"]
    assert [u["id"] for u in got["unavailable_scenarios"]] == ["E2"]
    e1_dates = {d for d in EQ if d.startswith("2011")}
    assert {p["date"] for p in got["fx_basis"]} == e1_dates
    assert {p["source"] for p in got["fx_basis"]} == {"ecb:test"}


def test_continued_heading_appears_once_over_three_pages():
    """H-332: ein Abschnitt ueber drei und mehr Seiten heisst auf jeder
    Folgeseite genau «<Abschnitt> (Fortsetzung)» -- nie «(Fortsetzung) (Fortsetzung)».
    Ohne ``overflow`` (Fluss ueber die Seite) und im Rest von ``DeferredNotes``."""
    from core.customer_terms import HYPO_NOTE_CONTINUED
    from services.pdf.components.stress_table import NoteColumns

    items = [f"Abdeckung {i}: ein Satz, der in der Spalte sicher umbricht und Platz braucht." for i in range(30)]
    piece, headings, seen = NoteColumns([("Abdeckung", items)]), [], []
    _w, full = piece.wrap(300, 10_000)
    avail = full / 4
    for _page in range(20):
        parts = piece.split(300, avail)
        if parts == [piece]:
            seen += [i for _h, its in piece._sections for i in its]
            headings.append(piece._sections[0][0])
            break
        first, piece = parts
        headings.append(first._sections[0][0])
        seen += [i for _h, its in first._sections for i in its]
    assert len(headings) >= 3 and seen == items
    cont = HYPO_NOTE_CONTINUED.format(heading="Abdeckung")
    assert headings == ["Abdeckung"] + [cont] * (len(headings) - 1)


def test_app_event_notes_have_heading_and_bullets_like_the_pdf(stored):
    """H-332 (Koordinator 27.12.): In der App stehen die Hinweise zu den
    Franken-Ereignissen unter der Ueberschrift «Franken-Ereignisse», die
    Einleitung ist ein Punkt wie jeder Satz -- dieselbe Folge wie im PDF
    (Abschnitt aus ``hypothetical_note_sections``, nur Vorschlag)."""
    from core.customer_terms import CHF_EVENTS_NOTE_HEADING

    events = stored["pdf"].chf_events_soll
    assert events["hinweis_titel"] == CHF_EVENTS_NOTE_HEADING
    app = _render_app(stored["payload"], {"chf_events": events})
    start = app.index(CHF_EVENTS_NOTE_HEADING)
    expected = dict(hypothetical_note_sections(_hypo(stored), [("Vorschlag", events)], with_intro=False,
                                               sides=("soll",), with_release=False))[CHF_EVENTS_NOTE_HEADING]
    assert app[start + 1:start + 1 + len(expected)] == ["• " + line for line in expected]
    assert events["einleitung"] not in app  # nie als Zeile ohne Punkt
    # Einleitung als erster Punkt genau dann, wenn ein Ereignis ausgewiesen ist (H-342 P2-3).
    assert (expected[0] == events["einleitung"]) is bool(events["scenarios"])
    shown = {**events, "scenarios": [{"id": "E2", "label": "x", "period": "x", "rendite_text": "-0.1 %",
                                      "max_verlust_text": "-0.1 %"}], "unavailable_scenarios": []}
    app = _render_app(stored["payload"], {"chf_events": shown})
    start = app.index(CHF_EVENTS_NOTE_HEADING)
    assert app[start + 1] == "• " + events["einleitung"]


# H-342 N-P1-1 (Pruefer A1174c): echte EZB-nahe Testkurse EUR/CHF x10000.
_EUR_REAL = {"2011-06-30": 12071, "2011-08-10": 10451, "2011-09-06": 12036,
             "2015-01-14": 12010, "2015-01-16": 10128}


@pytest.mark.parametrize("tag,backfill", [
    # vorwaerts gefuellt: 16.1.2015 = 14.1.2015, ueber alle fuenf Tage aber nicht konstant
    ("e2_forward_filled", {**_EUR_REAL, "2015-01-16": _EUR_REAL["2015-01-14"]}),
    # konstant nur auf den drei Stichtagen von E1, 2015 echt
    ("e1_flat", {d: (11000 if d.startswith("2011") else v) for d, v in _EUR_REAL.items()}),
])
def test_source_constant_on_one_events_dates_never_wins(tag, backfill):
    """H-342 N-P1-1: Die Konstanz zaehlt auf den Stichtagen DES Ereignisses. Eine
    Quelle mit Vorrang (backfill), die dort konstant ist, verliert gegen die
    plausible Quelle -- E2 -1446 bp, E1 -237 / maxDD 1584 bp wie mit echten Kursen."""
    fx = _fx_from({"backfill:filled": backfill, "daily:real": dict(_EUR_REAL)})
    got = compute_chf_event_bundle(WEIGHTS, fx, _prices(bd={d: 1000 for d in EQ}), reference_currency="CHF")
    scen = {x["id"]: (x["cumulative_return_bps"], x["max_drawdown_bps"]) for x in got["scenarios"]}
    assert scen == {"E1": (-237, 1584), "E2": (-1446, 1446)}, tag
    affected = ("2015-01-14", "2015-01-16") if tag.startswith("e2") else ("2011-06-30", "2011-08-10", "2011-09-06")
    assert {p["source"] for p in got["fx_basis"] if p["date"] in affected} == {"daily:real"}
    # Ohne plausible Alternative entfaellt das betroffene Ereignis mit Grund.
    alone = compute_chf_event_bundle(WEIGHTS, _fx_from({"backfill:filled": backfill}),
                                     _prices(bd={d: 1000 for d in EQ}), reference_currency="CHF")
    missing = {u["id"]: u["reason_code"] for u in alone["unavailable_scenarios"]}
    assert missing == {("E2" if tag.startswith("e2") else "E1"): "STRESS_HISTORY_DATA_MISSING"}


def test_eur_mandate_shows_no_event_intro():
    """H-342 P2-3: ohne ausgewiesenes Franken-Ereignis (EUR-Mandat) keine
    Einleitung «Wertänderung der gezeigten …» -- nur der Grund (PDF und App)."""
    from core.customer_terms import CHF_EVENTS_INTRO, CHF_EVENTS_NOTE_HEADING

    eur = compute_chf_event_bundle(WEIGHTS, None, None, reference_currency="EUR", basis="zielbetraege")
    sections = dict(hypothetical_note_sections(None, [("Vorschlag", eur)], with_intro=False, sides=("soll",)))
    assert sections[CHF_EVENTS_NOTE_HEADING] == eur["texte"]
    assert CHF_EVENTS_INTRO not in sections[CHF_EVENTS_NOTE_HEADING]
    app = _render_app({}, {"chf_events": eur})
    assert CHF_EVENTS_INTRO not in " ".join(app) and ("• " + eur["texte"][0]) in app
    chf = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    shown = dict(hypothetical_note_sections(None, [("Vorschlag", chf)], with_intro=False, sides=("soll",)))
    assert shown[CHF_EVENTS_NOTE_HEADING][0] == CHF_EVENTS_INTRO


def test_advisory_long_notes_continue_with_heading():
    """H-342 P2-4: lange Hinweise im Beratungsbericht laufen mit «<Abschnitt>
    (Fortsetzung)» auf die Folgeseite, jeder Punkt genau einmal und in
    Reihenfolge, die Fortsetzung je Seite genau einmal (wie im Depot-Check)."""
    from io import BytesIO

    from reportlab.platypus import SimpleDocTemplate

    from core.customer_terms import HYPO_NOTE_CONTINUED
    from services.pdf.documents.advisory_report import _hypothetical_notes, make_advisory_styles

    extra = [f"Zusatzhinweis {i:03d} zur Prüfung des Seitenumbruchs mit einem längeren Satz." for i in range(150)]
    events = compute_chf_event_bundle(WEIGHTS, _Fx(FX), _prices(), reference_currency="CHF")
    events["texte"] = list(events["texte"]) + extra
    buffer = BytesIO()
    SimpleDocTemplate(buffer).build(_hypothetical_notes(None, events, make_advisory_styles()))
    pages = [" ".join(t for _y, _x, t in sorted(spots, key=lambda s: (-s[0], s[1]))) for spots in _pdf_spots(buffer.getvalue())]
    assert len(pages) >= 4  # H-347 N-P2-3: mindestens drei Folgeseiten
    text = " ".join(pages)
    positions = [text.index(line) for line in extra]
    assert positions == sorted(positions) and all(text.count(line) == 1 for line in extra)
    continued = HYPO_NOTE_CONTINUED.format(heading="Franken-Ereignisse")
    suffix = HYPO_NOTE_CONTINUED.format(heading="").strip()
    for page in pages[1:]:
        assert page.count(continued) == 1 and page.lstrip().startswith(continued), page[:120]
        # H-347 N-P2-3 (Mutant D8): ab der dritten Seite nie «(Fortsetzung) (Fortsetzung)».
        assert page.count(suffix) == 1, page[:160]
    assert continued not in pages[0]


def test_ist_stress_limits_stay_with_their_table_or_carry_a_continuation_head(gap_pdf):
    """H-389 (A1210b-08): im IST-Block steht «Grenzen» bei der Tabelle; wandert
    ein Hinweisabsatz nach dem Umbruch auf die Folgeseite, steht dort oben der
    Fortsetzungskopf."""
    from io import BytesIO

    from pypdf import PdfReader

    from core.customer_terms import STRESS_IST_NOTES_CONTINUED_TITLE as STRESS_NOTES_CONTINUED_TITLE
    raw, _text = _render_pdf(gap_pdf["pdf"])
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(raw)).pages]
    head = "HISTORISCHE STRESS-SZENARIEN FÜR DAS HEUTIGE DEPOT"
    start = next(i for i, t in enumerate(pages) if head in t.upper())
    table = next(i for i in range(start, len(pages)) if "Erholung (Mt.)" in pages[i])
    if "Grenzen" not in pages[table]:
        nxt = pages[table + 1]
        assert STRESS_NOTES_CONTINUED_TITLE.upper() in nxt.upper()
        assert nxt.upper().index(STRESS_NOTES_CONTINUED_TITLE.upper()) < nxt.index("Grenzen")
    assert "Modell nicht freigegeben, deshalb nicht berechnet" in " ".join(pages[table:table + 2])


def test_continued_note_carries_the_head_only_at_the_top_of_a_frame():
    from types import SimpleNamespace

    from reportlab.platypus import Paragraph
    from reportlab.lib.styles import getSampleStyleSheet

    from services.pdf.documents.depotcheck import _ContinuedNote
    note = Paragraph("Grenzen Satz " * 40, getSampleStyleSheet()["Normal"])
    plain = note.wrap(400, 500)[1]
    wrapped = _ContinuedNote("Weitere Hinweise zu den Stress-Szenarien", note)
    assert wrapped.wrap(400, 500)[1] == plain          # ohne Rahmen (Ausmessen)
    wrapped._frame = SimpleNamespace(_atTop=0)
    assert wrapped.wrap(400, 500)[1] == plain          # mitten auf der Seite
    wrapped._frame = SimpleNamespace(_atTop=1)
    assert wrapped.wrap(400, 500)[1] > plain           # oben nach dem Umbruch: mit Kopf
    wrapped._frame = SimpleNamespace(_atTop=0)
    parts = wrapped.split(400, plain / 2)              # Rest wandert: wieder mit Kopf-Faehigkeit
    assert len(parts) == 2 and all(isinstance(p, _ContinuedNote) for p in parts)
