"""W4h4 (H-360, Pruefer A1188): Konsistenzmatrix als automatischer Test.

3 Personas x 7 Dokumente ueber die echten Routen (``get_*_pdf``):

* stiftung -- Foundation-Fall mit Depot A (``_seed(HOLD_A, EXT_A[:3])``);
* gemischt -- ``_mixed_case`` (H-318b);
* privat -- stiftung mit Pensionsalter 67 und dem Pensionsstrom
  29.12.2031-22.12.2056 jaehrlich (A1188-04).

Dokumente: Beratungsbericht (B), Anlagestrategie (S), Depotcheck (D),
Backtest (BT), Kostenausweis (K), Portfolio (P), Risikoprofil (R).

Regel des Pruefers: gleiches Etikett, gleicher Wert -- und zwei Groessen
tragen nie dasselbe Etikett (A1188-01 «IST»).
"""
from __future__ import annotations

import re
from datetime import date
from io import BytesIO

import pytest

from tests.test_h306_dc_rechnung import session_factory  # noqa: F401  (Fixture)
from tests.test_w4h_cross_document_consistency import CLASSES, _flat, extract_pairs, raw_enum_hits

DOCS = ("advisory", "anlagestrategie", "depotcheck", "backtest", "kostenausweis", "portfolio", "risikoprofil")


def _make_privat(s, m, adv=None):
    """Pensionsstrom 29.12.2031-22.12.2056 jaehrlich und Pensionsalter 67;
    mit ``adv`` Strategie und Lauf neu erzeugt (wie der Pruefer)."""
    from models.wealth import Goal, PlanningAssumption
    from services.portfolio_engine import generate_recommendation_run, generate_target_allocation

    goal = s.query(Goal).filter(Goal.mandate_id == m.id, Goal.goal_type == "Pensionsausgabe").one()
    goal.start_date, goal.target_date, goal.frequency = "2031-12-29", "2056-12-22", "jährlich"
    pa = s.query(PlanningAssumption).filter(PlanningAssumption.mandate_id == m.id,
                                            PlanningAssumption.is_current == 1).one()
    pa.retirement_age_primary = 67
    m.retirement_year = None
    s.flush()
    if adv is not None:
        ta = generate_target_allocation(db=s, mandate=m, user_id=adv.id, preferences=None)["target_allocation"]
        generate_recommendation_run(db=s, mandate=m, user_id=adv.id, preferences=None,
                                    target_allocation_id=ta.id, depot_bank=m.depot_bank)
        s.flush()


def _seed_returns(s) -> None:
    """Eigene Jahresrenditen 2010-2024 je Anlageklasse (wie der Pruefer)."""
    import uuid

    from models.snapshots import AssetClassAnnualReturn

    base = {"Aktien": 700, "Obligationen": 200, "Immobilien": 450, "Alternative": 300, "Liquiditaet": 50}
    for y in range(2010, 2025):
        for i, (cls, mean) in enumerate(base.items()):
            swing = ((y * 37 + i * 11) % 9 - 4) * (300 if cls == "Aktien" else 80)
            s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=cls, return_bps=mean + swing,
                                         source="seed", created_at="2026-12-01T00:00:00Z",
                                         updated_at="2026-12-01T00:00:00Z"))
    s.flush()


def _texts(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]


def render_persona(session_factory, persona, monkeypatch):  # noqa: F811
    """PDF-Texte aller 7 Dokumente und das Orakel (DB-Werte) einer Persona."""
    import config
    from models.clients import Client
    from routers.pdf_reports import (
        get_advisory_report_pdf, get_anlagestrategie_pdf, get_backtest_pdf, get_cost_disclosure_pdf,
        get_depotcheck_pdf, get_portfolio_pdf, get_risikoprofil_pdf)
    from services.recommendation_release_gate import mandate_tenant_id
    from services.valuation_clock import valuation_date
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import (EXT_A, HOLD_A, _add_holdings, _foundation, _put_external, _request,
                                            _seed, _snapshot_and_analysis)
    from tests.test_h318b_depotcheck import _mixed_case

    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    with session_factory() as s:
        if persona == "privat":
            m, adv = _foundation(s)
            _make_privat(s, m, adv)
            _add_holdings(s, m, HOLD_A)
            _put_external(s, m, adv, EXT_A[:3])
        else:
            m, adv = _mixed_case(s) if persona == "gemischt" else _seed(s, HOLD_A, EXT_A[:3])
        _seed_returns(s)
        _snap, ana = _snapshot_and_analysis(s, m, adv)
        pdfs = {"depotcheck": get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=ana["analysis_snapshot_id"],
                                                 db=s, current_user=adv).body}
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        pdfs["advisory"] = get_advisory_report_pdf(m.id, request=_request(), db=s, current_user=adv).body
        pdfs["anlagestrategie"] = get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body
        pdfs["backtest"] = get_backtest_pdf(m.id, db=s, current_user=adv).body
        for name, fn in (("kostenausweis", get_cost_disclosure_pdf), ("portfolio", get_portfolio_pdf),
                         ("risikoprofil", get_risikoprofil_pdf)):
            pdfs[name] = fn(m.id, _request(), db=s, current_user=adv).body
        client = s.get(Client, m.client_id)
        oracle = {"birth_year": int(str(client.date_of_birth)[:4]), "year": valuation_date().year}
    render_persona.last_pdfs = pdfs  # fuer die Bildpruefung (G5)
    return {name: _texts(pdf) for name, pdf in pdfs.items()}, oracle


def _sec8_rows(advisory: str) -> dict[str, tuple[str, str]]:
    flat = _flat(advisory)
    start = flat.index("Sektion 8 Asset Allocation")
    sec8 = flat[start:flat.index("EINORDNUNG", start)]
    out = {}
    for c in CLASSES:
        m = re.search(re.escape(c) + r" IST +(\S+ %) SOLL \S+ % (\S+ Pp)", sec8)
        assert m, (c, sec8[:500])
        out[c] = (m.group(1), m.group(2).replace("−", "-"))
    return out


def _depot_rows(depotcheck: str) -> dict[str, str]:
    flat = _flat(depotcheck)
    table = flat[flat.index("ANLAGEKLASSEN HEUTE, ZIEL UND ABWEICHUNG"):]
    out = {}
    for c in CLASSES:
        m = re.search(re.escape(c) + r" CHF [\d']+ (\S+ %)", table)
        assert m, (c, table[:500])
        out[c] = m.group(1)
    return out


_SPAN = re.compile(r"\d{2}\.\d{2}\.\d{4} – \d{2}\.\d{2}\.\d{4}")


def _goal_table(strategie: list[str]) -> str:
    for page in strategie:
        if "Ziel-Datum" in page and "Wiederholung" in page:
            return page
    raise AssertionError("Zieltabelle der Anlagestrategie nicht gefunden")


def _vermoegensuebersicht_ok(strategie: list[str]) -> list[str]:
    """Anteile je Klasse: Zeilen summieren auf ihr angezeigtes Total (A1188-08)."""
    problems = []
    page = next((p for p in strategie if "Vermögensübersicht" in p and "Total Beratungsvermögen" in p), None)
    assert page is not None, "Vermögensübersicht nicht gefunden"
    rows, totals = [], 0
    for line in page.splitlines():
        m = re.search(r"(\d+\.\d\d) %$", line.strip())
        if not m:
            continue
        hundredths = int(m.group(1).replace(".", ""))
        if line.strip().startswith("Total Beratungsvermögen"):
            if totals != 10000:
                problems.append(f"Klassen-Totale {totals} != 10000")
        elif line.strip().startswith("Total "):
            if sum(rows) != hundredths:
                problems.append(f"{line.strip()}: Zeilen {rows}")
            totals += hundredths
            rows = []
        else:
            rows.append(hundredths)
    return problems


def matrix_problems(docs: dict[str, list[str]], oracle: dict, persona: str) -> list[str]:
    """Alle Widersprueche der Matrix (leer = konsistent); einzeln benannt."""
    from core.customer_terms import IST_ADVISORY_LABEL, IST_DEPOT_LABEL

    bad: list[str] = []

    def check(ok, what):
        if not ok:
            bad.append(str(what)[:400])

    text = {name: "\n".join(pages) for name, pages in docs.items()}
    flat = {name: _flat(body).replace("\u00a0", " ") for name, body in text.items()}
    check(set(text) == set(DOCS), sorted(text))

    # Global: kein Rohwert, kein «Toleranzband», keine Prozentzahl ohne Leerzeichen.
    for name in DOCS:
        hits = raw_enum_hits(text[name], internal_ids=False)
        check(hits == [], (name, "Rohwert", hits))
        check(not re.search(r"(?i)toleranzb", flat[name]), (name, "Toleranzband"))
        check(not re.search(r"\d%", flat[name]), (name, "\\d%", re.findall(r".{0,30}\d%", flat[name])[:3]))

    # Kennzahlen: ein Wert je Etikett ueber alle 7 Dokumente; VaR in B, S und D (A1188-02).
    pairs: dict[str, set[str]] = {}
    for name in DOCS:
        for label, values in extract_pairs(text[name]).items():
            pairs.setdefault(label, set()).update(values)
    check({k: v for k, v in pairs.items() if len(v) > 1} == {}, ("Kennzahlen", pairs))
    for n in ("advisory", "anlagestrategie", "depotcheck"):
        check("VaR 95" in extract_pairs(text[n]), (n, "VaR fehlt", sorted(extract_pairs(text[n]))))

    # A1188-01: «IST» -- je Groesse ein Etikett; gleiches Etikett, gleiche Werte.
    check("AUSGANGSLAGE (IST)" not in flat["anlagestrategie"].upper(), "Ausgangslage (IST) ohne Basis")
    check(IST_ADVISORY_LABEL.upper() in flat["anlagestrategie"], "IST-Etikett Strategie fehlt")
    for n in DOCS:
        if n != "anlagestrategie":
            check(IST_ADVISORY_LABEL.upper() not in flat[n].upper(), (n, "Strategie-IST-Etikett fremd"))
    for n in ("advisory", "depotcheck"):
        check(IST_DEPOT_LABEL in flat[n], (n, "IST (Depot) fehlt"))
    try:
        sec8 = _sec8_rows(text["advisory"])
        depot = _depot_rows(text["depotcheck"])
    except (AssertionError, ValueError) as exc:
        bad.append(f"IST-Zeilen nicht lesbar: {exc}"[:400])
        sec8, depot = {}, {}
    check({c: v[0] for c, v in sec8.items()} == depot, ("IST (Depot) B gegen D", sec8, depot))

    # A1188-06: Abweichung im TE-Text = Abweichung in Sektion 8 (eine Rundung, eine Schreibweise).
    m = re.search(r"Grösster Beitrag: (\S+(?: Anlagen)?) \((\S+ Pp) gegenüber der Strategie\)", flat["depotcheck"])
    check(m, ("TE-Text", re.findall(r"Grösster Beitrag.{0,60}", flat["depotcheck"])))
    if m and sec8:
        check(m.group(2).replace("−", "-") == sec8[m.group(1)][1], ("TE gegen Sektion 8", m.groups(), sec8))
    check("Prozentpunkte unter der Strategie" not in flat["depotcheck"], "altes TE-Format")

    # A1188-14 / C-H355-01: Horizont gemaess Risikoprofil -- ein Wert samt Antwort.
    horizon = {n: set(re.findall(r"(?i)Anlagehorizont gemäss Risikoprofil (\d+ Jahre \(Antwort: [^)]+\)|nicht erfasst)",
                                 flat[n])) for n in ("advisory", "anlagestrategie", "depotcheck")}
    check(all(len(v) == 1 for v in horizon.values()) and len(set().union(*horizon.values())) == 1,
          ("Horizont", horizon))
    if horizon["advisory"]:
        am = re.search(r"\(Antwort: ([^)]+)\)", next(iter(horizon["advisory"])))
        check(am and am.group(1).lower() in flat["risikoprofil"].lower(), ("Antwort im Risikoprofil", horizon))

    # A1188-07: Jahre bis Pensionierung aus Geburtsjahr + Pensionsalter (valuation_date).
    years = oracle["birth_year"] + (67 if persona == "privat" else 63) - oracle["year"]
    check(f"Jahre bis Pensionierung {years} Jahre" in flat["advisory"],
          ("Pensionierung", years, re.findall(r"Jahre bis Pensionierung.{0,20}", flat["advisory"])))

    # A1188-04: Zahlungsfenster der Ziele -- Anlagestrategie wie Bericht, TT.MM.JJJJ.
    try:
        goals_s = _flat(_goal_table(docs["anlagestrategie"])).replace("\u00a0", " ")
    except AssertionError as exc:
        bad.append(str(exc))
        goals_s = ""
    # Fusszeile «Erzeugt: JJJJ-MM-TT» an pk69c (A1188-11); hier nur Tabellen.
    tables = re.sub(r"Erzeugt: \d{4}-\d{2}-\d{2} \d{2}:\d{2}", "", goals_s)
    check(not re.search(r"\d{4}-\d{2}-\d{2}", tables), ("ISO in Ziel-/Cashflowtabelle", re.findall(r".{40}\d{4}-\d{2}-\d{2}", tables)[:3]))
    goals_only = goals_s[goals_s.find("Ihre persönlichen Ziele"):]
    spans_s, spans_b = set(_SPAN.findall(goals_only)), set(_SPAN.findall(flat["advisory"]))
    check(spans_s <= spans_b and (spans_s or persona != "privat"), ("Spannen S gegen B", spans_s, spans_b))
    if persona == "privat":
        check("29.12.2031 – 29.12.2055" in spans_s and "22.12.2056" not in goals_only, ("Pensionsstrom", spans_s))

    # A1188-08: Teilsummen der Vermoegensuebersicht gehen sichtbar auf.
    check(_vermoegensuebersicht_ok(docs["anlagestrategie"]) == [], _vermoegensuebersicht_ok(docs["anlagestrategie"]))

    # Beratungsvermoegen: derselbe Betrag in B, S, D, K und P.
    amounts = {n: set(re.findall(r"Beratungsvermögen:? CHF ([\d']{7,})", flat[n]))
               for n in ("advisory", "anlagestrategie", "depotcheck", "kostenausweis", "portfolio")}
    check(len(set().union(*amounts.values())) == 1, ("Beratungsvermögen", amounts))

    # A1188-13: Backtest auf dem investierten Vermoegen = Strategiebasis der Anlagestrategie.
    base = re.findall(r"Total Anlagestrategie \(Strategiebasis\) 100\.0 % CHF ([\d']+)", flat["anlagestrategie"])
    bt = re.findall(r"Backtest auf dem investierten Vermögen von CHF ([\d']+)", flat["backtest"])
    check(base and bt and set(bt) == set(base), ("Backtest-Basis", base, bt))
    check(re.findall(r"Startkapital: CHF ([\d']+)", flat["backtest"])[:1] == base[:1], ("Startkapital", base))

    # A1188-10: eine Schreibweise fuer Bandbreiten (band_range_text, «9.9–24.8 %»).
    for n in ("advisory", "anlagestrategie", "depotcheck"):
        check(not re.search(r"\d\.\d % [-–] \d+\.\d %", flat[n]), (n, "Bandbreite alt",
                                                                  re.findall(r".{20}\d\.\d % [-–] \d+\.\d %", flat[n])[:3]))
    return bad


@pytest.mark.parametrize("persona", ["stiftung", "gemischt", "privat"])
def test_same_label_same_value_across_seven_documents(session_factory, persona, monkeypatch):  # noqa: F811
    docs, oracle = render_persona(session_factory, persona, monkeypatch)
    assert matrix_problems(docs, oracle, persona) == []


def test_retirement_texts_for_this_year_and_already_retired():
    """A1188-07: 0 = «im laufenden Jahr», negativ = «bereits pensioniert»,
    ohne Beleg «nicht erfasst» -- nie «nicht erfasst» bei erfasstem Pensionsjahr."""
    from core.customer_terms import retirement_years_text

    assert [retirement_years_text(v) for v in (None, 0, -3, 1, 13, "x", True)] == [
        "nicht erfasst", "im laufenden Jahr", "bereits pensioniert", "1 Jahr", "13 Jahre", "nicht erfasst",
        "nicht erfasst"]


@pytest.mark.parametrize("age, expected", [(50, "im laufenden Jahr"), (45, "bereits pensioniert"), (63, "13 Jahre")])
def test_retirement_years_follow_the_bound_valuation_date(session_factory, age, expected):  # noqa: F811
    """A1188-07 (Probe des Pruefers: Jahrgang 1976, Pensionsalter 50 bzw. 45):
    Stichtag ``valuation_date()``, nicht ``date.today()``."""
    from models.clients import Client
    from models.wealth import PlanningAssumption
    from services.advisory_report import _derive_years_to_retirement
    from core.customer_terms import retirement_years_text
    from services.valuation_clock import bound_valuation_date
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, _adv = _foundation(s)
        client = s.get(Client, m.client_id)
        client.date_of_birth = "1976-09-18"
        m.retirement_year = None
        s.query(PlanningAssumption).filter(PlanningAssumption.mandate_id == m.id).update(
            {"retirement_age_primary": age})
        s.flush()
        with bound_valuation_date(date(2026, 12, 30)):
            years = _derive_years_to_retirement(m, client, s)
        with bound_valuation_date(date(2027, 1, 2)):
            later = _derive_years_to_retirement(m, client, s)
    assert retirement_years_text(years) == expected
    assert later == years - 1


def test_risk_horizon_text_names_value_and_answer():
    """A1188-14: Stuetzwert und Antwortband zusammen, sonst nichts erfunden."""
    from core.customer_terms import risk_horizon_text

    assert risk_horizon_text(15, "Mehr als 12 Jahre") == "15 Jahre (Antwort: mehr als 12 Jahre)"
    assert risk_horizon_text(15, "12 Jahre und mehr") == "15 Jahre (Antwort: mehr als 12 Jahre)"
    assert risk_horizon_text(15, None) == "15 Jahre"
    assert risk_horizon_text(None, "Mehr als 12 Jahre") == "nicht erfasst"


def test_vermoegensuebersicht_subtotals_match_their_rows():
    """A1188-08 (Fraction-Orakel): Zeilen je Klasse summieren auf ihr Total,
    die Totale auf 100.00 %, jede Zeile hoechstens 1 Hundertstel vom exakten Wert."""
    import random
    from fractions import Fraction

    from services.pdf.components.vermoegensuebersicht import _shown_hundredths

    # Pruefer-Fall: 16.67 % + 6.67 % neben «Total Liquidität 23.33 %».
    case = {"liquidity": {"Konto": 450_000_00, "Geldmarkt": 180_000_00}, "equities": {"Aktien CH": 2_070_000_00}}
    shown = _shown_hundredths(case)
    assert shown[("liquidity", "Konto")] + shown[("liquidity", "Geldmarkt")] == shown["liquidity"]
    rng = random.Random(4)
    for _ in range(2000):
        buckets = {b: {f"s{i}": rng.randint(1, 10**9) for i in range(rng.randint(1, 4))}
                   for b in rng.sample(["liquidity", "bonds", "equities", "real_estate", "alternatives"], rng.randint(1, 5))}
        shown = _shown_hundredths(buckets)
        total = sum(sum(v.values()) for v in buckets.values())
        assert sum(shown[b] for b in buckets) == 10000
        for b, subs in buckets.items():
            assert sum(shown[(b, k)] for k in subs) == shown[b]
            assert abs(Fraction(sum(subs.values()) * 10000, total) - shown[b]) < 1
            for k, v in subs.items():
                assert abs(Fraction(v * 10000, total) - shown[(b, k)]) < 2


def test_te_largest_contribution_uses_the_shown_deviation():
    """A1188-06: Bericht «−7.4 Pp» (angezeigte Werte) gegen Depotcheck «7.5
    Prozentpunkte» (Rohwerte 74.51 − 67.047). Jetzt dieselbe Zahl und Schreibweise."""
    from types import SimpleNamespace

    from services.depot_check import IST_STATUS_COMPLETE, _tracking_error_block, ist_bucket_display

    # Rohwerte des Pruefers: IST 67.047 % (groesster Rest -> 67.1 %), SOLL 74.51 %:
    # roh 7.463 -> «7.5», angezeigt 67.1 − 74.5 = −7.4 Pp.
    held = {"equities": 670_470, "bonds": 200_100, "liquidity": 129_430}
    buckets = {k: {"ist_rappen": v, "ist_bps": round(v / 100), "soll_bps": s}
               for (k, v), s in zip(held.items(), (7451, 2549, 0))}
    result = {"ist_bewertung_status": IST_STATUS_COMPLETE, "buckets": buckets}
    ta = SimpleNamespace(**{**{f"target_{k}_bps": 0 for k in ("liquidity", "bonds", "equities", "real_estate",
                                                              "alternatives")},
                            "target_equities_bps": 7451, "target_bonds_bps": 2549})
    cma = SimpleNamespace(id="c")

    def fake_te(ist, soll, _cma):
        active = {k: ist.get(k, 0) - soll.get(k, 0) for k in soll}
        return {"te_exante_bps": 300, "beitraege_bps": {"equities": 200, "bonds": 100},
                "aktive_gewichte_bps": active, "bucket_volatilitaet_bps": {}, "correlation_source": "x",
                "correlation_matrix_digest": "d"}

    db = SimpleNamespace(get=lambda _model, _id: cma)
    block = _tracking_error_block(db, result, ta, "c", fake_te, lambda _c: {"cma_id": "c", "cma_hash": "h"})
    shown = ist_bucket_display(buckets, sum(held.values()))["zeilen"]["equities"]
    assert shown["anteil_text"] == "67.1 %" and shown["abweichung_text"].replace("−", "-") == "-7.4 Pp"
    assert block["texte"][1] == f"Grösster Beitrag: Aktien ({shown['abweichung_text']} gegenüber der Strategie)."


def test_ist_donut_is_labelled_ist_and_names_its_basis():
    """A1188-01: der IST-Donut traegt in der Mitte «IST», nicht «Soll-Allokation»,
    und im Titel seine Basis."""
    from reportlab.graphics.shapes import String

    from core.customer_terms import IST_ADVISORY_LABEL
    from services.pdf.components.saa_donut import make_two_donuts_comparison

    comp = make_two_donuts_comparison({"equities": 6000, "bonds": 4000}, {"equities": 7000, "bonds": 3000})[-1]
    left, right = comp._cellvalues[0]

    def strings(block):
        drawing = block._cellvalues[1][0]
        return [c.text for c in drawing.contents if isinstance(c, String)]

    assert strings(left)[-1] == "IST" and strings(right)[-1] == "Soll-Allokation"
    assert IST_ADVISORY_LABEL.upper() in left._cellvalues[0][0].text


def test_anlagestrategie_goal_period_is_the_report_payment_window(session_factory):  # noqa: F811
    """A1188-04: die Zieltabelle der Anlagestrategie nimmt dasselbe Zahlungsfenster
    wie der Bericht (``_goal_date_fields``) -- letzte Zahlung, TT.MM.JJJJ."""
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.valuation_clock import bound_valuation_date
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, adv = _foundation(s)
        _make_privat(s, m, adv)
        with bound_valuation_date(date(2026, 12, 30)):
            data = _build_anlagestrategie_data(m, s)
    periods = {g["name"]: g["period_label"] for g in data.goals_list}
    assert periods["Einkommensbrücke Pension"] == "29.12.2031\u00a0– 29.12.2055", periods
    assert not any(re.search(r"\d{4}-\d{2}-\d{2}", p) for p in periods.values()), periods


@pytest.mark.parametrize("year, expected", [(2026, "im laufenden Jahr"), (2020, "bereits pensioniert"),
                                            (2030, "4 Jahre")])
def test_recorded_retirement_year_in_the_past_or_now_is_not_unrecorded(session_factory, year, expected):  # noqa: F811
    """A1188-07: ein erfasstes ``mandate.retirement_year`` im laufenden Jahr oder
    davor hiess «nicht erfasst»."""
    from models.clients import Client
    from services.advisory_report import _derive_years_to_retirement
    from core.customer_terms import retirement_years_text
    from services.valuation_clock import bound_valuation_date
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, _adv = _foundation(s)
        m.retirement_year = year
        s.flush()
        with bound_valuation_date(date(2026, 12, 30)):
            years = _derive_years_to_retirement(m, s.get(Client, m.client_id), s)
    assert retirement_years_text(years) == expected
