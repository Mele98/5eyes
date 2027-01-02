"""ist1 (Codex H-378 C-H378-03/04/05): EINE IST-Quelle, Depot getrennt vom
Beratungsvermoegen, unbekanntes IST bleibt null bis zur Anzeige.

Orakel unabhaengig (Fraction, eigene Restverteilung), nie ueber die
Produktfunktion. Personas wie H-378: Depot 450'000 (55/30/5/5/5), Konto
80'000 -- A in CHF (Beratung 530'000), B in EUR x 0.9 (Beratung 522'000).
Aktien 247'500 = 46.70 % bzw. 47.41 % des Beratungsvermoegens vor Reserve.
Stichtag eingefroren auf 2027-01-02 (Jahreswechsel-Lehre H-351).
"""
from __future__ import annotations

from datetime import date
from fractions import Fraction as F
from types import SimpleNamespace

import pytest

from tests import test_e2e_thierry_goessi_walkthrough as w
from tests.test_e2e_thierry_goessi_walkthrough import advisor_user, api, session_factory  # noqa: F401

KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
DEPOT = 45_000_000
SPLIT = {"equities": 5500, "bonds": 3000, "real_estate": 500, "liquidity": 500, "alternatives": 500}
FROZEN = "2027-01-02 12:00:00+01:00"


def _no_live_db():
    import database
    url = str(database.engine.url).replace("\\", "/").lower()
    for bad in ("/ares/", "/5eyes/", "c:/arestest"):
        assert bad not in url, url


def _half_up(value: F) -> int:
    return int((2 * value + 1) // 2) if value >= 0 else -int((-2 * value + 1) // 2)


def _lr(total: int, weights: dict) -> dict:
    """Eigene Restverteilung (Orakel): abrunden, Rest nach groesstem Rest,
    dann groesserem Gewicht, dann fester Reihenfolge KEYS."""
    wsum = sum(weights.get(k, 0) for k in KEYS)
    if wsum == 0:
        return {k: 0 for k in KEYS}
    exact = {k: F(total * weights.get(k, 0), wsum) for k in KEYS}
    out = {k: int(exact[k]) for k in KEYS}
    order = sorted(KEYS, key=lambda k: (-(exact[k] - out[k]), -weights.get(k, 0), KEYS.index(k)))
    for k in order[: total - sum(out.values())]:
        out[k] += 1
    return out


def _wp(**fields):
    """Vermoegensposition wie aus der Datenbank (alle Spalten vorhanden)."""
    base = {"id": "wp", "label": None, "position_type": None, **{f"alloc_{k}_bps": None for k in KEYS}}
    return SimpleNamespace(**{**base, **fields})


# --------------------------------------------------------------------------- Einheiten

def test_split_rule_depot_needs_recorded_split_type_decides_otherwise():
    from services.depot_check import wealth_position_split_bps
    depot = _wp(position_type="Depot", **{f"alloc_{k}_bps": v for k, v in SPLIT.items()})
    assert wealth_position_split_bps(depot) == SPLIT
    assert wealth_position_split_bps(_wp(position_type="Depot")) is None  # nie 100 % Aktien
    half = _wp(position_type="Depot", alloc_equities_bps=5000)
    assert wealth_position_split_bps(half) is None  # 50 % ist keine Aufteilung
    assert wealth_position_split_bps(_wp(position_type="Vorsorge")) is None
    assert wealth_position_split_bps(_wp(position_type="Liquidität")) == {"liquidity": 10000}
    assert wealth_position_split_bps(_wp(position_type="Immobilien")) == {"real_estate": 10000}
    assert wealth_position_split_bps(_wp(position_type="Custom")) == {"alternatives": 10000}


def test_ist_source_exact_per_position_and_depot_value_without_accounts():
    from services.depot_check import ist_from_wealth_positions
    odd = _wp(id="d", label="Depot", position_type="Depot", alloc_equities_bps=3333,
                          alloc_bonds_bps=3333, alloc_liquidity_bps=3334)
    konto = _wp(id="k", label="Konto", position_type="Liquidität")
    out = ist_from_wealth_positions([(odd, 100_001), (konto, 7_200_000)])
    assert sum(out["teile"][0][1].values()) == 100_001  # Summe je Position exakt
    expected = _lr(100_001, {"equities": 3333, "bonds": 3333, "liquidity": 3334})
    assert expected == {"equities": 33330, "bonds": 33330, "real_estate": 0, "alternatives": 0, "liquidity": 33341}
    assert out["teile"][0][1] == {k: v for k, v in expected.items() if v}
    assert out["betraege"]["liquidity"] == expected["liquidity"] + 7_200_000
    assert out["total_rappen"] == 7_300_001
    assert out["depotwert_rappen"] == 100_001  # Konto zaehlt nie zum Depot
    assert out["unbekannt"] == []
    only_konto = ist_from_wealth_positions([(konto, 500)])
    assert only_konto["depotwert_rappen"] is None
    unknown = ist_from_wealth_positions([(_wp(id="x", label="Altdepot", position_type="Depot"), 900)])
    assert unknown["unbekannt"] == ["Altdepot"] and unknown["betraege"] == {k: 0 for k in KEYS}


def _basis_ta(**over):
    base = dict(advisory_wealth_at_generation_rappen=1_000_000, external_reserve_at_generation_rappen=200_000,
                target_equities_bps=7000, target_bonds_bps=2000, target_real_estate_bps=0,
                target_alternatives_bps=0, target_liquidity_bps=1000,
                band_equities_min_bps=6000, band_equities_max_bps=7000, band_bonds_min_bps=1000,
                band_bonds_max_bps=3000, band_real_estate_min_bps=0, band_real_estate_max_bps=0,
                band_alternatives_min_bps=0, band_alternatives_max_bps=0,
                band_liquidity_min_bps=1000, band_liquidity_max_bps=1000)
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("eq,liq,eq_in,liq_in", [
    (560_000, 280_100, True, True),     # Obergrenze exakt; Reserve + 1.00
    (560_001, 279_900, False, True),    # 1 Rappen ueber der Obergrenze; Reserve - 1.00
    (560_000, 280_101, True, False),    # Reserve + 1.01
    (480_000, 279_899, True, False),    # Untergrenze exakt; Reserve - 1.01
    (479_999, 280_000, False, True),    # 1 Rappen unter der Untergrenze
])
def test_advisory_basis_boundaries_exact_plus_minus_one_unit(eq, liq, eq_in, liq_in):
    """Torte = Zielbetraege (S = 800'000: 560'000 / 160'000 / 80'000) + Reserve
    200'000 in der Liquiditaet = 1'000'000. Band Aktien 60-70 % von S =
    480'000-560'000; Punktband Liquiditaet 280'000 +/- CHF 1."""
    from services.depot_check import advisory_basis_comparison
    buckets = {k: {"ist_rappen": 0, "ist_bps": 0} for k in KEYS}
    buckets["equities"] = {"ist_rappen": eq, "ist_bps": _half_up(F(eq, 1_000_000) * 10000)}
    buckets["liquidity"] = {"ist_rappen": liq, "ist_bps": _half_up(F(liq, 1_000_000) * 10000)}
    out = advisory_basis_comparison(_basis_ta(), buckets, 1_000_000, "CHF")
    rows = out["zeilen"]
    assert rows["equities"]["in_band"] is eq_in and rows["liquidity"]["in_band"] is liq_in
    assert {k: rows[k]["soll_bps"] for k in KEYS} == _lr(10000, {"equities": 560_000, "bonds": 160_000,
                                                                "liquidity": 280_000})
    assert (rows["equities"]["band_min_bps"], rows["equities"]["band_max_bps"]) == (4800, 5600)
    assert (rows["liquidity"]["band_min_bps"], rows["liquidity"]["band_max_bps"]) == (2800, 2800)
    assert out["reserve_rappen"] == 200_000 and out["strategie_rappen"] == 800_000


@pytest.mark.parametrize("liq,inside", [(240_000, True), (239_999, False), (320_000, True), (320_001, False)])
def test_advisory_basis_reserve_counts_in_a_non_fixed_liquidity_band(liq, inside):
    """Liquiditaetsband 5-15 % von S (40'000-120'000) plus Reserve 200'000 =
    240'000-320'000 von B = 1'000'000 (24.0 %-32.0 %), exakt +/- 1 Rappen."""
    from services.depot_check import advisory_basis_comparison
    ta = _basis_ta(band_liquidity_min_bps=500, band_liquidity_max_bps=1500)
    buckets = {k: {"ist_rappen": 0, "ist_bps": 0} for k in KEYS}
    buckets["liquidity"] = {"ist_rappen": liq, "ist_bps": _half_up(F(liq, 1_000_000) * 10000)}
    row = advisory_basis_comparison(ta, buckets, 1_000_000, "CHF")["zeilen"]["liquidity"]
    assert row["in_band"] is inside
    assert (row["band_min_bps"], row["band_max_bps"]) == (2400, 3200)


def test_ist_source_lives_in_pure_core_leaves_with_the_depot_check_bucket_order():
    """Die eine IST-Quelle liegt in den reinen Blaettern ``core.bucket_apportionment``
    (Teilquote, Betraege) und ``core.band_rule`` (Band/Urteil); der Depotcheck
    reicht sie nur weiter."""
    from core import band_rule, bucket_apportionment as ba
    from services import depot_check as dc
    assert ba.IST_BUCKET_KEYS == tuple(dc.BUCKET_LABELS)
    assert dc.ist_from_wealth_positions is ba.ist_from_wealth_positions
    assert dc.wealth_position_split_bps is ba.wealth_position_split_bps
    assert dc._bucket_from_position_type is ba.bucket_from_position_type
    assert dc.advisory_band_row is band_rule.advisory_band_row


def test_section8_pdf_soll_is_apportioned_like_reporting_and_app():
    """Sektion 8 (PDF) zeigt das Ziel gemeinsam apportioniert wie Reporting
    (``bucketShownBpsMap``) und App: Persona B Alternative 555 bp = «5.5 %»
    (einzeln gerundet waere es 5.6 %), Abweichung 4.3 - 5.5 = -1.2 Pp."""
    from reportlab.graphics.shapes import String
    from services.pdf.components.advisory_bar_chart import make_bar_chart_ist_soll
    items = [{"label": label, "ist_bps": ist, "soll_bps": soll, "drift_bps": ist - soll}
             for label, ist, soll in (("Liquidität", 1810, 958), ("Obligationen", 2586, 1479), ("Aktien", 4741, 6269),
                                      ("Immobilien", 431, 739), ("Alternative Anlagen", 431, 555))]

    def shown(apportion):
        table = make_bar_chart_ist_soll(items, inner_width_pt=400, apportion_soll=apportion)
        out = {}
        for label_cell, bars, drift in table._cellvalues:
            texts = [c.text for c in bars.contents if isinstance(c, String)]
            out[label_cell.text] = (next(t for t in texts if t.startswith("SOLL")), drift.text)
        return out
    got = shown(True)
    assert got["Alternative Anlagen"][0] == "SOLL 5.5 %" and "-1.2" in got["Alternative Anlagen"][1]
    assert [got[k][0] for k in ("Liquidität", "Obligationen", "Aktien", "Immobilien")] == [
        "SOLL 9.6 %", "SOLL 14.8 %", "SOLL 62.7 %", "SOLL 7.4 %"]  # Summe 100.0 %
    assert shown(False)["Alternative Anlagen"][0] == "SOLL 5.6 %"  # Sektion 9/10 unveraendert
    # Sektion 8 des Beratungsberichts nutzt genau diese Anzeige.
    from reportlab.platypus import Table
    from services.pdf.documents import advisory_report as doc
    flow = doc._build_asset_allocation_flowables({"items": items}, doc.make_advisory_styles())
    chart = next(f for f in flow if isinstance(f, Table) and len(f._cellvalues) == len(items))
    alt = [c for c in chart._cellvalues[-1][1].contents if isinstance(c, String) and c.text.startswith("SOLL")]
    assert alt[0].text == "SOLL 5.5 %"


def test_advisory_basis_not_applied_without_reserve_and_fixed_band():
    from services.depot_check import advisory_basis_comparison
    ta = _basis_ta(external_reserve_at_generation_rappen=0, band_liquidity_min_bps=0, band_liquidity_max_bps=2000)
    buckets = {k: {"ist_rappen": 0, "ist_bps": 0} for k in KEYS}
    assert advisory_basis_comparison(ta, buckets, 1_000_000, "CHF") is None  # S = B: Strategiequoten gelten
    assert advisory_basis_comparison(None, buckets, 1_000_000, "CHF") is None


# --------------------------------------------------------------------------- Personas

def _post(api, url, **data):
    r = api.post(url, json=data)
    assert r.is_success, r.text
    return r.json()


def _persona(api, advisor_user, case: str, *, depot_split=SPLIT, with_konto=True) -> tuple[str, str]:
    a = case == "A"
    c = _post(api, "/clients", first_name="Fall", last_name=case, client_number="IST1-" + case,
              advisor_id=advisor_user.id, household_type="Einzelperson",
              birth_date="1968-05-01" if a else "1985-03-04", tax_domicile="CH", data_classification="synthetic")["id"]
    m = _post(api, f"/clients/{c}/mandates", mandate_number="IST1-M-" + case,
              mandate_type="Anlageberatung" if a else "Vermögensverwaltung", base_currency="CHF")["id"]
    if not a:
        advisor_user.role = "admin"
        assert api.put("/fx-rates", json={"rates": [dict(currency="EUR", rate=0.9, source="Manual")]}).is_success
        advisor_user.role = "advisor"
    for label, amt in [("Lebenshaltung", -48000), ("Steuern", -6000)] + ([] if a else [("Einkommen", 96000)]):
        _post(api, f"/clients/{c}/cashflows", label=label, cashflow_type="Income" if amt > 0 else "Expense",
              amount_rappen=abs(amt) * 100, frequency="jährlich", nature="wiederkehrend", data_classification="synthetic")
    _post(api, f"/clients/{c}/wealth-positions", label="Depot Hausbank", position_type="Depot",
          assignment="Beratungsvermögen", current_value_rappen=DEPOT, currency="CHF", data_classification="synthetic",
          **{f"alloc_{k}_bps": v for k, v in depot_split.items()})
    if with_konto:
        _post(api, f"/clients/{c}/wealth-positions", label="Kontokorrent", position_type="Liquidität",
              assignment="Beratungsvermögen", current_value_rappen=8_000_000, currency="CHF" if a else "EUR",
              liquidity_instrument="Kontoguthaben", data_classification="synthetic")
    _post(api, f"/mandates/{m}/goals", goal_family="Cashflow", goal_type="Einmalige_Ausgabe", label="Umbau", rank=1,
          target_amount_rappen=5_000_000, target_date="2028-06-01", hardness="Hart", value_mode="nominal")
    w._seed_risk_profile(api, m)
    w._seed_products(api, advisor_user)
    _post(api, f"/mandates/{m}/target-allocation/generate")
    return c, m


def _frozen():
    import time_machine
    import product_evidence_test_support as support
    from services.valuation_clock import bound_valuation_date
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(support.synthetic_evidence_for_existing_flows())
    stack.enter_context(time_machine.travel(FROZEN))
    stack.enter_context(bound_valuation_date(date(2027, 1, 2)))
    return stack


def _ta(session_factory, mandate_id):
    from models.allocation import TargetAllocation
    with session_factory() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mandate_id,
                                              TargetAllocation.is_current == 1).one()
        s.expunge(ta)
        return ta


def _oracle_rows(ta, ist_amounts: dict, total: int) -> dict:
    """Ziel/Band/Urteil auf dem Beratungsvermoegen, unabhaengig gerechnet."""
    b0 = int(ta.advisory_wealth_at_generation_rappen)
    reserve = int(ta.external_reserve_at_generation_rappen or 0)
    strategy = b0 - reserve
    torte = _lr(strategy, {k: int(getattr(ta, f"target_{k}_bps")) for k in KEYS})
    torte["liquidity"] += reserve
    assert sum(torte.values()) == b0  # Torte = Beratungsvermoegen
    soll = _lr(10000, torte)
    rows = {}
    for k in KEYS:
        lo, hi = int(getattr(ta, f"band_{k}_min_bps")), int(getattr(ta, f"band_{k}_max_bps"))
        share = F(ist_amounts[k], total)
        if lo == hi and lo > 0:
            target = F(torte[k] * total, b0)
            in_band = abs(ist_amounts[k] - target) <= 100
        else:
            extra = reserve if k == "liquidity" else 0
            low = F(lo * strategy, 10000 * b0) + F(extra, b0)
            high = F(hi * strategy, 10000 * b0) + F(extra, b0)
            in_band = low <= share <= high
        rows[k] = {"soll_bps": soll[k], "in_band": in_band,
                   "drift_bps": _half_up(share * 10000) - soll[k]}
    return rows


@pytest.mark.parametrize("case,advisory,eq_bps", [("A", 53_000_000, 4670), ("B", 52_200_000, 4741)])
def test_persona_before_recommendation_ist_from_recorded_split_on_advisory_basis(
        case, advisory, eq_bps, api, advisor_user, session_factory):
    _no_live_db()
    konto = 8_000_000 if case == "A" else 8_000_000 * 9 // 10
    ist = {k: F(DEPOT * SPLIT[k], 10000) for k in KEYS}
    ist["liquidity"] += konto
    assert sum(ist.values()) == advisory
    assert _half_up(ist["equities"] / advisory * 10000) == eq_bps  # H-378: 46.70 % / 47.41 %
    with _frozen():
        _c, m = _persona(api, advisor_user, case)
        dc = api.get(f"/mandates/{m}/depot-check").json()
        ar = api.get(f"/mandates/{m}/advisory-report").json()["asset_allocation"]
    assert dc["buckets"]["equities"]["ist_bps"] == eq_bps  # Basis-Kopf: 8491 / 8621 (ganzes Depot als Aktien)
    assert dc["ist_bewertung_status"] == "vollstaendig" and dc["ist_quelle"] == "vermoegenspositionen"
    assert dc["total_advisory_wealth_rappen"] == advisory
    for k in KEYS:
        assert dc["buckets"][k]["ist_rappen"] == ist[k], k
        assert dc["buckets"][k]["ist_bps"] == _half_up(ist[k] / advisory * 10000), k
    assert dc["buckets"]["equities"]["ist_bps"] == eq_bps
    # C-H378-05: Depotwert = nur die Depotposition, das Konto erhoeht ihn nie.
    assert dc["vermoegensbasis"]["depotwert_ist_rappen"] == DEPOT
    assert dc["depotwert_erfasst_rappen"] == DEPOT
    depot_line = [x for x in dc["vermoegensbasis_ueberleitung"] if x.startswith("Depotwert")]
    assert depot_line == ["Depotwert (erfasster Wert der Depotpositionen): CHF 450'000; Konten und übrige "
                          "Positionen des Beratungsvermögens zählen nicht zum Depot."]
    # Eine Basis fuer IST und SOLL: das Beratungsvermoegen (Torte inkl. Reserve).
    ta = _ta(session_factory, m)
    rows = _oracle_rows(ta, {k: int(ist[k]) for k in KEYS}, advisory)
    assert dc["depot_basis"]["basis"] == "beratungsvermoegen"
    assert dc["depot_basis"]["depot_basis_rappen"] == advisory
    for k in KEYS:
        got = dc["buckets"][k]["depot_basis"]
        assert (got["soll_bps"], got["in_band"], got["drift_bps"]) == (
            rows[k]["soll_bps"], rows[k]["in_band"], rows[k]["drift_bps"]), k
        assert dc["buckets"][k]["in_band"] is rows[k]["in_band"], k
    assert sum(dc["buckets"][k]["depot_basis"]["soll_bps"] for k in KEYS) == 10000
    # Beratungsbericht Sektion 8 = dieselben Zahlen (Kanalparitaet).
    items = {it["key"]: it for it in ar["items"]}
    for k in KEYS:
        assert items[k]["ist_bps"] == dc["buckets"][k]["ist_bps"], k
        assert (items[k]["soll_bps"], items[k]["in_band"], items[k]["drift_bps"]) == (
            rows[k]["soll_bps"], rows[k]["in_band"], rows[k]["drift_bps"]), k
    assert ar["basis_hinweis"] == dc["depot_basis"]["hinweis"]
    assert "Beratungsvermögens CHF " in ar["basis_hinweis"]


@pytest.mark.parametrize("case", ["A", "B"])
def test_strategy_pdf_ist_reads_the_same_source(case, api, advisor_user, session_factory):
    _no_live_db()
    from models.mandates import Mandate
    from routers.pdf_reports import _advisory_wealth_positions
    with _frozen():
        _c, m = _persona(api, advisor_user, case)
        dc = api.get(f"/mandates/{m}/depot-check").json()
        with session_factory() as s:
            positions, bps, total = _advisory_wealth_positions(s.get(Mandate, m), s)
    assert total == dc["total_advisory_wealth_rappen"]
    assert bps == {k: dc["buckets"][k]["ist_bps"] for k in KEYS}
    amounts = {k: 0 for k in KEYS}
    for row in positions:
        amounts[row["asset_class"]] += row["current_amount_rappen"]
    assert amounts == {k: dc["buckets"][k]["ist_rappen"] for k in KEYS}


def test_control_depot_all_equities_plus_account_depot_value_unchanged(api, advisor_user):
    _no_live_db()
    split = {"equities": 10000, "bonds": 0, "real_estate": 0, "liquidity": 0, "alternatives": 0}
    with _frozen():
        _c, m = _persona(api, advisor_user, "A", depot_split=split)
        dc = api.get(f"/mandates/{m}/depot-check").json()
    assert dc["vermoegensbasis"]["depotwert_ist_rappen"] == DEPOT  # nicht 530'000
    assert dc["buckets"]["equities"]["ist_rappen"] == DEPOT
    assert dc["buckets"]["equities"]["ist_bps"] == _half_up(F(DEPOT, 53_000_000) * 10000)
    # Eine gemessene 0 bleibt eine Zahl mit Bandurteil (nicht «unbekannt»).
    assert dc["buckets"]["bonds"]["ist_bps"] == 0 and dc["buckets"]["bonds"]["ist_rappen"] == 0
    assert isinstance(dc["buckets"]["bonds"]["in_band"], bool)


@pytest.mark.parametrize("case", ["A", "B"])
def test_after_recommendation_without_titles_ist_stays_null_until_display(case, api, advisor_user):
    _no_live_db()
    with _frozen():
        _c, m = _persona(api, advisor_user, case)
        _post(api, f"/mandates/{m}/recommendations/generate")
        dc = api.get(f"/mandates/{m}/depot-check").json()
        ar = api.get(f"/mandates/{m}/advisory-report").json()["asset_allocation"]
    assert dc["ist_basiert_auf_soll"] is True
    assert all(it["ist_bps"] is None and it["in_band"] is None and it["drift_bps"] is None for it in ar["items"])
    assert ar["ist_nicht_beurteilbar_text"] == "nicht beurteilbar"
    assert ar["basis_hinweis"] is None


def test_depot_without_recorded_split_is_unknown_in_every_channel(api, advisor_user, session_factory):
    _no_live_db()
    from models.mandates import Mandate
    from models.wealth import WealthPosition
    from routers.pdf_reports import _advisory_wealth_positions
    with _frozen():
        c, m = _persona(api, advisor_user, "A")
        with session_factory() as s:  # Altbestand vor KN3-B: Depot ohne Aufteilung (am Schema vorbei)
            row = s.query(WealthPosition).filter(WealthPosition.client_id == c,
                                                 WealthPosition.position_type == "Depot").one()
            for k in KEYS:
                setattr(row, f"alloc_{k}_bps", 0)
            s.commit()
        from services.advisory_report_cache import invalidate_mandate
        invalidate_mandate(m)
        dc = api.get(f"/mandates/{m}/depot-check").json()
        ar = api.get(f"/mandates/{m}/advisory-report").json()["asset_allocation"]
        with session_factory() as s:
            positions, bps, _total = _advisory_wealth_positions(s.get(Mandate, m), s)
    assert dc["ist_bewertung_status"] == "unvollstaendig"
    assert all(dc["buckets"][k]["ist_bps"] is None and dc["buckets"][k]["in_band"] is None for k in KEYS)
    assert dc["vermoegensbasis"]["depotwert_ist_rappen"] is None
    assert dc["ist_bewertung_hinweis"] == (
        "Anlageklassen heute nicht beurteilbar: Für «Depot Hausbank» ist keine Aufteilung auf "
        "Anlageklassen erfasst.")
    assert all(it["ist_bps"] is None and it["in_band"] is None for it in ar["items"])
    assert positions == [] and bps == {}
