"""w41b2 (Koordinator zu #1190): Altbestand verschlechtert CH nicht, und jedes
nicht ausgewiesene Franken-Ereignis nennt genau seinen Grund.

1. Nachlauf Beobachtungsstatus: Zeilen ohne Status (Stand vor w41b) an den
   Stichtagen von E1/E2 sperren die Ereignisse. Der Nachlauf (einmal nach dem
   Start, dann taeglich, solange offen) ruft die Stichtage aus der Quelle ab
   und traegt den Status des Abrufs nur dort nach, wo er den gespeicherten Wert
   bestaetigt (w41b3, A1190-03) -- nie einen aus dem Altwert geratenen, nie ein
   neuer Wert. Ohne Netz bleibt die Sperre, unveraendert und idempotent.
2. Spezifischer Grund (PK «spezifischer Stressgrund»): je Ereignis genau der
   zutreffende Kundentext aus ``CHF_EVENT_CAUSE_TEXTS``; der Behebungsweg nur
   fuer die Beratung (App), nie im PDF.

Testkurse sind synthetisch, keine realen Marktdaten.
"""
from __future__ import annotations

import dataclasses
import datetime
import uuid
from decimal import Decimal
from io import BytesIO

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401
from tests.test_w41b_event_observation import DATES, EQ, RATES, WEIGHTS, _got, _oracle
from tests.market_data_fake_support import issued

NOW = datetime.datetime(2026, 12, 29, tzinfo=datetime.UTC).isoformat()
# w41b3 (A1190-05): Standard-Proxy Aktien mit Handelsplatz (XNYS) -- ohne
# Handelsplatz ist ein Kurs nie «observed». Kurse synthetisch.
SYMBOL = "URTH"
CCY = "USD"
FX_SYMBOL = "CHF=X"


def _bar(symbol, day, close, *, currency):
    from services.market_data.base import Bar

    c = Decimal(str(close))
    return issued(Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c, close=c,
               adjusted_close=c, currency=currency, volume=None, source="yfinance"))


class _Aggregator:
    def __init__(self, *, raises=None):
        self.calls = []
        self.raises = raises

    def get_history(self, symbol, start, end):
        from services.market_data.exceptions import MarketDataError

        self.calls.append(symbol)
        if self.raises:
            raise MarketDataError(self.raises)
        if symbol == SYMBOL:
            bars = [_bar(SYMBOL, d, EQ[i], currency=CCY) for i, d in enumerate(DATES)]
        elif symbol == FX_SYMBOL:
            bars = [_bar(symbol, d, Decimal(RATES[i]) / 10000, currency="CHF") for i, d in enumerate(DATES)]
        else:
            bars = []
        return [b for b in bars if start <= b.date <= end]


@pytest.fixture(autouse=True)
def _fresh_followup_state(monkeypatch):
    """w41b3 (A1190-09): Backoff-Zaehler je Test neu (Stand im Prozess)."""
    import services.market_data_daily_refresh as mdr

    monkeypatch.setattr(mdr, "_followup_state", {"failures": 0, "last_attempt_at": None, "last_status": None,
                                                 "conflicts": [], "errors": []})


def _seed_legacy(s):
    """Stand vor w41b: Kurse und Wechselkurse ohne Beobachtungsstatus."""
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory

    for i, d in enumerate(DATES):
        s.add(AssetClassPriceHistory(
            id=str(uuid.uuid4()), asset_class="Aktien", price_date=d, close_rappen=EQ[i] * 100, currency=CCY,
            source=f"backfill:{SYMBOL}", created_at=NOW, updated_at=NOW))
        s.add(AssetClassPriceHistory(
            id=str(uuid.uuid4()), asset_class="Obligationen", price_date=d, close_rappen=100_000, currency="CHF",
            source="yfinance:test", created_at=NOW, updated_at=NOW,
            provider="yfinance", return_basis="TR", observation="observed"))
        s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=CCY, price_date=d,
                                  rate_to_chf_x10000=RATES[i], source=f"backfill:{FX_SYMBOL}",
                                  created_at=NOW, updated_at=NOW))
    s.commit()


def _rows(s):
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory

    p = sorted((r.asset_class, r.source, r.price_date, r.close_rappen, r.observation, r.updated_at)
               for r in s.query(AssetClassPriceHistory).all())
    f = sorted((r.currency, r.source, r.price_date, r.rate_to_chf_x10000, r.observation, r.updated_at)
               for r in s.query(AssetClassFxHistory).all())
    return p, f


def _bundle(s):
    from services.backtest_stress import chf_event_bundle_for

    return chf_event_bundle_for(s, WEIGHTS, "CHF")


def _use(monkeypatch, aggregator):
    import services.market_data.factory as factory

    monkeypatch.setattr(factory, "build_default_aggregator", lambda: aggregator)


def test_followup_reloads_legacy_rows_and_events_return(session_factory, monkeypatch):
    """Altbestand mit NULL -> nach dem Nachlauf beobachtet; E1/E2 wie das
    Fraction-Orakel (-237 / 1'584, -1'446). Zweiter Lauf ohne Netzabruf."""
    from services.market_data_daily_refresh import run_event_observation_followup

    agg = _Aggregator()
    _use(monkeypatch, agg)
    with session_factory() as s:
        _seed_legacy(s)
        before = _bundle(s)
        assert before["scenarios"] == []
        assert {u["cause"] for u in before["unavailable_scenarios"]} == {"herkunft_unbekannt"}
        result = run_event_observation_followup(s)
        assert result["status"] == "done", result
        assert result["pending_before"]["prices"] == [("Aktien", SYMBOL)]
        assert result["pending_before"]["fx"] == [CCY]
        assert result["confirmed"] == 2 * len(DATES) and result["conflicts"] == []
        prices, fx = _rows(s)
        assert {r[4] for r in prices if r[2] in DATES} == {"observed"}
        assert {r[4] for r in fx if r[2] in DATES} == {"observed"}
        # nur der Status (und fehlende Herkunft): Kurse unveraendert
        assert sorted(r[3] for r in prices if r[0] == "Aktien") == sorted(c * 100 for c in EQ)
        assert sorted(r[3] for r in fx) == sorted(RATES)
        after = _bundle(s)
        assert after["unavailable_scenarios"] == []
        assert _got(after) == _oracle() == (-237, 1584, -1446)
        snapshot = _rows(s)
        calls = len(agg.calls)
        again = run_event_observation_followup(s)
        assert again["status"] == "nothing_pending"
        assert len(agg.calls) == calls and _rows(s) == snapshot  # idempotent, kein Abruf


def test_followup_reloads_fx_only_legacy_rows(session_factory, monkeypatch):
    """Nur die Wechselkurse sind Altbestand (Kurse beobachtet): der Nachlauf
    laedt allein die FX-Reihe neu."""
    from models.snapshots import AssetClassPriceHistory
    from services.market_data_daily_refresh import run_event_observation_followup

    agg = _Aggregator()
    _use(monkeypatch, agg)
    with session_factory() as s:
        _seed_legacy(s)
        for row in s.query(AssetClassPriceHistory).filter_by(asset_class="Aktien").all():
            row.provider, row.return_basis, row.observation, row.symbol = "yfinance", "TR", "observed", SYMBOL
        s.commit()
        result = run_event_observation_followup(s)
        assert result["pending_before"] == {"prices": [], "fx": [CCY], "not_reloadable": 0}
        assert result["status"] == "done" and agg.calls == [FX_SYMBOL], (result, agg.calls)
        assert _got(_bundle(s)) == _oracle()


def test_network_error_keeps_the_block_unchanged_and_idempotent(session_factory, monkeypatch):
    from services.market_data_daily_refresh import run_event_observation_followup

    agg = _Aggregator(raises="kein Netz")
    _use(monkeypatch, agg)
    with session_factory() as s:
        _seed_legacy(s)
        snapshot = _rows(s)
        for _ in range(2):
            result = run_event_observation_followup(s)
            assert result["status"] == "blocked" and result["errors"], result
            assert result["pending_after"] == result["pending_before"]
            assert _rows(s) == snapshot  # kein Status geraten, keine Zeile beruehrt
        got = _bundle(s)
        assert got["scenarios"] == []
        assert {u["cause"] for u in got["unavailable_scenarios"]} == {"herkunft_unbekannt"}


def test_missing_provider_configuration_fails_closed(session_factory, monkeypatch):
    import services.market_data.factory as factory
    from services.market_data_daily_refresh import run_event_observation_followup

    def broken():
        raise RuntimeError("kein Anbieter konfiguriert")

    monkeypatch.setattr(factory, "build_default_aggregator", broken)
    with session_factory() as s:
        _seed_legacy(s)
        snapshot = _rows(s)
        result = run_event_observation_followup(s)
        assert result["status"] == "failed" and _rows(s) == snapshot


def test_provider_without_the_date_leaves_it_blocked_never_guessed(session_factory, monkeypatch):
    """Liefert die Quelle den 10.08.2011 nicht, bekommt die Altzeile keinen
    Status aus dem Altwert: E1 bleibt gesperrt, E2 wird ausgewiesen."""
    from services.market_data_daily_refresh import run_event_observation_followup

    agg = _Aggregator()
    original = agg.get_history

    def without_low(symbol, start, end):
        return [b for b in original(symbol, start, end) if b.date.isoformat() != "2011-08-10"]

    agg.get_history = without_low
    _use(monkeypatch, agg)
    with session_factory() as s:
        _seed_legacy(s)
        result = run_event_observation_followup(s)
        assert result["status"] in ("blocked", "done"), result
        got = _bundle(s)
    assert [x["id"] for x in got["scenarios"]] == ["E2"]
    assert [u["id"] for u in got["unavailable_scenarios"]] == ["E1"]
    assert _got(got)[2] == _oracle()[2]


def test_sources_that_cannot_be_reloaded_cost_no_network(session_factory, monkeypatch):
    from models.snapshots import AssetClassFxHistory
    from services.market_data_daily_refresh import run_event_observation_followup

    agg = _Aggregator()
    _use(monkeypatch, agg)
    with session_factory() as s:
        s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=CCY, price_date=DATES[0],
                                  rate_to_chf_x10000=RATES[0], source="ecb:alt", created_at=NOW, updated_at=NOW))
        s.commit()
        result = run_event_observation_followup(s)
        assert result["status"] == "nothing_pending" and agg.calls == []
        assert result["pending_before"]["not_reloadable"] == 1
        # Ohne offene Zeilen wird nicht einmal ein Anbieter aufgebaut ...
        import services.market_data.factory as factory

        def no_provider():
            raise AssertionError("kein Anbieter ohne offene Zeilen")

        monkeypatch.setattr(factory, "build_default_aggregator", no_provider)
        assert run_event_observation_followup(s)["status"] == "nothing_pending"
        # ... und der Nachlauf selbst ruft nichts ab.
        from services.market_data.asset_class_price_backfill import backfill_event_observation

        direct = backfill_event_observation(s, agg)
        assert direct["status"] == "nothing_pending" and agg.calls == []


def test_scheduler_registers_start_and_daily_followup(monkeypatch):
    from unittest.mock import MagicMock

    import price_updater

    fake = MagicMock()
    monkeypatch.setattr(price_updater.settings, "market_data_event_followup_enabled", True)
    monkeypatch.setattr(price_updater.settings, "market_data_daily_refresh_enabled", True)
    monkeypatch.setattr(price_updater.settings, "market_data_daily_refresh_hour", 23)
    monkeypatch.setattr(price_updater.settings, "market_data_daily_refresh_minute", 50)
    price_updater._register_event_observation_followup(fake)
    calls = {c.kwargs["id"]: c for c in fake.add_job.call_args_list}
    assert set(calls) == {"event_observation_followup_start", "event_observation_followup"}
    assert calls["event_observation_followup_start"].kwargs["trigger"] == "date"
    cron = str(calls["event_observation_followup"].kwargs["trigger"])
    assert "hour='0'" in cron and "minute='20'" in cron  # 23:50 + 30 min
    fake.reset_mock()
    monkeypatch.setattr(price_updater.settings, "market_data_daily_refresh_enabled", False)
    price_updater._register_event_observation_followup(fake)
    assert fake.add_job.call_count == 0


def test_followup_wrapper_respects_a_staged_restore(monkeypatch):
    import price_updater

    monkeypatch.setattr(price_updater, "_restore_staged_skip", lambda job: {"status": "skipped", "job": job})
    assert price_updater._event_observation_followup_wrapper() == {
        "status": "skipped", "job": "event_observation_followup"}


# --- 2. Genau der zutreffende Grund je Ereignis -------------------------------

def _fx(by_source, excluded=None):
    from services.backtest_stress import ChfEventFx

    fx = ChfEventFx.__new__(ChfEventFx)
    fx._by_source = {"EUR": by_source}
    fx._excluded = {"EUR": excluded or {}}
    return fx


def _prices(eq_closes=None, excluded=None, causes=None):
    eq = dict(zip(DATES, EQ)) if eq_closes is None else eq_closes
    return {"equities": {"source": "test", "currency": "EUR", "closes": eq,
                         "excluded": excluded or {}, "excluded_cause": causes or {}},
            "bonds": {"source": "test", "currency": "CHF", "closes": {d: 1000 for d in DATES}}}


FULL = dict(zip(DATES, RATES))
E1 = set(DATES[:3])


def _case(cause):
    """(fx, prices) mit genau einer Ursache fuer E1; E2 ausgewiesen (ausser konstant/unbekannt)."""
    low = "2011-08-10"
    if cause == "kurs_fehlt":
        return _fx({"backfill:a": FULL}), _prices({d: c for d, c in zip(DATES, EQ) if d != low})
    if cause == "fortgeschrieben":
        return _fx({"backfill:a": FULL}), _prices({d: c for d, c in zip(DATES, EQ) if d != low},
                                                  {low: "fortgeschrieben/gefuellt"}, {low: "fortgeschrieben"})
    if cause == "herkunft_unbekannt":
        return _fx({}, {"backfill:a": {d: "Herkunft unbekannt (kein Beobachtungsstatus)" for d in DATES}}), _prices()
    if cause == "ohne_gesamtrendite":
        return _fx({"backfill:a": FULL}), _prices({d: c for d, c in zip(DATES, EQ) if d != low},
                                                  {low: "keine Gesamtrendite (x)"}, {low: "ohne_gesamtrendite"})
    if cause == "quellen_widersprechen":
        other = dict(FULL, **{low: RATES[0]})
        return _fx({"backfill:a": FULL, "daily:b": other}), _prices()
    if cause == "keine_einzelne_quelle":
        return _fx({"backfill:a": {d: r for d, r in FULL.items() if d != low},
                    "daily:b": {low: FULL[low]}}), _prices()
    if cause == "konstant":
        return _fx({"backfill:a": {d: 10000 for d in DATES}}), _prices()
    raise AssertionError(cause)


CAUSES = ("kurs_fehlt", "fortgeschrieben", "herkunft_unbekannt", "ohne_gesamtrendite",
          "quellen_widersprechen", "keine_einzelne_quelle", "konstant")


@pytest.mark.parametrize("cause", CAUSES)
def test_each_unavailable_event_names_exactly_its_cause(cause):
    from core import customer_terms as terms
    from services.backtest_stress import compute_chf_event_bundle

    fx, prices = _case(cause)
    got = compute_chf_event_bundle(WEIGHTS, fx, prices, reference_currency="CHF")
    blocked = {u["id"]: u for u in got["unavailable_scenarios"]}
    assert "E1" in blocked and blocked["E1"]["cause"] == cause
    assert blocked["E1"]["reason_code"] == "STRESS_HISTORY_DATA_MISSING"  # Code unveraendert
    assert blocked["E1"]["grund"] == terms.CHF_EVENT_CAUSE_TEXTS[cause]
    line = f"{terms.CHF_EVENT_LABELS['E1']}"
    assert any(t.startswith(line) and t.endswith(terms.CHF_EVENT_CAUSE_TEXTS[cause] + ".") for t in got["texte"])
    for other in set(CAUSES) - {cause}:
        assert all(terms.CHF_EVENT_CAUSE_TEXTS[other] not in t for t in got["texte"]), other
    assert terms.HYPO_STRESS_REASON_TEXTS["STRESS_HISTORY_DATA_MISSING"] not in " ".join(got["texte"])
    assert got["berater_titel"] == terms.CHF_EVENT_ADVISOR_TITLE
    assert any(terms.CHF_EVENT_ADVISOR_HINTS[cause] in h for h in got["berater_hinweise"])


def test_cause_texts_are_distinct_and_customer_neutral():
    from core import customer_terms as terms

    texts = terms.CHF_EVENT_CAUSE_TEXTS
    assert set(texts) == set(CAUSES) == set(terms.CHF_EVENT_ADVISOR_HINTS)
    assert len(set(texts.values())) == len(texts)
    for text in texts.values():
        assert text.startswith("nicht ausgewiesen, weil ") and "Systemverwaltung" not in text and "ß" not in text
    for hint in terms.CHF_EVENT_ADVISOR_HINTS.values():
        assert "ß" not in hint


@pytest.mark.parametrize("cause", CAUSES)
def test_advisory_pdf_text_names_exactly_its_cause(cause):
    """Beratungsbericht (Sektion 17): der Grund steht im PDF-Text, der
    Behebungsweg nicht."""
    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from core import customer_terms as terms
    from services.backtest_stress import compute_chf_event_bundle, stress_currency_context
    from services.depot_check import factor_stress_block, position_without_product
    from services.pdf.documents.advisory_report import _build_stress_replay_flowables, make_advisory_styles

    fx, prices = _case(cause)
    events = compute_chf_event_bundle(WEIGHTS, fx, prices, reference_currency="CHF")
    soll = [position_without_product("a", "Aktien Welt", 6_000_000, "equities", {"EUR": 10000}),
            position_without_product("b", "Obligationen CHF", 4_000_000, "bonds", {"CHF": 10000})]
    hypo = factor_stress_block(None, soll, reference_currency="CHF", ist_reason="STRESS_EXPOSURE_NOT_VALUED")
    sr = {"scenarios": [{"label": "Finanzkrise", "period": "2008-2009", "cumulative_return_bps": -1831,
                         "max_drawdown_bps": 2400, "recovery_text": "28 Monate"}], "note": "", "currency_note": stress_currency_context("CHF", [])["currency_note"],
          "hypothetical": hypo, "chf_events": events}
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(_build_stress_replay_flowables(sr, make_advisory_styles()))
    text = " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(buf.getvalue())).pages).split())
    assert " ".join(terms.CHF_EVENT_CAUSE_TEXTS[cause].split()) in text
    for other in set(CAUSES) - {cause}:
        assert " ".join(terms.CHF_EVENT_CAUSE_TEXTS[other].split()) not in text, other
    assert "Systemverwaltung" not in text and terms.CHF_EVENT_ADVISOR_TITLE not in text


@pytest.fixture(scope="module")
def depot_pdf_data(tmp_path_factory):
    """Depotcheck-Daten des Datenluecken-Falls (wie ``gap_pdf`` in test_w4_1);
    die Ereignisbuendel werden je Ursache ersetzt."""
    from routers.pdf_reports import _build_depotcheck_data
    from services import depot_check_snapshot as dca
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings, _store_analysis
    from tests.test_w4_1_stress_channels import _gap_factory, _seed_gap_market

    factory, engine = _gap_factory(tmp_path_factory.mktemp("w41b2") / "gap.db")
    try:
        with factory() as session:
            mandate, advisor = _seed_with_holdings(session)
            _seed_gap_market(session)
            _snapshot, created = _store_analysis(session, mandate, advisor)
            analysis = dca.load_depot_check_analysis(session, mandate, created["analysis_snapshot_id"])
            yield {"pdf": _build_depotcheck_data(mandate, session, analysis=analysis)}
    finally:
        engine.dispose()


@pytest.mark.parametrize("cause", CAUSES)
def test_depotcheck_pdf_text_names_exactly_its_cause(depot_pdf_data, cause):
    from core import customer_terms as terms
    from services.backtest_stress import compute_chf_event_bundle
    from tests.test_w4_1_stress_channels import _render_pdf

    fx, prices = _case(cause)
    events = compute_chf_event_bundle(WEIGHTS, fx, prices, reference_currency="CHF")
    data = dataclasses.replace(depot_pdf_data["pdf"], chf_events_soll=events, chf_events_ist=events)
    _raw, text = _render_pdf(data)
    assert " ".join(terms.CHF_EVENT_CAUSE_TEXTS[cause].split()) in text
    for other in set(CAUSES) - {cause}:
        assert " ".join(terms.CHF_EVENT_CAUSE_TEXTS[other].split()) not in text, other
    assert "Systemverwaltung" not in text and terms.CHF_EVENT_ADVISOR_TITLE not in text


def test_app_shows_the_advisor_hint_only_in_the_app():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "depot-check-kennzahlen.js").read_text(
        encoding="utf-8")
    assert "events.berater_hinweise" in js and "events.berater_titel" in js
    pdf_root = Path(__file__).resolve().parents[1] / "services" / "pdf"
    for path in pdf_root.rglob("*.py"):
        assert "berater_hinweis" not in path.read_text(encoding="utf-8"), path
