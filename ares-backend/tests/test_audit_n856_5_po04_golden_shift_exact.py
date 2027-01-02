"""N-856-5 (Pruefrunde #856): exakte PO-04-Verschiebung je Golden-Fall.

Der Golden-Snapshot vergleicht die Totals-Momente mit 30 bps Solver-Toleranz.
Die PO-04-Verschiebung (Umsetzung minus SAA) ist in zwei von drei
Bucket-5-Faellen kleiner (default -3/-11, equities_global -6/-21): ohne
PO-04 blieben diese Golden-Faelle gruen. Dieser Test prueft deshalb die
Verschiebung EXAKT in bps, gemessen innerhalb desselben Laufs (Umsetzung und
SAA stammen aus derselben Soll-Allokation, BLAS-Rauschen der SAA hebt sich in
der Differenz auf).

Erwartete Werte = Differenz der Golden-Totals vor/nach PO-04 (unabhaengig
nachgerechnet in Dok. 86, Pruefrunde #856, Abschnitt 3: lineare Rendite
445.4->442.0, 458.3->451.6, 459.3->442.5; Aktien-Bucket-Vola-Plausibilisierung
-11/-22/-54).
"""
from __future__ import annotations

import math
from fractions import Fraction

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_golden_snapshot_ch_regression as G
from database import Base
from models.mandates import Mandate
from services.portfolio_engine import generate_recommendation_run, generate_target_allocation
from services.valuation_clock import bound_valuation_date

# combo -> (Rendite-Verschiebung, Vola-Verschiebung) in bps
#
# zielwk3 (#1207, gewollte Methodenaenderung «eine Teuerungskonvention
# ACT/365.25», Commit 0929900a, CIO 01.01.2027 Punkt 6): zwei Pins aendern sich
# um 1 bp, (-17, -53) -> (-16, -53) und (-3, -11) -> (-3, -10).
# Ursache (belegt): am Kopf mit NUR 0929900a zurueckgenommen gilt wieder
# (-17, -53)/(-3, -11); die Stichtagsbindung (Fixture unten) ist gesetzt, die
# eingefrorene Uhr 2026-12-30 ergibt dieselben Werte -- kein Neujahrsfall.
# Mechanik: die exakte Laufzeit verschiebt in der SAA 1 bp von Geldmarktfonds
# (248 -> 247) zu Aktien Global (1919 -> 1920); die SAA-Kennzahlen bleiben
# (459/821, 445/776, 458/804).
# Fraction-Orakel (``_fraction_shift``, exakt, R = L·Lᵀ aus dem
# Korrelationsfaktor der CMA, Rundung wie round()):
#   chfonly_em_focus: Rendite Umsetzung 221271/500 = 442.542 -> 443
#     (vorher 884969/2000 = 442.4845 -> 442), SAA 229671/500 = 459.342 -> 459:
#     443 - 459 = -16; Vola 767.93 -> 768, SAA 820.83 -> 821: -53.
#   default_prefs: Vola Umsetzung 765.597 -> 766 (vorher 765.449 -> 765),
#     SAA 775.878 -> 776: -10; Rendite 221031/500 = 442.062 -> 442,
#     SAA 222711/500 = 445.422 -> 445: -3.
#   equities_global: (-6, -21) unveraendert (783.36 / 803.96).
EXPECTED_SHIFT_BPS = {
    "bucket5_ausgewogen_default_prefs": (-3, -10),
    "bucket5_ausgewogen_equities_global": (-6, -21),
    "bucket5_ausgewogen_chfonly_em_focus": (-16, -53),
}


def _round_half_even(x: Fraction) -> int:
    n, r = divmod(x.numerator, x.denominator)
    r = Fraction(r, x.denominator)
    return n + (1 if r > Fraction(1, 2) or (r == Fraction(1, 2) and n % 2) else 0)


def _sqrt_bps(variance: Fraction) -> int:
    """round(sqrt(variance) * 10'000) exakt (ohne Float)."""
    w = variance * 10**8
    n = math.isqrt(w.numerator // w.denominator)
    while Fraction(2 * n + 1, 2) ** 2 <= w:
        n += 1
    while n > 0 and Fraction(2 * n - 1, 2) ** 2 > w:
        n -= 1
    return n


def _fraction_metrics(rows: list[dict], weight_key: str, cma) -> tuple[int, int]:
    """Unabhaengig nachgerechnet: Bucket-Rendite/-Vola = gewichtetes Mittel der
    Sub-CMA (ganze bp), Rendite = Sum(t_b r_b)/10'000, Vola = sqrt(e' R e)."""
    from services import portfolio_engine_cma as pc
    from services.portfolio_engine import _ASSET_CLASS_LABEL_TO_BUCKET, BUCKET_FIELDS, _norm_text

    fallback_r, fallback_v = pc._asset_class_expected_metrics(cma, apply_market_adjustments=False)
    adjust = pc._apply_cma_market_adjustments({k: 0 for k in BUCKET_FIELDS}, cma)
    subs = pc._sub_asset_class_model_map(cma)
    wr = dict.fromkeys(BUCKET_FIELDS, 0); wv = dict.fromkeys(BUCKET_FIELDS, 0)
    ws = dict.fromkeys(BUCKET_FIELDS, 0); t = dict.fromkeys(BUCKET_FIELDS, 0)
    for row in rows:
        bucket = _ASSET_CLASS_LABEL_TO_BUCKET.get(_norm_text(row["asset_class"]))
        weight = row.get(weight_key) if row.get(weight_key) is not None else row["target_weight_bps"]
        if not bucket or not weight:
            continue
        sub = subs.get(row["sub_asset_class"])
        r, v = ((int(sub["expected_return_bps"]), int(sub["expected_volatility_bps"])) if sub
                else (fallback_r[bucket], fallback_v[bucket]))
        wr[bucket] += r * weight; wv[bucket] += v * weight; ws[bucket] += weight
        t[bucket] += int(row["target_weight_bps"])
    ret = {b: (_round_half_even(Fraction(wr[b], ws[b])) if ws[b] else fallback_r[b]) + adjust[b] for b in BUCKET_FIELDS}
    vol = {b: (_round_half_even(Fraction(wv[b], ws[b])) if ws[b] else fallback_v[b]) for b in BUCKET_FIELDS}
    factor = pc._bucket_correlation(cma)
    factor = factor[0] if isinstance(factor, tuple) else factor
    L = [[Fraction(float(x)) for x in row] for row in factor]
    n = len(BUCKET_FIELDS)
    R = [[sum(L[i][k] * L[j][k] for k in range(n)) for j in range(n)] for i in range(n)]
    e = [Fraction(t[b], 10000) * Fraction(vol[b], 10000) for b in BUCKET_FIELDS]
    variance = sum(e[i] * e[j] * R[i][j] for i in range(n) for j in range(n))
    return _round_half_even(sum(Fraction(t[b]) * ret[b] for b in BUCKET_FIELDS) / 10000), _sqrt_bps(variance)


def _fraction_shift(target_payload: dict, cma, positions: list[dict]) -> tuple[int, int]:
    """Orakel der PO-04-Verschiebung: SAA aus der Blaupause (within_bucket),
    Umsetzung = unveraenderte Buckets aus der SAA, sonst die Positionen."""
    from services.portfolio_engine import _ASSET_CLASS_LABEL_TO_BUCKET, _norm_text

    def by_bucket(items):
        out: dict = {}
        for item in items:
            b = _ASSET_CLASS_LABEL_TO_BUCKET.get(_norm_text(item.get("asset_class")))
            out.setdefault(b, {}).setdefault(item.get("sub_asset_class"), 0)
            out[b][item.get("sub_asset_class")] += int(item.get("target_weight_bps") or 0)
        return out

    saa_rows = [r for r in target_payload["sub_allocations"] if int(r.get("target_weight_bps") or 0) > 0]
    saa_b, impl_b = by_bucket(saa_rows), by_bucket(positions)
    same = lambda item: saa_b.get(_ASSET_CLASS_LABEL_TO_BUCKET.get(_norm_text(item.get("asset_class")))) == \
        impl_b.get(_ASSET_CLASS_LABEL_TO_BUCKET.get(_norm_text(item.get("asset_class"))))
    impl_rows = [r for r in saa_rows if same(r)] + [
        {k: p.get(k) for k in ("asset_class", "sub_asset_class", "target_weight_bps")}
        for p in positions if not same(p) and int(p.get("target_weight_bps") or 0) > 0]
    saa = _fraction_metrics(saa_rows, "within_bucket_weight_bps", cma)
    impl = _fraction_metrics(impl_rows, "__positionsgewicht__", cma)
    return impl[0] - saa[0], impl[1] - saa[1]
COMBOS = {combo["name"]: combo for combo in G.COMBOS}


@pytest.fixture(autouse=True)
def _golden_valuation_date():
    """zb31 (Jahreswechsel): derselbe feste Stichtag wie die Golden-Fixtures.

    ``G._seed_ch_mandate`` legt die Zieldaten relativ zu ``G.AS_OF.year`` an
    (2026: Rente ab 30.06.2031, Vermoegensziel 30.06.2036); die erwarteten
    Verschiebungen stammen aus Laeufen an ``G.AS_OF``. Ohne Bindung lief der
    Test an der Wanduhr: ab 01.01.2027 lagen alle Ziele ein Kalenderjahr
    naeher (Startjahr 2027), die SAA war eine andere -> (-16, -53) statt
    (-17, -53) und (-3, -10) statt (-3, -11). Das ist eine korrekte
    Stichtagsabhaengigkeit, kein Produktfehler; die autouse-Fixture des
    Golden-Moduls wird beim Import nicht geerbt. Werte damals unveraendert;
    zielwk3: die heutigen Pins aendert ACT/365.25 (siehe EXPECTED_SHIFT_BPS)."""
    with bound_valuation_date(G.AS_OF):
        yield


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'n8565.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.mark.parametrize("name", sorted(EXPECTED_SHIFT_BPS))
def test_po04_shift_is_exact_per_golden_case(session_factory, name, monkeypatch):
    import services.portfolio_engine as pe

    combo = COMBOS[name]
    oracle: list = []
    engine_metrics = pe._implementation_metrics

    def _with_oracle(target_payload, cma, positions):
        oracle.append(_fraction_shift(target_payload, cma, positions))
        return engine_metrics(target_payload, cma, positions)

    monkeypatch.setattr(pe, "_implementation_metrics", _with_oracle)
    adv, _cid, mid, _aid = G._seed_ch_mandate(session_factory, suffix=name, score_x10=combo["score_x10"])
    with session_factory() as s:
        mandate = s.query(Mandate).filter(Mandate.id == mid).first()
        ta = generate_target_allocation(s, mandate, adv, preferences=combo["preferences"])
        ta_id = ta["target_allocation"].id
        saa = (int(ta["expected_return_bps"]), int(ta["expected_volatility_bps"]))
        s.commit()
    with session_factory() as s:
        mandate = s.query(Mandate).filter(Mandate.id == mid).first()
        run = generate_recommendation_run(
            s, mandate, adv, preferences=combo["preferences"], target_allocation_id=ta_id,
        )
    assert (run["saa_expected_return_bps"], run["saa_expected_volatility_bps"]) == saa
    shift = (
        run["expected_return_bps"] - run["saa_expected_return_bps"],
        run["expected_volatility_bps"] - run["saa_expected_volatility_bps"],
    )
    assert shift == EXPECTED_SHIFT_BPS[name]
    # zielwk3: das Fraction-Orakel rechnet aus denselben Gewichten dieselbe Zahl.
    assert oracle == [EXPECTED_SHIFT_BPS[name]]
    assert run["implementation_metrics"]["deviating_sub_asset_classes"] == [
        "Aktien Schweiz", "Aktien Schwellenlaender",
    ]
