"""H-306 Audit Depotcheck (Rechnung): unabhaengiges Orakel fuer die Depots A/B/C.

Audit: docs/ares-rebranding/handoffs-pending/H-306-audit-depotcheck.md
(Befunde AUD-DC-01/-03/-05/-09/-10/-15). Die Orakelwerte sind hier OHNE
Produktcode gerechnet (Summen, Anteile, FX mit den Testkursen); der Produktcode
liefert nur Seed und Ergebnis. Mandat: Foundation-Beispielfall (CHF), FX-Testkurse
USD 0.88 / EUR 0.94 -- synthetische Testvektoren, keine Fachwerte.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_portfolio_generate_after_saa_recalc import (  # noqa: E402,F401
    _seed_foundation,
    session_factory,
)

NOW = "2026-12-22T10:00:00.000Z"
FX = {"USD": 0.88, "EUR": 0.94}
#: zb32 (Zeitbombe 02.01.2027): fester Stichtag statt Importtag. Die Handfall-Pins
#: dieses Moduls und der Module, die die Uhr von hier beziehen (Umschlag
#: 183_788_412, Reserve 5_420_287 = 264 bps x S 205_313_896, «CHF 54'203»,
#: Immobilien «9.0 %»), sind Werte des Foundation-SOLL an diesem Stichtag
#: (gemessen 22.-31.12.2026 identisch). Der Foundation-Fall hat feste Zieldaten
#: (2028-09-30, 2033-01-01, 2035-12-31 ...); an einem anderen Stichtag ist es
#: eine andere SAA (02.01.2027: 263 bps x 205_559_009 = 5_406_202, Umschlag
#: 183_488_269) -- korrekte Stichtagsabhaengigkeit, die generischen Orakel der
#: Tests halten dort ebenso (Beleg im PR). Werte unveraendert.
TODAY = date(2026, 12, 22).isoformat()

from tests.import_day_clock import fixed_import_clock  # noqa: E402

_fixed_import_clock = fixed_import_clock(TODAY)  # KN6: Wanduhr am festen Stichtag (zb32)


# ------------------------------------------------------------------ Seed
def _isin(prefix: str) -> str:
    """ISO 6166 Pruefziffer (eigene Implementierung, nicht aus dem Produktcode)."""
    digits = "".join(str(int(c, 36)) for c in prefix)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 == 0 else 1)
        total += n // 10 + n % 10
    return prefix + str((10 - total % 10) % 10)


def _ext(label, asset_class, ccy, value_units, isin_prefix=None):
    item = {"label": label, "asset_class": asset_class, "currency": ccy,
            "market_value_rappen": value_units * 100, "valuation_date": TODAY}
    if isin_prefix:
        item["isin"] = _isin(isin_prefix)
    return item


# Depot A (Audit): 10 Empfehlungsprodukte Stueck x Kurs CHF 100, 15 Fremdtitel.
HOLD_A = {
    "Aktien Schweiz": 3_000_000, "Aktien Global": 2_500_000, "Aktien Europa": 1_000_000,
    "Aktien Schwellenlaender": 500_000, "Obligationen CHF IG": 2_000_000,
    "Obligationen Global Hedged": 1_000_000, "Immobilien Schweiz": 1_200_000,
    "Immobilien Global": 300_000, "Gold / Rohstoffe": 400_000, "Geldmarktfonds": 300_000,
}  # units_milli; Kurs immer 10'000 Rappen
EXT_A = [
    _ext("Nahrungsmittel AG Namenaktie", "Aktien", "CHF", 150_000, "CH000000001"),
    _ext("Pharma AG Genussschein", "Aktien", "CHF", 120_000, "CH000000002"),
    _ext("Software Inc Common", "Aktien", "USD", 100_000, "US000000003"),
    _ext("Halbleiter Corp Common", "Aktien", "USD", 50_000, "US000000004"),
    _ext("Autobau SE Stammaktie", "Aktien", "EUR", 40_000, "DE000000005"),
    _ext("Eidgenossenschaft 1.0% 2032", "Obligationen", "CHF", 80_000, "CH000000006"),
    _ext("Unternehmensanleihe 3.5% 2030", "Obligationen", "EUR", 60_000, "XS000000007"),
    _ext("US-Staatsanleihe 4.0% 2034", "Obligationen", "USD", 70_000, "US000000008"),
    _ext("Barrier Reverse Convertible 8% auf drei Aktien", "Alternative Anlagen", "CHF", 50_000, "CH000000009"),
    _ext("Kontokorrent CHF", "Liquidität", "CHF", 40_000),
    _ext("Kontokorrent USD", "Liquidität", "USD", 20_000),
    _ext("Mischfonds extern Obligationen CHF", "Obligationen", "CHF", 30_000, "CH000000010"),
    _ext("Regionalbank AG Namenaktie", "Aktien", "CHF", 25_000, "CH000000011"),
    _ext("Immobilienfonds Schweiz extern", "Immobilien", "CHF", 30_000, "CH000000012"),
    _ext("Festgeld EUR 3 Monate", "Liquidität", "EUR", 10_000),
]
# Depot B (Audit): 60 % in einer Einzelaktie.
HOLD_B = {"Aktien Global": 2_000_000, "Obligationen CHF IG": 3_000_000,
          "Immobilien Schweiz": 1_500_000, "Geldmarktfonds": 1_500_000}
EXT_B = [_ext("Familienholding AG Namenaktie", "Aktien", "CHF", 1_200_000, "CH000000099")]


def _request():
    return SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))


def _foundation(s):
    from models.users import User
    from tests.fx_test_support import seed_attested_fx

    mandate = _seed_foundation(s)
    seed_attested_fx(s, FX)
    return mandate, s.query(User).filter(User.id == "advisor-1").one()


def _run_positions(s, mandate):
    from models.review import Product, RecommendationPosition
    from services.depot_check import _select_latest_run

    run = _select_latest_run(s, mandate)
    out = {}
    for pos in s.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all():
        prod = s.query(Product).filter(Product.id == pos.product_id).one()
        out[prod.sub_asset_class] = (run, pos, prod)
    return out


def _add_holdings(s, mandate, holdings):
    from models.review import PriceHistory, RecommendationHolding

    rp = _run_positions(s, mandate)
    for sub, units in holdings.items():
        run, pos, prod = rp[sub]
        s.add(RecommendationHolding(
            id=f"h-{pos.id}", run_id=run.id, recommendation_position_id=pos.id, product_id=prod.id,
            as_of_date=TODAY, units_milli=units, source="manual", created_at=NOW, updated_at=NOW))
        s.add(PriceHistory(
            id=f"px-{pos.id}", product_id=prod.id, price_date=TODAY, price_rappen=10_000,
            currency=prod.currency, source="test", fetched_at=NOW))
    s.commit()
    return rp


def _put_external(s, mandate, advisor, items):
    from models.wealth import WealthPosition
    from routers.allocation import put_external_holdings
    from schemas.allocation import ExternalHoldingsUpdate

    wp = s.query(WealthPosition).filter(
        WealthPosition.client_id == mandate.client_id, WealthPosition.position_type == "Depot").one()
    return put_external_holdings(mandate.id, wp.id, ExternalHoldingsUpdate(items=items), db=s, current_user=advisor)


def _seed(s, hold, ext):
    m, adv = _foundation(s)
    _add_holdings(s, m, hold)
    _put_external(s, m, adv, ext)
    return m, adv


def _live(s, m, adv, analysis_id=None):
    from routers.allocation import get_depot_check

    return get_depot_check(m.id, analysis_snapshot_id=analysis_id, db=s, current_user=adv)


def _snapshot_and_analysis(s, m, adv):
    from routers.allocation import create_depot_check_analysis, create_depot_snapshot

    snap = create_depot_snapshot(m.id, _request(), db=s, current_user=adv)
    ana = create_depot_check_analysis(m.id, snap["snapshot"]["snapshot_id"], _request(), db=s, current_user=adv)
    return snap, ana


# ------------------------------------------------------------------ Orakel
def _chf_rappen(item) -> int:
    rate = 1.0 if item["currency"] == "CHF" else FX[item["currency"]]
    return round(item["market_value_rappen"] * rate)


def _held_rappen(units_milli: int) -> int:
    return units_milli * 10_000 // 1000  # Stueck x Kurs CHF 100


def _bps(part: int, total: int) -> int:
    return int(round(part / total * 10000))


#: Waehrung der Musterprodukte (eigene Zuordnung: CHF-abgesicherte Fonds = CHF,
#: Gold = USD, CHF-Anlagen = CHF).
_PRODUCT_CCY = {sub: ("USD" if sub == "Gold / Rohstoffe" else "CHF") for sub in HOLD_A}


def _oracle_currency(hold, ext) -> dict[str, int]:
    amounts: dict[str, int] = {}
    for sub, units in hold.items():
        amounts[_PRODUCT_CCY[sub]] = amounts.get(_PRODUCT_CCY[sub], 0) + _held_rappen(units)
    for item in ext:
        amounts[item["currency"]] = amounts.get(item["currency"], 0) + _chf_rappen(item)
    return amounts


# ------------------------------------------------------------------ AUD-DC-01
def test_aud_dc_01_depot_a_exposures_cover_the_whole_depot(session_factory):
    """Waehrung: jeder Fremdtitel mit seiner Handelswaehrung; Land/Sektor ohne
    Daten als «nicht zugeordnet» -- nichts wird hochgerechnet."""
    ccy = _oracle_currency(HOLD_A, EXT_A)
    total = sum(ccy.values())
    assert total == 205_960_000  # CHF 2'059'600.00
    assert ccy == {"CHF": 170_500_000, "USD": 25_120_000, "EUR": 10_340_000}
    ext_total = sum(_chf_rappen(i) for i in EXT_A)
    sector_known_ext = sum(_chf_rappen(i) for i in EXT_A if i["asset_class"] in ("Liquidität", "Immobilien"))
    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        live = _live(s, m, adv)
    assert live["total_advisory_wealth_rappen"] == total
    assert live["currency_exposure_bps"] == {k: _bps(v, total) for k, v in ccy.items()}  # USD 1220, EUR 502
    assert live["currency_exposure_coverage_bps"] == 10000
    src = live["currency_exposure_source_bps"]
    assert src["fremdtitel_handelswaehrung"] == _bps(ext_total, total) == 4077
    assert abs(sum(src.values()) - 10000) <= 1
    # Land: kein Fremdtitel hat Laenderdaten -> 40.77 % «nicht zugeordnet».
    assert live["country_exposure_bps"]["nicht zugeordnet"] == _bps(ext_total, total)
    assert live["country_exposure_coverage_bps"] == 10000 - _bps(ext_total, total)
    assert abs(sum(live["country_exposure_bps"].values()) - 10000) <= 15  # Rundung je Land
    # Sektor: Konten = Cash, Immobilienfonds = Real Estate, Rest offen.
    assert live["sector_exposure_bps"]["nicht zugeordnet"] == _bps(ext_total - sector_known_ext, total)
    # SOLL aus der Empfehlung (alle Musterprodukte mit Daten): vollstaendig.
    assert "nicht zugeordnet" not in live["soll_currency_exposure_bps"]
    assert abs(sum(live["soll_currency_exposure_bps"].values()) - 10000) <= 1
    # Drift = IST - SOLL je zugeordnetem Schluessel, «nicht zugeordnet» ist keine Drift.
    for dim in ("country", "sector", "currency"):
        drift = live[f"{dim}_exposure_drift_bps"]
        assert "nicht zugeordnet" not in drift
        for key, value in drift.items():
            ist = live[f"{dim}_exposure_bps"].get(key, 0)
            soll = live[f"soll_{dim}_exposure_bps"].get(key, 0)
            assert value == ist - soll, (dim, key)
    # Belegt ist bei 40.8 % unbekanntem Land kein Laender-Unterhang.
    assert not [w for w in live["warnings"] if w.startswith("Land-Drift Unterhang")], live["warnings"]
    assert any(w.startswith("Ohne Zuordnung (Anteil am Depot): Länder 40.8 %") for w in live["warnings"])


def test_aud_dc_01b_pure_chf_account_is_100_percent_chf_without_underweight(session_factory):
    with session_factory() as s:
        m, adv = _foundation(s)
        _put_external(s, m, adv, [_ext("Rappenposten", "Liquidität", "CHF", 0) | {"market_value_rappen": 1}])
        live = _live(s, m, adv)
    assert live["total_advisory_wealth_rappen"] == 1
    assert live["currency_exposure_bps"] == {"CHF": 10000}
    assert live["sector_exposure_bps"] == {"Cash & Equivalents": 10000}
    assert live["country_exposure_bps"] == {"nicht zugeordnet": 10000}
    assert live["country_exposure_coverage_bps"] == 0
    assert live["concentration_hhi"]["country"] == 0
    assert not [w for w in live["warnings"] if "Unterhang" in w], live["warnings"]


def test_aud_dc_01c_reporting_currency_section_matches_the_oracle(session_factory):
    from routers.allocation import get_advisory_report

    ccy = _oracle_currency(HOLD_A, EXT_A)
    total = sum(ccy.values())
    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        rep = get_advisory_report(m.id, db=s, current_user=adv)
    items = {i["label"]: i["ist_bps"] for i in rep["risikowaehrungen"]["items"]}
    assert items["USD"] == _bps(ccy["USD"], total) == 1220
    assert items["EUR"] == _bps(ccy["EUR"], total) == 502
    assert items["CHF"] == _bps(ccy["CHF"], total) == 8278
    # Branchen: Aktienquote inkl. Fremdaktien; deren Sektor ist unbekannt.
    equity_products = sum(_held_rappen(HOLD_A[s]) for s in HOLD_A if s.startswith("Aktien"))
    equity_ext = sum(_chf_rappen(i) for i in EXT_A if i["asset_class"] == "Aktien")
    assert (equity_products, equity_ext) == (70_000_000, 46_460_000)
    branchen = rep["branchen"]
    assert branchen["anteil_aktien_bps"] == _bps(equity_products + equity_ext, total) == 5654
    open_row = next(i for i in branchen["items"] if i["label"] == "nicht zugeordnet")
    assert open_row["ist_bps"] == _bps(equity_ext, equity_products + equity_ext) == 3989
    assert open_row["soll_bps"] == 0
    assert abs(sum(i["ist_bps"] for i in branchen["items"]) - 10000) <= 15


# ------------------------------------------------------------------ AUD-DC-03
def test_aud_dc_03_wealth_basis_one_definition_per_label(session_factory):
    """Beratungsvermoegen = Strategiebasis (Vermoegenspositionen «Beratungsvermögen»),
    investierbar = Basis der Zielbetraege (Zielquote x Basis = Zielbetrag),
    Depotwert = bewerteter Bestand."""
    from models.allocation import TargetAllocation
    from models.wealth import WealthPosition

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        live = _live(s, m, adv)
        advisory = sum(int(w.current_value_rappen or 0) for w in s.query(WealthPosition).filter(
            WealthPosition.client_id == m.client_id, WealthPosition.assignment == "Beratungsvermögen",
            WealthPosition.deleted_at.is_(None)).all())
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == m.id,
                                              TargetAllocation.is_current == 1).one()
        rows = [(pos.target_weight_bps, pos.target_amount_rappen) for _r, pos, _p in _run_positions(s, m).values()]
    basis = live["vermoegensbasis"]
    assert basis["beratungsvermoegen_rappen"] == advisory == 270_000_000  # Depot 2.25 Mio + Konto 0.45 Mio
    assert basis["liquiditaetsreserve_rappen"] == int(ta.external_reserve_at_generation_rappen)
    investable = advisory - basis["liquiditaetsreserve_rappen"]
    assert basis["investierbares_vermoegen_rappen"] == investable
    assert basis["zielbetraege_summe_rappen"] == sum(t for _w, t in rows)
    assert abs(basis["zielbetraege_summe_rappen"] - investable) <= len(rows)  # Rundung je Zeile
    for weight, amount in rows:  # Zielquote x Basis = Zielbetrag (auf den Rappen, Quote in bps gerundet)
        assert abs(weight * investable / 10000 - amount) <= investable / 20000 + 1, (weight, amount)
    assert basis["depotwert_ist_rappen"] == live["total_advisory_wealth_rappen"] == 205_960_000
    assert live["ist_bewertung_status"] == "vollstaendig"


def test_aud_dc_03_depot_value_is_none_when_not_fully_valued(session_factory):
    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": 1_000_000})
        _put_external(s, m, adv, [{"label": "Titel ohne Wert", "asset_class": "Aktien", "currency": "CHF"}])
        live = _live(s, m, adv)
    basis = live["vermoegensbasis"]
    assert basis["depotwert_ist_rappen"] is None
    assert basis["beratungsvermoegen_rappen"] == 270_000_000  # Strategiebasis bleibt belegt


# ------------------------------------------------------------------ AUD-DC-09
def test_aud_dc_09_depot_c_not_fully_valued_has_no_percentages(session_factory):
    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": 1_000_000})
        _put_external(s, m, adv, [
            _ext("Britische Aktie plc", "Aktien", "GBP", 50_000, "GB000000001"),
            {"label": "Titel ohne Wert", "asset_class": "Aktien", "currency": "CHF"},
        ])
        live = _live(s, m, adv)
    assert live["fremdbestand_nicht_bewertbar"] == 2
    assert live["ist_bewertung_status"] == "unvollstaendig"
    assert live["total_advisory_wealth_rappen"] is None
    assert live["bewerteter_teilbestand_rappen"] == _held_rappen(1_000_000) == 10_000_000
    assert all(b["ist_bps"] is None and b["drift_bps"] is None for b in live["buckets"].values())
    assert live["buckets"]["equities"]["ist_rappen"] == 10_000_000  # Betrag der bewerteten Titel bleibt
    assert set(live["concentration_hhi"].values()) == {None}
    assert live["currency_exposure_bps"] == {} and live["country_exposure_drift_bps"] == {}
    assert all(p["weight_bps"] is None for p in live["top_positions"])
    assert set(live["liquidity_profile"].values()) == {None}
    assert not [w for w in live["warnings"] if "Herfindahl" in w or "Toleranzband" in w], live["warnings"]


def test_aud_dc_09_positive_control_fully_valued_depot_keeps_quotes(session_factory):
    with session_factory() as s:
        m, adv = _seed(s, HOLD_B, EXT_B)
        live = _live(s, m, adv)
    total = sum(_held_rappen(u) for u in HOLD_B.values()) + _chf_rappen(EXT_B[0])
    assert live["total_advisory_wealth_rappen"] == total == 200_000_000
    assert live["ist_bewertung_status"] == "vollstaendig"
    top = live["top_positions"][0]
    assert (top["product_name"], top["weight_bps"]) == ("Familienholding AG Namenaktie", 6000)


# ------------------------------------------------------------------ AUD-DC-10
def test_aud_dc_10_external_titles_have_unknown_ter(session_factory):
    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        live = _live(s, m, adv)
    ext = [p for p in live["top_positions"] if p.get("ausserhalb_empfehlung")]
    assert ext and all(p["ter_bps"] is None for p in ext)
    # Abdeckung der gewichteten TER = Anteil der Empfehlungstitel (Fremdtitel unbekannt).
    covered = sum(_held_rappen(u) for u in HOLD_A.values())
    assert live["fund_characteristics"]["covered_share_bps"] == _bps(covered, 205_960_000) == 5923


# ------------------------------------------------------------------ AUD-DC-15
_LIVE_LABEL = {"Aktien": "Aktien", "Obligationen": "Obligationen", "Immobilien": "Immobilien",
               "Alternative Anlagen": "Alternative", "Liquidität": "Liquiditaet"}
_PRODUCT_LIVE_LABEL = {
    "Aktien Schweiz": "Aktien", "Aktien Global": "Aktien", "Aktien Europa": "Aktien",
    "Aktien Schwellenlaender": "Aktien", "Obligationen CHF IG": "Obligationen",
    "Obligationen Global Hedged": "Obligationen", "Immobilien Schweiz": "Immobilien",
    "Immobilien Global": "Immobilien", "Gold / Rohstoffe": "Alternative", "Geldmarktfonds": "Liquiditaet",
}


def test_aud_dc_15_live_rebalancing_covers_the_whole_depot(session_factory):
    """Umschichtung im Berater-Payload: Basis = Depotwert IST (Empfehlungstitel +
    Fremdtitel), Fremdtitel SOLL 0 mit Aktion REVIEW, Kaeufe - Verkaeufe = 0."""
    from routers.review import get_current_recommendation_payload

    total = sum(_held_rappen(u) for u in HOLD_A.values()) + sum(_chf_rappen(i) for i in EXT_A)
    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        lr = get_current_recommendation_payload(m.id, db=s, current_user=adv)["live_rebalancing"]
    assert lr["live_total_value_rappen"] == total == 205_960_000
    assert lr["external_positions_count"] == len(EXT_A)
    assert lr["external_total_value_rappen"] == sum(_chf_rappen(i) for i in EXT_A) == 83_960_000
    assert lr["external_unvalued_count"] == 0
    rows = lr["position_drifts"]
    ext_rows = [r for r in rows if r.get("holding_origin") == "external_holding"]
    assert sorted(r["product_name"] for r in ext_rows) == sorted(i["label"] for i in EXT_A)
    for r in ext_rows:
        assert r["target_amount_rappen"] == 0 and r["rebalance_amount_rappen"] == -r["current_market_value_rappen"]
        assert r["rebalance_action_code"] == "REVIEW" and r["product_id"] is None
    product_rows = [r for r in rows if r.get("holding_origin") != "external_holding"]
    assert sum(r["target_weight_bps"] for r in product_rows) == 10000
    for r in product_rows:  # SOLL = Zielquote x Depotwert (Rappen-Rundung)
        assert abs(r["target_amount_rappen"] - r["target_weight_bps"] * total / 10000) <= 1
    assert sum(r["current_market_value_rappen"] for r in rows) == total
    assert abs(sum(r["rebalance_amount_rappen"] for r in rows)) <= len(product_rows)
    # Anlageklassen: IST = Orakel je Klasse (Fremdtitel nach ihrer Klasse).
    expected: dict[str, int] = {}
    for sub, units in HOLD_A.items():
        expected[_PRODUCT_LIVE_LABEL[sub]] = expected.get(_PRODUCT_LIVE_LABEL[sub], 0) + _held_rappen(units)
    for item in EXT_A:
        expected[_LIVE_LABEL[item["asset_class"]]] = expected.get(_LIVE_LABEL[item["asset_class"]], 0) + _chf_rappen(item)
    assert {b["asset_class"]: b["current_market_value_rappen"] for b in lr["bucket_drifts"]} == expected


# ------------------------------------------------------------------ Handelsliste (Handoff)
def test_handoff_trade_list_depot_a_matches_the_oracle(session_factory):
    """Eigenes Orakel der Handelsliste: Basis = gehaltene Empfehlungstitel +
    Liquiditaet im Beratungsvermoegen + Fremdtitel; Produkte Zielquote x (Basis -
    Reserve), Liquiditaet = Reserve, Fremdtitel 0 (Vorschlag, nie Auftrag);
    Summe IST = Summe SOLL = Basis, Kaeufe - Verkaeufe = 0 auf den Rappen."""
    from models.allocation import TargetAllocation
    from models.wealth import WealthPosition
    from services.depot_check import _select_latest_run
    from services.portfolio_handoff import snapshot_handoff

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        rp = _run_positions(s, m)
        cash = sum(int(w.current_value_rappen or 0) for w in s.query(WealthPosition).filter(
            WealthPosition.client_id == m.client_id, WealthPosition.position_type == "Liquidität",
            WealthPosition.assignment == "Beratungsvermögen", WealthPosition.deleted_at.is_(None)).all())
        reserve = int(s.query(TargetAllocation).filter(
            TargetAllocation.mandate_id == m.id, TargetAllocation.is_current == 1).one().external_reserve_at_generation_rappen)
        trades, total, basis = snapshot_handoff(s, m, _select_latest_run(s, m), adv.id)
    held = sum(_held_rappen(u) for u in HOLD_A.values())
    ext_total = sum(_chf_rappen(i) for i in EXT_A)
    assert cash == 45_000_000 and basis == "recorded_depot"
    assert total == held + cash + ext_total == 250_960_000
    product_basis = total - reserve
    by_name = {t["product_name"]: t for t in trades}
    for sub, (_run, pos, prod) in rp.items():
        expected_target = pos.target_weight_bps * product_basis / 10000
        trade = by_name.get(prod.product_name)
        current = _held_rappen(HOLD_A[sub])
        if trade is None:  # unter der Anzeigeschwelle 0.5 % der Basis
            assert abs(expected_target - current) < total * 0.005 + 1, sub
            continue
        assert trade["current_market_value_rappen"] == current
        assert abs(trade["target_amount_rappen"] - expected_target) <= 1, sub
        assert trade["rebalance_amount_rappen"] == trade["target_amount_rappen"] - current
        assert trade["instruction_kind"] in ("executable_instruction", "rebalancing_recommendation")
    ext_trades = [t for t in trades if t["holding_origin"] == "external_holding"]
    assert sorted(t["product_name"] for t in ext_trades) == sorted(i["label"] for i in EXT_A)
    for t in ext_trades:  # jeder Fremdtitel erscheint (auch unter der Schwelle), nie ausfuehrbar
        item = next(i for i in EXT_A if i["label"] == t["product_name"])
        assert t["current_market_value_rappen"] == _chf_rappen(item)
        assert t["target_amount_rappen"] == 0 and t["rebalance_amount_rappen"] == -_chf_rappen(item)
        assert t["rebalance_action_code"] == "REVIEW" and t["instruction_kind"] == "rebalancing_recommendation"
    cash_rows = [t for t in trades if t["holding_origin"] == "advisory_cash"]
    assert cash_rows and sum(t["target_amount_rappen"] for t in cash_rows) == pytest.approx(reserve, abs=len(rp))


# ------------------------------------------------------------------ AUD-DC-05
def _oracle_turnover(s, m, hold, ext) -> int:
    """Eigenes Orakel: Summe |Zielbetrag - Stueck x Kurs| ueber die Titel des
    Laufs + Verkauf aller Titel ausserhalb der Empfehlung."""
    rp = _run_positions(s, m)
    traded = sum(abs(int(pos.target_amount_rappen) - _held_rappen(hold.get(sub, 0)))
                 for sub, (_run, pos, _prod) in rp.items())
    return traded + sum(_chf_rappen(i) for i in ext)


def _transaction_item(payload):
    return next(i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs")


def test_aud_dc_05_turnover_uses_units_times_price_and_external_sales(session_factory):
    from routers.allocation import get_advisory_report

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        expected = _oracle_turnover(s, m, HOLD_A, EXT_A)
        snap, ana = _snapshot_and_analysis(s, m, adv)
        rep = get_advisory_report(m.id, db=s, current_user=adv)
    # Codex-Auflage #1135: Foundation-Paar (50/48) Lebensende Median letzter Ueberlebender
    # 2068 statt 2066 -> laengerer Horizont, andere Zielgewichte. Vorher CHF 1'822'280.28
    # (Audit-Orakel gerundet: 1'822'281); das Orakel oben rechnet unveraendert.
    # H-310 (amtliche BFS-Tafel 2025): Foundation-Horizont erneut laenger -> andere
    # Zielgewichte; vorher CHF 1'833'367.22 (Linux-CI-Wert, Orakel unveraendert).
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders; vorher 183_788_412 (ohne ACT/365.25 183_706_287).
    # Das Orakel oben (Stueck x Kurs) rechnet unveraendert und liefert die Zahl.
    assert expected == 184_435_607  # CHF 1'844'356.07
    cost = ana["inputs"]["cost_disclosure"]
    item = _transaction_item(cost)
    assert item["basis_rappen"] == expected
    assert item["amount_rappen"] == round(expected * 15 / 10000)  # 15 bps
    assert "bewerteten Depot" in item["basis_label"]
    basis = cost["transaction_cost_basis"]
    assert (basis["status"], basis["reason_code"], basis["quelle"], basis["nicht_bewertet"]) == (
        "bewerteter_bestand", None, "depot_snapshot", False)
    assert basis["stichtag"] == snap["snapshot"]["holdings_as_of"][:10]
    # Beratungsbericht: dieselbe Basis aus der Live-Bewertung des Berichts.
    rep_basis = rep["cost_disclosure"]["transaction_cost_basis"]
    assert _transaction_item(rep["cost_disclosure"])["basis_rappen"] == expected
    assert (rep_basis["status"], rep_basis["quelle"]) == ("bewerteter_bestand", "depotcheck_bewertung")


def test_aud_dc_05_channel_without_passed_basis_values_the_depot_itself(session_factory):
    """H-310b A1 (Koordinator-Entscheid): ein Kanal ohne uebergebene Basis
    (Kostenausweis-PDF/JSON, Kundeninformation) bewertet das Depot ueber den
    Depotcheck -- dieselbe Zahl, nie die Zielbetraege als Ersatz."""
    from services.cost_disclosure import build_cost_disclosure

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A)
        expected = _oracle_turnover(s, m, HOLD_A, EXT_A)
        payload = build_cost_disclosure(s, m)  # Kanal ohne uebergebene Bewertung
    item = _transaction_item(payload)
    # Integration 3d: SOLL nach #1157 (Haushaltshorizont letzter Ueberlebender)
    # und #1163 (BFS-Tafel 2025, Paar 50/48 Median +44 statt +42); #1160 allein
    # 182_228_028, mit #1157 183_336_722 (Orakel unveraendert, nur der Ziel-SOLL).
    # zielwk3 (#1207, gewollte Methodenaenderung S-02 Bezahlt-Pfad + Teuerung ACT/365.25, CIO 01.01.2027): Foundation-SOLL am 22.12.2026 anders; vorher 183_788_412, Orakel unveraendert.
    assert item["basis_rappen"] == expected == 184_435_607
    assert item["label"] == "Transaktionskosten Umsetzung (Umschlag)"
    basis = payload["transaction_cost_basis"]
    assert (basis["status"], basis["reason_code"], basis["quelle"]) == (
        "bewerteter_bestand", None, "depotcheck_bewertung")
    assert basis["inputs_hash"] and basis["recommendation_run_id"]
    assert not [w for w in payload["warnings"] if "Zielbeträge" in w or "nicht ausweisbar" in w]


def test_aud_dc_05_unvalued_title_has_no_turnover_figure(session_factory):
    """H-310b A1: teilbewertet -> keine Zahl (jede Ersatzzahl waere eine
    Untergrenze ohne den Verkauf der nicht bewerteten Titel)."""
    from services.cost_disclosure import build_cost_disclosure
    from services.depot_check import compute_depot_check

    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": 1_000_000})
        _put_external(s, m, adv, [{"label": "Titel ohne Wert", "asset_class": "Aktien", "currency": "CHF"}])
        basis = compute_depot_check(s, m)["umschlagsbasis"]
        payload = build_cost_disclosure(s, m)
    assert (basis["status"], basis["grund"], basis["gehandeltes_volumen_rappen"]) == (
        "nicht_ausweisbar", "teilbewertet", None)
    assert not [i for i in payload["cost_items"] if i["key"] == "initial_transaction_costs"]
    tcb = payload["transaction_cost_basis"]
    assert (tcb["status"], tcb["reason_code"], tcb["grund"]) == (
        "nicht_ausweisbar", "turnover_basis_not_valued", "teilbewertet")
    assert any(w.startswith("Transaktionskosten nicht ausweisbar – Depot zuerst bewerten (Depotcheck).")
               for w in payload["warnings"])


def test_aud_dc_09_report_names_the_incomplete_valuation(session_factory):
    from routers.allocation import get_advisory_report

    with session_factory() as s:
        m, adv = _foundation(s)
        _add_holdings(s, m, {"Aktien Schweiz": 1_000_000})
        _put_external(s, m, adv, [{"label": "Titel ohne Wert", "asset_class": "Aktien", "currency": "CHF"}])
        rep = get_advisory_report(m.id, db=s, current_user=adv)
    note = rep["risikowaehrungen"]["erklaerung"]
    assert note.startswith("Depot nicht vollständig bewertet: 1 Titel ohne belegten Wert")
    # C-H333-08: nur Anzahl und Grund, kein bewerteter Teilbetrag im Kundentext.
    assert "Teilbestand" not in note and "100'000" not in note
    assert rep["branchen"]["analyse"] == note
