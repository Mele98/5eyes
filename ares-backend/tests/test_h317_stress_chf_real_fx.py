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
from tests.stress_fx_helpers import CHF_BOND_CUSTOMER_REASONS, install_stress_model_release  # h357b
import models  # noqa: F401  (alle Tabellen registrieren)

USD_CHF = {
    "1972-12-31": 37740, "1973-12-31": 32435, "1974-12-31": 25400,
    "1999-12-31": 15980, "2000-12-31": 16353, "2001-12-31": 16782, "2002-12-31": 13872,
    "2007-12-31": 11264, "2008-12-31": 10562, "2009-12-31": 10293,
    "2019-12-31": 9683, "2020-03-23": 9821, "2020-12-31": 8812,
    "2021-12-31": 9127, "2022-12-31": 9233,
}
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# d1chf2 (H-354 P2-D): Ein CHF-Mandat rechnet die Obligationen im Stress mit der
# Schweizer Anleihenreihe (veroeffentlichte Jahreswerte in CHF, ohne Umrechnung);
# ohne Jahreswert ist das Szenario «nicht berechnet». Die Kursprobe aller fuenf
# Fenster laeuft deshalb auf W_FX (Obligationen-Anteil in USD-Aktien); das
# Orakel W_FX ist mit exakten Bruechen nachgerechnet (Katalogzellen x Kurse oben;
# dieselbe Rechnung ergibt fuer W die fruehere Zahl 2022 = -1267.701 bp).
W_FX = {"equities": 7000, "bonds": 0, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
ORACLE_CHF_FX = {
    "dotcom_2000_2002": (Fraction(-3387288, 1000), Fraction(3387288, 1000)),
    "global_financial_crisis_2008": (Fraction(-2020746, 1000), Fraction(3530480, 1000)),
    "covid_2020": (Fraction(576668, 1000), Fraction(2492842, 1000)),
    "bonds_crash_2022": (Fraction(-1423389, 1000), Fraction(1423389, 1000)),
    "stagflation_1973_1974": (Fraction(-4022673, 1000), Fraction(4022673, 1000)),
}
ORACLE_PHASES_FX = {
    "dotcom_2000_2002": (Fraction(-47625, 100), Fraction(-79243, 100), Fraction(-245904, 100)),
    "global_financial_crisis_2008": (Fraction(-353048, 100), Fraction(233361, 100)),
    "covid_2020": (Fraction(-249284, 100), Fraction(408878, 100)),
    "bonds_crash_2022": (Fraction(-142339, 100),),
    "stagflation_1973_1974": (Fraction(-164437, 100), Fraction(-284635, 100)),
}
LOCAL_1973_FX = -1559  # W_FX ohne Umrechnung (-1558.616 bp)
# W mit Obligationen 2022: Anleihen Schweiz -12.10 % in CHF, Rest umgerechnet
ORACLE_CHF_2022_SBI = Fraction(-1270710, 1000)
# vor d1chf2 (Obligationen = US-Katalogzelle umgerechnet), zur Nachvollziehbarkeit:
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


def _bundle(sf, weights=W_FX):
    from services.backtest_stress import StressFx, compute_stress_bundle

    with sf() as s:
        return compute_stress_bundle(weights, StressFx(s, "CHF"))


def test_chf_mandate_with_real_usd_chf_rates_matches_hand_oracle(sf):
    _seed(sf, USD_CHF)
    bundle = _bundle(sf)
    assert not bundle["unavailable_scenarios"]
    by_id = {sc["id"]: sc for sc in bundle["scenarios"]}
    assert set(by_id) == set(ORACLE_CHF_FX)
    for sid, (cum, mdd) in ORACLE_CHF_FX.items():
        assert abs(by_id[sid]["cumulative_return_bps"] - cum) <= Fraction(1, 2), sid
        assert abs(by_id[sid]["max_drawdown_bps"] - mdd) <= Fraction(1, 2), sid
        phases = [y["return_bps"] for y in by_id[sid]["annual_breakdown"]]
        assert len(phases) == len(ORACLE_PHASES_FX[sid])
        for got, want in zip(phases, ORACLE_PHASES_FX[sid]):
            assert abs(got - want) <= Fraction(1, 2), (sid, phases)
    # USD-Zerfall 1973/74 ist entscheidend: in CHF mehr als doppelt so tief wie lokal
    assert by_id["stagflation_1973_1974"]["cumulative_return_bps"] < Fraction(25, 10) * LOCAL_1973_FX
    used = {(u["currency"], u["date"]) for u in bundle["fx_basis"]}
    assert ("USD", "1972-12-31") in used and ("USD", "2020-03-23") in used
    assert "in CHF umgerechnet, Währungsrisiko ungesichert" in bundle["currency_note"]


# d1chf3 (H-354 B-1): Obligationen Schweiz je Phase in CHF (Modellreihe SNB,
# Covid Phase 2 = Rest bis zur veroeffentlichten Jahresrendite 2020 von 0.90 %).
MODEL_BONDS_BPS = {"global_financial_crisis_2008": (377, 918), "covid_2020": (-294, 396)}
_WINDOWS = {"global_financial_crisis_2008": (("2007-12-31", "2008-12-31"), ("2008-12-31", "2009-12-31")),
            "covid_2020": (("2019-12-31", "2020-03-23"), ("2020-03-23", "2020-12-31"))}


def _oracle_with_chf_bonds(sid, bonds_bps):
    """Eigene Rechnung mit Bruechen: USD-Klassen (1 + r) * FX_Ende / FX_Beginn - 1,
    Obligationen Schweiz und Liquiditaet ohne Umrechnung."""
    from core.stress_catalog import STRESS_CATALOG
    cells = next(c for c in STRESS_CATALOG if c["id"] == sid)["annual_returns_bps"]
    value = Fraction(1)
    for cell, (a, b), bond in zip(cells, _WINDOWS[sid], bonds_bps):
        fx = Fraction(USD_CHF[b], USD_CHF[a])
        r = sum(Fraction(W[k], 10000) * ((1 + Fraction(cell[k], 10000)) * fx - 1)
                for k in ("equities", "real_estate", "alternatives"))
        r += Fraction(W["bonds"], 10000) * Fraction(bond, 10000)
        r += Fraction(W["liquidity"], 10000) * Fraction(cell["liquidity"], 10000)
        value *= 1 + r
    return (value - 1) * 10000


@pytest.mark.parametrize("released", [False, True])
def test_chf_with_bonds_uses_swiss_bonds_2022_and_never_the_us_cell(sf, released, monkeypatch, tmp_path):
    """d1chf2 (H-354 P2-D): 40/30/10/10/10 in CHF -> 2022 mit Anleihen Schweiz
    (-12.10 % in CHF); d1chf3: 2008/09 und Covid mit der Modellreihe, 2000-2002
    und 1973/74 «nicht berechnet». h357b: die Modellphasen nur mit Freigabe,
    sonst «nicht berechnet: Modell nicht freigegeben»."""
    if released:
        install_stress_model_release(monkeypatch, tmp_path)
    _seed(sf, USD_CHF)
    bundle = _bundle(sf, W)
    by_id = {sc["id"]: sc for sc in bundle["scenarios"]}
    if not released:
        assert list(by_id) == ["bonds_crash_2022"]
        assert abs(by_id["bonds_crash_2022"]["cumulative_return_bps"] - ORACLE_CHF_2022_SBI) <= Fraction(1, 2)
        assert {u["id"]: u["reason_code"] for u in bundle["unavailable_scenarios"]} == CHF_BOND_CUSTOMER_REASONS
        return
    # d1chf3 (H-354 B-1): 2008/09 und Covid mit der Modellreihe Obligationen Schweiz
    assert list(by_id) == ["global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"]
    sc = by_id["bonds_crash_2022"]
    assert abs(sc["cumulative_return_bps"] - ORACLE_CHF_2022_SBI) <= Fraction(1, 2)
    assert sc["cumulative_return_bps"] != round(ORACLE_CHF["bonds_crash_2022"][0])  # nicht die US-Zelle
    assert {u["id"] for u in bundle["unavailable_scenarios"]} == {"dotcom_2000_2002", "stagflation_1973_1974"}
    for sid, bonds in MODEL_BONDS_BPS.items():
        want = _oracle_with_chf_bonds(sid, bonds)
        got = by_id[sid]["cumulative_return_bps"]
        assert abs(got - want) <= Fraction(1, 2), (sid, got, float(want))
        assert got != round(ORACLE_CHF[sid][0])  # nicht die US-Zelle
    assert {u["reason_code"] for u in bundle["unavailable_scenarios"]} == {"STRESS_REFERENCE_SERIES_MISSING"}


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
