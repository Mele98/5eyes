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
    assert "Aktien mit dem Aktienfaktor (Beta) 1.20 des Depots gerechnet." in got["texte"]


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
            seed_flat_stress_fx(session)
            _snapshot, created = _store_analysis(session, mandate, advisor)
            analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
            payload = get_depot_check(mandate.id, analysis_snapshot_id=created["analysis_snapshot_id"],
                                      db=session, current_user=advisor)
            live = get_depot_check(mandate.id, analysis_snapshot_id=None, db=session, current_user=advisor)
            pdf = _build_depotcheck_data(mandate, session, analysis=analysis)
            legacy = _as_v2(analysis)
            dca.verify_depot_check_analysis(legacy)
            legacy_pdf = _build_depotcheck_data(mandate, session, analysis=legacy)
        yield {"analysis": analysis, "payload": payload, "live": live, "pdf": pdf, "legacy": legacy,
               "legacy_payload": dca.public_depot_check_payload(legacy), "legacy_pdf": legacy_pdf}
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
    kein Hinweis geht verloren, keine Seite traegt nur den Abschnittsrest."""
    from io import BytesIO

    from pypdf import PdfReader


    raw, _flat = _render_pdf(stored["pdf"])
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(raw)).pages]
    hypo = _hypo(stored)
    title = hypo["titel"].upper()
    (start,) = [i for i, p in enumerate(pages) if title in p]
    text = " ".join(pages[start:start + 2])
    text = text[text.index(title):]  # «Grenzen» steht auch beim historischen Stress davor
    first_row, last_row = text.index(hypo["zeilen"][0]["label"]), text.index(hypo["zeilen"][-1]["label"])
    assert text.index(title) < first_row < last_row < text.index("Abdeckung") < text.index("Grenzen")
    for line in all_lines(hypo, [("Heutiges Depot", stored["pdf"].chf_events_ist),
                                 ("Vorschlag", stored["pdf"].chf_events_soll)]):
        if line != hypo["einleitung"] and line not in {row["label"] for row in hypo["zeilen"]}:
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

    def fake_replays(db, mandate, *, current_ta=None, equity_beta_x10000=None):
        seen["beta"] = equity_beta_x10000
        return {"scenarios": [], "warning": "x"}

    monkeypatch.setattr(ar, "backtest_customer_release", lambda: True)
    monkeypatch.setattr(ar, "_cached_projection_gate", lambda db, m: SimpleNamespace(note=""))
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda db, m: False)
    monkeypatch.setattr(ar, "_cached_current_ta", lambda db, m: None)
    monkeypatch.setattr(bs, "compute_stress_replays", fake_replays)
    dc = {"hypothetical_stress": {"status": "berechnet", "soll": {"coverage": {"equity_beta_x10000": 11500}}}}
    out = ar._build_stress_replay(None, SimpleNamespace(id="m"), dc=dc)
    assert seen["beta"] == 11500
    assert out["hypothetical"]["soll"]["coverage"]["equity_beta_x10000"] == 11500
    # Ohne Kundenfreigabe (H-294): weder Faktorschocks noch E1/E2 im Kundendokument.
    monkeypatch.setattr(ar, "backtest_customer_release", lambda: False)
    withheld = ar._build_stress_replay(None, SimpleNamespace(id="m"), dc=dc)
    assert not withheld.get("hypothetical") and not withheld.get("chf_events")
