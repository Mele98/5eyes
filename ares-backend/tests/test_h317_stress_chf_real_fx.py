"""H-317 (G5): Stress-Szenarien eines CHF-Mandats mit echten Wechselkursen.

Die Katalogwerte fuer Aktien, Obligationen, Immobilien und Gold sind in USD
notiert (STRESS_CATALOG_CURRENCY), Liquiditaet in CHF. Fuer einen CHF-Kunden
entscheidet bei 1973/74 der Zerfall des USD (3.774 -> 2.540 CHF) ueber das
Ergebnis: lokal -3.4 %, in CHF -31.9 %.

Kurse (USD 1 in CHF, wie im Kursspeicher auf 4 Dezimalen):
- Jahresenden: SNB-Datenportal, Würfel ``devkum`` (Devisenkurse Monatsende,
  M1, USD1), abgerufen 25.12.2026; 0.96825 (12/2019) und 0.92325 (12/2022)
  kaufmaennisch auf 4 Dezimalen gerundet.
- 23.3.2020 (Covid-Tief, kein Monatsende): EZB-Referenzkurse 23.3.2020
  CHF 1.0590 / USD 1.0783 je EUR -> USD/CHF 0.98210.

Orakel: hier ABGESCHRIEBEN, mit exakten Bruechen per Hand nachgerechnet
(Portfolio 40/30/10/10/10; je USD-Klasse (1 + r) * FX_Ende / FX_Beginn - 1,
Liquiditaet unveraendert). Beispiel 2022: Quote 0.9233 / 0.9127 = 1.011614;
Aktien (1 - 0.1814) * 1.011614 - 1 = -17.189 %, ... Portfolio -12.677 %.

Ohne Kurs fuer ein Fenster (der taegliche Kursabgleich liefert USD/CHF erst ab
2003) wird das Szenario NICHT flach gerechnet: es steht mit Grund unter
``unavailable_scenarios`` und der Hinweis nennt es als «Nicht ausgewiesen».
"""
from __future__ import annotations

import datetime
import uuid
from fractions import Fraction

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from tests.stress_fx_helpers import mark_event_days_observed
import models  # noqa: F401  (alle Tabellen registrieren)

USD_CHF = {
    "1972-12-31": 37740, "1973-12-31": 32435, "1974-12-31": 25400,
    "1999-12-31": 15980, "2000-12-31": 16353, "2001-12-31": 16782, "2002-12-31": 13872,
    "2007-12-31": 11264, "2008-12-31": 10562, "2009-12-31": 10293,
    "2019-12-31": 9683, "2020-03-23": 9821, "2020-12-31": 8812,
    "2021-12-31": 9127, "2022-12-31": 9233,
}
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# (kumuliert, MDD) in bp, exakte Brueche gerundet auf 1/1000 bp
ORACLE_CHF = {
    "dotcom_2000_2002": (Fraction(-1493985, 1000), Fraction(1723607, 1000)),
    "global_financial_crisis_2008": (Fraction(-972518, 1000), Fraction(2237891, 1000)),
    "covid_2020": (Fraction(524800, 1000), Fraction(1505772, 1000)),
    "bonds_crash_2022": (Fraction(-1267701, 1000), Fraction(1267701, 1000)),
    "stagflation_1973_1974": (Fraction(-3186187, 1000), Fraction(3186187, 1000)),
}
# Phasenrenditen in bp (gerundet auf 1/100 bp)
ORACLE_PHASES = {
    "dotcom_2000_2002": (Fraction(27744, 100), Fraction(-1475, 100), Fraction(-171138, 100)),
    "global_financial_crisis_2008": (Fraction(-223789, 100), Fraction(163019, 100)),
    "covid_2020": (Fraction(-150577, 100), Fraction(239053, 100)),
    "bonds_crash_2022": (Fraction(-126770, 100),),
    "stagflation_1973_1974": (Fraction(-129888, 100), Fraction(-216904, 100)),
}
LOCAL_1973 = -342  # derselbe Mix ohne Umrechnung (test_h317_stress_catalog_evidence)


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h317fx.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    engine.dispose()


def _seed(sf, rates):
    from models.snapshots import AssetClassFxHistory

    now = datetime.datetime.now(datetime.UTC).isoformat()
    with sf() as s:
        for d, x in rates.items():
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d,
                                      rate_to_chf_x10000=x, source="test:snb-devkum", created_at=now,
                                      updated_at=now))
        s.commit()
    mark_event_days_observed(sf)  # A1199-01: Ereignistag beobachtet (wie der Kursabgleich)


def _bundle(sf):
    from services.backtest_stress import StressFx, compute_stress_bundle

    with sf() as s:
        return compute_stress_bundle(W, StressFx(s, "CHF"))


def test_chf_mandate_with_real_usd_chf_rates_matches_hand_oracle(sf):
    _seed(sf, USD_CHF)
    bundle = _bundle(sf)
    assert not bundle["unavailable_scenarios"]
    by_id = {sc["id"]: sc for sc in bundle["scenarios"]}
    assert set(by_id) == set(ORACLE_CHF)
    for sid, (cum, mdd) in ORACLE_CHF.items():
        assert abs(by_id[sid]["cumulative_return_bps"] - cum) <= Fraction(1, 2), sid
        assert abs(by_id[sid]["max_drawdown_bps"] - mdd) <= Fraction(1, 2), sid
        phases = [y["return_bps"] for y in by_id[sid]["annual_breakdown"]]
        assert len(phases) == len(ORACLE_PHASES[sid])
        for got, want in zip(phases, ORACLE_PHASES[sid]):
            assert abs(got - want) <= Fraction(1, 2), (sid, phases)
    # USD-Zerfall 1973/74 ist entscheidend: in CHF fast zehnmal tiefer als lokal
    assert by_id["stagflation_1973_1974"]["cumulative_return_bps"] < 9 * LOCAL_1973
    used = {(u["currency"], u["date"]) for u in bundle["fx_basis"]}
    assert ("USD", "1972-12-31") in used and ("USD", "2020-03-23") in used
    assert "in CHF umgerechnet, Währungsrisiko ungesichert" in bundle["currency_note"]


def test_windows_without_rates_are_not_shown_never_flat(sf):
    # Kursabgleich-Abdeckung: USD/CHF taeglich erst ab September 2003
    _seed(sf, {d: x for d, x in USD_CHF.items() if d >= "2003-09-16"})
    bundle = _bundle(sf)
    shown = {sc["id"] for sc in bundle["scenarios"]}
    missing = {u["id"]: u for u in bundle["unavailable_scenarios"]}
    assert shown == {"global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"}
    assert set(missing) == {"dotcom_2000_2002", "stagflation_1973_1974"}
    for u in missing.values():
        assert u["reason_code"] == "BACKTEST_FX_RATE_MISSING"
        assert "cumulative_return_bps" not in u and "max_drawdown_bps" not in u
    note = bundle["currency_note"]
    assert "Nicht ausgewiesen:" in note
    for u in missing.values():
        assert u["label"] in note
    assert "ohne Umrechnung zeigt Ares keine Zahlen" in note
