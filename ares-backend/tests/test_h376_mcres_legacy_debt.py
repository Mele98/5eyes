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


ENGINE_ENTRIES = {"build_deterministic_projection", "_run_allocation_monte_carlo", "run_allocation_monte_carlo",
                  "memoized_allocation_monte_carlo"}
FOUNDATION_KEY = "external_foundation_projection"


def _is_none(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _kwargs_binding_hands_over(func: ast.AST, name: str) -> bool:
    """``**name``: in derselben Funktion muss ``name`` den Schluessel mit einem
    Wert ungleich None tragen (dict(...=X), {"...": X} oder name["..."] = X)."""
    for node in ast.walk(func):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    value = node.value
                    if isinstance(value, ast.Call) and getattr(value.func, "id", None) == "dict":
                        if any(k.arg == FOUNDATION_KEY and not _is_none(k.value) for k in value.keywords):
                            return True
                    if isinstance(value, ast.Dict):
                        if any(isinstance(k, ast.Constant) and k.value == FOUNDATION_KEY and not _is_none(v)
                               for k, v in zip(value.keys, value.values)):
                            return True
                if (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                        and target.value.id == name and isinstance(target.slice, ast.Constant)
                        and target.slice.value == FOUNDATION_KEY and not _is_none(node.value)):
                    return True
    return False


def _call_hands_over_foundation(call: ast.Call, func: ast.AST) -> bool:
    """C-H385-01: der Wert zaehlt, nicht das Schluesselwort. Explizites None
    und ein ``**kwargs`` ohne Bindung des Schluessels in derselben Funktion
    fallen durch (vorher genuegte der Text irgendwo in der Datei)."""
    for kw in call.keywords:
        if kw.arg == FOUNDATION_KEY:
            return not _is_none(kw.value)
    for kw in call.keywords:
        if kw.arg is None and isinstance(kw.value, ast.Name) and _kwargs_binding_hands_over(func, kw.value.id):
            return True
    return False


_SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)


def _direct_calls(scope) -> list:
    """Aufrufe, deren innerste umschliessende Funktion (bzw. Modul) ``scope`` ist."""
    inner = {id(n) for sub in ast.walk(scope) if sub is not scope and isinstance(sub, _SCOPES[1:])
             for n in ast.walk(sub)}
    return [n for n in ast.walk(scope) if isinstance(n, ast.Call) and id(n) not in inner]


def _engine_calls(source: str):
    """(Geltungsbereich, Aufruf) fuer jeden Aufruf eines Engine-Einstiegs."""
    for scope in ast.walk(ast.parse(source)):
        if isinstance(scope, _SCOPES):
            for call in _direct_calls(scope):
                if (getattr(call.func, "id", None) or getattr(call.func, "attr", None)) in ENGINE_ENTRIES:
                    yield scope, call


@pytest.mark.parametrize("source, expected", [
    ("def g(fp):\n    build_deterministic_projection(external_foundation_projection=fp)\n", [True]),
    ("def g():\n    build_deterministic_projection(external_foundation_projection=None)\n", [False]),
    ("def g(fp):\n    kw = dict(a=1, external_foundation_projection=fp)\n    memoized_allocation_monte_carlo(**kw)\n", [True]),
    ("def g(fp):\n    kw = {\"external_foundation_projection\": fp}\n    _run_allocation_monte_carlo(**kw)\n", [True]),
    ("def g(fp):\n    kw = {}\n    kw[\"external_foundation_projection\"] = fp\n    _run_allocation_monte_carlo(**kw)\n", [True]),
    ("def g():\n    kwargs = {}\n    _run_allocation_monte_carlo(**kwargs)\n", [False]),
    ("def g():\n    kw = dict(external_foundation_projection=None)\n    _run_allocation_monte_carlo(**kw)\n", [False]),
    # Schluessel nur als Text irgendwo in der Datei (vorher ausreichend):
    ("NOTE = 'external_foundation_projection'\ndef g(**kwargs):\n    _run_allocation_monte_carlo(**kwargs)\n", [False]),
    ("def h(fp):\n    kw = dict(external_foundation_projection=fp)\ndef g():\n    kw = {}\n"
     "    memoized_allocation_monte_carlo(**kw)\n", [False]),
    ("def g():\n    memoized_allocation_monte_carlo(a=1)\n", [False]),
])
def test_foundation_guard_checks_the_value_not_the_keyword(source, expected):
    """C-H385-01 Negativproben: explizites None, leeres ``**kwargs`` und ein
    Schluessel nur als Text werden erkannt."""
    assert [_call_hands_over_foundation(call, scope) for scope, call in _engine_calls(source)] == expected


def test_regular_customer_path_always_hands_over_the_foundation_contract():
    """Jeder Aufruf der Engines (auch ``memoized_allocation_monte_carlo``) in
    services/ und routers/ uebergibt ein Fundament ungleich None (Wert, nicht
    Schluesselwort); ``_build_external_foundation_projection`` liefert nur
    Dicts. Der Laufzeitbeleg (Generate und Replay) steht im Kanalvergleich."""
    found = []
    for path in sorted((BACKEND / "services").rglob("*.py")) + sorted((BACKEND / "routers").rglob("*.py")):
        if path.name == "portfolio_engine_mc_simulation.py":
            continue
        for scope, call in _engine_calls(path.read_text(encoding="utf8")):
            found.append((path.name, call.lineno, _call_hands_over_foundation(call, scope)))
    assert len({(f, ln) for f, ln, _ in found}) >= 4, found  # 2 x deterministisch, 2 x MC (Generate, Replay)
    assert [x for x in found if not x[2]] == []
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


SERIES_KEYS_H1 = ("property_series_rappen", "liability_series_rappen", "pledged_asset_series_rappen",
                  "pension_series_rappen")


def _record_engine_inputs(monkeypatch, phase: list) -> list:
    """C-H385-01: tatsaechlich uebergebene Struktur je Engine-Aufruf aufzeichnen
    (Produktaufrufer unveraendert, Spion ruft durch)."""
    import services.portfolio_engine as pe

    seen: list = []
    for name in ("build_deterministic_projection", "memoized_allocation_monte_carlo"):
        real = getattr(pe, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            seen.append((phase[0], _name, FOUNDATION_KEY in kwargs, kwargs.get(FOUNDATION_KEY),
                         len(kwargs.get("cashflow_projection_series_rappen") or [])))
            return _real(*args, **kwargs)

        monkeypatch.setattr(pe, name, spy)
    return seen


def _assert_complete_foundation(foundation, horizon: int) -> None:
    """Vollstaendig: Dict mit allen Reihen, je Ganzzahlen, Laenge H+1 (Bezuege H)."""
    assert isinstance(foundation, dict), type(foundation)
    for key in SERIES_KEYS_H1:
        series = foundation[key]
        assert len(series) == horizon + 1 and all(type(v) is int for v in series), key
    payouts = foundation["pension_payout_series_rappen"]
    assert len(payouts) == horizon and all(type(v) is int for v in payouts)
    # MX-FOUNDATION-01 traegt Immobilie, Hypothek und Vorsorge: das Fundament ist nicht leer.
    assert foundation["property_series_rappen"][0] > 0 and foundation["liability_series_rappen"][0] > 0
    assert any(foundation["pension_series_rappen"])


def _record_path_lists(monkeypatch) -> dict:
    """Pfadlisten je Jahr, aus denen der Rechenkern seine Quantile bildet
    (Reihenfolge = Pfadindex, in allen Reihen desselben Laufs gleich)."""
    import services.portfolio_engine_mc_simulation as engine  # zur Laufzeit (Fixture kann Module neu laden)

    seen: dict = {}
    real = engine._percentile

    def spy(values, quantile):
        seen.setdefault((len(values), sum(values), tuple(values[:3])), values)
        return real(values, quantile)

    monkeypatch.setattr(engine, "_percentile", spy)
    return seen


def _interpolated(values: list[int], q: float) -> int:
    """Quantil wie dokumentiert (linear zwischen geordneten Pfaden, Typ 7,
    Gewicht als Gleitkommazahl, danach kaufmaennisch gerundet) -- eigene
    Umsetzung fuer den Abgleich der Rundungsreste."""
    ordered = sorted(float(v) for v in values)
    index = q * (len(ordered) - 1)
    lo, hi = int(index // 1), -int(-index // 1)
    if lo == hi:
        return int(round(ordered[lo]))
    weight = index - lo
    return int(round(ordered[lo] * (1 - weight) + ordered[hi] * weight))


def _path_list(lists: dict, mcs: dict, key: str, t: int) -> list:
    """Die Pfadliste des Jahres t, deren P10/P50/P90 die gespeicherte Reihe ``key`` ergeben."""
    index = lists.setdefault("_by_quantiles", {})
    if not index:
        for k, v in list(lists.items()):
            if k != "_by_quantiles":
                index.setdefault(tuple(_interpolated(v, q) for q in (0.1, 0.5, 0.9)), v)
    want = tuple(mcs[f"{key}_{q}_series_rappen"][t] for q in ("p10", "p50", "p90"))
    assert want in index, (key, t)
    return index[want]


def _drift(mcs: dict, q: str) -> list[int]:
    ist = [a - b for a, b in zip(mcs[f"total_current_{q}_series_rappen"], mcs[f"current_{q}_series_rappen"])]
    soll = [a - b for a, b in zip(mcs[f"total_target_{q}_series_rappen"], mcs[f"target_{q}_series_rappen"])]
    return [s_ - i_ for s_, i_ in zip(soll, ist)]


def test_goals_report_and_strategy_show_the_stored_and_rebuilt_series(session_factory, monkeypatch):  # noqa: F811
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

    phase = ["generate"]
    seen = _record_engine_inputs(monkeypatch, phase)
    lists = _record_path_lists(monkeypatch)
    with session_factory() as s:
        m = _seed_foundation(s)
        adv = s.query(User).filter(User.id == "advisor-1").one()
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        gen = pe.generate_target_allocation(db=s, mandate=m, user_id=adv.id, preferences=None)
        s.commit()
        phase[0] = "replay"
        ta = s.query(TargetAllocation).filter(TargetAllocation.id == gen["target_allocation"].id).one()
        rebuilt = pe.build_target_payload_from_allocation(
            s, m, ta, s.query(OptimizerPolicy).filter(OptimizerPolicy.id == ta.policy_id).one(),
            s.query(CapitalMarketAssumption).filter(CapitalMarketAssumption.id == ta.capital_market_assumptions_id).one(),
            s.query(RiskAssessment).filter(RiskAssessment.id == ta.based_on_assessment_id).one(), preferences=None,
        )
        phase[0] = "pdf"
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
    # 1b) C-H385-01: tatsaechlich uebergebene Struktur -- Generate und Replay
    # rufen beide Engines mit vollstaendigem Fundament (nie None, nie leer),
    # und beide Phasen sehen dasselbe Fundament.
    by_phase = {}
    for ph, name, present, foundation, horizon in seen:
        assert present, (ph, name)
        _assert_complete_foundation(foundation, horizon)
        by_phase.setdefault(ph, {})[name] = {k: foundation[k] for k in SERIES_KEYS_H1}
    assert set(by_phase) >= {"generate", "replay"}
    for ph in ("generate", "replay"):
        assert set(by_phase[ph]) == {"build_deterministic_projection", "memoized_allocation_monte_carlo"}, ph
    assert by_phase["generate"] == by_phase["replay"]
    # 2) regulaerer Weg: Gesamt minus Beratung ist auf SOLL und IST dieselbe
    # Fundamentreihe -- exakt, ohne Toleranz (C-H385-01). Der Musterfall traegt
    # keine Vermoegenssteuer (Basis ohne «_after_wealth_tax»); die fruehere
    # Begruendung der 2·t-Toleranz (Steuerrundung je Bucket) traf hier nicht zu.
    # a) je Pfad und Jahr: SOLL-Gesamt - SOLL = IST-Gesamt - IST, t = 0 eingeschlossen.
    assert "wealth_tax" not in sim["projection_basis"] and "wealth_tax_basis" not in mcs
    years = len(sim["year_labels"])
    for t in range(years):
        tt, tg = _path_list(lists, mcs, "total_target", t), _path_list(lists, mcs, "target", t)
        tc, cu = _path_list(lists, mcs, "total_current", t), _path_list(lists, mcs, "current", t)
        assert len(tt) == len(tg) == len(tc) == len(cu) == mcs["simulations"]
        soll = {a - b for a, b in zip(tt, tg)}
        ist = {a - b for a, b in zip(tc, cu)}
        assert soll == ist and len(soll) == 1, (t, sorted(soll)[:3], sorted(ist)[:3])
        # b) Quantile: die gespeicherte Differenz ist genau der Rundungsrest der
        # Interpolation beider Seiten (kein Pfad weicht ab), Rappen fuer Rappen.
        net = soll.pop()
        for q, share in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9)):
            residue = ((_interpolated(tt, share) - _interpolated(tg, share) - net)
                       - (_interpolated(tc, share) - _interpolated(cu, share) - net))
            assert _drift(mcs, q)[t] == residue, (q, t)
    assert all(_drift(mcs, q)[0] == 0 for q in ("p10", "p50", "p90"))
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
