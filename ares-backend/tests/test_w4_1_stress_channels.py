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
                                         created_at=now))
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Obligationen", price_date=d,
                                         close_rappen=BD[d] * 100, currency="CHF", source="yfinance:test", updated_at=now,
                                         created_at=now))
        for (ccy, d), rate in FX.items():
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                      rate_to_chf_x10000=round(rate * 10000), source="ecb:test",
                                      created_at=now, updated_at=now))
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
    kein Hinweis geht verloren. Reichen die Hinweise ueber die Seite (Fixture mit
    fehlender Duration und ohne Ereigniskurse), laufen sie in zwei Spalten weiter."""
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
    text = " ".join(pages[start:start + 2])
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
    (limits,) = [n for n in hypo["hinweise"] if n["titel"] == "Grenzen"]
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
                                             updated_at=now, created_at=now))
        for (ccy, d), rate in FX.items():
            # E1 vollständig bei der EZB; E2 gemischt: 14.1. nur yahoo, 16.1. nur EZB.
            src = "yahoo:test" if d == "2015-01-14" else "ecb:test"
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                      rate_to_chf_x10000=round(rate * 10000), source=src,
                                      created_at=now, updated_at=now))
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
                                      created_at=now, updated_at=now))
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
                                         updated_at=now, created_at=now))
        # Kürzere Reihe einer gleichrangigen Quelle (alphabetisch vorne): verliert,
        # weil sie weniger Beobachtungen hat.
        s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date="2011-06-30",
                                     close_rappen=5, currency="EUR", source="yfinance:a",
                                     updated_at=now, created_at=now))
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
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.stress_fx_helpers import seed_flat_stress_fx
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis

    engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('w41gap') / 'gap.db'}",
                           connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = datetime.datetime.now(datetime.UTC).isoformat()
    try:
        with factory() as session:
            mandate, advisor = _seed_with_holdings(session)
            seed_flat_stress_fx(session)
            for asset_class, ccy in (("Aktien", "EUR"), ("Obligationen", "CHF"), ("Immobilien", "CHF"),
                                     ("Liquiditaet", "CHF"), ("Alternative", "USD")):
                for d in EQ:
                    session.add(AssetClassPriceHistory(
                        id=str(uuid.uuid4()), asset_class=asset_class, price_date=d,
                        close_rappen=(EQ[d] if asset_class == "Aktien" else 1000) * 100, currency=ccy,
                        source="yfinance:test", created_at=now, updated_at=now))
            for ccy, rates in (("EUR", (12071, 10451, 12036, 12010, 10128)), ("USD", (8410, 7274, 7920, 8528, 8571))):
                for d, rate in zip(EQ, rates):
                    session.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d,
                                                    rate_to_chf_x10000=rate, source="ecb:test",
                                                    created_at=now, updated_at=now))
            session.commit()
            _snapshot, created = _store_analysis(session, mandate, advisor)
            analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
            yield {"analysis": analysis, "pdf": _build_depotcheck_data(mandate, session, analysis=analysis)}
    finally:
        engine.dispose()


def test_depotcheck_data_gaps_leave_no_sparse_notes_page(gap_pdf):
    """Koordinator 27.12.: Datenluecken (keine Duration, kein Rating) -- keine
    Seite, die nur Hinweise traegt und zu weniger als 25 % gefuellt ist; laufen
    die Hinweise ueber die Seite, beginnt der Rest mit einer Ueberschrift."""
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.units import mm

    from core.customer_terms import CHF_EVENTS_TITLE
    from services.pdf.styles import MARGIN_BOTTOM, MARGIN_TOP, PAGE_SIZE

    hypo = gap_pdf["analysis"]["result"]["hypothetical_stress"]
    data = gap_pdf["pdf"]
    events = [("Heutiges Depot", data.chf_events_ist), ("Vorschlag", data.chf_events_soll)]
    assert all(bundle and bundle.get("scenarios") for _side, bundle in events)  # Ereignistabelle gezeigt
    joined = " ".join(all_lines(hypo, events))
    assert "keine Duration erfasst" in joined and "kein Rating erfasst" in joined  # Fixture: Datenluecken
    raw, _flat = _render_pdf(data)
    footer = re.compile(r"^(Dieses Dokument dient|Ergebnisse\. Erstellt am|Seite \d+$|Audit:|Beratungsentscheid:|Erzeugt:)")
    inner = PAGE_SIZE[1] - MARGIN_TOP - MARGIN_BOTTOM - 12 * mm
    headings = [h for h, _items in hypothetical_note_sections(hypo, events, with_intro=False, with_release=False)]
    titles = ("Depot-Check", hypo["titel"].upper(), CHF_EVENTS_TITLE.upper())  # Banner, Abschnittstitel
    pages = []
    for page in PdfReader(BytesIO(raw)).pages:
        spots: list[tuple[float, float, str]] = []

        def visit(text, cm, tm, _font, _size, spots=spots):
            if text.strip() and not footer.match(text.strip()):
                spots.append((tm[4] * cm[1] + tm[5] * cm[3] + cm[5], tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
                              text.strip()))

        page.extract_text(visitor_text=visit)
        pages.append(spots)
    flat = [" ".join(" ".join(t for _y, _x, t in spots).split()) for spots in pages]

    def top(spots):  # oberste Zeile, linke Spalte
        return min(spots, key=lambda s: (-round(s[0]), s[1]))[2] if spots else ""
    (start,) = [i for i, text in enumerate(flat) if hypo["titel"].upper() in text]
    last = " ".join(hypothetical_note_sections(hypo, events, with_intro=False, with_release=False)[-1][1][-1].split())
    end = next(i for i in range(start, len(flat)) if last[-45:] in flat[i])
    assert end == start + 1  # die Fixture laeuft wirklich ueber die Seite
    for number in range(start + 1, end + 1):  # weitergelaufene Hinweise
        first = top(pages[number])
        assert first.startswith(tuple(headings)), f"Seite {number + 1} beginnt ohne Überschrift: {first[:60]}"
    for number, spots in enumerate(pages):
        text = flat[number]
        if not spots or not top(spots).startswith(("•", *headings)) or any(t in text for t in titles):
            continue  # Seite mit Banner oder Abschnittstitel
        ys = [y for y, _x, _t in spots]
        fill = (max(ys) - min(ys) + 12) / inner
        assert fill >= 0.25, f"Seite {number + 1}: nur Hinweise, {fill:.0%} gefüllt"
