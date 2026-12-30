"""H-337 (Pruefer A1177, Auflagen zu H-328 D1): Kundentexte, Wechselkursschranke,
gewichtete Sperren, Fingerabdruck, Positivliste, Vier-Augen-Verwerfen.

Vertrag (je Auflage):
* A1: das Kunden-PDF und die Kundenhinweise der App nennen nie Quellcodes oder
  Ticker; mehrere Abrufe einer Reihe ergeben einen neutralen Satz, der erwartete
  Fall «historische Reihe vor Tagesabruf» gar keinen. Einzelheiten: API
  (``price_source_conflicts``) und ``advisor_notes`` (nur Beratung).
* A2: die Wechselkursschranke gilt je Bein gegen CHF in Log-Rendite
  (|ln r| <= ln 1.30), nie auf dem Kreuzkurs. Der SNB-Tag 15./16.1.2015 rechnet
  in CHF-, EUR- und USD-Mandaten mit den echten Schlusskursen.
* P2-1: Naht- und Sprungbefunde sperren nur Reihen mit Gewicht.
* P2-2: Verlaengern nur, wenn je Tag und in der Summe hoechstens
  max(1 Rp., 1 bp) abweicht.
* P2-3: nicht gewaehlte Tagesquellen (Hinweis) gehoeren zum Fingerabdruck.
* P2-4: die Positivliste «Kursrendite = Gesamtrendite» gilt je (Reihe,
  Anbieter, Symbol) und nur fuer Systemquellen; die Admin-Eingabe traegt
  ``manual:<Konto>``.
* P2-5: eine Tagesreihe laesst sich nur mit Vier-Augen-Entscheid verwerfen.
* P2-6: keine Handlungsanweisung im Kundentext.
* P2-7: ein Split muss das Verhaeltnis im Rohkurs genau treffen.
* P2-8: GC=F (Future) ist keine Gesamtrendite.
* vorbestehend: ein gesperrter Backtest behauptet keine Waehrungsangabe.

Kurse am SNB-Tag: oeffentlich berichtete Tagesschlusskurse (Pruefer A1177,
``snb\\``), gespeichert mit vier Dezimalen wie ``asset_class_fx_history``.
"""
from __future__ import annotations

import datetime as dt
import io
import math
import re
import uuid
from types import SimpleNamespace

import pytest

from tests.test_h292_bt01_backtest_fx import _mandate, _now, _run, sf  # noqa: F401
from tests.test_h328_daily_provenance import BONDS, DAYS3, EQUITY, TR_PROV, Agg, _backfill, _flat

# D1-8 (H-328 P1-1): CHF-Mandat rechnet gewichtete Obligationen/Liquiditaet nur
# mit Reihen in CHF; Wechselkurs-Faelle mit USD/EUR-Tageskursen daher auf der
# Aktienreihe (alle Reihen identisch).

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")
LIQ = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10000}
PR_PROV = {"provider": "yfinance", "symbol": "AGG", "return_basis": "PR", "adjustment_as_of": None}
# Ticker, Quellcodes und Anbieter, die nie im Kunden-PDF stehen duerfen.
CUSTOMER_FORBIDDEN = re.compile(
    r"backfill:|daily:|manual:|reference:|yfinance|stooq|bloomberg|\b(?:URTH|AGG|VNQ|GLD|BIL|GC=F|BTC-USD|CHF=X|"
    r"EURCHF=X|xauusd)\b|BACKTEST_|MARKET_DATA_",
    re.I,
)
ADMIN_WORDS = ("Bitte", "Administration", "neu laden", "laden.")


def _put(SF, cls, points, *, source, currency="CHF", **prov):
    from models.snapshots import AssetClassPriceHistory

    t = _now()
    with SF() as s:
        for d, close, raw in points:
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=cls, price_date=d, close_rappen=close,
                                         currency=currency, source=source, created_at=t, updated_at=t,
                                         raw_close_rappen=raw, **prov))
        s.commit()


def _fx(SF, currency, rates, *, source="backfill:CHF=X"):
    from models.snapshots import AssetClassFxHistory

    t = _now()
    with SF() as s:
        for d, rate in rates:
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=currency, price_date=d,
                                      rate_to_chf_x10000=rate, source=source, created_at=t, updated_at=t))
        s.commit()


def _customer_texts(res) -> list[str]:
    return list(res.get("warnings") or []) + [n["text"] for n in res.get("required_notices") or []]


def _pdf_text(SF, mid, **kw) -> str:
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    with SF() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None, strategy_fee_bps=0, **kw)
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=dt.date(2026, 12, 27), base_currency="CHF")
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _assert_customer_clean(texts):
    for text in texts:
        assert not CUSTOMER_FORBIDDEN.search(text), text
        for word in ADMIN_WORDS:
            assert word not in text, (word, text)


# ---------------------------------------------------------------------------
# A1: Quellkonflikt ohne Codes; erwarteter Fall ohne Kundenhinweis
# ---------------------------------------------------------------------------
def test_expected_daily_refresh_next_to_history_gives_no_customer_notice(sf):
    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, **TR_PROV)
    _put(sf, "Obligationen", [("2023-01-03", 100_00, 100_00), ("2023-01-05", 101_00, 101_00)],
         source="daily:AGG", **PR_PROV)
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    (conflict,) = res["price_source_conflicts"]
    assert conflict["chosen"]["source"] == "backfill:X" and conflict["ignored"][0]["source"] == "daily:AGG"
    assert not [w for w in res["warnings"] if "Abruf" in w]
    assert any("daily:AGG" in n for n in res["advisor_notes"])
    _assert_customer_clean(_customer_texts(res))


def test_other_source_conflict_is_one_neutral_sentence_details_for_the_advisor(sf):
    from core.customer_terms import price_source_conflict_notice

    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, **TR_PROV)
    _put(sf, "Obligationen", [("2023-01-02", 99_00, 99_00), ("2023-01-03", 99_00, 99_00)],
         source="backfill:AGG", **TR_PROV)
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    neutral = price_source_conflict_notice(["Obligationen"], most_complete=True)
    assert neutral in res["warnings"]
    assert "vollständigere Abruf" in neutral
    detail = next(n for n in res["advisor_notes"] if "backfill:AGG" in n)
    assert "backfill:X" in detail and "2 Kurse" in detail
    _assert_customer_clean(_customer_texts(res))


def test_customer_pdf_never_shows_source_codes_tickers_or_admin_instructions(sf):
    """Waechter (A1/P2-6): Quellkonflikt, Wechselkurskonflikt und Tagesabruf im
    gerechneten PDF (gesperrte PDFs: die beiden folgenden Tests)."""
    mid = _mandate(sf, weights=EQUITY)  # D1-8: Konflikte auf der Aktienreihe (USD -> CHF)
    _flat(sf, DAYS3, skip=("Aktien",), **TR_PROV)
    # H-343 (C-H343-04): Symbol je Zeile wie von der Quelle vorgegeben.
    _put(sf, "Aktien", [(d, 100_00, 100_00) for d in DAYS3], source="backfill:URTH", currency="USD",
         **dict(TR_PROV, symbol="URTH"))
    _put(sf, "Aktien", [("2023-01-02", 98_00, 98_00), ("2023-01-03", 98_00, 98_00)],
         source="backfill:AGG", currency="USD", **dict(TR_PROV, symbol="AGG"))
    _put(sf, "Aktien", [("2023-01-04", 100_00, 100_00)], source="daily:URTH", currency="USD",
         **dict(PR_PROV, symbol="URTH"))
    _fx(sf, "USD", [(d, 9000) for d in DAYS3])
    _fx(sf, "USD", [(d, 9010) for d in DAYS3], source="daily:CHF=X")
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None and res["price_source_conflicts"] and res["fx_source_conflicts"]
    assert len(res["warnings"]) >= 2  # neutraler Quell- und Wechselkurshinweis
    assert any("CHF=X" in n for n in res["advisor_notes"]) and any("backfill:AGG" in n for n in res["advisor_notes"])
    text = _pdf_text(sf, mid, resolution="daily")
    assert "mehrere Abrufe" in text and "Wechselkurse aus mehreren Abrufen" in text
    _assert_customer_clean([text])


def test_blocked_customer_pdf_names_the_splice_without_instruction(sf):
    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    _put(sf, "Obligationen", [(d, 100_00, 100_00) for d in DAYS3[:2]], source="backfill:AGG", **TR_PROV)
    _put(sf, "Obligationen", [(DAYS3[2], 100_00, 100_00)], source="backfill:AGG",
         **{**TR_PROV, "adjustment_as_of": "2027-01-05T10:00:00"})
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == "BACKTEST_DAILY_SERIES_SPLICED"
    assert res["advisor_notes"] and "neu laden" in res["advisor_notes"][-1]
    text = _pdf_text(sf, mid, resolution="daily")
    assert "nicht zusammenpassen" in text
    _assert_customer_clean([text, *_customer_texts(res)])


def test_total_return_block_names_the_reason_not_an_instruction(sf):
    from core.customer_terms import ADVISOR_ACTION_LOAD_TOTAL_RETURN

    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Obligationen",), **TR_PROV)
    _put(sf, "Obligationen", [(d, 100_00, 100_00) for d in DAYS3], source="backfill:AGG", **PR_PROV)
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == "BACKTEST_SERIES_PRICE_RETURN_ONLY"
    assert res["advisor_notes"] == [ADVISOR_ACTION_LOAD_TOTAL_RETURN]
    text = _pdf_text(sf, mid, resolution="daily")
    assert "fehlt eine belegte Gesamtrendite" in text
    _assert_customer_clean([text, *_customer_texts(res)])


def test_blocked_result_claims_no_currency_conversion_and_no_missing_sources(sf):
    """Vorbestehend (A1177 §9): gesperrt -> weder «keine Währungsumrechnung
    erforderlich» noch «Datenquellen … nicht hinterlegt»."""
    from core.customer_terms import NOTICE_BLOCKED_DATA_SOURCE

    mid = _mandate(sf, weights=EQUITY)  # D1-8: Kursreihe in USD auf der Aktienreihe
    _flat(sf, DAYS3, skip=("Aktien",), **TR_PROV)
    _put(sf, "Aktien", [(d, 100_00, 100_00) for d in DAYS3], source="backfill:AGG", currency="USD", **PR_PROV)
    _fx(sf, "USD", [(d, 9000) for d in DAYS3])
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]
    notices = {n["key"]: n["text"] for n in res["required_notices"]}
    assert "keine Währungsumrechnung erforderlich" not in notices["currency"]
    assert notices["data_source"] == NOTICE_BLOCKED_DATA_SOURCE
    text = _pdf_text(sf, mid, resolution="daily")
    assert "keine Währungsumrechnung erforderlich" not in text and "nicht hinterlegt" not in text


# ---------------------------------------------------------------------------
# A2: Wechselkursschranke je Bein, SNB-Tag rechnet
# ---------------------------------------------------------------------------
SNB_DAYS = ["2015-01-14", "2015-01-15", "2015-01-16"]
SNB = {"EUR": (12008, 12008, 9942), "USD": (10189, 10189, 8544)}  # 1.2008 -> 0.9942, 1.01893 -> 0.8544


@pytest.mark.parametrize("mandate_ccy,series_ccy", [
    ("CHF", "USD"), ("CHF", "EUR"), ("USD", "CHF"), ("EUR", "CHF"), ("EUR", "USD"),
])
def test_snb_day_2015_computes_in_both_directions_with_real_rates(sf, mandate_ccy, series_ccy):
    mid = _mandate(sf, base_currency=mandate_ccy, weights=EQUITY)
    for cls in DE:
        _put(sf, cls, [(d, 100_00, 100_00) for d in SNB_DAYS], source="backfill:X", currency=series_ccy, **TR_PROV)
    for ccy, rates in SNB.items():
        _fx(sf, ccy, list(zip(SNB_DAYS, rates)))
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None, res.get("blocked")

    def to_chf(ccy, i):
        return 1.0 if ccy == "CHF" else SNB[ccy][i] / 10000

    expected = (to_chf(series_ccy, 2) / to_chf(mandate_ccy, 2)) / (to_chf(series_ccy, 0) / to_chf(mandate_ccy, 0)) - 1
    path = [v for _t, v in res["soll"]["rebalanced"]["wealth_path_rappen"]]
    assert path[-1] / path[0] - 1 == pytest.approx(expected, abs=1e-6)
    if (mandate_ccy, series_ccy) == ("EUR", "CHF"):
        assert expected == pytest.approx(0.2078, abs=0.0001)  # Kreuzkurs +20.78 %: heute frei
    assert not [w for w in res["warnings"] if "Datenfehler" in w]


@pytest.mark.parametrize("new_rate,blocks", [
    (12_900, False), (13_100, True),    # +29 % / +31 % gegen CHF
    (7_700, False), (7_600, True),      # ln: -0.261 / -0.274 (Schranke ln 1.30 = 0.262)
])
def test_fx_leg_threshold_is_symmetric_in_log_return(sf, new_rate, blocks):
    mid = _mandate(sf, weights=EQUITY)
    for cls in DE:
        _put(sf, cls, [(d, 100_00, 100_00) for d in DAYS3], source="backfill:X", currency="USD", **TR_PROV)
    _fx(sf, "USD", list(zip(DAYS3, (10_000, new_rate, new_rate))))
    res = _run(sf, mid, resolution="daily")
    assert (abs(math.log(new_rate / 10_000)) > math.log(1.30)) is blocks
    if blocks:
        assert res["blocked"]["cause"] == "fx_jump" and res["blocked"]["series"] == "fx:USD/CHF"
        assert "Datenfehler" in res["blocked"]["message"]
    else:
        assert res.get("blocked") is None


def test_reference_currency_leg_is_checked_too(sf):
    """EUR-Mandat, Reihe in USD: ein Datenfehler im EUR-Kurs (Bein der
    Referenzwaehrung) sperrt, auch wenn der USD-Kurs ruhig ist."""
    mid = _mandate(sf, base_currency="EUR", weights=BONDS)
    for cls in DE:
        _put(sf, cls, [(d, 100_00, 100_00) for d in DAYS3], source="backfill:X", currency="USD", **TR_PROV)
    _fx(sf, "USD", [(d, 9_000) for d in DAYS3])
    _fx(sf, "EUR", list(zip(DAYS3, (9_500, 15_000, 15_000))))  # +58 % an einem Tag: Datenfehler
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["series"] == "fx:EUR/CHF" and res["blocked"]["cause"] == "fx_jump"


# ---------------------------------------------------------------------------
# P2-1: Sperren nur fuer gewichtete Reihen
# ---------------------------------------------------------------------------
def _unweighted_findings(sf):
    _flat(sf, DAYS3, skip=("Liquiditaet", "Aktien"), **TR_PROV)
    _put(sf, "Liquiditaet", [("2023-01-02", 100_00, 100_00), ("2023-01-03", 100_00, 100_00)],
         source="backfill:X", **TR_PROV)
    _put(sf, "Liquiditaet", [("2023-01-04", 100_00, 100_00)], source="backfill:X",
         **{**TR_PROV, "provider": "stooq"})
    _put(sf, "Aktien", [("2023-01-02", 100_00, 100_00), ("2023-01-03", 60_00, 100_00),
                        ("2023-01-04", 60_00, 100_00)], source="backfill:X", **TR_PROV)


def test_splice_and_jump_in_an_unweighted_series_do_not_block(sf):
    mid = _mandate(sf, weights=BONDS)
    _unweighted_findings(sf)
    res = _run(sf, mid, resolution="daily")
    assert res.get("blocked") is None
    assert res["series_findings"]["liquidity"][0]["reason_code"] == "BACKTEST_DAILY_SERIES_SPLICED"
    assert res["series_findings"]["equities"][0]["cause"] == "adjustment_jump"
    via_benchmark = _run(sf, mid, resolution="daily", benchmark_weights_bps={
        "equities": 5000, "bonds": 5000, "real_estate": 0, "alternatives": 0, "liquidity": 0})
    assert via_benchmark["blocked"]["cause"] == "adjustment_jump" and via_benchmark["blocked"]["series"] == "equities"


def test_the_same_splice_blocks_when_the_series_is_weighted_in_soll(sf):
    mid = _mandate(sf, weights=LIQ)
    _unweighted_findings(sf)
    weighted = _run(sf, mid, resolution="daily")
    assert weighted["blocked"]["reason_code"] == "BACKTEST_DAILY_SERIES_SPLICED"
    assert weighted["blocked"]["series"] == "liquidity"


# ---------------------------------------------------------------------------
# P2-2: relative Nahttoleranz und Summenpruefung
# ---------------------------------------------------------------------------
def _stored(prices):
    return [SimpleNamespace(price_date=f"2023-02-{i + 1:02d}", close_rappen=p, provider="yfinance",
                            return_basis="TR", adjustment_as_of="2026-12-26T10:00:00")
            for i, p in enumerate(prices)]


@pytest.mark.parametrize("stored,fetched,plan", [
    ([500] * 20, [501] * 20, None),                 # 5 USD, Umskalierung +0.2 %: je Tag 1 Rp., Summe 20 Rp.
    ([500] * 20, [501] + [500] * 19, "extended"),   # ein Tag Rundung
    ([500_000] * 20, [500_040] * 20, "extended"),   # 5000 USD, +0.8 bp je Tag
    ([500_000] * 20, [500_060] * 20, None),         # +1.2 bp je Tag
    ([10_000] * 20, [10_002] * 20, None),           # 100 USD, +2 bp
])
def test_seam_tolerance_is_relative_and_catches_systematic_rescaling(stored, fetched, plan):
    from services.market_data.asset_class_price_backfill import plan_series_write

    existing = _stored(stored)
    fresh = {r.price_date: (p, p, "USD") for r, p in zip(existing, fetched)}
    got, refusal = plan_series_write(existing, fresh, provider="yfinance", basis="TR", overwrite=False)
    if plan is None:
        assert got is None and refusal["cause"] == "gap_fill_incompatible" and refusal["deviating_days"] >= 1
        replaced, _ = plan_series_write(existing, fresh, provider="yfinance", basis="TR", overwrite=True)
        assert replaced == "replaced"
    else:
        assert (got, refusal) == (plan, None)


# ---------------------------------------------------------------------------
# P2-3: Fingerabdruck umfasst die nicht gewaehlten Tagesquellen
# ---------------------------------------------------------------------------
def test_an_ignored_daily_source_changes_the_fingerprint_not_the_numbers(sf):
    _backfill(sf, Agg(), 2022, 2023)
    mid = _mandate(sf, weights=BONDS, base_currency="USD")  # D1-8: Reihe in USD ohne Umrechnung
    run = lambda: _run(sf, mid, resolution="daily", start_year=2023, end_year=2023)  # noqa: E731
    base = run()
    _put(sf, "Obligationen", [("2023-06-01", 99_00, 99_00)], source="daily:AGG", currency="USD", **PR_PROV)
    again = run()
    assert again["soll"]["rebalanced"]["metrics"] == base["soll"]["rebalanced"]["metrics"]
    assert again["price_source_conflicts"] and not base["price_source_conflicts"]
    assert again["input_evidence_hash"] != base["input_evidence_hash"]
    assert again["input_parameters_hash"] == base["input_parameters_hash"]


# ---------------------------------------------------------------------------
# P2-4: Positivliste je (Reihe, Anbieter, Symbol), Admin-Quelle fest
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("series,source,gap", [
    ("alternatives", "backfill:GLD:price_return", None),
    ("equities", "backfill:GLD", "price_return"),              # Gold-Symbol auf der Aktienreihe
    ("alternatives", "manual:adm-a", "price_return"),          # Admin-Eingabe
    ("alternatives", "GLD", "price_return"),                    # freie Angabe ohne Systemquelle
    ("Alternative_Gold", "backfill:yfinance:GLD:price_return", None),
    ("Alternative_Gold", "backfill:stooq:GLD:price_return", "price_return"),  # falscher Anbieter
    ("Alternative_Gold", "backfill:yfinance:GC=F:price_return", "price_return"),  # P2-8 Future
    ("Alternative_Krypto", "backfill:yfinance:BTC-USD", None),
    ("Alternative_Gold", "backfill:yfinance:BTC-USD", "price_return"),
])
def test_price_equals_total_return_is_bound_to_series_provider_and_symbol(series, source, gap):
    from services.market_data.return_provenance import total_return_gap

    assert total_return_gap("PR", series, source=source) == gap


def test_daily_price_equals_total_return_needs_the_listed_provider(sf):
    from services.market_data.return_provenance import total_return_gap

    assert total_return_gap("PR", "alternatives", provider="yfinance", symbol="GLD") is None
    assert total_return_gap("PR", "equities", provider="yfinance", symbol="GLD") == "price_return"
    assert total_return_gap("PR", "alternatives", provider=None, symbol="GLD") == "price_return"


def test_admin_entry_gets_a_fixed_manual_source_and_cannot_unlock_price_return(sf, tmp_path):
    """Admin-PUT «Aktien 2024, PR, source=backfill:GLD» galt als Gesamtrendite."""
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from models.snapshots import AssetClassAnnualReturn
    from services.auth import get_current_user, require_admin, require_advisor

    admin = SimpleNamespace(id="adm-a", full_name="Admin A", email="a@example.test", role="admin")

    def _db():
        with sf() as s:
            yield s

    app.dependency_overrides.update({get_db: _db, require_admin: lambda: admin,
                                     require_advisor: lambda: admin, get_current_user: lambda: admin})
    try:
        with TestClient(app) as client:
            r = client.put("/admin/system/annual-returns/2024/Aktien",
                           json={"return_bps": 1500, "source": "backfill:GLD", "return_currency": "USD",
                                 "return_basis": "PR"})
            assert r.status_code == 200, r.text
    finally:
        app.dependency_overrides.clear()
    with sf() as s:
        row = s.query(AssetClassAnnualReturn).filter_by(year=2024, asset_class="Aktien").one()
    assert row.source == "manual:adm-a"
    from services.market_data.return_provenance import total_return_gap

    assert total_return_gap(row.return_basis, "equities", source=row.source) == "price_return"


def test_gold_future_is_not_total_return_in_the_catalog():
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG

    gold = {(p.provider, p.symbol): p for p in SUB_ASSET_CATALOG["Alternative_Gold"].provider_symbols}
    assert gold[("yfinance", "GC=F")].is_total_return is False
    assert gold[("yfinance", "GLD")].is_total_return is True


# ---------------------------------------------------------------------------
# P2-5: Verwerfen nur mit Vier-Augen-Entscheid
# ---------------------------------------------------------------------------
def _people(SF):
    from models.users import User

    t = _now()
    with SF() as s:
        for uid in ("adm-a", "adm-b"):
            s.add(User(id=uid, tenant_id="t-a", username=uid, password_hash="x", full_name=f"Person {uid}",
                       role="admin", is_active=1, created_at=t, updated_at=t))
        s.commit()


def test_discarding_a_daily_series_needs_two_people_and_leaves_an_audit_entry(sf, monkeypatch):
    from config import settings
    from core.reason_codes import DomainError
    from models.review import AuditLog
    from models.snapshots import AssetClassPriceHistory
    from models.users import User
    from services import dual_control
    from services.market_data.daily_series_discard import DAILY_SERIES_DISCARD_ACTION

    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    _people(sf)
    _put(sf, "Obligationen", [(d, 100_00, None) for d in DAYS3], source="backfill:OLD",
         provider=None, symbol=None, return_basis=None, adjustment_as_of=None)
    _put(sf, "Aktien", [(d, 100_00, None) for d in DAYS3], source="backfill:OLD",
         provider=None, symbol=None, return_basis=None, adjustment_as_of=None)
    params = {"asset_class": "Obligationen", "source": "backfill:OLD", "reason": "Altbestand frueher als Quelle"}
    with sf() as s:
        req = dual_control.create_request(s, s.get(User, "adm-a"), DAILY_SERIES_DISCARD_ACTION, params)
        s.commit()
        rid = req.id
    with sf() as s, pytest.raises(DomainError) as same:
        dual_control.approve_request(s, s.get(User, "adm-a"), rid)
    assert same.value.reason_code == "DUAL_CONTROL_SAME_PERSON"
    with sf() as s:
        _req, result = dual_control.approve_request(s, s.get(User, "adm-b"), rid)
        s.commit()
    assert result["deleted_rows"] == 3
    with sf() as s:
        left = {r.asset_class for r in s.query(AssetClassPriceHistory)}
        audit = s.query(AuditLog).filter_by(table_name="asset_class_price_history", action="DELETE").one()
    assert left == {"Aktien"}
    assert "rows=3 first=2023-01-02 last=2023-01-04" == audit.old_value
    assert rid in audit.new_value and "adm-a" in audit.new_value and audit.user_id == "adm-b"


def test_discard_is_bound_to_the_series_state_at_request_time(sf, monkeypatch):
    from config import settings
    from core.reason_codes import DomainError
    from models.users import User
    from services import dual_control
    from services.market_data.daily_series_discard import DAILY_SERIES_DISCARD_ACTION

    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    _people(sf)
    _put(sf, "Obligationen", [(d, 100_00, None) for d in DAYS3[:2]], source="backfill:OLD",
         provider=None, symbol=None, return_basis=None, adjustment_as_of=None)
    with sf() as s:
        rid = dual_control.create_request(s, s.get(User, "adm-a"), DAILY_SERIES_DISCARD_ACTION, {
            "asset_class": "Obligationen", "source": "backfill:OLD", "reason": "x"}).id
        s.commit()
    _put(sf, "Obligationen", [(DAYS3[2], 100_00, None)], source="backfill:OLD",
         provider=None, symbol=None, return_basis=None, adjustment_as_of=None)
    with sf() as s, pytest.raises(DomainError) as changed:
        dual_control.approve_request(s, s.get(User, "adm-b"), rid)
    assert changed.value.reason_code == "DUAL_CONTROL_STATE_CHANGED"
    with sf() as s, pytest.raises(DomainError) as unknown:
        dual_control.create_request(s, s.get(User, "adm-a"), DAILY_SERIES_DISCARD_ACTION, {
            "asset_class": "Aktien", "source": "backfill:NONE", "reason": "x"})
    assert unknown.value.reason_code == "API_BODY_INVALID"


def test_admin_status_names_series_with_unknown_basis(sf):
    from routers.system import get_asset_class_prices_status

    _put(sf, "Aktien", [("2023-01-02", 100_00, None)], source="backfill:OLD",
         provider=None, symbol=None, return_basis=None, adjustment_as_of=None)
    _backfill(sf, Agg(), 2023, 2023)
    with sf() as s:
        status = get_asset_class_prices_status(db=s, current_user=None)
    assert status["unknown_basis"]["daily"] == [
        {"asset_class": "Aktien", "source": "backfill:OLD", "first": "2023-01-02", "last": "2023-01-02", "points": 1}]
    assert "Tageskurse Aktien (backfill:OLD" in status["unknown_basis_notice"]
    assert "überschreiben" in status["unknown_basis_notice"]


# ---------------------------------------------------------------------------
# P2-7: Split nur bei genauem Verhaeltnis im Rohkurs
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("close,verdict", [
    (66_50, "market_move"),   # -33.5 %: Marktbewegung, trifft 2:3 nicht genau
    (66_67, "split_suspect"), # 3:2-Zusammenlegung bis auf die Rappenrundung
    (50_00, "split_suspect"),
    (150_00, "split_suspect"),
    (151_00, "market_move"),  # +51 %
])
def test_split_needs_an_exact_ratio_in_the_raw_close(sf, close, verdict):
    mid = _mandate(sf, weights=BONDS)
    _flat(sf, DAYS3, skip=("Aktien",), **TR_PROV)
    _put(sf, "Aktien", [("2023-01-02", 100_00, 100_00), ("2023-01-03", close, close), ("2023-01-04", close, close)],
         source="backfill:X", **TR_PROV)
    res = _run(sf, mid, resolution="daily")  # Aktien ohne Gewicht: Befund sichtbar, keine Sperre
    (check,) = res["price_jump_checks"]
    assert check["verdict"] == verdict
