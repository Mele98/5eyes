"""H-317b: Amtliche SNB-Monatsendkurse fuer die Stress-Szenarien vor 2003.

Befund (H-317 §9.2): Der Kursspeicher hatte USD/CHF erst ab 16.9.2003 (Kursabgleich);
Dotcom (Start 31.12.1999) und 1973/74 (Start 31.12.1972) wurden fuer CHF-Mandate
mit ``BACKTEST_FX_RATE_MISSING`` ausgeblendet.

Fix: die Monatsendreihe der Schweizerischen Nationalbank (Wuerfel ``devkum``, M1,
USD1/EUR1) liegt als Rohdatei mit gepinnter Pruefsumme im Repo und als
eingebettete Daten (``core.snb_fx_reference``); der Kursabgleich schreibt sie
als eigene Quelle ``reference:snb-devkum-m1@<Ausgabe>``. Regeln:
- Die Tagesreihe bleibt massgebend; die SNB-Reihe fuellt nur Stichtage VOR dem
  ersten Tageskurs derselben Waehrung.
- Ein Stressfenster wird ganz aus EINER Quelle gerechnet, sonst nicht ausgewiesen.
- Der Backtest (Tages- und Jahresmodus) verwendet die Monatswerte nie.

Orakel (G3, Mix 40/30/10/10/10, vom Stress-Agenten mit SNB-Monatsenden gerechnet,
vom Koordinator fuer 1973/74 bestaetigt, hier mit exakten Bruechen abgeschrieben):
Dotcom kumuliert -14.94 % / MDD 17.24 %; 1973/74 -31.86 % / MDD 31.86 %.
Kurse: 3.7740 / 3.2435 / 2.5400 (1972-74), 1.5980 / 1.6353 / 1.6782 / 1.3872 (1999-2002).
"""
from __future__ import annotations

import datetime
import importlib.util
import uuid
from fractions import Fraction
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from tests.stress_fx_helpers import mark_event_days_observed
import models  # noqa: F401  (alle Tabellen registrieren)

BACKEND = Path(__file__).resolve().parents[1]
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# d1chf2 (H-354 P2-D): CHF-Obligationen im Stress = Anleihen Schweiz (ohne
# Jahreswert vor 2014 «nicht berechnet»). Die Kursquellen-Proben fuer CHF laufen
# auf W_FX (Obligationen-Anteil in USD-Aktien); Orakel mit exakten Bruechen aus
# denselben Kursen (test_h317_stress_chf_real_fx.ORACLE_CHF_FX).
# Vorher (W, US-Obligationen umgerechnet): Dotcom -1493.985 / 1723.607,
# 1973/74 -3186.187 / 3186.187.
from tests.test_h317_stress_chf_real_fx import ORACLE_CHF_FX, W_FX  # noqa: E402

# (kumuliert, MDD) in bp, exakte Brueche (Toleranz 1 bp)
ORACLE_SNB = {sid: ORACLE_CHF_FX[sid] for sid in ("dotcom_2000_2002", "stagflation_1973_1974")}
SNB_LABEL = "Schweizerische Nationalbank, Monatsende"


def _script():
    spec = importlib.util.spec_from_file_location("import_snb_devkum", BACKEND / "scripts" / "import_snb_devkum.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h317b.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    engine.dispose()


def _import_snb(sf):
    from services.market_data.asset_class_price_backfill import import_snb_reference_fx

    with sf() as s:
        result = import_snb_reference_fx(s)
        s.commit()
    return result


def _seed_daily(sf, rates, source="backfill:CHF=X"):
    from models.snapshots import AssetClassFxHistory

    now = datetime.datetime.now(datetime.UTC).isoformat()
    with sf() as s:
        for d, x in rates.items():
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d, rate_to_chf_x10000=x,
                                      source=source, created_at=now, updated_at=now))
        s.commit()
    mark_event_days_observed(sf)  # A1199-01: Ereignistag beobachtet (wie der Kursabgleich)


def _bundle(sf, ccy="CHF"):  # CHF: W_FX, sonst W
    from services.backtest_stress import StressFx, compute_stress_bundle

    with sf() as s:
        return compute_stress_bundle(W_FX if ccy == "CHF" else W, StressFx(s, ccy))


# --- Quelle: Rohdatei, Pruefsumme, Einheit ---------------------------------------
def test_raw_file_checksum_and_embedded_values_match_the_official_file():
    from core import snb_fx_reference as ref

    script = _script()
    raw = (BACKEND / "scripts" / "reference_data" / "snb_devkum_m1_usd1_eur1.csv").read_bytes()
    assert script.sha256_bytes(raw) == ref.SNB_DEVKUM_SHA256 == script.SNB_DEVKUM_SHA256
    assert (BACKEND / "core" / "snb_fx_reference.py").read_text(encoding="utf-8") == script.render_module(raw)
    assert ref.SNB_DEVKUM_M1 == script.parse_devkum_csv(raw)
    assert raw.startswith('﻿"CubeId";"devkum"'.encode("utf-8"))
    assert b'"PublishingDate";"2026-12-01 14:30"' in raw
    usd, eur = ref.SNB_DEVKUM_M1["USD"], ref.SNB_DEVKUM_M1["EUR"]
    assert (usd[0][0], usd[-1][0], len(usd)) == ("1970-01-31", "2026-11-30", 682)
    assert (eur[0][0], eur[-1][0], len(eur)) == ("1999-01-31", "2026-11-30", 335)
    assert "1972-06-30" not in dict(usd)  # SNB ohne Monatsendwert: Luecke bleibt Luecke
    assert ref.SNB_FX_SOURCE == "reference:snb-devkum-m1@2026-12-01" and ref.SNB_FX_FIXING == "month_end"


def test_unit_is_chf_per_one_unit_and_unknown_units_are_rejected():
    script = _script()
    head = '﻿"CubeId";"devkum"\r\n"PublishingDate";"x"\r\n\r\n"Date";"D0";"D1";"Value"\r\n'
    assert script.parse_devkum_csv((head + '"1972-12";"M1";"USD1";"3.774"\r\n').encode("utf-8")) == {
        "USD": (("1972-12-31", "3.774"),)}
    with pytest.raises(ValueError, match="Waehrungseinheit"):
        script.parse_devkum_csv((head + '"1972-12";"M1";"JPY100";"1.25"\r\n').encode("utf-8"))
    with pytest.raises(ValueError, match="Monatsende"):
        script.parse_devkum_csv((head + '"1972-12";"M0";"USD1";"3.8"\r\n').encode("utf-8"))


def test_import_stores_month_end_rates_with_own_provenance_idempotently(sf):
    from models.snapshots import AssetClassFxHistory

    first = _import_snb(sf)
    again = _import_snb(sf)
    assert first["rows_written"] == 682 + 335 and again["rows_written"] == 0
    assert (first["source"], first["fixing"], first["as_of"]) == (
        "reference:snb-devkum-m1@2026-12-01", "month_end", "2026-12-01")
    assert first["label"] == SNB_LABEL
    with sf() as s:
        rows = {(r.currency, r.price_date): r for r in s.query(AssetClassFxHistory)}
    # «USD 1.-» in CHF, 4 Dezimalen kaufmaennisch (0.96825 -> 0.9683; nie x100)
    assert rows[("USD", "1972-12-31")].rate_to_chf_x10000 == 37740
    assert rows[("USD", "1974-12-31")].rate_to_chf_x10000 == 25400
    assert rows[("USD", "1999-12-31")].rate_to_chf_x10000 == 15980
    assert rows[("USD", "2002-12-31")].rate_to_chf_x10000 == 13872
    assert rows[("USD", "2019-12-31")].rate_to_chf_x10000 == 9683
    assert rows[("EUR", "1999-12-31")].rate_to_chf_x10000 == 16059
    assert {r.source for r in rows.values()} == {"reference:snb-devkum-m1@2026-12-01"}


# --- G3: Orakel ueber die Engine -------------------------------------------------
def test_chf_oracle_dotcom_and_1973_from_snb_month_ends_fresh_db(sf):
    _import_snb(sf)
    bundle = _bundle(sf)
    by_id = {sc["id"]: sc for sc in bundle["scenarios"]}
    for sid, (cum, mdd) in ORACLE_SNB.items():
        sc = by_id[sid]
        assert abs(sc["cumulative_return_bps"] - cum) <= 1, (sid, sc["cumulative_return_bps"])
        assert abs(sc["max_drawdown_bps"] - mdd) <= 1, (sid, sc["max_drawdown_bps"])
        assert sc["fx_source"] == {"kind": "snb_monthly", "label": SNB_LABEL, "fixing": "month_end",
                                   "source": "reference:snb-devkum-m1@2026-12-01", "as_of": "2026-12-01"}
    used = {(u["currency"], u["date"]): u for u in bundle["fx_basis"]}
    assert used[("USD", "1972-12-31")]["rate_to_chf"] == 3.774
    assert used[("USD", "1974-12-31")]["rate_to_chf"] == 2.54
    assert [used[("USD", f"{y}-12-31")]["rate_to_chf"] for y in range(1999, 2003)] == [1.598, 1.6353, 1.6782, 1.3872]
    # Covid braucht den 23.3.2020 -- kein Monatsende: nie mit dem Februarwert gerechnet
    assert "covid_2020" in {u["id"] for u in bundle["unavailable_scenarios"]}


def test_daily_series_stays_authoritative_snb_fills_only_before_it(sf):
    from tests.test_h317_stress_chf_real_fx import USD_CHF
    ORACLE_CHF = ORACLE_CHF_FX  # noqa: N806

    _import_snb(sf)
    daily = {d: x for d, x in USD_CHF.items() if d >= "2003-09-16"}
    daily["2003-09-16"] = 13950
    daily["2020-12-31"] = 8813  # weicht vom SNB-Monatsende ab: die Tagesreihe gilt
    _seed_daily(sf, daily)
    bundle = _bundle(sf)
    assert not bundle["unavailable_scenarios"]
    by_id = {sc["id"]: sc for sc in bundle["scenarios"]}
    kinds = {sid: sc["fx_source"]["kind"] for sid, sc in by_id.items()}
    assert kinds == {"dotcom_2000_2002": "snb_monthly", "stagflation_1973_1974": "snb_monthly",
                     "global_financial_crisis_2008": "daily", "covid_2020": "daily", "bonds_crash_2022": "daily"}
    assert by_id["global_financial_crisis_2008"]["fx_source"]["source"] == "backfill:CHF=X"
    for sid in ("dotcom_2000_2002", "stagflation_1973_1974", "global_financial_crisis_2008", "bonds_crash_2022"):
        cum, mdd = ORACLE_CHF[sid]
        assert abs(by_id[sid]["cumulative_return_bps"] - cum) <= 1, sid
        assert abs(by_id[sid]["max_drawdown_bps"] - mdd) <= 1, sid
    used = {(u["currency"], u["date"]): u for u in bundle["fx_basis"]}
    assert used[("USD", "2020-12-31")]["rate_to_chf"] == 0.8813 and "source" not in used[("USD", "2020-12-31")]
    assert used[("USD", "2001-12-31")]["source"] == "reference:snb-devkum-m1@2026-12-01"
    note = bundle["currency_note"]
    assert f"{SNB_LABEL}: Dotcom-Crash 2000-2002 und Ölkrise + Stagflation 1973-1974." in note
    assert ("Tageskurse des Ares-Kursspeichers: Globale Finanzkrise 2008, Covid-Crash 2020 und "
            "Bond-Crash + Equity-Bear 2022.") in note


def test_window_is_never_mixed_from_two_sources(sf):
    """Tagesreihe ab 29.6.2001: Dotcom braucht 1999/2000 (nur SNB) und 2001/2002
    (Tagesreihe) -- keine Quelle traegt das ganze Fenster -> nicht ausgewiesen."""
    _import_snb(sf)
    _seed_daily(sf, {"2001-06-29": 17300, "2001-12-31": 16782, "2002-12-31": 13872})
    bundle = _bundle(sf)
    missing = {u["id"]: u for u in bundle["unavailable_scenarios"]}
    assert "dotcom_2000_2002" in missing
    assert missing["dotcom_2000_2002"]["reason_code"] == "BACKTEST_FX_RATE_MISSING"
    assert "stagflation_1973_1974" in {sc["id"] for sc in bundle["scenarios"]}  # ganz vor der Tagesreihe


def test_eur_mandate_gets_1973_hidden_no_eur_before_1999(sf):
    _import_snb(sf)
    bundle = _bundle(sf, "EUR")
    shown = {sc["id"]: sc for sc in bundle["scenarios"]}
    assert shown["dotcom_2000_2002"]["fx_source"]["kind"] == "snb_monthly"
    assert "stagflation_1973_1974" in {u["id"] for u in bundle["unavailable_scenarios"]}


# --- Backtest: Monatswerte nie -------------------------------------------------
def test_backtest_never_uses_snb_month_ends_daily_or_annual(sf):
    from models.snapshots import AssetClassPriceHistory
    from services.backtest_data import (
        BacktestBlocked,
        _load_fx_to_chf,
        convert_annual_returns,
        load_daily_returns_series,
    )

    _import_snb(sf)
    now = datetime.datetime.now(datetime.UTC).isoformat()
    with sf() as s:
        assert "USD" not in _load_fx_to_chf(s, {"USD"})
        for ac in ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet"):
            for d, px in (("2002-12-30", 10000), ("2002-12-31", 10100)):
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=ac, price_date=d, close_rappen=px,
                                             currency="USD", source="backfill:X", created_at=now, updated_at=now))
        s.commit()
        with pytest.raises(BacktestBlocked) as daily:
            load_daily_returns_series(s, reference_currency="CHF")
        assert daily.value.reason_code == "BACKTEST_FX_RATE_MISSING"
        rows = {2001: {"equities": {"bps": -1682, "currency": "USD", "basis": "TR", "source": "x"}}}
        with pytest.raises(BacktestBlocked) as annual:
            convert_annual_returns(s, rows, [2001], ["equities"], "CHF")
        assert annual.value.reason_code == "BACKTEST_FX_RATE_MISSING"


def test_backtest_input_evidence_ignores_snb_rows(sf):
    from services.backtest_strategy import _fx_rows

    _seed_daily(sf, {"2008-12-31": 10562})
    with sf() as s:
        before = _fx_rows(s, "2008-01-01", "2009-12-31")
    _import_snb(sf)
    with sf() as s:
        assert _fx_rows(s, "2008-01-01", "2009-12-31") == before


# --- Kundentext gegliedert ----------------------------------------------------
def test_customer_note_is_structured_and_keeps_every_source_part(sf):
    from core.customer_terms import STRESS_NOTE_HEADINGS, stress_note_blocks

    _import_snb(sf)
    bundle = _bundle(sf)
    blocks = stress_note_blocks(bundle["currency_note"])
    assert [line for kind, line in blocks if kind == "heading"] == list(STRESS_NOTE_HEADINGS)
    assert all(kind in ("heading", "bullet") for kind, _ in blocks)
    note = bundle["currency_note"]
    for brand in ("MSCI", "Bloomberg", "Nareit", "FTSE", "Damodaran", "SARON", "URTH", "GLD", "VNQ", "AGG",
                  "Yahoo", "CHF=X", "devkum", "Stooq"):
        assert brand not in note
    assert "Kurse der Nationalbank sind Monatsendwerte, keine Tagesschlusskurse." in note
    assert "Nicht ausgewiesen: Covid-Crash 2020." in note


# --- G4: App = API = PDF (Beratungsbericht, Depotcheck) ---------------------------
def _pdf_text(pdf: bytes) -> str:
    from io import BytesIO

    from pypdf import PdfReader

    return " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages)


def test_app_api_and_both_pdfs_show_the_same_snb_numbers_and_sources(sf, monkeypatch):
    from io import BytesIO

    from reportlab.platypus import SimpleDocTemplate

    from core.presentation_rounding import format_bps_signed_pct
    from models.mandates import Mandate
    from services import advisory_report as ar
    from services.backtest_stress import compute_stress_replays
    from services.pdf.components.advisory_palette import (
        MARGIN_BOTTOM, MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, PAGE_SIZE,
    )
    from services.pdf.documents import advisory_report as ar_pdf
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_h292_bt01_backtest_fx import _mandate
    from tests.test_h306_dc_presentation import _ctx, _depot_b
    from tests.test_h317_stress_chf_real_fx import USD_CHF

    # Projektions-Gate ist hier nicht Gegenstand (eigene Tests); geprueft wird die Kanalgleichheit.
    monkeypatch.setattr(ar, "_cached_projection_gate", lambda db, m: None)
    monkeypatch.setattr(ar, "_allocation_projection_hidden", lambda db, m: False)
    _import_snb(sf)
    _seed_daily(sf, {d: x for d, x in USD_CHF.items() if d >= "2003-09-16"} | {"2003-09-16": 13950})
    mid = _mandate(sf, weights=W_FX, base_currency="CHF")
    with sf() as s:
        mandate = s.get(Mandate, mid)
        api = compute_stress_replays(s, mandate)  # API (Stress-Replay) und App lesen dieses Payload
        report = ar._build_stress_replay(s, mandate)
    assert [(x["id"], x["cumulative_return_bps"], x["max_drawdown_bps"], x["fx_source"]) for x in api["scenarios"]] \
        == [(x["id"], x["cumulative_return_bps"], x["max_drawdown_bps"], x["fx_source"]) for x in report["scenarios"]]
    assert api["currency_note"] == report["currency_note"]
    by_id = {x["id"]: x for x in api["scenarios"]}
    assert by_id["dotcom_2000_2002"]["cumulative_return_bps"] == -3387
    assert by_id["stagflation_1973_1974"]["cumulative_return_bps"] == -4023
    note_flat = " ".join(api["currency_note"].split())

    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=PAGE_SIZE, leftMargin=MARGIN_LEFT, rightMargin=MARGIN_RIGHT, topMargin=MARGIN_TOP,
                      bottomMargin=MARGIN_BOTTOM).build(
        ar_pdf._build_stress_replay_flowables(report, ar_pdf.make_advisory_styles()))
    advisory = _pdf_text(buf.getvalue())
    depot = _pdf_text(ReportLabRenderer().render_depotcheck(_ctx(), _depot_b(
        stress_scenarios=api["scenarios"], stress_currency_note=api["currency_note"],
        ist_stress_scenarios=api["scenarios"], ist_stress_note=None, ist_stress_currency_note=api["currency_note"])))
    assert note_flat in depot.replace(" ", " ")
    for text in (advisory, depot):
        for heading in ("Was gezeigt wird", "Datengrundlage", "Wechselkurse", "Grenzen"):
            assert heading in text
        assert "Schweizerische Nationalbank, Monatsende: Dotcom-Crash 2000-2002 und Ölkrise + Stagflation" in text
        for sc in api["scenarios"]:
            assert format_bps_signed_pct(sc["cumulative_return_bps"]) in text, sc["id"]
    for line in api["currency_note"].split("\n"):
        assert " ".join(line.removeprefix("• ").split()) in advisory.replace(" ", " "), line


def test_reused_stress_fx_keeps_the_source_per_scenario(sf):
    """A/B-Vergleich rechnet zwei Gewichtungen mit DERSELBEN StressFx-Instanz."""
    from services.backtest_stress import StressFx, compute_stress_bundle

    _import_snb(sf)
    with sf() as s:
        fx = StressFx(s, "CHF")
        first = compute_stress_bundle(W_FX, fx)
        second = compute_stress_bundle({"equities": 10000}, fx)
    assert [x["fx_source"] for x in first["scenarios"]] == [x["fx_source"] for x in second["scenarios"]]
    assert all(x["fx_source"]["as_of"] == "2026-12-01" for x in second["scenarios"])
    assert first["currency_note"] == second["currency_note"]


def _usage_view(bundle):
    return ([(x["id"], x["cumulative_return_bps"], x.get("fx_source")) for x in bundle["scenarios"]],
            bundle["fx_basis"], bundle["currency_note"])


@pytest.mark.parametrize("other", [W, W_FX, {"equities": 10000}])
def test_shared_stress_fx_usage_is_per_call_and_per_scenario(sf, other):
    """Codex C-H333-06: A allein, B allein, A/B und B/A auf DERSELBEN Instanz ->
    identische Verwendungsliste, Quellenausgabe und Hinweise. Reine CHF-
    Liquiditaet rechnet nichts um: keine Kursquelle, keine Kurse."""
    from services.backtest_stress import StressFx, compute_stress_bundle

    cash = {"liquidity": 10000}
    _import_snb(sf)
    with sf() as s:
        cash_alone = _usage_view(compute_stress_bundle(cash, StressFx(s, "CHF")))
        other_alone = _usage_view(compute_stress_bundle(other, StressFx(s, "CHF")))
        shared = StressFx(s, "CHF")
        ab = (_usage_view(compute_stress_bundle(other, shared)), _usage_view(compute_stress_bundle(cash, shared)))
        shared = StressFx(s, "CHF")
        ba = (_usage_view(compute_stress_bundle(cash, shared)), _usage_view(compute_stress_bundle(other, shared)))
    assert ab == (other_alone, cash_alone) and ba == (cash_alone, other_alone)
    rows, basis, _note = cash_alone
    assert basis == [] and all(source is None for _id, _ret, source in rows)
    rows, basis, _note = other_alone
    assert basis and all(source is not None for _id, _ret, source in rows)
    # jede Kurszeile gehoert zu einer Phasengrenze eines ausgewiesenen Szenarios
    from core.stress_catalog import STRESS_CATALOG, fx_windows

    shown = {i for i, _ret, _src in rows}
    dates = {d for sc in STRESS_CATALOG if sc["id"] in shown for w in fx_windows(sc) for d in w}
    # ... und jede Phasengrenze jedes ausgewiesenen Szenarios steht in der Kursbasis
    # (die Basis ist die Vereinigung je Szenario, nicht nur das letzte Szenario).
    assert {u["date"] for u in basis} == dates


def test_optimizer_conversion_uses_its_own_usage_list(sf):
    """Codex C-H333-06 (Optimierer-Panel): eine vorher benutzte Instanz bringt
    keine fremden Kurse in die Kursbasis der Umrechnung."""
    from services.backtest_stress import StressFx, compute_stress_bundle
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    _import_snb(sf)
    with sf() as s:
        fresh = convert_stress_scenarios(StressFx(s, "CHF")).fx_basis
        reused_fx = StressFx(s, "CHF")
        compute_stress_bundle(W, reused_fx)
        reused_fx.used[("XXX", "1900-12-31")] = {"currency": "XXX", "date": "1900-12-31"}
        reused = convert_stress_scenarios(reused_fx).fx_basis
    assert reused == fresh and all(u["currency"] != "XXX" for u in reused)
