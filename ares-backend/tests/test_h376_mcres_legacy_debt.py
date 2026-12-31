"""C-H376-02 (Codex H-376, P1): Rueckfallpfad ohne ``external_foundation_projection``.

Befund: ``max(0, Gesamt - Schuld) - Reserve`` wurde gekappt und danach die
Reserve addiert. Die Reserve wirkte als Mindest-Nettovermoegen, ein Teil der
Schuld verschwand. Codex-Gegenprobe (edge376.py 1204, Beratung = Brutto-Gesamt
= 1 Mio., Reserve 200'000, Start in Rappen):

    Schuld    Soll netto   SOLL det.   SOLL MC    IST MC
    0         1'000'000    1'000'000   1'000'000  1'000'000
    800'000   200'000      200'000     200'000    200'000
    900'000   100'000      200'000     200'000    100'000   <- rot

Fix: SAA-Basis = Brutto-Gesamt minus Reserve, die Verbindlichkeit laeuft wie
beim IST getrennt als Defizit mit. Liegt die Reserve ueber dem Brutto-Gesamt,
ist der Altpfad nicht rekonstruierbar -> typisierte Sperre.

Orakel unabhaengig vom Produktcode: Nettovermoegen = Brutto - Schuld (Ganzzahl),
ohne Rendite und mit festen Zahlungen exakt je Jahr.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
BACKEND = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_mcres_total_soll_reserve import ADVISORY, HORIZON, RESERVE, _cma, _kwargs, _summary  # noqa: E402

import services.portfolio_engine_mc_simulation as mc  # noqa: E402

GROSS = sum(ADVISORY.values())  # 1 Mio.
assert GROSS == 1_000_000_00 and RESERVE == 200_000_00
CASHFLOW = -20_000_00  # _kwargs: fester Abfluss je Jahr


def _legacy(debt: int, *, reserve: int = RESERVE, cma=None, gross: dict | None = None) -> dict:
    kwargs = _kwargs("plain", reserve=reserve, cma=cma)
    kwargs.pop("external_foundation_projection")
    kwargs.update(total_summary=_summary(gross or ADVISORY), total_liabilities_rappen=debt)
    return kwargs


def _starts(monkeypatch, debt: int, **kw) -> tuple[int, int, int, int]:
    kwargs = _legacy(debt, **kw)
    det = mc.build_deterministic_projection(**kwargs)[0]
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: 250)
    out = mc._run_allocation_monte_carlo(
        **kwargs, advisory_wealth_rappen=GROSS, total_wealth_rappen=GROSS - debt,
        policy=None, mandate_id="m",
    )
    return (det["total_mix_target_series_rappen"][0], out["total_target_p50_series_rappen"][0],
            out["total_current_p50_series_rappen"][0], det["total_mix_current_series_rappen"][0])


@pytest.mark.parametrize("debt", [0, 800_000_00, 900_000_00])
def test_codex_table_soll_equals_net_wealth(monkeypatch, debt):
    """Codex-Tabelle: alle vier Kanaele = Brutto - Schuld (vorher 900'000 -> SOLL 200'000)."""
    assert _starts(monkeypatch, debt) == (GROSS - debt,) * 4


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_one_rappen_on_both_sides_of_the_reserve_boundary(monkeypatch, delta):
    """Grenze: Netto = Reserve (Schuld 800'000). +-1 Rappen bleibt +-1 Rappen
    (vorher: 800'000.01 Schuld -> SOLL 200'000.00, Rappen verschwunden)."""
    debt = GROSS - RESERVE + delta
    assert _starts(monkeypatch, debt) == (RESERVE - delta,) * 4


@pytest.mark.parametrize("debt", [1_000_000_00, 1_000_000_01, 1_200_000_00])
def test_overindebted_soll_stays_negative_like_ist(monkeypatch, debt):
    """Ueberschuldung: SOLL = IST = Brutto - Schuld <= 0 (vorher SOLL 200'000)."""
    assert _starts(monkeypatch, debt) == (GROSS - debt,) * 4


@pytest.mark.parametrize("debt", [0, 900_000_00, 1_200_000_00])
def test_whole_horizon_without_returns_soll_and_ist_carry_the_debt(monkeypatch, debt):
    """Ohne Rendite/Vola: Netto je Jahr = Brutto - Schuld + t * Cashflow, exakt,
    deterministisch und in jedem MC-Quantil, SOLL wie IST."""
    kwargs = _legacy(debt, cma=_cma(0, 0))
    oracle = [GROSS - debt + CASHFLOW * t for t in range(HORIZON + 1)]
    det = mc.build_deterministic_projection(**kwargs)[0]
    assert det["total_mix_target_series_rappen"] == oracle
    assert det["total_mix_current_series_rappen"] == oracle
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: 250)
    out = mc._run_allocation_monte_carlo(
        **kwargs, advisory_wealth_rappen=GROSS, total_wealth_rappen=GROSS - debt,
        policy=None, mandate_id="m",
    )
    for q in ("p10", "p50", "p90"):
        assert out[f"total_target_{q}_series_rappen"] == oracle, q
        assert out[f"total_current_{q}_series_rappen"] == oracle, q


def test_reserve_above_gross_total_is_a_typed_refusal(monkeypatch):
    """Nicht rekonstruierbar (Reserve > Brutto-Gesamt): typisierte Sperre,
    keine Kappung. Gleichstand ist zulaessig, 1 Rappen darunter sperrt."""
    small = {"liquidity": RESERVE}  # Brutto-Gesamt = Reserve
    det = mc.build_deterministic_projection(**_legacy(0, gross=small))[0]
    assert det["total_mix_target_series_rappen"][0] == RESERVE
    short = {"liquidity": RESERVE - 1}
    with pytest.raises(mc.TotalPathNotReconstructableError) as exc:
        mc.build_deterministic_projection(**_legacy(0, gross=short))
    assert exc.value.code == "TOTAL_PATH_RESERVE_EXCEEDS_GROSS_TOTAL"
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: 250)
    with pytest.raises(mc.TotalPathNotReconstructableError):
        mc._run_allocation_monte_carlo(
            **_legacy(0, gross=short), advisory_wealth_rappen=GROSS, total_wealth_rappen=RESERVE - 1,
            policy=None, mandate_id="m",
        )


def test_regular_customer_path_always_hands_over_the_foundation_contract():
    """Kein regulaerer Kundenweg erreicht den Rueckfallpfad: jeder Aufruf der
    beiden Engines in services/ uebergibt ``external_foundation_projection``,
    und ``_build_external_foundation_projection`` liefert nie None."""
    targets = {"build_deterministic_projection", "_run_allocation_monte_carlo", "run_allocation_monte_carlo"}
    calls = []
    for path in sorted((BACKEND / "services").rglob("*.py")) + sorted((BACKEND / "routers").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name in targets:
                    calls.append((path.name, node.lineno, node))
    product = [(f, ln, n) for f, ln, n in calls if f != "portfolio_engine_mc_simulation.py"]
    assert len(product) >= 2, product
    for f, ln, node in product:
        kw = {k.arg for k in node.keywords}
        assert "external_foundation_projection" in kw or None in kw, (f, ln)
        if None in kw:  # **kwargs: Herkunft im Produktcode muss den Schluessel tragen
            assert "external_foundation_projection" in (BACKEND / "services" / f).read_text(encoding="utf8"), (f, ln)
    source = (BACKEND / "services" / "portfolio_engine.py").read_text(encoding="utf8")
    fn = next(n for n in ast.walk(ast.parse(source))
              if isinstance(n, ast.FunctionDef) and n.name == "_build_external_foundation_projection")
    returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return)]
    assert returns and all(isinstance(r.value, ast.Dict) for r in returns)


# ------------------------------------------------------------ Kanalvergleich (regulaerer Weg)
from tests.test_h306_dc_rechnung import session_factory  # noqa: E402,F401  (Fixture)


def _chf(rappen: int) -> str:
    """Eigene Formatierung (Orakel): ganze Franken, kaufmaennisch, Apostroph."""
    francs = (abs(int(rappen)) + 50) // 100
    return ("-" if rappen < 0 and francs else "") + f"{francs:,}".replace(",", "'")


def test_goals_report_and_strategy_show_the_stored_and_rebuilt_series(session_factory):  # noqa: F811
    """C-H376-02 Kanalvergleich am Musterfall MX-FOUNDATION-01 (Reserve 646'861.04,
    mehrere Freigabejahre, Hypothek, Vorsorge): gespeicherte Reihe (generate)
    = neu berechnete Reihe (Rebuild) je Jahr inklusive Freigabejahr; Strategie
    zeigt genau die gespeicherten Endwerte je Basis, Bericht und Strategie
    denselben Ziel-Fehlbetrag und dieselbe Erfolgs-Wkt."""
    import re

    import services.portfolio_engine as pe
    from models.allocation import CapitalMarketAssumption, OptimizerPolicy, TargetAllocation
    from models.profiling import RiskAssessment
    from models.users import User
    from routers.pdf_reports import get_advisory_report_pdf, get_anlagestrategie_pdf
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import _request
    from tests.test_pk02_08_strategiedokument import _pages
    from tests.test_portfolio_generate_after_saa_recalc import _seed_foundation

    with session_factory() as s:
        m = _seed_foundation(s)
        adv = s.query(User).filter(User.id == "advisor-1").one()
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        gen = pe.generate_target_allocation(db=s, mandate=m, user_id=adv.id, preferences=None)
        s.commit()
        ta = s.query(TargetAllocation).filter(TargetAllocation.id == gen["target_allocation"].id).one()
        rebuilt = pe.build_target_payload_from_allocation(
            s, m, ta, s.query(OptimizerPolicy).filter(OptimizerPolicy.id == ta.policy_id).one(),
            s.query(CapitalMarketAssumption).filter(CapitalMarketAssumption.id == ta.capital_market_assumptions_id).one(),
            s.query(RiskAssessment).filter(RiskAssessment.id == ta.based_on_assessment_id).one(), preferences=None,
        )
        report = [" ".join(p.split()) for p in _pages(get_advisory_report_pdf(
            m.id, request=_request(), db=s, current_user=adv).body)]
        strategy = [" ".join(p.split()) for p in _pages(get_anlagestrategie_pdf(
            m.id, _request(), db=s, current_user=adv).body)]

    sim, mcs = gen["simulation"], gen["monte_carlo"]
    # 1) gespeichert = neu berechnet, je Jahr (deterministisch, MC-Quantile, Reservekonto, Freigaben)
    for key in ("total_mix_target_series_rappen", "total_mix_current_series_rappen", "target_mix_series_rappen",
                "external_reserve_balance_series_rappen", "year_labels"):
        assert rebuilt["simulation"][key] == sim[key], key
    for key in [k for k in mcs if k.endswith("_series_rappen")]:
        assert rebuilt["monte_carlo"][key] == mcs[key], key
    releases = list(gen["reserve_funding_ledger"]["release_series_rappen"])
    assert list(rebuilt["reserve_funding_ledger"]["release_series_rappen"]) == releases
    # Freigabejahr: das Reservekonto sinkt im Folgejahr genau um die Freigabe, in beiden Reihen.
    balance = sim["external_reserve_balance_series_rappen"]
    assert balance == mcs["external_reserve_balance_series_rappen"]
    assert len([t for t, r in enumerate(releases) if r]) >= 2  # mehrere Freigabejahre (stichtagsabhaengig)
    for t, release in enumerate(releases[: len(balance) - 1]):
        assert balance[t + 1] == balance[t] - release, t
    # 2) regulaerer Weg: Gesamt minus Beratung ist auf SOLL und IST dieselbe
    # Fundamentreihe. Mit Vermoegenssteuer rundet der Gesamtpfad den Steuerbetrag
    # anteilig je Bucket (vorbestehend, test_mcres_total_soll_reserve
    # ::test_with_wealth_tax_total_soll_drifts_like_total_ist_only): hoechstens
    # 1 Rappen je Jahr auf jeder Seite (dort <= t), also <= 2 * t zwischen SOLL und IST;
    # CI 31.12. (Linux, Shard 5/8) sah hier p10-Rappen-Drift.
    for q in ("p10", "p50", "p90"):
        ist = [a - b for a, b in zip(mcs[f"total_current_{q}_series_rappen"], mcs[f"current_{q}_series_rappen"])]
        soll = [a - b for a, b in zip(mcs[f"total_target_{q}_series_rappen"], mcs[f"target_{q}_series_rappen"])]
        drift = [s_ - i_ for s_, i_ in zip(soll, ist)]
        assert all(abs(d) <= 2 * t for t, d in enumerate(drift)), (q, [(t, d) for t, d in enumerate(drift) if d])
    # 3) Strategie zeigt die gespeicherten Endwerte je Basis (IST/SOLL Beratung, IST/SOLL Gesamt)
    end_year = sim["year_labels"][-1] - 1
    row = " ".join(f"CHF {_chf(mcs[k][-1])}" for k in (
        "current_p50_series_rappen", "target_p50_series_rappen",
        "total_current_p50_series_rappen", "total_target_p50_series_rappen"))
    verlauf = next(p for p in strategy if "VERLAUF UND KENNZAHLEN JE VERMÖGENSBASIS" in p)
    assert f"Erwartetes Endvermögen Ende {end_year} (Median) {row}" in verlauf, row
    # 4) Ziele: Bericht und Strategie zeigen denselben gespeicherten Fehlbetrag und dieselbe Erfolgs-Wkt.
    assert [g["goal_id"] for g in rebuilt["goal_analysis"]] == [g["goal_id"] for g in gen["goal_analysis"]]
    checked = 0
    for stored, again in zip(gen["goal_analysis"], rebuilt["goal_analysis"]):
        for key in ("shortfall_p25_rappen", "success_rate_pct", "projected_value_p50_rappen"):
            assert stored.get(key) == again.get(key), (stored["label"], key)
        shortfall = stored.get("shortfall_p25_rappen")
        if shortfall:
            text = f"CHF {_chf(shortfall)}"
            assert any(re.search(rf"{re.escape(stored['label'])} .{{0,120}}{text}", p) for p in report), stored["label"]
            assert any(re.search(rf"{re.escape(stored['label'])} .{{0,120}}{text}", p) for p in strategy), stored["label"]
            checked += 1
    assert checked >= 1
