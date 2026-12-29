"""W4h (H-348, Befunde 2, 6 und 9): Konsistenz ueber Beratungsbericht,
Anlagestrategie, Depotcheck, App und Reporting.

Teil A (rein, ohne Datenbank) prueft die Regeln mit einem unabhaengigen
Orakel (``fractions.Fraction``):

* Bandwort: ob eine Klasse «innerhalb» oder «ausserhalb» heisst, entscheidet
  der ungerundete Anteil ``Bestand / Depotwert`` gegen die Grenzen
  (``core.band_rule``); jede Aussage im Bericht (Erkenntnisse «Asset
  Allocation» und «Alternative Anlagen», Sektion 8) liest dasselbe
  ``in_band`` der Strategiequoten (A318b2 P1-1). Der Depotcheck nennt
  dieselben Worte, solange er nicht ausdruecklich auf die Depotbasis
  umrechnet (H-318b, mit Hinweis «in % des Depotwerts»).
* Balken: die angezeigten Zeilen der Laender-, Sektor- und Waehrungsbalken
  summieren auf genau 100.0 %; was nicht gezeigt wird, steht in einer
  Sammelzeile; ein Betrag > 0 heisst nie «0.0 %».
* Volatilitaet: zwei Kennzahlen, zwei Namen, eine Genauigkeit.

Teil B rendert Beratungsbericht, Anlagestrategie und Depotcheck fuer die
Fixtures foundation und mixed, zieht Zahl-Etikett-Paare aus dem Text und
vergleicht sie ueber die Dokumente (Werkzeug: ``extract_pairs``).
"""
from __future__ import annotations

import random
import re
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLASSES = ("Aktien", "Obligationen", "Immobilien", "Alternative Anlagen", "Liquidität")
KEY_OF = {"Aktien": "equities", "Obligationen": "bonds", "Immobilien": "real_estate",
          "Alternative Anlagen": "alternatives", "Liquidität": "liquidity"}


# --------------------------------------------------------------------------- Teil A: Bandwort

def _oracle_in_band(held: int, depot: int, low_bps: int, high_bps: int) -> bool:
    share = Fraction(held, depot)
    return Fraction(low_bps, 10000) <= share <= Fraction(high_bps, 10000)


def _dc_alt(held: int, depot: int, low: int, high: int, *, strategy_in_band=None, depot_basis=True) -> dict:
    """Depotcheck-Ergebnis mit Alternativen; ``in_band`` aus der Produktregel."""
    from core.band_rule import in_band_amount

    own = in_band_amount(held, depot, low, high)
    info = {"label": "Alternative Anlagen", "ist_rappen": held, "ist_bps": round(held * 10000 / depot),
            "soll_bps": 300, "band_min_bps": low, "band_max_bps": high,
            "in_band": own if strategy_in_band is None else strategy_in_band}
    if depot_basis and strategy_in_band is not None:
        info["depot_basis"] = {"in_band": own, "band_min_bps": low, "band_max_bps": high, "soll_bps": 300}
    rest = {"label": "Aktien", "ist_rappen": depot - held, "ist_bps": 10000 - info["ist_bps"],
            "soll_bps": 9700, "band_min_bps": 0, "band_max_bps": 10000, "in_band": True}
    return {"buckets": {"alternatives": info, "equities": rest}, "total_advisory_wealth_rappen": depot}


def _alt_word(dc: dict) -> str:
    from services.advisory_report import _check_alternative_anlagen

    text = _check_alternative_anlagen(dc)["beurteilung"]
    assert ("innerhalb" in text) != ("ausserhalb" in text), text
    return "innerhalb" if "innerhalb" in text else "ausserhalb"


def test_alternatives_band_word_matches_fraction_oracle_at_both_edges():
    """Beide Grenzen +/- 1 Rappen (Depotwert nicht durch 10'000 teilbar):
    «innerhalb» genau dann, wenn das Orakel im Band sagt. Vorher: eigene
    Schwelle < 15 % -> «innerhalb üblicher Bandbreite» bei 2.5 % und Band 3.0-10.0 %."""
    depot, low, high = 1_578_000_03, 300, 1000
    seen = set()
    for bound in (low, high):
        boundary = depot * bound // 10000
        for held in (boundary - 1, boundary, boundary + 1, boundary + 2):
            expected = "innerhalb" if _oracle_in_band(held, depot, low, high) else "ausserhalb"
            seen.add(expected)
            assert _alt_word(_dc_alt(held, depot, low, high)) == expected, (bound, held)
    assert seen == {"innerhalb", "ausserhalb"}


@pytest.mark.parametrize("strategy_in_band", [True, False])
def test_alternatives_row_says_what_section_7_and_8_say(strategy_in_band):
    """Zeile «Alternative Anlagen», Zeile «Asset Allocation» und Sektion 8
    lesen dasselbe ``in_band`` der Strategie -- die Depotbasis des Depotchecks
    (anderes Urteil) zieht nicht in den Bericht (A318b2 P1-1)."""
    from services.advisory_report import _build_asset_allocation, _check_asset_allocation

    dc = _dc_alt(29_000_00, 1_000_000_00, 300, 1000, strategy_in_band=strategy_in_band)
    dc["buckets"]["alternatives"]["depot_basis"]["in_band"] = not strategy_in_band
    from core.customer_terms import ALT_FINDING_TEXTS
    from services.advisory_report import _check_alternative_anlagen

    word = "innerhalb" if strategy_in_band else "ausserhalb"
    assert _alt_word(dc) == word
    case = "in_band" if strategy_in_band else "out_of_band"
    assert _check_alternative_anlagen(dc)["beurteilung"] == ALT_FINDING_TEXTS[case].format(x="2.9 %")
    row = _check_asset_allocation(dc, None)["beurteilung"]
    assert (("Alternative Anlagen" in row) and ("ausserhalb" in row)) is (not strategy_in_band), row
    items = {it["key"]: it for it in _build_asset_allocation(dc)["items"]}
    assert items["alternatives"]["in_band"] is strategy_in_band


def test_alternatives_without_band_verdict_never_says_innerhalb():
    """Ohne Bandurteil (``in_band`` None, z. B. Strategie veraltet): kein
    «innerhalb», keine Ampel «OK»."""
    from services.advisory_report import _check_alternative_anlagen

    dc = _dc_alt(25_000_00, 1_000_000_00, 300, 1000)
    dc["buckets"]["alternatives"]["in_band"] = None
    out = _check_alternative_anlagen(dc)
    assert out["bewertung"] == "nicht_beurteilbar"
    assert "innerhalb" not in out["beurteilung"] and "ausserhalb" not in out["beurteilung"]


def test_alternatives_cap_is_exact_on_rappen():
    """«über 25 %» nur, wenn der ungerundete Anteil 25 % uebersteigt (± 1 Rappen)."""
    from services.advisory_report import _check_alternative_anlagen

    depot = 1_000_000_01
    for held in (depot // 4, depot // 4 + 1):
        dc = _dc_alt(held, depot, 0, 4000)
        over = Fraction(held, depot) > Fraction(1, 4)
        assert ("über 25" in _check_alternative_anlagen(dc)["beurteilung"]) is over, held


def test_section8_ist_from_depot_check_display_soll_from_strategy():
    """Sektion 8: IST wie die Depotcheck-Tabelle (``ist_anzeige``), SOLL die
    Strategiequote, Abweichung aus den angezeigten Werten -- nie der Zieltext
    der Depotbasis."""
    from services.advisory_report import _build_asset_allocation

    dc = _dc_alt(25_000_00, 1_000_000_00, 300, 1000)
    dc["ist_anzeige"] = {"zeilen": {"alternatives": {"anteil_text": "2.6 %", "ziel_text": "2.9 %",
                                                     "abweichung_text": "-0.3 Pp"}}}
    item = {it["key"]: it for it in _build_asset_allocation(dc)["items"]}["alternatives"]
    assert (item["ist_text"], item["soll_text"], item["drift_text"]) == ("2.6 %", "3.0 %", "-0.4 Pp")


# --------------------------------------------------------------------------- Teil A: Balken

def _pct_tenths(text: str) -> int:
    m = re.fullmatch(r"[<>]? ?(\d+)\.(\d) %", text)
    assert m, text
    return int(m.group(1)) * 10 + int(m.group(2))


def _rows(weights, labels=None):
    from core.bucket_apportionment import exposure_rows
    from core.customer_terms import EXPOSURE_ROW_TERMS

    return exposure_rows(weights, labels, **EXPOSURE_ROW_TERMS)


@pytest.mark.parametrize("seed", range(40))
def test_exposure_rows_sum_to_100_and_match_fraction_oracle(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 25)
    weights = {f"L{i:02d}": rng.choice([0, 1, 2, 3, 4, 7, 40, 120, 333, 999, 2500]) for i in range(n)}
    if not any(weights.values()):
        weights["L00"] = 10000
    rows = _rows(weights)
    positive = sorted(((k, v) for k, v in weights.items() if v > 0), key=lambda kv: (-kv[1], kv[0]))
    total = sum(v for _, v in positive)
    assert len(rows) == min(len(positive), 12)
    assert sum(r["zehntel"] for r in rows) == 1000  # Summe der Anzeige genau 100.0 %
    shown = positive if len(positive) <= 12 else positive[:11]
    rest = sum(v for _, v in positive[11:]) if len(positive) > 12 else None
    for row, (key, value) in zip(rows, shown):
        assert (row["label"], row["bps"]) == (key, value)
    if rest is not None:
        assert rows[-1]["sammelzeile"] and rows[-1]["bps"] == rest
    for row in rows:
        exact = Fraction(row["bps"] * 1000, total)
        # groesster Rest: weniger als 1 Zehntel neben dem exakten Wert; Ausnahme
        # nur die Sichtbarkeit (ein Wert > 0 erhaelt mindestens 1 Zehntel) und
        # die Abgabe dafuer durch die groesste Zeile.
        assert abs(row["zehntel"] - exact) < 1 + sum(1 for r in rows if Fraction(r["bps"] * 1000, total) < 1)
        assert row["zehntel"] >= 1
        assert row["text"] != "0.0 %"
        assert (row["text"] == "< 0.1 %") is (exact < 1), (row, exact)


@pytest.mark.parametrize("small, text", [(9, "< 0.1 %"), (10, "0.1 %"), (11, "0.1 %")])
def test_exposure_share_below_one_tenth_is_marked_exactly(small, text):
    """«< 0.1 %» genau dann, wenn der ungerundete Anteil unter 0.1 % liegt
    (Grenze exakt: 10 von 10'000 sind 0.1 %)."""
    rows = {r["label"]: r for r in _rows({"A": 10000 - small, "B": small})}
    assert (Fraction(small, 10000) < Fraction(1, 1000)) is (text == "< 0.1 %")
    assert rows["B"]["text"] == text


def test_exposure_rest_row_names_unassigned_only_when_contained():
    from core.customer_terms import EXPOSURE_REST_LABEL, EXPOSURE_REST_UNASSIGNED_LABEL

    weights = {f"L{i:02d}": 700 - i for i in range(13)}
    assert _rows(weights)[-1]["label"] == EXPOSURE_REST_LABEL
    weights["nicht zugeordnet"] = 1
    assert _rows(weights)[-1]["label"] == EXPOSURE_REST_UNASSIGNED_LABEL
    big = {"nicht zugeordnet": 5000, **{f"L{i:02d}": 300 - i for i in range(13)}}
    assert _rows(big)[0]["label"] == "nicht zugeordnet"  # in den ersten elf: eigene Zeile
    assert _rows(big)[-1]["label"] == EXPOSURE_REST_LABEL


def test_measured_int4b_country_vector_now_sums_to_100():
    """Laendervektor der Fixture foundation (int4b: 12 Balken, Summe 97.2 %)."""
    soll = {"CH": 5192, "US": 2231, "RoW": 650, "Global": 300, "GB": 300, "JP": 260, "FR": 230, "DE": 195,
            "CN": 105, "NL": 100, "EU": 100, "IN": 70, "KR": 60, "TW": 55, "CA": 40, "AU": 35, "CH2": 30,
            "SE": 20, "DK": 15, "NO": 7, "FI": 4}
    rows = _rows(soll)
    assert sum(_pct_tenths(r["text"]) for r in rows) == 1000
    assert rows[-1]["sammelzeile"]


def test_advisory_columns_sum_to_100_with_drift_from_shown_values():
    from services.advisory_report import _apply_share_texts

    items = [{"ist_bps": i, "soll_bps": s} for i, s in
             [(1924, 1325), (1278, 1731), (803, 951), (884, 1953), (876, 741), (482, 1497), (357, 288),
              (241, 198), (318, 551), (191, 276), (644, 512), (2002, 0)]]  # int4b mixed: IST 99.9 %, SOLL 100.3 %
    _apply_share_texts(items)
    assert sum(_pct_tenths(it["ist_text"]) for it in items) == 1000
    assert sum(_pct_tenths(it["soll_text"]) for it in items) == 1000
    for it in items:
        diff = _pct_tenths(it["ist_text"]) - _pct_tenths(it["soll_text"])
        assert it["drift_text"] == ("+" if diff > 0 else "-" if diff < 0 else "") + \
            f"{abs(diff) // 10}.{abs(diff) % 10} Pp"


def test_app_reads_server_rows_and_has_no_own_rounding():
    """App (Classic): Balken aus ``exposure_anzeige`` -- kein ``slice(0, 10)``
    und keine eigene Prozentformatierung mehr."""
    src = (ROOT / "ares-desktop/frontend/ares-main-12.js").read_text(encoding="utf-8")
    body = src[src.index("function dcRenderExposureList("):src.index("function dcRenderTopPositions(")]
    assert "slice(" not in body and "fmtPct" not in body and "row.text" in body
    assert "d.exposure_anzeige" in src


def test_report_band_status_has_no_second_rule():
    """Reporting (React): Bandstatus nur aus ``in_band`` des Servers."""
    src = (ROOT / "ares-desktop/frontend/reporting/src/components/BarChartIstSoll.tsx").read_text(encoding="utf-8")
    body = src[src.index("export function bandStatus("):src.index("export function BarChartIstSoll(")]
    assert "<=" not in body and "band_min_bps" not in body
    page = (ROOT / "ares-desktop/frontend/reporting/src/pages/AssetAllocation.tsx").read_text(encoding="utf-8")
    assert "in_band: it.in_band" in page and "soll_text: it.soll_text" in page


# --------------------------------------------------------------------------- Teil A: Volatilitaet

def test_volatility_names_are_one_source_in_every_channel():
    from core.customer_terms import (MAX_DRAWDOWN_SIMULATED_LABEL, RISK_KPI_DECIMALS, VOLATILITY_MODEL_LABEL,
                                     VOLATILITY_SIMULATED_LABEL)

    assert VOLATILITY_MODEL_LABEL != VOLATILITY_SIMULATED_LABEL and RISK_KPI_DECIMALS == 2
    from services.pdf.components.static_texts import kennzahlen_definitions

    glossary = dict(kennzahlen_definitions())["Standardabweichung"]
    assert f"«{VOLATILITY_MODEL_LABEL}»" in glossary and f"«{VOLATILITY_SIMULATED_LABEL}»" in glossary
    react = (ROOT / "ares-desktop/frontend/reporting/src/pages/Ausgangslage.tsx").read_text(encoding="utf-8")
    assert f"'{VOLATILITY_SIMULATED_LABEL}'" in react and f"'{MAX_DRAWDOWN_SIMULATED_LABEL}'" in react
    assert "'Erw. Volatilität'" not in react and "'Max Drawdown'" not in react
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert f">{VOLATILITY_SIMULATED_LABEL}</td>" in html
    app = (ROOT / "ares-desktop/frontend/ares-main-12.js").read_text(encoding="utf-8")
    assert f"abMetricBox('{VOLATILITY_MODEL_LABEL}'" in app
    # kein Rueckfall der simulierten Zeile auf die Modell-Volatilitaet
    assert "mc.target_volatility_1y_bps:result.expected_volatility_bps" not in app
    for rel in ("services/pdf/documents/advisory_report.py", "services/pdf/components/depotcheck_soll.py"):
        src = (ROOT / "ares-backend" / rel).read_text(encoding="utf-8")
        assert "Erw. Volatilität" not in src and "ERWARTETE VOLATILITÄT" not in src, rel


# --------------------------------------------------------------------------- Teil B: Dokumente

PCT = r"[−-]?\d+\.\d+ ?%"


def _flat(text: str) -> str:
    return " ".join(text.replace("\u2212", "-").split())


def extract_pairs(text: str) -> dict[str, set[str]]:
    """Werkzeug: Zahl-Etikett-Paare eines Dokuments (Text flach, Minus normiert)."""
    flat = _flat(text)
    patterns = {
        "Volatilität (Modell)": rf"VOLATILITÄT \(MODELL\) ({PCT})",
        "Volatilität 1 Jahr (simuliert)": rf"Volatilität 1 Jahr \(simuliert\) ({PCT})",
        "Erwartete Rendite": rf"ERWARTETE RENDITE(?: P\.A\.)? ({PCT})",
        "VaR 95": rf"(?:VaR 95 ?%|VAR 95%|VALUE-AT-RISK 95%) ({PCT})",
        "Max. Drawdown": rf"(?:MAX\. DRAWDOWN \(MEDIAN, SIMULIERT\)|Max\. Drawdown \(Median, simuliert\)|MAX\. DRAWDOWN) ({PCT})",
        "Risikobehafteter Anteil": rf"Risikobehafteter Anteil ({PCT})",
        "TER der Empfehlung": rf"Produktkosten \(gewichtete TER\) jährlich ({PCT})",
        "TER des heutigen Depots": rf"(?:LAUFENDE PRODUKTKOSTEN \(TER\)|Laufende Produktkosten \(TER\) des heutigen Depots) ({PCT})",
    }
    out: dict[str, set[str]] = {}
    for name, pattern in patterns.items():
        for m in re.finditer(pattern, flat, flags=re.IGNORECASE if name == "Volatilität (Modell)" else 0):
            out.setdefault(name, set()).add(m.group(1).replace(" ", ""))
    return out


def band_statements(advisory: str, depotcheck: str | None) -> dict[str, set[str]]:
    """Werkzeug: jede Bandaussage je Klasse (Beratungsbericht; Depotcheck nur,
    wenn er nicht auf die Depotbasis umrechnet)."""
    flat_a = _flat(advisory)
    said: dict[str, set[str]] = {c: set() for c in CLASSES}
    m = re.search(r"Asset Allocation (?:\S+ ){1,2}?(?:\d+ Anlageklassen? liegen ausserhalb des Bandes|"
                  r"\d+ Anlageklasse\(n\) ausserhalb des Bandes): (.*?)\.", flat_a)
    out = {x.strip() for x in m.group(1).split(",")} if m else set()
    for c in CLASSES:
        said[c].add("ausserhalb" if c in out else "innerhalb")
    m = re.search(r"Folgende Anlageklassen liegen ausserhalb des Toleranzbandes: (.*?)\. Eine", flat_a)
    out8 = {x.strip() for x in m.group(1).split(",")} if m else set()
    for c in CLASSES:
        said[c].add("ausserhalb" if c in out8 else "innerhalb")
    m = re.search(r"Alternative Anlagen (?:\S+ ){1,2}?Anteil \S+ ?%,? (innerhalb|ausserhalb)", flat_a)
    assert m, "Zeile «Alternative Anlagen» der Erkenntnisse nicht gefunden"
    said["Alternative Anlagen"].add(m.group(1))
    if depotcheck is None:
        return said
    flat_d = _flat(depotcheck)
    table = flat_d[flat_d.index("ANLAGEKLASSEN HEUTE, ZIEL UND ABWEICHUNG"):]
    for c in CLASSES:
        m = re.search(re.escape(c) + r" CHF [\d']+ .*?(im Band|ausserhalb)", table)
        assert m, c
        said[c].add("innerhalb" if m.group(1) == "im Band" else "ausserhalb")
    return said


def _page_pct_sum(pages: list[str], title: str) -> int | None:
    for page in pages:
        lines = [x.strip() for x in page.splitlines()]
        if title in lines:
            start = lines.index(title)
            # Wert am Zeilenende, mit oder ohne Etikett davor (pypdf-Versionen trennen verschieden)
            vals = [m.group(1) for x in lines[start:] if (m := re.search(r"(?:^|\s)((?:[<>] )?\d+\.\d %)$", x))]
            return sum(_pct_tenths(v) for v in vals)
    return None


def _bar_column_sums(pages: list[str], kicker: str, title: str) -> tuple[int, int] | None:
    for page in pages:
        lines = [x.strip() for x in page.splitlines()]
        if kicker in lines and title in lines:
            ist = [_pct_tenths(m) for m in re.findall(r"IST {1,2}([<>]? ?\d+\.\d %)", page)]
            soll = [_pct_tenths(m) for m in re.findall(r"SOLL ([<>]? ?\d+\.\d %)", page)]
            return sum(ist), sum(soll)
    return None


def _render(session_factory, case):
    from io import BytesIO

    from pypdf import PdfReader

    from routers.pdf_reports import get_advisory_report_pdf, get_anlagestrategie_pdf, get_depotcheck_pdf
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis
    from tests.test_h318b_depotcheck import _mixed_case

    def pages(pdf: bytes) -> list[str]:
        return [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages]

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A[:3]) if case == "foundation" else _mixed_case(s)
        _snap, ana = _snapshot_and_analysis(s, m, adv)
        out = {"depotcheck": pages(get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=ana["analysis_snapshot_id"],
                                                      db=s, current_user=adv).body)}
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        out["advisory"] = pages(get_advisory_report_pdf(m.id, request=_request(), db=s, current_user=adv).body)
        out["anlagestrategie"] = pages(get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body)
    return out


from tests.test_h306_dc_rechnung import session_factory  # noqa: E402,F401  (Fixture)


@pytest.mark.parametrize("case", ["foundation", "mixed"])
def test_documents_agree_on_bands_bars_and_metrics(session_factory, case):  # noqa: F811
    docs = _render(session_factory, case)
    text = {name: "\n".join(p) for name, p in docs.items()}

    # 1) Bandwort: jede Aussage je Klasse gleich (Bericht 7 + 8 + Zeile
    # Alternative; Depotcheck, ausser er rechnet erklaert auf die Depotbasis um)
    said = band_statements(text["advisory"], None)
    assert {c: v for c, v in said.items() if len(v) != 1} == {}, said
    both = band_statements(text["advisory"], text["depotcheck"])  # Depotcheck: ein Wort je Klasse lesbar
    if "Ziel, Abweichung und Bandbreite in % des Depotwerts" not in _flat(text["depotcheck"]):
        assert both == said, both
    assert "Bandbreite in % des Depotwerts" not in _flat(text["advisory"])  # Bericht: Strategiequoten

    # 2) Balken: Summe der Anzeige genau 100.0 %
    for title in ("Länderallokation", "Sektorallokation", "Währungsallokation"):
        assert _page_pct_sum(docs["depotcheck"], title) == 1000, title
    for kicker, title in (("Sektion 8", "Asset Allocation"), ("Sektion 9", "Risikowährungen"),
                          ("Sektion 10", "Diversifikation Branchen")):
        sums = _bar_column_sums(docs["advisory"], kicker, title)
        assert sums is not None and sums == (1000, 1000), (title, sums)

    # 3) Kennzahlen: ein Wert je Etikett ueber alle Dokumente, kein altes Etikett
    pairs: dict[str, set[str]] = {}
    for name in text:
        for label, values in extract_pairs(text[name]).items():
            pairs.setdefault(label, set()).update(values)
    assert {k: v for k, v in pairs.items() if len(v) > 1} == {}, pairs
    assert {"Volatilität (Modell)", "Volatilität 1 Jahr (simuliert)", "VaR 95", "Erwartete Rendite",
            "TER der Empfehlung", "TER des heutigen Depots"} <= set(pairs), pairs
    for name, body in text.items():
        flat = _flat(body)
        assert "Erw. Volatilität" not in flat and "ERWARTETE VOLATILITÄT" not in flat, name
        assert "üblicher Bandbreite" not in flat and "Gewichtete TER" not in flat, name
