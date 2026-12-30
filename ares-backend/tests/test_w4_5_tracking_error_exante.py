"""H-314 W4-5: Tracking Error IST gegenueber SOLL (ex ante, CMA-Kovarianz).

Vertrag (Spezifikation H-314 W4-5):
* d = w_IST - w_SOLL je Anlageklasse (IST = ``buckets[*].ist_bps``, SOLL =
  ``TargetAllocation.target_*_bps``), Σ = D·R·D mit den Bucket-
  Volatilitaeten der CMA des Laufs OHNE Sub-Allokation.
* TE = √(dᵀΣd), ``te_exante_bps = round(TE·10000)``; Beitraege
  c_k = d_k·(Σd)_k / TE summieren auf den TE.
* CMA fehlt -> TE_EXANTE_CMA_MISSING; SOLL ausgeblendet -> TE_EXANTE_SOLL_HIDDEN;
  IST nicht vollstaendig bewertet -> STRESS_EXPOSURE_NOT_VALUED; IST = SOLL ->
  0 bp (gueltiger Wert).

Orakel (G3): TE und Beitraege rechnet dieser Test selbst als Doppelsumme
dᵀΣd mit der Matrix aus der Spezifikation -- ohne Cholesky und ohne die
Produktfunktion.
"""
from __future__ import annotations

import json
import math
import random

import pytest

from models.allocation import CapitalMarketAssumption, TargetAllocation
from models.review import RecommendationRun
from services import depot_check_snapshot as dca
from services import depot_snapshot as ds
from services import portfolio_engine as pe  # Attribute zur Laufzeit: am Basiskopf je Test rot (G1)
from tests.test_depot_snapshot_ist_stress import AS_OF, FX, NOW, _seed, session_factory  # noqa: F401

KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
NOW_CMA = "2026-01-01T00:00:00Z"

# Orakel 2 der Spezifikation.
R2 = [[1, .2, .6, .5, 0], [.2, 1, .3, .1, .1], [.6, .3, 1, .4, 0], [.5, .1, .4, 1, 0], [0, .1, 0, 0, 1]]
SIGMA2_BPS = (1600, 500, 1200, 900, 50)
IST2 = (5500, 2500, 500, 0, 1500)
SOLL2 = (4500, 3500, 1000, 500, 500)


def _cma(cma_id="cma-run", *, vols=SIGMA2_BPS, matrix=R2, is_current=0, **extra):
    eq, bd, re_, alt, liq = vols
    return CapitalMarketAssumption(
        id=cma_id, assumption_set_name="Test", version=1, valid_from="2026-01-01", is_current=is_current,
        equity_ch_return_bps=500, equity_ch_vol_bps=eq, equity_intl_return_bps=600, equity_intl_vol_bps=eq,
        bonds_chf_ig_return_bps=150, bonds_chf_ig_vol_bps=bd, bonds_fx_hedged_return_bps=180,
        bonds_fx_hedged_vol_bps=bd, real_estate_ch_return_bps=350, real_estate_ch_vol_bps=re_,
        alternatives_gold_return_bps=300, alternatives_gold_vol_bps=alt,
        liquidity_return_bps=50, liquidity_vol_bps=liq,
        correlation_matrix_json=json.dumps(matrix) if matrix is not None else None,
        created_by="adv-a", created_at=NOW_CMA, updated_at=NOW_CMA, **extra,
    )


def _oracle(d_bps, sigma_bps, corr):
    """Eigene Rechnung: dᵀΣd als Doppelsumme, Beitraege d_k·(Σd)_k/TE (bp)."""
    d = [x / 10000 for x in d_bps]
    s = [x / 10000 for x in sigma_bps]
    n = len(d)
    sigma_d = [sum(corr[i][j] * s[i] * s[j] * d[j] for j in range(n)) for i in range(n)]
    te = math.sqrt(sum(d[i] * sigma_d[i] for i in range(n)))
    return te * 10000, [d[i] * sigma_d[i] / te * 10000 for i in range(n)]


def _weights(values):
    return dict(zip(KEYS, values))


# --- Orakel -------------------------------------------------------------------

def test_oracle_1_two_classes_by_hand():
    corr = [[1.0 if i == j else 0.0 for j in range(5)] for i in range(5)]
    corr[0][1] = corr[1][0] = 0.2
    te_exact, _ = _oracle((1000, -1000, 0, 0, 0), (1500, 500, 1, 1, 1), corr)
    # TE² = 0.01·0.0225 + 0.01·0.0025 − 2·0.01·0.2·0.15·0.05 = 0.000220
    assert math.isclose((te_exact / 10000) ** 2, 0.000220, rel_tol=1e-12)
    assert round(te_exact, 2) == 148.32
    te = pe.exante_tracking_error(_weights((6000, 4000, 0, 0, 0)), _weights((5000, 5000, 0, 0, 0)),
                               _cma(vols=(1500, 500, 1, 1, 1), matrix=corr))
    assert te["te_exante_bps"] == round(te_exact) == 148
    assert sum(te["beitraege_bps"].values()) == 148


def test_oracle_2_five_buckets_and_contributions():
    d = [i - s for i, s in zip(IST2, SOLL2)]
    assert d == [1000, -1000, -500, -500, 1000]
    te_exact, contrib_exact = _oracle(d, SIGMA2_BPS, R2)
    assert round(te_exact, 2) == 127.24
    assert [round(c, 2) for c in contrib_exact] == [115.06, 15.72, -1.41, -2.12, 0.0]
    assert math.isclose(sum(contrib_exact), te_exact, rel_tol=1e-12)
    te = pe.exante_tracking_error(_weights(IST2), _weights(SOLL2), _cma())
    assert te["te_exante_bps"] == round(te_exact) == 127
    got = [te["beitraege_bps"][k] for k in KEYS]
    assert sum(got) == te["te_exante_bps"]
    assert all(abs(g - c) < 1 for g, c in zip(got, contrib_exact)), (got, contrib_exact)
    assert te["aktive_gewichte_bps"] == _weights(d)
    assert te["correlation_source"] == "cma:correlation_matrix_json"
    assert len(te["correlation_matrix_digest"]) == 16


def test_mutation_identity_correlation_changes_oracle_2():
    identity = [[1.0 if i == j else 0.0 for j in range(5)] for i in range(5)]
    d = [i - s for i, s in zip(IST2, SOLL2)]
    wrong, _ = _oracle(d, SIGMA2_BPS, identity)
    assert round(wrong) != 127
    assert pe.exante_tracking_error(_weights(IST2), _weights(SOLL2), _cma())["te_exante_bps"] == 127


def test_mutation_sign_of_d_is_kept():
    corr = [[1.0 if i == j else 0.0 for j in range(5)] for i in range(5)]
    corr[0][1] = corr[1][0] = 0.2
    wrong, _ = _oracle((1000, 1000, 0, 0, 0), (1500, 500, 1, 1, 1), corr)
    assert round(wrong) == 167  # abs(d): Vorzeichen verloren
    te = pe.exante_tracking_error(_weights((6000, 4000, 0, 0, 0)), _weights((5000, 5000, 0, 0, 0)),
                               _cma(vols=(1500, 500, 1, 1, 1), matrix=corr))
    assert te["te_exante_bps"] == 148


def test_mutation_sigma_without_sub_allocation():
    """σ sind die CMA-Bucket-Werte ohne Sub-Allokation (sonst haetten IST und
    SOLL verschiedene σ). Die Sub-Annahmen der CMA weichen bewusst ab."""
    subs = {"Aktien Schwellenlaender": {"asset_class": "Aktien", "expected_return_bps": 900,
                                         "expected_volatility_bps": 2500}}
    cma = _cma(sub_asset_class_assumptions_json=json.dumps(subs))
    te = pe.exante_tracking_error(_weights(IST2), _weights(SOLL2), cma)
    assert te["bucket_volatilitaet_bps"] == _weights(SIGMA2_BPS)
    assert te["te_exante_bps"] == 127


def test_ist_equals_soll_is_zero_not_missing():
    te = pe.exante_tracking_error(_weights(SOLL2), _weights(SOLL2), _cma())
    assert te["te_exante_bps"] == 0 and set(te["beitraege_bps"].values()) == {0}


def test_default_correlation_provenance_is_named():
    te = pe.exante_tracking_error(_weights(IST2), _weights(SOLL2), _cma(matrix=None))
    assert te["correlation_source"] == "default:swiss_market_correlation_v1"


# --- Golden-Pflichtprobe: Umstellung auf _bucket_covariance bitgleich ---------

def _legacy_portfolio_volatility_bps(targets, bucket_vols_bps, cma):
    """Wortgleiche Kopie von ``_portfolio_volatility_bps`` am Basiskopf 6aeba82f."""
    from services.portfolio_engine import BUCKET_FIELDS, _build_cholesky_from_cma

    cholesky = _build_cholesky_from_cma(cma)
    exposures = [
        (int(targets.get(key, 0) or 0) / 10000.0) * (int(bucket_vols_bps.get(key, 0) or 0) / 10000.0)
        for key in BUCKET_FIELDS
    ]
    variance = 0.0
    for col in range(len(BUCKET_FIELDS)):
        factor_loading = 0.0
        for row in range(len(BUCKET_FIELDS)):
            factor_loading += exposures[row] * float(cholesky[row][col])
        variance += factor_loading * factor_loading
    return int(round(math.sqrt(max(0.0, variance)) * 10000))


def test_portfolio_volatility_is_bit_identical_after_the_refactor():
    rng = random.Random(314)
    cmas = [_cma(), _cma(matrix=None)]
    for _ in range(40):
        cmas.append(_cma(vols=tuple(rng.randint(1, 3000) for _ in range(5)),
                         matrix=None if rng.random() < 0.5 else R2))
    checked = 0
    for cma in cmas:
        for _ in range(25):
            raw = [rng.randint(-10000, 10000) for _ in KEYS]
            targets = _weights(raw)
            vols = _weights([rng.randint(0, 3000) for _ in KEYS])
            assert pe._portfolio_volatility_bps(targets, vols, cma) == \
                _legacy_portfolio_volatility_bps(targets, vols, cma)
            checked += 1
    assert checked == 42 * 25


# --- Einbindung im Depot-Check -------------------------------------------------

def _store(s, mandate):
    snapshot = ds.build_depot_snapshot(s, mandate, as_of=AS_OF, fx_source=FX)
    ds.persist_depot_snapshot(s, snapshot, mandate=mandate, created_by="adv-a", created_at=NOW)
    s.flush()
    return dca.build_depot_check_analysis(s, mandate, snapshot)


def _with_cmas(s, *, run_cma=True, current_vols=(400, 100, 300, 200, 10)):
    """CMA des Laufs (Orakel-2-Werte) plus eine NEUERE aktuelle CMA mit
    anderen Volatilitaeten -- der Depot-Check muss die des Laufs nehmen."""
    s.add(_cma("cma-run"))
    s.add(_cma("cma-current", vols=current_vols, is_current=1))
    s.flush()
    if run_cma:
        s.get(RecommendationRun, "run-a").capital_market_assumptions_id = "cma-run"
    s.flush()


def _depot_te(oracle_vols=SIGMA2_BPS):
    """IST des _seed-Bestands: Aktien 688'000, Obligationen 300'000 (von 988'000)
    gegen SOLL 60/40 (TargetAllocation des _seed)."""
    ist = [int(round(688_000 / 988_000 * 10000)), int(round(300_000 / 988_000 * 10000)), 0, 0, 0]
    soll = [6000, 4000, 0, 0, 0]
    d = [i - s for i, s in zip(ist, soll)]
    te, contrib = _oracle(d, oracle_vols, R2)
    return ist, d, te, contrib


def test_depot_check_uses_the_run_cma_and_states_the_sentences(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        _with_cmas(s)
        result = _store(s, mandate)["result"]
    block = result["tracking_error_exante"]
    ist, d, te_exact, contrib = _depot_te()
    assert [result["buckets"][k]["ist_bps"] for k in KEYS] == ist
    assert block["status"] == "berechnet" and block["reason_code"] is None
    assert block["te_exante_bps"] == round(te_exact)
    assert block["cma_id"] == "cma-run" and len(block["cma_hash"]) == 64
    assert block["etikett"] == "Modellwert"
    wrong_current, _ = _oracle(d, (400, 100, 300, 200, 10), R2)
    assert round(wrong_current) != block["te_exante_bps"]  # aktuelle CMA ergaebe anderes
    largest = max(range(5), key=lambda i: contrib[i])
    assert block["groesster_beitrag"]["bucket"] == KEYS[largest] == "equities"
    pct = f"{round(te_exact) / 100:.2f} %"
    # W4h4 (A1188-06): Abweichung aus den angezeigten Werten, Schreibweise «+x.x Pp».
    import re as _re
    m = _re.fullmatch(r"Grösster Beitrag: Aktien \(\+(\d+\.\d) Pp gegenüber der Strategie\)\.", block["texte"][1])
    assert m and abs(float(m.group(1)) - abs(d[0]) / 100) <= 0.1, block["texte"][1]
    assert block["texte"][:1] + block["texte"][2:] == [
        f"Abweichung von der Strategie (Tracking Error, Modellwert): {pct} p.a. Das ist die erwartete "
        "jährliche Schwankung der Renditedifferenz zwischen Ihrem heutigen Depot und der empfohlenen "
        "Strategie. Grundlage sind die Kapitalmarktannahmen auf Ebene der Anlageklassen.",
        "Abweichungen innerhalb einer Anlageklasse (andere Titel, Regionen, Währungen) sind nicht "
        "enthalten. Der tatsächliche Unterschied kann deshalb grösser sein.",
    ]


def test_depot_check_without_cma_reports_missing(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        block = _store(s, mandate)["result"]["tracking_error_exante"]
    assert block["status"] == "nicht_berechnet" and block["reason_code"] == "TE_EXANTE_CMA_MISSING"
    assert block["te_exante_bps"] is None
    assert block["texte"] == ["Abweichung von der Strategie: für diesen Depotcheck nicht berechnet "
                              "(die Kapitalmarktannahmen der Strategie sind nicht verfügbar)."]


def test_depot_check_falls_back_to_the_allocation_cma_never_the_current(session_factory):
    with session_factory() as s:
        _advisor, mandate = _seed(s)
        _with_cmas(s, run_cma=False)
        s.get(TargetAllocation, "ta-a").capital_market_assumptions_id = "cma-run"
        s.flush()
        block = _store(s, mandate)["result"]["tracking_error_exante"]
    assert block["cma_id"] == "cma-run" and block["te_exante_bps"] == round(_depot_te()[2])


def test_depot_check_with_hidden_soll_has_no_figure(session_factory):
    from services import depot_check

    block = depot_check._tracking_error_block(None, {"ist_bewertung_status": "vollstaendig", "soll_ausgeblendet": True},
                                  object(), None, None, None)
    assert block["reason_code"] == "TE_EXANTE_SOLL_HIDDEN" and block["te_exante_bps"] is None
    block = depot_check._tracking_error_block(None, {"ist_bewertung_status": "abgeleitet"}, object(), None, None, None)
    assert block["reason_code"] == "STRESS_EXPOSURE_NOT_VALUED" and block["te_exante_bps"] is None
