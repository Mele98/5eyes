"""W4h4 (Befund A1188-05, P2): Bandwort auf Depotbasis -- die Grenze
x (D - R) / (D x W) wird genau EINMAL (aus dem exakten Bruch, kaufmaennisch)
auf Zehntelprozent gerundet; Urteil «innerhalb/ausserhalb» und Randtext
«knapp über/unter …» kommen aus den ungerundeten Werten und stimmen zur
Anzeige (angezeigter Anteil, angezeigte Bandbreite).

Fraction-Orakel: 40'000 deterministische Stichproben auf Depotbasis (je die
Haelfte nahe Unter- und Obergrenze) und 20'000 auf Strategiebasis, jeweils
durch den echten Pfad ``depot_check_basis`` -> ``ist_bucket_display`` ->
``bucket_band_statements`` (dieselbe Quelle fuer App, PDF und Hinweise).
Vorher (d4ffa012): Widersprueche > 0 (Pruefer: 688 von 40'000); jetzt 0."""
from __future__ import annotations

import random
from collections import Counter
from fractions import Fraction
from types import SimpleNamespace

BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
NBSP = "\u00a0"


def _ta(**weights):
    fields = {}
    for b in BUCKETS:
        w, low, high = weights.get(b, (0, None, None))
        fields.update({f"target_{b}_bps": w, f"band_{b}_min_bps": low, f"band_{b}_max_bps": high})
    return SimpleNamespace(**fields)


def _buckets(amounts, depot, fixed_in_band=None, strategy_bands=None):
    out = {}
    for b in BUCKETS:
        a = int(amounts.get(b, 0))
        info = {"label": b, "ist_rappen": a, "ist_bps": int(round(a / depot * 10000)),  # wie services.depot_check
                "in_band": (fixed_in_band or {}).get(b)}
        if strategy_bands and b in strategy_bands:
            low, high = strategy_bands[b]
            info.update({"band_min_bps": low, "band_max_bps": high, "soll_bps": (low + high) // 2})
            info["in_band"] = Fraction(low, 10000) <= Fraction(a, depot) <= Fraction(high, 10000)
        out[b] = info
    return out


def _half_up(f: Fraction) -> int:
    return (f + Fraction(1, 2)).__floor__()


def _tenths_text(t: int) -> str:
    return f"{t // 10}.{t % 10}{NBSP}%"


def _contradiction(statement, shown_tenths, lo_exact, hi_exact, share, *, pdf_bounds=None):
    """``None`` = widerspruchsfrei; sonst Grund. ``lo_exact``/``hi_exact``/``share``:
    exakte Brueche (Anteil des Depots, 1 = 100 %)."""
    lo_t, hi_t = _half_up(lo_exact * 1000), _half_up(hi_exact * 1000)
    verdict = lo_exact <= share <= hi_exact
    word = "innerhalb" if verdict else "ausserhalb"
    if statement.get("wort") != word:
        return f"Wort {statement.get('wort')} statt {word}"
    if f"{_tenths_text(lo_t)[:-2]}–{_tenths_text(hi_t)}" not in (statement.get("text") or ""):
        return f"Bandbreite nicht einmal gerundet ({_tenths_text(lo_t)}–{_tenths_text(hi_t)}): {statement.get('text')}"
    if pdf_bounds is not None and tuple(pdf_bounds) != (lo_t, hi_t):
        return f"PDF/App-Grenzen {pdf_bounds} statt {(lo_t, hi_t)}"
    shown_inside = lo_t <= shown_tenths <= hi_t
    rand = statement.get("rand")
    if verdict == shown_inside:
        expected = None
    elif not verdict:
        side_high = share > hi_exact
        expected = (f"knapp über der Grenze von {_tenths_text(hi_t)}" if side_high
                    else f"knapp unter der Grenze von {_tenths_text(lo_t)}").replace(NBSP, " ")
    else:
        bound = hi_t if shown_tenths > hi_t else lo_t
        expected = f"ungerundet knapp innerhalb der Grenze von {_tenths_text(bound)}".replace(NBSP, " ")
    if rand != expected:
        return f"Randtext {rand!r} statt {expected!r} (angezeigt {shown_tenths}, Grenzen {lo_t}-{hi_t})"
    if expected and not (statement.get("text") or "").endswith(", " + expected):
        return f"Satz ohne Randtext: {statement.get('text')}"
    return None


def _depot_case(rng, near_high: bool):
    alt_min = rng.randint(100, 500)
    alt_max = rng.randint(800, 1500)
    alt_w = rng.randint(alt_min, alt_max)
    eq_w = rng.randint(3000, 6000)
    bd_w = rng.randint(1000, 3000)
    weight = alt_w + eq_w + bd_w
    reserve_bps = rng.randint(200, 2500)
    ta = _ta(equities=(eq_w, 0, 10000), bonds=(bd_w, 0, 10000), alternatives=(alt_w, alt_min, alt_max),
             liquidity=(reserve_bps, reserve_bps, reserve_bps))
    strategy = rng.randint(10_000_000, 900_000_000)
    reserve = strategy * reserve_bps // 10000
    depot = rng.randint(reserve + 1_000_000, 2 * strategy + 2_000_000)
    if depot == strategy:
        depot += 1
    rest = depot - reserve
    x = alt_max if near_high else alt_min
    bound = Fraction(x * rest, depot * weight)  # Anteil des Depots
    spread = max(1, depot * 6 // 10000)  # +/- 0.06 Prozentpunkte: eine Anzeigestufe weit
    alt = max(0, min(rest, int(bound * depot) + rng.randint(-spread, spread)))
    eq = rng.randint(0, rest - alt)
    targets = {"equities": strategy * eq_w // 10000, "bonds": strategy * bd_w // 10000,
               "alternatives": strategy * alt_w // 10000, "liquidity": reserve}
    amounts = {"alternatives": alt, "equities": eq, "bonds": rest - alt - eq, "liquidity": reserve}
    return ta, targets, depot, reserve, weight, (alt_min, alt_max), amounts


def _run_depot(n: int, seed: int):
    import core.customer_terms as terms
    from core.customer_terms import bucket_band_statements, depot_check_view
    from services.depot_check import depot_check_basis, ist_bucket_display

    band_shown_bounds = getattr(terms, "band_shown_bounds", None)  # fehlt auf d4ffa012 (Zaehlung vorher)
    rng = random.Random(seed)
    bad, checked, seen = [], 0, Counter()
    for i in range(n):
        ta, targets, depot, reserve, weight, (lo_x, hi_x), amounts = _depot_case(rng, near_high=i % 2 == 0)
        buckets = _buckets(amounts, depot, {"liquidity": True})
        basis = depot_check_basis(ta, targets, buckets, depot, "vollstaendig", "CHF")
        rows = basis["zeilen"]
        for b, info in buckets.items():
            info["depot_basis"] = rows.get(b)
        display = ist_bucket_display(depot_check_view(buckets), depot)["zeilen"]
        statements = bucket_band_statements(buckets, display)
        st = statements["alternatives"]
        lo_exact = Fraction(lo_x * (depot - reserve), depot * weight)
        hi_exact = Fraction(hi_x * (depot - reserve), depot * weight)
        share = Fraction(amounts["alternatives"], depot)
        view = depot_check_view(buckets)["alternatives"]
        pdf_bounds = band_shown_bounds(view) if band_shown_bounds else None
        why = _contradiction(st, int(display["alternatives"]["anteil_zehntel"]), lo_exact, hi_exact, share,
                             pdf_bounds=pdf_bounds)
        checked += 1
        seen[(st["wort"], (st["rand"] or "-").split(" der Grenze")[0])] += 1
        if why:
            bad.append((depot, reserve, weight, amounts["alternatives"], why))
    return checked, bad, seen


def _run_strategy(n: int, seed: int):
    from core.customer_terms import bucket_band_statements
    from services.depot_check import ist_bucket_display

    rng = random.Random(seed)
    bad, seen = [], Counter()
    for i in range(n):
        low, high = rng.randint(100, 3000), rng.randint(3100, 8000)
        depot = rng.randint(1_000_000, 2_000_000_000)
        x = high if i % 2 == 0 else low
        spread = max(1, depot * 6 // 10000)
        a = max(0, min(depot, depot * x // 10000 + rng.randint(-spread, spread)))
        other = rng.randint(0, depot - a)
        amounts = {"equities": a, "bonds": other, "real_estate": depot - a - other}
        buckets = _buckets(amounts, depot, strategy_bands={"equities": (low, high)})
        buckets = {k: v for k, v in buckets.items() if k in amounts}
        display = ist_bucket_display(buckets, depot)["zeilen"]
        st = bucket_band_statements(buckets, display)["equities"]
        why = _contradiction(st, int(display["equities"]["anteil_zehntel"]), Fraction(low, 10000),
                             Fraction(high, 10000), Fraction(a, depot))
        seen[(st["wort"], (st["rand"] or "-").split(" der Grenze")[0])] += 1
        if why:
            bad.append((depot, low, high, a, why))
    return n, bad, seen


def test_depot_basis_band_fraction_oracle_40000_samples_no_contradiction():
    checked, bad, seen = _run_depot(40_000, seed=118805)
    assert checked == 40_000
    assert not bad, f"{len(bad)} Widersprüche von {checked}, z. B. {bad[:3]}"
    # Abdeckung: beide Urteile und beide Randtexte kommen in der Stichprobe vor
    for key in (("innerhalb", "-"), ("ausserhalb", "-"), ("ausserhalb", "knapp über"),
                ("ausserhalb", "knapp unter")):
        assert seen[key] >= 100, (key, seen)
    assert seen[("innerhalb", "ungerundet knapp innerhalb")] >= 1, seen


def test_strategy_basis_band_fraction_oracle_20000_samples_no_contradiction():
    checked, bad, seen = _run_strategy(20_000, seed=118806)
    assert not bad, f"{len(bad)} Widersprüche von {checked}, z. B. {bad[:3]}"
    assert seen[("ausserhalb", "knapp über")] >= 100 and seen[("ausserhalb", "knapp unter")] >= 100, seen
    assert seen[("innerhalb", "ungerundet knapp innerhalb")] >= 1, seen


def _reviewer_case(alt_amount):
    """Pruefer-Fall: D = 163'553'813, R = 13'152'263, W = 8'250, Grenzen 300/1'000 bps."""
    from core.customer_terms import bucket_band_statements, depot_check_view
    from services.depot_check import depot_check_basis, ist_bucket_display

    depot, reserve = 163_553_813, 13_152_263
    ta = _ta(equities=(5000, 0, 10000), bonds=(2250, 0, 10000), alternatives=(1000, 300, 1000),
             liquidity=(1750, 1750, 1750))
    targets = {"equities": 50_000_000, "bonds": 22_500_000, "alternatives": 10_000_000, "liquidity": reserve}
    rest = depot - reserve - alt_amount
    amounts = {"alternatives": alt_amount, "equities": rest // 2, "bonds": rest - rest // 2, "liquidity": reserve}
    buckets = _buckets(amounts, depot, {"liquidity": True})
    rows = depot_check_basis(ta, targets, buckets, depot, "vollstaendig", "CHF")["zeilen"]
    for b, info in buckets.items():
        info["depot_basis"] = rows.get(b)
    display = ist_bucket_display(depot_check_view(buckets), depot)["zeilen"]
    return rows["alternatives"], display["alternatives"], bucket_band_statements(buckets, display)["alternatives"]


def test_reviewer_example_upper_bound_is_rounded_once():
    """Exakte Obergrenze 1000 x 150'401'550 / (163'553'813 x 8250) = 11.1465 %:
    angezeigt 11.1 % (nicht 11.2 % aus 1115 bps); ein Anteil von 11.148 % ist
    ausserhalb, angezeigt 11.1 % -> «knapp über der Grenze von 11.1 %»."""
    exact = Fraction(1000 * (163_553_813 - 13_152_263), 163_553_813 * 8250)
    assert 0.111464 < float(exact) < 0.111466
    alt = int(Fraction(11148, 100000) * 163_553_813)
    row, shown, st = _reviewer_case(alt)
    assert row["band_max_bps"] == 1115  # bps-Feld bleibt (Rechenfelder), die Anzeige liest die Zehntel
    assert (row["band_min_zehntel"], row["band_max_zehntel"]) == (33, 111)
    assert st["wort"] == "ausserhalb"
    assert "3.3–11.1\u00a0%" in st["text"] and "11.2" not in st["text"]
    lo_exact = Fraction(300 * (163_553_813 - 13_152_263), 163_553_813 * 8250)
    assert _contradiction(st, int(shown["anteil_zehntel"]), lo_exact, exact, Fraction(alt, 163_553_813)) is None
    # angezeigt 11.1 % (kaufmaennisch gerundeter Anteil): Randtext noetig
    from core.customer_terms import band_shown_bounds, band_statement

    text = band_statement("depot", False, row["band_min_bps"], row["band_max_bps"], ist_bps=1115,
                          shown_text="11.1 %", shown_bounds=band_shown_bounds(row))
    assert text == ("Heutiges Depot: ausserhalb der Bandbreite 3.3–11.1\u00a0% (in % des Depotwerts), "
                    "knapp über der Grenze von 11.1 %")


def test_reviewer_example_inside_and_clearly_outside():
    depot = 163_553_813
    lo_exact = Fraction(300 * (depot - 13_152_263), depot * 8250)
    hi_exact = Fraction(1000 * (depot - 13_152_263), depot * 8250)
    for pct, word in ((11140, "innerhalb"), (11160, "ausserhalb"), (3350, "innerhalb"), (3340, "ausserhalb")):
        alt = int(Fraction(pct, 100000) * depot)
        row, shown, st = _reviewer_case(alt)
        assert st["wort"] == word and "3.3–11.1\u00a0%" in st["text"]
        assert _contradiction(st, int(shown["anteil_zehntel"]), lo_exact, hi_exact, Fraction(alt, depot)) is None


def test_inside_verdict_with_shown_value_beyond_bound_gets_inside_edge_text():
    """Umgekehrt: ungerundet innerhalb, der angezeigte Anteil (groesster Rest)
    liegt aber jenseits der angezeigten Grenze -> Randtext statt Widerspruch."""
    from core.customer_terms import band_edge_text, band_statement

    text = band_statement("depot", True, 330, 1115, ist_bps=1114, shown_text="11.2 %", shown_bounds=(33, 111))
    assert text == ("Heutiges Depot: innerhalb der Bandbreite 3.3–11.1\u00a0% (in % des Depotwerts), "
                    "ungerundet knapp innerhalb der Grenze von 11.1 %")
    assert band_edge_text(True, 500, 2000, ist_bps=500, shown_text="4.9 %") == \
        "ungerundet knapp innerhalb der Grenze von 5.0 %"
    # Urteil ohne Beleg im Anteil (bps ausserhalb des Bandes): kein Randtext erfunden
    assert band_edge_text(True, 300, 1000, ist_bps=290, shown_text="2.9 %") is None
    assert band_edge_text(True, 500, 2000, ist_bps=1000, shown_text="10.0 %") is None
    assert band_edge_text(True, 340, 340, ist_bps=341, shown_text="3.5 %") is None  # Punktband: Betrag
    # ausserhalb, angezeigt INNERHALB (nicht nur auf) der Grenze -> Randtext
    assert band_edge_text(False, 500, 2000, ist_bps=2001, shown_text="19.9 %") == "knapp über der Grenze von 20.0 %"
    assert band_edge_text(False, 500, 2000, ist_bps=2006, shown_text="20.1 %") is None
