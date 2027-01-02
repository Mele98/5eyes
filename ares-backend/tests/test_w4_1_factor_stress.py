"""H-314 W4-1: hypothetische Faktorschocks H1-H6 und Titelstress -- Orakel.

Das Orakel rechnet unabhaengig (eigene Formel mit ``Fraction``, kein
Produktimport fuer die Rechnung) das Beispieldepot aus H-314 §9 nach
(CHF 1'000'000, Referenzwaehrung CHF). Die Zahlen der Spezifikation sind
vorher von Hand nachgeprueft:

* Fremdwaehrung 391'000 = 300'000 * 0.97 + 50'000 + 50'000;
  EUR 49'000 = 39'000 + 10'000; USD 282'500 = 195'000 + 50'000 + 37'500.
* H1 -58'650 (-586.5 bp -> round half-even -586), H2 -7'350 (-73.5 -> -74),
  H3 -42'375 (-423.75 -> -424), H4 -34'000, H5 -165'000 (beta 1) bzw.
  -171'000 (Einzeltitel Tech 1.20 + 0.20), H6 -16'500.
"""
from __future__ import annotations

from fractions import Fraction
from types import SimpleNamespace

import pytest

from services import depot_check as hypo  # H-314 W4-1: Rechenstelle im Depot-Check

CHF = 100  # Rappen je Franken


def _product(**kw):
    base = dict(product_type="ETF", sub_asset_class="", sector_exposure_json=None,
                duration_years_x10=None, equity_beta_x100=None, product_name="P")
    base.update(kw)
    return SimpleNamespace(**base)


def _depot(*, tech_type="Einzeltitel", bond_duration=60, hy_duration=40, hy_rating="BB", global_exp=None):
    tech = _product(product_type=tech_type, sub_asset_class="Aktien USA",
                    sector_exposure_json='{"Information Technology": 10000}')
    rows = [
        ("Aktien Schweiz", 200_000, "equities", _product(), {"CHF": 10000}, None),
        ("Aktien Global", 300_000, "equities", _product(),
         {"USD": 6500, "EUR": 1300, "JPY": 600, "GBP": 400, "CHF": 300, "RoW": 900} if global_exp is None else global_exp, None),
        ("Tech Einzeltitel", 50_000, "equities", tech, {"USD": 10000}, None),
        ("Obligationen CHF IG", 250_000, "bonds", _product(duration_years_x10=bond_duration,
                                                             sub_asset_class="Obligationen CHF IG"), {"CHF": 10000}, "AA"),
        ("Obligationen High Yield", 50_000, "bonds", _product(duration_years_x10=hy_duration,
                                                                sub_asset_class="Obligationen High Yield"),
         {"USD": 7500, "EUR": 2000, "RoW": 500}, hy_rating),
        ("Immobilien Schweiz", 50_000, "real_estate", _product(), {"CHF": 10000}, None),
        ("Liquiditaet CHF", 100_000, "liquidity", _product(), {"CHF": 10000}, None),
    ]
    return [hypo.position_from_product(name, name, chf * CHF, bucket, prod, exp, rating)
            for name, chf, bucket, prod, exp, rating in rows]


# --- unabhaengiges Orakel ---------------------------------------------------

ORACLE_DEPOT = {  # Name: (CHF, Klasse, {Waehrung: Anteil %}, Duration, Spread bp, Beta)
    "Aktien Schweiz": (200_000, "eq", {"CHF": 100}, None, None, Fraction(1)),
    "Aktien Global": (300_000, "eq", {"USD": 65, "EUR": 13, "JPY": 6, "GBP": 4, "CHF": 3, "RoW": 9}, None, None, Fraction(1)),
    "Tech": (50_000, "eq", {"USD": 100}, None, None, Fraction(140, 100)),
    "IG": (250_000, "bd", {"CHF": 100}, Fraction(6), 50, None),
    "HY": (50_000, "bd", {"USD": 75, "EUR": 20, "RoW": 5}, Fraction(4), 450, None),
    "Immo": (50_000, "re", {"CHF": 100}, None, None, None),
    "Cash": (100_000, "li", {"CHF": 100}, None, None, None),
}


def _oracle():
    value = sum(v[0] for v in ORACLE_DEPOT.values())
    fw = sum(Fraction(a) * sum(Fraction(p, 100) for c, p in e.items() if c != "CHF") for a, _k, e, *_ in ORACLE_DEPOT.values())
    eur = sum(Fraction(a) * Fraction(e.get("EUR", 0), 100) for a, _k, e, *_ in ORACLE_DEPOT.values())
    usd = sum(Fraction(a) * Fraction(e.get("USD", 0), 100) for a, _k, e, *_ in ORACLE_DEPOT.values())
    losses = {
        "H1": -Fraction(15, 100) * fw, "H2": -Fraction(15, 100) * eur, "H3": -Fraction(15, 100) * usd,
        "H4": -sum(a * d * Fraction(2, 100) for a, k, _e, d, _s, _b in ORACLE_DEPOT.values() if k == "bd"),
        "H5": -sum(a * Fraction(30, 100) * b for a, k, _e, _d, _s, b in ORACLE_DEPOT.values() if k == "eq"),
        "H6": -sum(a * d * Fraction(s, 10000) for a, k, _e, d, s, _b in ORACLE_DEPOT.values() if k == "bd"),
    }
    return value, fw, eur, usd, losses


def test_oracle_matches_specification_numbers():
    value, fw, eur, usd, losses = _oracle()
    assert (value, fw, eur, usd) == (1_000_000, 391_000, 49_000, 282_500)
    assert {k: v for k, v in losses.items()} == {
        "H1": -58_650, "H2": -7_350, "H3": -42_375, "H4": -34_000, "H5": -171_000, "H6": -16_500}


def test_factor_stress_equals_oracle_in_rappen_and_bp():
    value, _fw, _eur, _usd, losses = _oracle()
    res = hypo.compute_factor_stress(_depot(), reference_currency="CHF")
    for sid, loss in losses.items():
        cell = res["scenarios"][sid]
        assert cell["status"] == "berechnet", (sid, cell)
        assert cell["loss_rappen"] == round(loss * CHF), sid
        # eine Rundung je Zahl, half-even (rounding policy ares-rounding/1, int(round(x)))
        assert cell["loss_bps"] == round(loss / value * 10000), sid
    assert res["scenarios"]["H1"]["loss_bps"] == -586  # -586.5 half-even
    assert res["scenarios"]["H2"]["loss_bps"] == -74  # -73.5 half-even
    assert res["scenarios"]["H3"]["loss_bps"] == -424
    assert res["scenarios"]["H5"]["loss_bps"] == -1710
    assert res["scenarios"]["H1"]["betrag_text"] == "CHF -58'650"
    assert res["scenarios"]["H1"]["prozent_text"] == "-5.9 %"


def test_h5_beta_one_for_a_broad_fund():
    res = hypo.compute_factor_stress(_depot(tech_type="ETF"), reference_currency="CHF")
    assert res["scenarios"]["H5"]["loss_rappen"] == -165_000 * CHF
    assert res["scenarios"]["H5"]["loss_bps"] == -1650


def test_titelstress_raises_the_loss_by_the_beta_difference():
    """Pruefer-Fall: der Einzeltitel kostet 0.30 * Anteil * (beta - 1) * V mehr."""
    base = hypo.compute_factor_stress(_depot(tech_type="ETF"), reference_currency="CHF")
    single = hypo.compute_factor_stress(_depot(), reference_currency="CHF")
    diff = single["scenarios"]["H5"]["loss_rappen"] - base["scenarios"]["H5"]["loss_rappen"]
    assert diff == -int(Fraction(30, 100) * 50_000 * Fraction(40, 100) * CHF)


def test_coverage_shares():
    res = hypo.compute_factor_stress(_depot(), reference_currency="CHF")
    cov = res["coverage"]
    assert cov["duration_coverage_bps"] == 10000 and cov["duration_missing_bps"] == 0
    assert cov["beta_origin_bps"] == {"produktdaten": 0, "sektor_proxy": 909, "ohne_branchendaten": 0,
                                      "fonds": 9091, "ohne_produktdaten": 0}
    # Mittleres Beta (500'000 * 1 + 50'000 * 1.4) / 550'000 = 1.036363...
    assert cov["equity_beta_x10000"] == round(Fraction(570_000, 550_000) * 10000)
    assert cov["currency_unassigned_bps"] == 0


def test_unassigned_currency_counts_as_foreign():
    """Mutation 1: nicht zugeordnete Waehrung zaehlt als Fremdwaehrung (strenge Annahme)."""
    res = hypo.compute_factor_stress(_depot(global_exp={}), reference_currency="CHF")
    # Aktien Global 300'000 ganz «nicht zugeordnet» -> in H1, H2 und H3 betroffen.
    assert res["scenarios"]["H1"]["loss_rappen"] == -int(Fraction(15, 100) * (300_000 + 50_000 + 50_000) * CHF)
    assert res["scenarios"]["H2"]["loss_rappen"] == -int(Fraction(15, 100) * (300_000 + 10_000) * CHF)
    assert res["coverage"]["currency_unassigned_bps"] == 3000


def test_duration_zero_is_valid_and_null_is_missing():
    """Mutation 2: Duration 0 (Geldmarkt, Floater) ist gueltig, NULL fehlt."""
    zero = hypo.compute_factor_stress(_depot(hy_duration=0), reference_currency="CHF")
    assert zero["scenarios"]["H4"]["loss_rappen"] == -30_000 * CHF  # nur IG 250'000 * 6 * 2 %
    assert zero["coverage"]["duration_coverage_bps"] == 10000
    missing = hypo.compute_factor_stress(_depot(hy_duration=None), reference_currency="CHF")
    for sid in ("H4", "H6"):
        cell = missing["scenarios"][sid]
        # Mutation 5: keine Teilzahl bei fehlender Duration
        assert cell["status"] == "nicht_ausgewiesen" and cell["loss_rappen"] is None
        assert cell["reason_code"] == "STRESS_RATE_DURATION_MISSING"
        assert cell["positionen"] == ["Obligationen High Yield"]
    assert missing["coverage"]["duration_coverage_bps"] == 8333 and missing["coverage"]["duration_missing_bps"] == 1667


def test_released_duration_proxy_is_used_and_disclosed():
    catalog = dict(hypo.HYPOTHETICAL_STRESS_CATALOG, duration_proxy_released=True)
    res = hypo.compute_factor_stress(_depot(hy_duration=None), reference_currency="CHF", catalog=catalog)
    # Proxy High Yield 4.5 Jahre: 250'000*6*2 % + 50'000*4.5*2 % = 34'500
    assert res["scenarios"]["H4"]["loss_rappen"] == -34_500 * CHF
    assert res["coverage"]["duration_proxy_bps"] == 1667
    lines = hypo.coverage_lines(res)
    assert any("16.7 %" in line and "Annahme je Anlagekategorie" in line for line in lines)


def test_unrated_bond_uses_the_strict_spread():
    """Mutation 3: ohne Rating 650 bp (nicht 0)."""
    res = hypo.compute_factor_stress(_depot(hy_rating=None), reference_currency="CHF")
    expected = 250_000 * 6 * Fraction(50, 10000) + 50_000 * 4 * Fraction(650, 10000)
    assert res["scenarios"]["H6"]["loss_rappen"] == -int(expected * CHF)
    assert res["coverage"]["rating_missing_bps"] == 1667


def test_eur_mandate_marks_chf_scenarios_not_applicable():
    res = hypo.compute_factor_stress(_depot(), reference_currency="EUR")
    for sid in ("H1", "H2", "H3"):
        assert res["scenarios"][sid]["reason_code"] == "STRESS_HYPO_REFERENCE_CURRENCY_UNSUPPORTED"
        assert res["scenarios"][sid]["loss_rappen"] is None
    assert res["scenarios"]["H4"]["loss_rappen"] == -34_000 * CHF


@pytest.mark.parametrize("product,expected,origin", [
    (dict(equity_beta_x100=90, product_type="Einzeltitel"), Fraction(1), "produktdaten"),  # Boden 1.00
    (dict(equity_beta_x100=130, product_type="Einzeltitel"), Fraction(13, 10), "produktdaten"),
    (dict(equity_beta_x100=80, product_type="ETF"), Fraction(8, 10), "produktdaten"),
    (dict(product_type="Einzeltitel", sector_exposure_json='{"Utilities": 10000}'), Fraction(12, 10), "sektor_proxy"),
    (dict(product_type="Einzeltitel", sector_exposure_json='{"Financials": 10000}'), Fraction(13, 10), "sektor_proxy"),
    (dict(product_type="ETF", sub_asset_class="Thema Tabak", sector_exposure_json='{"Consumer Staples": 10000}'),
     Fraction(75, 100), "sektor_proxy"),
    # H-332 (N-P2-6): ohne Sektordaten streng 1.20 + 0.20 -- kein Branchenwert.
    (dict(product_type="Einzeltitel"), Fraction(14, 10), "ohne_branchendaten"),
    (dict(product_type="ETF", sub_asset_class="Thema Ohne Proxy"), Fraction(12, 10), "ohne_branchendaten"),
    (dict(product_type="ETF"), Fraction(1), "fonds"),
])
def test_equity_beta_ranking(product, expected, origin):
    assert hypo.equity_beta(_product(**product)) == (expected, origin)


def test_equity_without_product_data_uses_the_strict_single_stock_beta():
    """Pruefer-Fall Depot B (H-306/H-310b): Fremdaktie 60 % ohne Produktdaten."""
    pos = [hypo.position_without_product("ext:1", "Familienholding AG", 1_200_000 * CHF, "equities", {"CHF": 10000}),
           hypo.position_from_product("f", "Aktien Global", 800_000 * CHF, "equities", _product(), {"CHF": 10000}, None)]
    res = hypo.compute_factor_stress(pos, reference_currency="CHF")
    beta = Fraction(14, 10)
    assert res["scenarios"]["H5"]["loss_rappen"] == -int((Fraction(30, 100) * (1_200_000 * beta + 800_000)) * CHF)
    # um 0.30 * 0.60 * (beta - 1) * V groesser als mit Beta 1
    assert res["scenarios"]["H5"]["loss_rappen"] - (-600_000 * CHF) == -int(
        Fraction(30, 100) * Fraction(60, 100) * (beta - 1) * 2_000_000 * CHF)
    assert res["coverage"]["beta_origin_bps"]["ohne_produktdaten"] == 6000


def test_block_withholds_ist_when_not_valued_and_names_the_reason():
    block = hypo.factor_stress_block(None, _depot(), reference_currency="CHF",
                                     ist_reason="STRESS_EXPOSURE_NOT_VALUED")
    assert block["ist"] is None and block["ist_reason_code"] == "STRESS_EXPOSURE_NOT_VALUED"
    assert all(row["ist"]["loss_rappen"] is None for row in block["zeilen"])
    assert block["soll"]["scenarios"]["H1"]["loss_rappen"] == -58_650 * CHF
    assert block["fusstext"] == "Vorlagewerte – noch nicht freigegeben"
    assert block["katalog_version"] == "2026-12.w4-1.v1" and len(block["katalog_hash"]) == 64
    assert [row["id"] for row in block["zeilen"]] == ["H1", "H2", "H3", "H4", "H5", "H6"]  # kein H7
    notes = {n["titel"]: n["punkte"] for n in block["hinweise"]}
    assert any("Heutiges Depot" in p and "nicht vollständig bewertet" in p for p in notes["Abdeckung"])


def test_empty_side_gets_its_own_reason():
    """Ohne Positionen: IST «nicht bewertet», SOLL «kein Vorschlag» -- nie der Grund der anderen Seite."""
    block = hypo.factor_stress_block([], [], reference_currency="CHF")
    assert block["ist_reason_code"] == "STRESS_EXPOSURE_NOT_VALUED"
    assert block["soll_reason_code"] == "STRESS_SOLL_NOT_AVAILABLE"
    assert {row["soll"]["reason_code"] for row in block["zeilen"]} == {"STRESS_SOLL_NOT_AVAILABLE"}


def _beta_line(*products):
    rows = [hypo.position_from_product(f"T{i}", f"Titel {i}", amount * CHF, "equities", prod, {"CHF": 10000}, None)
            for i, (amount, prod) in enumerate(products)]
    cov = hypo.compute_factor_stress(rows, reference_currency="CHF")["coverage"]
    return hypo.beta_origin_parts(cov)


def test_beta_stand_names_the_oldest_date():
    """H-332 / Mutante MD: zwei Stichtage -> «ältester Stand» nennt den älteren."""
    line = _beta_line(
        (100_000, _product(product_type="Einzeltitel", equity_beta_x100=120, beta_source="Factsheet",
                           beta_as_of="2026-11-30")),
        (100_000, _product(product_type="Einzeltitel", equity_beta_x100=110, beta_source="Factsheet",
                           beta_as_of="2025-06-30")))
    assert "aus Produktdaten (Factsheet, ältester Stand 30.06.2025), nicht nachgemessen" in line, line
    assert "30.11.2026" not in line


def test_beta_stand_without_any_date_and_partly():
    none = _beta_line((100_000, _product(product_type="Einzeltitel", equity_beta_x100=120, beta_source="Factsheet")))
    assert "(Factsheet, ohne Stichtag)" in none, none
    partly = _beta_line(
        (100_000, _product(product_type="Einzeltitel", equity_beta_x100=120, beta_source="Factsheet")),
        (100_000, _product(product_type="Einzeltitel", equity_beta_x100=110, beta_source="Factsheet",
                           beta_as_of="2026-11-30")))
    assert "(Factsheet, ältester Stand 30.11.2026, teils ohne Stichtag)" in partly, partly
    assert "Stichtag nicht erfasst" not in none + partly


def test_single_title_without_sector_is_named_as_such():
    """N-P2-6: ein Einzeltitel ohne Branchendaten heisst so -- nie «Branchenwerte»."""
    line = _beta_line((100_000, _product(product_type="Einzeltitel")))
    assert line == "1.40; 100.0 % ohne Branchendaten mit strenger Annahme", line
    assert "Branchenwert" not in line



@pytest.mark.parametrize("bps,text", [
    (10000, "100.0 %"), (9996, "> 99.9 %"), (9995, "> 99.9 %"), (9994, "99.9 %"),
    (0, "0.0 %"), (1, "< 0.1 %"), (4, "< 0.1 %"), (5, "0.1 %"),
])
def test_share_texts_never_claim_complete_or_nothing_at_the_edges(bps, text):
    """H-332 (Grenzaussagen, Lehre aus H-333): «100.0 %»/«0.0 %» nur, wenn genau."""
    assert hypo._fs_pct(bps) == text


def test_duration_coverage_line_at_the_edge():
    """Eine Obligation von 10'000 ohne Duration: nie «für 100.0 % erfasst»."""
    big = hypo.position_from_product("A", "A", 9_996 * CHF, "bonds", _product(duration_years_x10=50), {"CHF": 10000}, "AA")
    small = hypo.position_from_product("B", "B", 4 * CHF, "bonds", _product(), {"CHF": 10000}, "AA")
    res = hypo.compute_factor_stress([big, small], reference_currency="CHF")
    lines = hypo.coverage_lines(res)
    assert any("für > 99.9 % erfasst" in line and "für < 0.1 % nicht erfasst" in line for line in lines), lines
    assert not any("100.0 %" in line for line in lines), lines


@pytest.mark.parametrize("bps,expected", [
    (None, None), (0, None), (10000, None),
    (6000, "für 60.0 % der Obligationen erfasst"), (9999, "für > 99.9 % der Obligationen erfasst"),
])
def test_app_duration_coverage_hint(bps, expected):
    """H-322 P2-11: die App nennt die Abdeckung der Duration bei Teilabdeckung."""
    from pathlib import Path

    assert hypo.duration_coverage_text(bps) == expected
    app = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    line = next(x for x in app.splitlines() if "'dc-fc-duration'" in x)
    assert "fc.duration_coverage_text" in line


def test_tiny_shares_stay_visible_and_partial_never_reads_as_all():
    assert hypo._fs_share_bps(1, 10_000_000) == 1  # 0.001 bp -> nicht verschwiegen
    assert hypo._fs_share_bps(9_999_999, 10_000_000) == 9999  # nie «alle»
    assert hypo._fs_share_bps(0, 10) == 0 and hypo._fs_share_bps(10, 10) == 10000
    assert hypo._fs_share_bps(1, 3) == 3333
    unrated = hypo.position_from_product("B", "B", 1 * CHF, "bonds", _product(duration_years_x10=50), {"CHF": 10000}, None)
    rated = hypo.position_from_product("A", "A", 99_999 * CHF, "bonds", _product(duration_years_x10=50), {"CHF": 10000}, "AA")
    res = hypo.compute_factor_stress([rated, unrated], reference_currency="CHF")
    assert res["coverage"]["rating_missing_bps"] == 1
    assert any("Für < 0.1 % der Obligationen ist kein Rating erfasst" in line for line in hypo.coverage_lines(res))


def test_coverage_shares_come_from_amounts_and_never_contradict():
    """H-342 N-P1-2 (Pruefer A1174c): 1'000 Rp neben 99'999'000 Rp. Abdeckung von
    Duration und Beta aus den Betraegen -- nie «100.0 % erfasst» neben «Keine
    Duration erfasst für …», nie ein Produktdaten-Anteil > 0, der verschwindet;
    der App-Hinweis erscheint auch dann."""
    rows = [
        dict(key="b1", label="Obli gross", bucket="bonds", amount_rappen=99_999_000, currency_exposure={"CHF": 10000},
             duration_years_x10=50, rating="AA"),
        dict(key="b2", label="Obli winzig ohne Duration", bucket="bonds", amount_rappen=1_000,
             currency_exposure={"CHF": 10000}, duration_years_x10=None, rating="AA"),
        dict(key="e1", label="Aktie gross", bucket="equities", amount_rappen=99_999_000,
             currency_exposure={"CHF": 10000}, beta=Fraction(1), beta_origin=hypo.BETA_ORIGIN_FUND),
        dict(key="e2", label="Aktie winzig mit Beta", bucket="equities", amount_rappen=1_000,
             currency_exposure={"CHF": 10000}, beta=Fraction(13, 10), beta_origin=hypo.BETA_ORIGIN_PRODUCT,
             beta_source="Factsheet", beta_as_of="2026-11-30"),
    ]
    res = hypo.compute_factor_stress(rows, reference_currency="CHF")
    cov = res["coverage"]
    assert (cov["duration_coverage_bps"], cov["duration_missing_bps"]) == (9999, 1)
    assert cov["beta_origin_bps"][hypo.BETA_ORIGIN_PRODUCT] == 1 and cov["beta_origin_bps"][hypo.BETA_ORIGIN_FUND] == 9999
    lines = hypo.coverage_lines(res)
    assert lines[0] == "Duration der Obligationen für > 99.9 % erfasst, für < 0.1 % nicht erfasst."
    assert "Keine Duration erfasst für Obli winzig ohne Duration." in lines
    assert not any("100.0 %" in line for line in lines)
    beta = hypo.beta_origin_parts(cov)
    assert "< 0.1 % aus Produktdaten (Factsheet" in beta and "> 99.9 % breite Fonds" in beta
    assert hypo.duration_coverage_text(cov["duration_coverage_bps"]) == "für > 99.9 % der Obligationen erfasst"


def test_largest_remainder_visible_keeps_every_positive_share():
    from core.bucket_apportionment import largest_remainder, largest_remainder_visible

    keys = ("a", "b", "c")
    assert largest_remainder(10000, {"a": 99_999_000, "b": 1_000}, keys) == {"a": 10000, "b": 0, "c": 0}
    assert largest_remainder_visible(10000, {"a": 99_999_000, "b": 1_000}, keys) == {"a": 9999, "b": 1, "c": 0}
    out = largest_remainder_visible(10000, {"a": 10**12, "b": 1, "c": 1}, keys)
    assert out == {"a": 9998, "b": 1, "c": 1} and sum(out.values()) == 10000
    # ohne Grenzfall gleich wie largest_remainder (Rechnung und Goldens unveraendert)
    for weights in ({"a": 1, "b": 1, "c": 1}, {"a": 3, "b": 2}, {"a": 7}):
        assert largest_remainder_visible(10000, weights, keys) == largest_remainder(10000, weights, keys)
    assert largest_remainder_visible(1, {"a": 1, "b": 1}, keys) == largest_remainder(1, {"a": 1, "b": 1}, keys)
