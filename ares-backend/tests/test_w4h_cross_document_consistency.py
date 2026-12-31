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
    band = f"Strategie: {word} der Bandbreite 3.0–10.0\u00a0%"  # Basis sichtbar (Runde 2)
    assert _check_alternative_anlagen(dc)["beurteilung"] == ALT_FINDING_TEXTS[case].format(x="2.9 %", band=band)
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


@pytest.mark.parametrize("basis, label, note", [("strategy", "Strategie", ""),
                                                  ("depot", "Heutiges Depot", " (in % des Depotwerts)")])
def test_every_band_statement_names_its_basis(basis, label, note):
    """Runde 2: jede Bandaussage traegt ihre Basis und ihre Bandbreite."""
    from core.customer_terms import band_list_statement, band_statement

    assert band_statement(basis, True, 500, 2000) == f"{label}: innerhalb der Bandbreite 5.0–20.0\u00a0%{note}"
    assert band_statement(basis, False, 490, 1940) == f"{label}: ausserhalb der Bandbreite 4.9–19.4\u00a0%{note}"
    assert band_statement(basis, None, 500, 2000) is None
    assert band_list_statement(basis, []).startswith(f"{label}{note}: ")
    assert band_list_statement(basis, [("Aktien", 6000, 7500, None)]) == (
        f"{label}{note}: 1 Anlageklasse ausserhalb der Bandbreite: Aktien (60.0–75.0\u00a0%).")


def test_depot_check_statements_follow_their_own_basis():
    """Runde 2: Depotcheck je Klasse mit seiner Basis -- Depotbasis, wo sie gilt
    (Wort aus deren ``in_band``), sonst Strategie (Wort aus dem Bucket)."""
    from core.customer_terms import bucket_band_statements

    buckets = {
        "real_estate": {"in_band": True, "band_min_bps": 500, "band_max_bps": 2000, "ist_bps": 2000,
                        "depot_basis": {"in_band": False, "band_min_bps": 490, "band_max_bps": 1940}},
        "bonds": {"in_band": True, "band_min_bps": 1000, "band_max_bps": 2500, "ist_bps": 2000},
    }
    out = bucket_band_statements(buckets, {"real_estate": {"anteil_text": "20.0 %"}})
    assert (out["real_estate"]["basis_label"], out["real_estate"]["wort"]) == ("Heutiges Depot", "ausserhalb")
    assert out["real_estate"]["text"] == "Heutiges Depot: ausserhalb der Bandbreite 4.9–19.4\u00a0% (in % des Depotwerts)"
    assert (out["bonds"]["basis_label"], out["bonds"]["wort"]) == ("Strategie", "innerhalb")


@pytest.mark.parametrize("held, edge", [
    (200_000_01, "knapp über der Grenze von 20.0 %"),   # 20.000001 %: angezeigt 20.0 %, ungerundet ausserhalb
    (200_499_99, "knapp über der Grenze von 20.0 %"),   # 20.04999 %: angezeigt 20.0 %
    (200_500_00, None),                                 # 20.05 %: angezeigt 20.1 %, verschieden von der Grenze
    (200_000_00, None),                                 # genau 20 %: innerhalb
    (49_999_99, "knapp unter der Grenze von 5.0 %"),    # 4.99999 %: angezeigt 5.0 %
    (49_500_00, "knapp unter der Grenze von 5.0 %"),    # 4.95 %: kaufmaennisch angezeigt 5.0 %
    (49_000_00, None),                                  # 4.9 %: angezeigt 4.9 %, verschieden von der Grenze
])
def test_edge_note_when_shown_value_equals_rounded_bound(held, edge):
    """Grenzwort aus ungerundeten Werten (Fraction-Orakel); steht der angezeigte
    Anteil auf der gerundeten Grenze, nennt der Satz «knapp über/unter …»."""
    from core.bucket_apportionment import share_text
    from core.customer_terms import band_edge_text, band_statement

    depot, low, high = 1_000_000_00, 500, 2000
    in_band = _oracle_in_band(held, depot, low, high)
    shown = share_text(held, depot, (held * 1000 * 2 + depot) // (2 * depot))
    ist_bps = round(held * 10000 / depot)
    got = band_edge_text(in_band, low, high, ist_bps=ist_bps, shown_text=shown)
    bound = "20.0 %" if 2 * held * 10000 >= depot * (low + high) else "5.0 %"
    oracle = (f"knapp {'über' if bound == '20.0 %' else 'unter'} der Grenze von {bound}"
              if not in_band and shown == bound else None)
    assert got == oracle
    if edge is not None:
        assert got == edge
    text = band_statement("strategy", in_band, low, high, ist_bps=ist_bps, shown_text=shown)
    assert ("ausserhalb" in text) is (not in_band) and (("knapp" in text) is (oracle is not None))


def test_one_label_for_median_return_and_var_in_every_channel():
    """Runde 2: «Rendite p.a. (Median, simuliert)» und «VaR 95 %» als einzige Etiketten."""
    from core.customer_terms import MEDIAN_RETURN_SIMULATED_LABEL, VAR_LABEL
    from tests.monolith_source import read_monolith_bundle

    assert (MEDIAN_RETURN_SIMULATED_LABEL, VAR_LABEL) == ("Rendite p.a. (Median, simuliert)", "VaR 95 %")
    sources = {rel: (ROOT / rel).read_text(encoding="utf-8") for rel in (
        "ares-backend/services/pdf/components/risiko_metriken.py",
        "ares-backend/services/pdf/components/sollist_vergleich.py",
        "ares-backend/services/pdf/components/depotcheck_soll.py",
        "ares-backend/services/pdf/documents/advisory_report.py",
        "ares-desktop/frontend/reporting/src/pages/Ausgangslage.tsx")}
    sources["app"] = read_monolith_bundle()
    for rel, src in sources.items():
        for old in ('"Median CAGR"', '"Rendite p.a. (Median)"', '"Median-Rendite (simuliert)"', "'Median-Rendite (simuliert)'",
                    '"VaR 95%"', '"VALUE-AT-RISK 95%"', ">VaR 95% (1J)<", "Rendite p.a. (Median, zeitgewichtet)",
                    "'Median-Rendite '", ">Median CAGR<"):  # W4h3: Legacy-Demo
            assert old not in src, (rel, old)
    assert f"'{MEDIAN_RETURN_SIMULATED_LABEL}'" in sources["ares-desktop/frontend/reporting/src/pages/Ausgangslage.tsx"]
    assert f">{MEDIAN_RETURN_SIMULATED_LABEL}<" in sources["app"] and f">{VAR_LABEL}<" in sources["app"]


_APP_PCT = re.compile(r"\+\s*'%'|\+\s*\"%\"|'%\s[A-Za-zäöüÄÖÜ]|\d%\s?[A-Za-zäöü(<]|\d%['\"]"
                      r"|\}%|\+\s*'%\)'|\+\s*\"%\)\"")  # W4h4 A1188-09: `${x}%`, + '%)'
_CSS = re.compile(r"width|left:|right:|top:|height|color-mix|gradient|transform|opacity|%;|style\.|font-size|"
                  r"margin|padding|flex|translate|keyframes|max-width|max-height|min-width|min-height|cutout|u00a0")


def app_pct_hits(src: str, *, skip: set | None = None) -> list[str]:
    found = []
    for n, line in enumerate(src.splitlines(), 1):
        if line.lstrip().startswith("//") or (skip and line in skip):
            continue
        for m in _APP_PCT.finditer(line):
            ctx = line[max(0, m.start() - 60):m.end() + 20]
            if not _CSS.search(ctx):
                found.append(f"{n}: {ctx.strip()[:100]}")
    return found


def test_app_shows_no_percent_without_space():
    """Runde 2 (Guard): sichtbare Prozentzahlen der App mit Leerzeichen («65.3 %»);
    CSS-Breiten und das Rundungsmodul (eigener Trenner) ausgenommen."""
    from tests.monolith_source import read_frontend_sources, rounding_module_source

    rounding = set(rounding_module_source().replace("\r\n", "\n").splitlines())
    assert app_pct_hits(read_frontend_sources(), skip=rounding) == []


def test_customer_texts_in_code_have_no_percent_without_space():
    """Runde 2 (Guard): Kundentexte der Erkenntnisse und Depotcheck-Hinweise."""
    for rel in ("services/advisory_report.py", "services/depot_check.py"):
        src = (ROOT / "ares-backend" / rel).read_text(encoding="utf-8")
        assert not re.search(r"\}%", src), rel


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
        "VaR 95": rf"(?:VaR 95 ?%|VALUE-AT-RISK 95 ?%) ({PCT})",  # W4h4: jede Schreibweise (IGNORECASE)
        "Max. Drawdown": rf"(?:MAX\. DRAWDOWN \(MEDIAN, SIMULIERT\)|Max\. Drawdown \(Median, simuliert\)|MAX\. DRAWDOWN) ({PCT})",
        "Risikobehafteter Anteil": rf"Risikobehafteter Anteil ({PCT})",
        "TER der Empfehlung": rf"Produktkosten \(gewichtete TER\) jährlich ({PCT})",
        "TER des heutigen Depots": rf"(?:LAUFENDE PRODUKTKOSTEN \(TER\)|Laufende Produktkosten \(TER\) des heutigen Depots) ({PCT})",
    }
    out: dict[str, set[str]] = {}
    for name, pattern in patterns.items():
        for m in re.finditer(pattern, flat, flags=re.IGNORECASE if name in ("Volatilität (Modell)", "VaR 95") else 0):
            out.setdefault(name, set()).add(m.group(1).replace(" ", ""))
    return out


_LIST = r"(?:alle Anlageklassen innerhalb der Bandbreite|\d+ Anlageklassen? ausserhalb der Bandbreite: ((?:[^()]+\([^()]*\)(?:, )?)+))\."


def _list_out(group: str | None) -> set[str]:
    return {x.strip() for x in re.findall(r"(?:^|, )([^(),]+?) \(", group or "")}


def band_statements(advisory: str) -> dict[str, set[str]]:
    """Werkzeug: jede Bandaussage des Beratungsberichts je Klasse -- jede traegt
    die Basis «Strategie:» (Erkenntnisse «Asset Allocation» und «Alternative
    Anlagen», Sektion 8 Einordnung und Balken)."""
    flat_a = _flat(advisory)
    said: dict[str, set[str]] = {c: set() for c in CLASSES}
    m7 = re.search(r"Asset Allocation (?:\S+ ){1,2}?Strategie: " + _LIST, flat_a)
    m8 = re.search(r"EINORDNUNG Strategie: " + _LIST, flat_a)
    assert m7 and m8, "Sammelaussage mit Basis nicht gefunden"
    for m in (m7, m8):
        out = _list_out(m.group(1))
        for c in CLASSES:
            said[c].add("ausserhalb" if c in out else "innerhalb")
    m = re.search(r"Alternative Anlagen (?:\S+ ){1,2}?Anteil \S+ %; Strategie: (innerhalb|ausserhalb) der", flat_a)
    assert m, "Zeile «Alternative Anlagen» der Erkenntnisse nicht gefunden"
    said["Alternative Anlagen"].add(m.group(1))
    sec8 = flat_a[flat_a.index("Sektion 8 Asset Allocation"):flat_a.index("EINORDNUNG", flat_a.index("Sektion 8 Asset Allocation"))]
    for c in CLASSES:
        m = re.search(re.escape(c) + r" IST +\S+ % SOLL \S+ % \S+ Pp( Strategie: ausserhalb)?", sec8)
        assert m, (c, sec8)
        said[c].add("ausserhalb" if m.group(1) else "innerhalb")
    return said


def depot_check_statements(depotcheck: str) -> dict[str, set[tuple[str, str]]]:
    """Werkzeug: Bandaussagen des Depotchecks je Klasse als (Basis, Wort) --
    Tabelle «Anlageklassen heute» und Hinweise."""
    flat_d = _flat(depotcheck)
    said: dict[str, set[tuple[str, str]]] = {c: set() for c in CLASSES}
    table = flat_d[flat_d.index("ANLAGEKLASSEN HEUTE, ZIEL UND ABWEICHUNG"):]
    head = re.search(r"Status(?: \((Strategie|Heutiges Depot)\))? ", table)
    assert head, table[:400]
    for c in CLASSES:
        m = re.search(re.escape(c) + r" CHF [\d']+ .*?(innerhalb|ausserhalb)(?: (Strategie|Heutiges Depot))?", table)
        assert m, (c, table[:600])
        basis = m.group(2) or head.group(1)
        assert basis, (c, "Bandwort ohne Basis")
        said[c].add((basis, m.group(1)))
    for m in re.finditer(r"- ([A-Za-zäöüÄÖÜ ]+), Anteil \S+ % – (Strategie|Heutiges Depot): (innerhalb|ausserhalb) der", flat_d):
        said[m.group(1).strip()].add((m.group(2), m.group(3)))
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


def _render_pdfs(session_factory, case):
    """PDF-Bytes der drei Dokumente und die API-Antwort des Depotchecks (derselbe
    Analyse-Snapshot wie das Depotcheck-PDF) samt Strategie-Buckets."""
    from routers.allocation import get_depot_check
    from routers.pdf_reports import get_advisory_report_pdf, get_anlagestrategie_pdf, get_depotcheck_pdf
    from services.depot_check import compute_depot_check
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _request, _seed, _snapshot_and_analysis
    from tests.test_h318b_depotcheck import _mixed_case

    with session_factory() as s:
        m, adv = _seed(s, HOLD_A, EXT_A[:3]) if case == "foundation" else _mixed_case(s)
        _snap, ana = _snapshot_and_analysis(s, m, adv)
        out = {"depotcheck": get_depotcheck_pdf(m.id, _request(), analysis_snapshot_id=ana["analysis_snapshot_id"],
                                                db=s, current_user=adv).body}
        api = get_depot_check(m.id, analysis_snapshot_id=ana["analysis_snapshot_id"], db=s, current_user=adv)
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        out["advisory"] = get_advisory_report_pdf(m.id, request=_request(), db=s, current_user=adv).body
        out["anlagestrategie"] = get_anlagestrategie_pdf(m.id, _request(), db=s, current_user=adv).body
        api["_strategie_buckets"] = (compute_depot_check(s, m) or {}).get("buckets") or {}
    return out, api


def _render(session_factory, case):
    from io import BytesIO

    from pypdf import PdfReader

    pdfs, api = _render_pdfs(session_factory, case)
    return {name: [p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages] for name, pdf in pdfs.items()}, api


from tests.test_h306_dc_rechnung import session_factory  # noqa: E402,F401  (Fixture)


@pytest.mark.parametrize("case", ["foundation", "mixed"])
def test_documents_agree_on_bands_bars_and_metrics(session_factory, case):  # noqa: F811
    docs, api = _render(session_factory, case)
    text = {name: "\n".join(p) for name, p in docs.items()}

    # 1) Bandwort je Basis (Koordinator Runde 2, P2-8 bleibt): der Bericht spricht
    # fuer die Strategie, der Depotcheck je Klasse fuer seine Basis -- beide
    # gegen das Orakel ihrer Basis, und fuer dieselbe Basis dasselbe Wort.
    from core.customer_terms import BAND_BASIS_LABELS

    label_of = {v: k for k, v in KEY_OF.items()}
    strategy = {label_of[k]: ("innerhalb" if b["in_band"] else "ausserhalb")
                for k, b in api["_strategie_buckets"].items() if k in label_of and b.get("in_band") is not None}
    said = band_statements(text["advisory"])
    assert {c: v for c, v in said.items() if v != {strategy[c]}} == {}, (said, strategy)
    depot = {label_of[k]: (v["basis_label"], v["wort"]) for k, v in api["band_aussagen"].items() if v.get("wort")}
    dsaid = depot_check_statements(text["depotcheck"])
    assert {c: v for c, v in dsaid.items() if v != {depot[c]}} == {}, (dsaid, depot)
    for c, (basis, word) in depot.items():
        if basis == BAND_BASIS_LABELS["strategy"]:
            assert word == strategy[c], c  # dieselbe Basis, dasselbe Wort
    for name in ("advisory", "depotcheck"):
        flat = _flat(text[name])
        assert not re.search(r"des Toleranzbandes|ausserhalb des Bandes|Toleranzband:|im Band\b", flat), name

    # 1b) C-H355-01: Horizonte -- gleiches Etikett, gleicher Wert; kein Horizont ohne Etikett
    horizon = {name: set(re.findall(r"(?i)Anlagehorizont gemäss Risikoprofil (\d+ Jahre|nicht erfasst)", _flat(body)))
               for name, body in text.items()}
    assert len(set().union(*horizon.values())) == 1 and all(horizon.values()), horizon
    assert re.findall(r"Jahre bis Pensionierung (\d+ Jahre|nicht erfasst)", _flat(text["advisory"])), "Pensionierung"
    for name, body in text.items():
        assert not re.search(r"(?i)Anlagehorizont(?: \(Risikoprofil\))? \d+ Jahre", _flat(body)), name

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
    # W4h4 (A1188-02): der VaR steht in allen drei Dokumenten und wird ueberall erkannt.
    assert all("VaR 95" in extract_pairs(text[n]) for n in ("advisory", "anlagestrategie", "depotcheck")), {
        n: sorted(extract_pairs(text[n])) for n in text}
    assert {"Volatilität (Modell)", "Volatilität 1 Jahr (simuliert)", "VaR 95", "Erwartete Rendite",
            "TER der Empfehlung", "TER des heutigen Depots"} <= set(pairs), pairs
    for name, body in text.items():
        flat = _flat(body)
        # W4h3: kein Enum-Rohwert; ISO-Daten/Hashes an pk69c (A1188-11), dort scharf.
        assert raw_enum_hits(body, internal_ids=False) == [], (name, raw_enum_hits(body, internal_ids=False))
        assert not re.search(r"(?i)toleranzb", flat), name  # W4h4 A1188-03: ein Begriff im PDF
        # Runde 2 (Guard): keine Prozentzahl ohne Leerzeichen in den Kunden-PDFs
        assert not re.search(r"\d%", flat), (name, re.findall(r".{0,30}\d%", flat)[:5])
        assert "Erw. Volatilität" not in flat and "ERWARTETE VOLATILITÄT" not in flat, name
        assert "üblicher Bandbreite" not in flat and "Gewichtete TER" not in flat, name


# --------------------------------------------------------------------------- H-355 (Codex)
def _backtest_pdf_text(soll, benchmark, resolution):
    import datetime as _dt
    from io import BytesIO

    from pypdf import PdfReader

    from services.pdf.base import BacktestData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 12, 21), base_currency="CHF")
    data = BacktestData(
        mandate_number="M-1", initial_value_rappen=1_000_000_00, soll_weights_bps=soll,
        start_year=2010, end_year=2022, resolution_used=resolution,
        soll_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_600_000_00)],
        soll_metrics={"cagr_bps": 370, "vol_bps": 900, "max_drawdown_bps": 1200, "years_count": 13},
        benchmark_weights_bps=benchmark,
        benchmark_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_500_000_00)],
    )
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages).split())


def _summary_pcts(flat: str, head: str) -> list[str]:
    part = flat.split(head + ":", 1)[1]
    for stop in ("Benchmark:", "Auflösung:"):
        part = part.split(stop, 1)[0]
    return re.findall(r"(\d+(?:\.\d+)?) %", part)


@pytest.mark.parametrize("weights, shown", [
    # C-H355-04: einzeln gerundet 75+11+9+3+3 = 101 %
    ({"equities": 7451, "bonds": 1059, "real_estate": 926, "alternatives": 300, "liquidity": 264},
     ["74.5", "10.6", "9.3", "3.0", "2.6"]),
    # einzeln gerundet 33+33+33 = 99 %
    ({"equities": 3334, "bonds": 3333, "real_estate": 3333}, ["33.4", "33.3", "33.3"]),
    # kleine Position und Gleichstand
    ({"equities": 4995, "bonds": 4995, "liquidity": 10}, None),
    ({"equities": 6000, "bonds": 4000}, ["60.0", "40.0"]),
])
@pytest.mark.parametrize("resolution", ["annual", "monthly"])
def test_backtest_weight_summaries_add_up_to_100_in_the_pdf(weights, shown, resolution):
    """C-H355-04: SOLL und Vergleich im echten Backtest-PDF summieren auf genau
    100.0 % (Orakel: Summe der Anzeige; Lage: groesster Rest); beide Aufloesungen."""
    from fractions import Fraction

    flat = _backtest_pdf_text(weights, dict(weights), resolution)
    for head in ("SOLL", "Benchmark"):
        pcts = _summary_pcts(flat, head)
        assert sum(Fraction(x) for x in pcts) == 100, (head, pcts)
        assert len(pcts) == len(weights), (head, pcts)
        for x, bps in zip(pcts, [weights[k] for k in weights]):
            assert abs(Fraction(x) * 100 - bps) < 10, (x, bps)  # hoechstens 0.1 Pp vom Rohwert
        if shown:
            assert pcts == shown, pcts


def test_incomplete_weight_vectors_are_not_silently_normalised():
    """C-H355-04: summiert ein Vektor nicht auf 100 %, zeigt die Anzeige die
    exakten Werte (Summe = echte Summe), keine stille Normalisierung."""
    from core.bucket_apportionment import weights_texts
    from services.backtest_strategy import _weights_summary

    assert weights_texts({"a": 6000, "b": 3900}) == {"a": "60.00 %", "b": "39.00 %"}
    assert weights_texts({"a": 6000, "b": 4100}) == {"a": "60.00 %", "b": "41.00 %"}
    assert _weights_summary([{"label": "Aktien", "weight_bps": 7451}, {"label": "Obligationen", "weight_bps": 1059},
                             {"label": "Immobilien", "weight_bps": 926}, {"label": "Alternative", "weight_bps": 300},
                             {"label": "Liquidität", "weight_bps": 264}]) == (
        "Aktien 74.5 % · Obligationen 10.6 % · Immobilien 9.3 % · Alternative 3.0 % · Liquidität 2.6 %")


@pytest.mark.parametrize("bench, strat, gap", [(5000, 7001, "20.01"), (7001, 5000, "20.01"), (5000, 7000, None),
                                               (5000, 6999, None), (2999, 5000, "20.01"), (10000, 1500, "85.00")])
def test_benchmark_gap_note_shows_numbers_that_prove_the_statement(bench, strat, gap):
    """C-H355-06: «50.00 % gegenüber 70.01 % … 20.01 Prozentpunkte» (vorher
    «50 % gegenüber 70 % … über 20 Prozentpunkte»); beide Richtungen, Trigger unveraendert."""
    from services.backtest_strategy import _suitability_warning

    text = _suitability_warning(bench, strat)
    assert (text is not None) is (gap is not None)
    if text:
        b, s = (f"{v // 100}.{v % 100:02d} %" for v in (bench, strat))
        assert f"Aktienanteil des Benchmarks {b} gegenüber {s} in der Strategie" in text
        assert f"(Abweichung {gap} Prozentpunkte, über 20 Prozentpunkte)" in text
        assert Fraction_gap(text) > 20


def Fraction_gap(text):  # noqa: N802
    from fractions import Fraction

    return Fraction(re.search(r"Abweichung (\d+\.\d+) Prozentpunkte", text).group(1))


def test_horizon_texts_never_invent_a_value():
    """C-H355-01: ohne Beleg «nicht erfasst», nie 0 oder 10."""
    from core.customer_terms import years_text

    assert [years_text(x) for x in (13, 1, 0, None, -3, "x", True)] == [
        "13 Jahre", "1 Jahr", "nicht erfasst", "nicht erfasst", "nicht erfasst", "nicht erfasst", "nicht erfasst"]


def test_horizon_components_show_not_recorded_when_missing():
    from services.pdf.components.depotcheck_soll import make_risk_kpis
    from services.pdf.components.risikoprofil_box import make_risikoprofil_box
    from services.pdf.documents.advisory_report import _build_client_info_block, make_advisory_styles
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    def text(flowables):
        buf = BytesIO()
        SimpleDocTemplate(buf).build(list(flowables))
        return " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(buf.getvalue())).pages).split())

    kpis = text([make_risk_kpis("Ausgewogen", {"investment_horizon_years": None})])
    assert "ANLAGEHORIZONT GEMÄSS RISIKOPROFIL" in kpis and "nicht erfasst" in kpis and "0 Jahre" not in kpis
    box = text(make_risikoprofil_box(score_x10=50, profile_label="Ausgewogen", horizon_years=None,
                                     mandate_type="Anlageberatung"))
    assert "ANLAGEHORIZONT GEMÄSS RISIKOPROFIL" in box and "nicht erfasst" in box
    info = text([_build_client_info_block(
        {"jahre_bis_pensionierung": None, "anlagehorizont_risikoprofil_jahre": None}, make_advisory_styles())])
    assert info.count("nicht erfasst") == 2 and "Jahre bis Pensionierung" in info


def test_three_horizons_stay_apart_in_the_advisory_report(session_factory):  # noqa: F811
    """C-H355-01: Pensionierung 13 J., Risikoprofil 15 J., Lebensdauerplanung 45
    Kalenderjahre -- jede Groesse unter ihrem Etikett, keine unter einer anderen."""
    from datetime import date

    from services.advisory_report import compute_advisory_report
    from tests.test_h306_dc_rechnung import _foundation

    with session_factory() as s:
        m, adv = _foundation(s)
        m.retirement_year = date.today().year + 13
        m.life_expectancy_year = date.today().year + 44
        s.commit()
        info = compute_advisory_report(s, m, advisor=adv)["ausgangslage"]["client_info"]
    assert info["jahre_bis_pensionierung"] == 13
    assert info["anlagehorizont_risikoprofil_jahre"] == 15
    assert "anlagehorizont_jahre" not in info  # das gemischte Feld gibt es nicht mehr


def test_retirement_years_without_evidence_are_not_recorded(session_factory, monkeypatch):  # noqa: F811
    """C-H355-01: ohne Pensionsjahr «nicht erfasst», nie die Lebensdauerplanung
    (45 Kalenderjahre) oder der Modellhorizont."""
    from datetime import date

    from services.advisory_report import compute_advisory_report
    from tests.test_h306_dc_rechnung import _foundation

    # ohne Pensionsjahr: «nicht erfasst», nie die Lebensdauerplanung (45 J.) oder der Modellhorizont
    import services.advisory_report as ar

    monkeypatch.setattr(ar, "_retirement_year_from_planning", lambda *_a, **_k: None)
    with session_factory() as s:
        m, adv = _foundation(s)
        m.retirement_year = None
        m.life_expectancy_year = date.today().year + 45
        s.commit()
        info = compute_advisory_report(s, m, advisor=adv)["ausgangslage"]["client_info"]  # neue DB je Test
    assert info["jahre_bis_pensionierung"] is None and info["anlagehorizont_risikoprofil_jahre"] == 15


# --------------------------------------------------------------------------- W4h3: Enum-Rohwerte
#: Rohwerte aus Enums (Aufloesung, Frequenz, Basis, Modus, Status), die nie im
#: Kundentext stehen duerfen -- dazu jedes snake_case-Token.
RAW_ENUM_VALUES = (
    "annual", "annually", "monthly", "daily", "weekly", "quarterly", "yearly", "semiannual", "illiquid", "unknown",
    "strategy", "stochastic", "shadow", "jaehrlich", "halbjaehrlich", "vierteljaehrlich",
    "woechentlich", "taeglich", "zielbetraege", "income", "expense", "true", "false", "none", "nan",
)
#: Nur kleingeschrieben ein Rohwert (gross ist es ein deutsches Wort: «Depot»).
RAW_ENUM_LOWER_ONLY = ("depot",)
#: W4h4 (A1188-09): snake_case in jeder Schreibweise (HOUSE_MATRIX), camelCase,
#: kebab-case innerhalb einer Zeile (Silbentrennung am Zeilenende ausgenommen),
#: «null» als Tabellenwert, «n/a», «einmalig_».
_SNAKE = re.compile(r"\b[A-Za-z]+(?:_[A-Za-z0-9]+)+\b|\beinmalig_")
_CAMEL = re.compile(r"\b[a-z]{2,}[A-Z][A-Za-z]*\b")
_KEBAB = re.compile(r"\b[a-z]{2,}(?:-[a-z]{2,})+\b")
_NULL = re.compile(r"(?:^|[:·|/(]\s*)null\b|\bnull\s*(?:$|[·|)])", re.IGNORECASE | re.MULTILINE)
_NA = re.compile(r"(?<![\w/])n/a(?![\w/])", re.IGNORECASE)
#: Interne Kennungen (ISO-Datum, Hash) -- an pk69c (A1188-11); hier nur erkannt.
_INTERNAL_IDS = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b[0-9a-f]{12,}\b")
#: Gewollte Woerter: Produktnamen (Fondsuniversum der Fixtures), Fachbegriffe.
_ALLOWED_CAMEL = {"iShares", "eBanking"}
_ALLOWED_KEBAB = {"ex-ante", "ex-post"}  # Fachbegriffe (Kostenausweis, Tracking Error)


def raw_enum_hits(text: str, *, internal_ids: bool = True) -> list[str]:
    """Rohwerte im Kundentext -- jede Schreibweise (W4h4: auch ``.upper()``-Etiketten)."""
    flat = _flat(text)
    hits = [m.group(0) for m in _SNAKE.finditer(flat)]
    hits += [m.group(0) for m in _CAMEL.finditer(flat) if m.group(0) not in _ALLOWED_CAMEL]
    for line in text.splitlines():
        hits += [m.group(0) for m in _KEBAB.finditer(line) if m.group(0) not in _ALLOWED_KEBAB]
    hits += [m.group(0).strip(" :·|/()") for m in _NULL.finditer(text.replace("\u2212", "-"))]
    hits += [m.group(0) for m in _NA.finditer(flat)]
    hits += [w for w in RAW_ENUM_VALUES
             if re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", flat, flags=re.IGNORECASE)]
    hits += [w for w in RAW_ENUM_LOWER_ONLY if re.search(r"(?<![\w-])" + re.escape(w) + r"(?![\w-])", flat)]
    if internal_ids:
        hits += [m.group(0) for m in _INTERNAL_IDS.finditer(flat)]
    return hits


def test_raw_enum_guard_controls():
    assert raw_enum_hits("Auflösung: monthly") == ["monthly"]
    assert raw_enum_hits("Kosten gross_of_mandate_fees") == ["gross_of_mandate_fees"]
    assert raw_enum_hits("Auflösung: monatlich · Heutiges Depot · Strategie: innerhalb") == []


@pytest.mark.parametrize("resolution, word", [("annual", "jährlich"), ("monthly", "monatlich"), ("daily", "täglich")])
def test_backtest_resolution_is_german_and_no_raw_enum_in_the_pdf(resolution, word):
    """W4h3: «Auflösung: monthly» war Englisch im Kunden-PDF."""
    flat = _backtest_pdf_text({"equities": 6000, "bonds": 4000}, {"equities": 6000, "bonds": 4000}, resolution)
    assert f"Auflösung: {word}" in flat
    assert raw_enum_hits(flat, internal_ids=False) == [], raw_enum_hits(flat, internal_ids=False)


def test_frequency_and_resolution_labels_translate_every_raw_value():
    from core.customer_terms import FREQUENCY_LABELS, backtest_resolution_label, frequency_label

    for raw, shown in FREQUENCY_LABELS.items():
        assert frequency_label(raw) == shown and not raw_enum_hits(shown)
        assert frequency_label(raw.upper()) == shown
    assert frequency_label(None) == "-" and frequency_label("", empty="nicht erfasst") == "nicht erfasst"
    assert frequency_label("alle zwei Jahre") == "alle zwei Jahre"  # freier Text bleibt
    assert [backtest_resolution_label(v) for v in ("annual", "monthly", "daily", "x", None)] == [
        "jährlich", "monatlich", "täglich", "nicht angegeben", "nicht angegeben"]


def test_further_customer_pdfs_carry_no_raw_enum_value(session_factory):  # noqa: F811
    """W4h3-Waechter auch fuer Risikoprofil, Portfolio und Kostenausweis (Fall «mixed»)."""
    from io import BytesIO

    from pypdf import PdfReader

    from routers.pdf_reports import get_cost_disclosure_pdf, get_portfolio_pdf, get_risikoprofil_pdf
    from services.recommendation_release_gate import mandate_tenant_id
    from tests.client_onboarding_fixture import ensure_test_legal_profile, satisfy_contract_layer
    from tests.test_h306_dc_rechnung import _request
    from tests.test_h318b_depotcheck import _mixed_case

    with session_factory() as s:
        m, adv = _mixed_case(s)
        ensure_test_legal_profile(s, mandate_tenant_id(s, m))
        satisfy_contract_layer(s, m)
        s.commit()
        bodies = {name: fn(m.id, _request(), db=s, current_user=adv).body for name, fn in (
            ("risikoprofil", get_risikoprofil_pdf), ("portfolio", get_portfolio_pdf),
            ("kostenausweis", get_cost_disclosure_pdf))}
    for name, pdf in bodies.items():
        text = " ".join((p.extract_text() or "") for p in PdfReader(BytesIO(pdf)).pages)
        assert raw_enum_hits(text, internal_ids=False) == [], (name, raw_enum_hits(text, internal_ids=False))
        assert not re.search(r"(?i)toleranzb", text), name  # W4h4 A1188-03


_JS_COMMENT = re.compile(r"/\*.*?\*/|(?<![:'\"\\])//[^\n]*", re.DOTALL)
_JS_JOIN = re.compile(r"(['\"`])\s*\+\s*\1")
_JS_LITERAL = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|`(?:[^`\\]|\\.)*`|>[^<>{}\n]+<")
_TOLERANZ = re.compile(r"toleranzb", re.IGNORECASE)


def _decode_js(lit: str) -> str:
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), lit)


def python_literal_texts(src: str) -> list[tuple[int, str]]:
    """Alle String-Literale eines Moduls -- benachbarte Literale verbunden
    (``ast`` fuegt ``"Toleranz" "bändern"`` zusammen), Escapes aufgeloest;
    Docstrings ausgenommen."""
    import ast

    tree = ast.parse(src)
    docstrings = {id(n.value) for n in ast.walk(tree)  # Docstrings und Attribut-Doku (Ausdrucksanweisung)
                  if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            out.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            out.append((node.lineno, "".join(v.value for v in node.values
                                             if isinstance(v, ast.Constant) and isinstance(v.value, str))))
    return out


def js_literal_texts(src: str) -> list[str]:
    """Sichtbare Texte einer JS/TSX-Quelle: Kommentare entfernt, ``'a' + 'b'``
    verbunden, ``\\u00e4`` aufgeloest, auch JSX-Text zwischen Tags."""
    code = _JS_JOIN.sub("", _JS_COMMENT.sub("", src))
    return [_decode_js(m.group(0)) for m in _JS_LITERAL.finditer(code)]


def toleranz_hits(name: str, src: str) -> list[str]:
    """W4h4 (A1188-03/-09): «Toleranzband» in jeder Schreibweise und Zerlegung."""
    texts = ([t for _n, t in python_literal_texts(src)] if name.endswith(".py") else js_literal_texts(src))
    # Ausnahme: Frage 11 des Risikoprofils (Verlusttoleranz), kein Allokationsband.
    return [t[:120] for t in texts if _TOLERANZ.search(t) and "Frage 11" not in t]


def test_one_band_term_bandbreite_in_app_and_backend_texts():
    """W4h3: App sagte «Toleranzband», PDF «Bandbreite» -- ein Begriff: «Bandbreite».
    W4h4: Literale verbunden, gross/klein egal, Kommentare statt Zeilenanfaenge ausgenommen."""
    from tests.monolith_source import read_frontend_sources

    reporting = ROOT / "ares-desktop" / "frontend" / "reporting" / "src"
    sources = [("app.js", read_frontend_sources())]
    sources += [(p.name, p.read_text(encoding="utf-8")) for p in sorted(reporting.rglob("*.tsx"))
                if ".test." not in p.name]
    sources += [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for d in ("services", "core", "routers")
                for p in sorted((ROOT / "ares-backend" / d).rglob("*.py"))]
    hits = [(name, h) for name, text in sources for h in toleranz_hits(name, text)]
    assert hits == [], hits


def test_guards_catch_the_reviewer_bypasses():
    """W4h4 (A1188-09): die 15 Umgehungen des Pruefers (B1-B8, T1-T4, P1-P3) sind rot."""
    for probe in ("AUFLÖSUNG: MONTHLY", "Auflösung: Monthly", "Quelle HOUSE_MATRIX", "Quelle houseMatrix",
                  "Quelle house-matrix", "Wert NaN % · null", "Erzeugt 2026-12-30 · 097705eb7a3f", "Audit: n/a"):
        assert raw_enum_hits(probe), probe
    assert raw_enum_hits("Erzeugt 2026-12-30 · 097705eb7a3f", internal_ids=False) == []  # pk69c-Ausnahme benannt
    for probe in ('x = ("inklusive Toleranz"\n     "bändern und Risikobudget.")', 'x = "TOLERANZBAND"',
                  'x = (\n- 1,\n"Toleranzband")', 'x = "Toleranzb\\u00e4nder"'):
        assert toleranz_hits("probe.py", probe), probe
    for probe in ("var a = 'inklusive Toleranz' + 'bändern';", "el.textContent = 'TOLERANZBAND';",
                  "var t = 'Toleranzb\\u00e4nder';", "return <b>Toleranzband</b>;"):
        assert toleranz_hits("probe.js", probe), probe
    for probe in ("return `${v.toFixed(1)}%`;", "return '(' + v + '%)';", "return 'max-Gewicht ' + v + '%';"):
        assert app_pct_hits(probe), probe
    # Gegenproben: richtige Texte bleiben gruen.
    assert raw_enum_hits("Auflösung: monatlich · Heutiges Depot · ist sie null oder positiv, steht 0.00 %") == []
    assert toleranz_hits("ok.py", '"Bandbreite"  # Toleranzband im Kommentar') == []
    assert app_pct_hits("el.style.width = v + '%';") == [] and app_pct_hits("return v + ' %';") == []


def test_anlagestrategie_horizon_has_no_default_ten(session_factory):  # noqa: F811
    """W4h3: ``horizon_years`` war immer 10 (Mandate tragen kein Horizontfeld).
    Jetzt nur der Risikoprofil-Horizont; ohne Wert None."""
    import dataclasses

    from routers.pdf_reports import _build_anlagestrategie_data
    from services.pdf.base import AnlagestrategieData
    from tests.test_h306_dc_rechnung import _foundation

    field = {f.name: f for f in dataclasses.fields(AnlagestrategieData)}["horizon_years"]
    assert field.default is None
    with session_factory() as s:
        m, _adv = _foundation(s)
        data = _build_anlagestrategie_data(m, s)
    assert data.horizon_years == data.investment_horizon_years == 15


def test_cost_tables_translate_raw_frequency_values():
    """W4h3: Turnus aus Enum/Erfassung («annual», «monthly», «jaehrlich») erscheint
    in Depotcheck-Kostentabelle, Kostenausweis und Retrozessionszeile deutsch."""
    from reportlab.platypus import Table

    from services.cost_disclosure import calculate_cost_disclosure
    from services.pdf.components import kostenausweis
    from services.pdf.components.depotcheck_soll import make_cost_table

    costs = {"cost_items": [
        {"label": "Vermögensverwaltung", "frequency": "annual", "rate_bps": 100, "amount_rappen": 10_000},
        {"label": "Depotgebühr", "frequency": "monthly", "rate_bps": 10, "amount_rappen": 1_000},
        {"label": "Ausgabe", "frequency": "einmalig", "rate_bps": 5, "amount_rappen": 500}], "totals": {}}
    table = make_cost_table(costs)
    assert isinstance(table, Table)
    cells = [str(getattr(c, "text", c)) for row in table._cellvalues[1:4] for c in row[1:2]]
    assert cells == ["jährlich", "monatlich", "einmalig"], cells
    assert [kostenausweis._frequency_label(v) for v in ("jaehrlich", "annual", "monthly", None)] == [
        "jährlich", "jährlich", "monatlich", "—"]
    data = calculate_cost_disclosure(
        advisory_wealth_rappen=100_000_000, positions=[{"amount_rappen": 50_000_000, "ter_bps": 20}],
        fee_model={"default_advisory_fee_bps": 75},
        inducements=[{"amount_rappen": 10_000, "frequency": "monthly", "reimbursed_to_client": True, "provider": "X"}])
    retro = [i for i in data["cost_items"] if i["category"] == "Vergütungen von Dritten"]
    assert [i["frequency"] for i in retro] == ["monatlich"] and retro[0]["included_in_total"] is False


# --------------------------------------------------------------------------- W4h3: Ziel und Horizont
def test_pension_stream_end_is_not_a_payment_and_the_horizon_covers_the_last_payment():
    """Bildpruefung Sektion 11: «Prognosehorizont bis Ende 2055 … letztes datiertes
    Ziel» neben «Pension 22.12.2056». Das Datum ist das ENDE des Stroms (Start
    29.12.2031 jaehrlich); die letzte Zahlung ist der 29.12.2055 -- im Horizont."""
    from datetime import date
    from types import SimpleNamespace

    from core.customer_terms import goal_date_text
    from services.cashflow_timeline import recurring_due_span
    from services.portfolio_engine_mc_simulation import _simulation_horizon_derivation
    from services.valuation_clock import bound_valuation_date

    goal = SimpleNamespace(goal_type="Pensionsausgabe", target_amount_rappen=24_000_00, frequency="jährlich",
                           start_date="2031-12-29", target_date="2056-12-22", is_ongoing=0, horizon_years=0)
    with bound_valuation_date(date(2026, 12, 30)):
        first, last = recurring_due_span(frequency="jährlich", start_date=date(2031, 12, 29),
                                         end_date=date(2056, 12, 22), base_year=2026)
        horizon = _simulation_horizon_derivation([goal], None)
    assert (first, last) == (date(2031, 12, 29), date(2055, 12, 29))
    assert horizon["years"] == 30 and "bis Ende 2055" in horizon["sentence"], horizon
    assert "der letzten Fälligkeit der Ziele" in horizon["sentence"] and "datierten Ziel" not in horizon["sentence"]
    assert goal_date_text("2056-12-22", first.isoformat(), last.isoformat()) == "29.12.2031\u00a0– 29.12.2055"
    assert goal_date_text("2036-12-27") == "27.12.2036" and goal_date_text("") == "—"
    # Monatlich, Ende vor dem Ankertag: letzte Zahlung im Vormonat.
    assert recurring_due_span(frequency="monatlich", start_date=date(2027, 1, 31), end_date=date(2027, 3, 30),
                              base_year=2026) == (date(2027, 1, 31), date(2027, 2, 28))


def test_goal_after_the_simulated_horizon_is_not_rated_reachable(session_factory, monkeypatch):  # noqa: F811
    """W4h3: ein Ziel nach dem (bisherigen) Horizontende ist «ausserhalb Horizont»
    und «nicht bewertet», nie «erreichbar» -- in Bericht und PDF-Tabelle."""
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.platypus import SimpleDocTemplate

    import services.advisory_report as ar
    from services.pdf.documents.advisory_report import _goals_table
    from services.pdf.documents.advisory_report import make_advisory_styles
    from tests.test_h306_dc_rechnung import _foundation

    real = ar._build_monte_carlo_paths_section
    with session_factory() as s:
        m, adv = _foundation(s)
        full = ar._build_goal_based_investing(s, m)
        # Faecher des alten Laufs: 10 Kalenderjahre 2026-2035.
        monkeypatch.setattr(ar, "_build_monte_carlo_paths_section",
                            lambda db, mandate: {**real(db, mandate), "horizon_years": 10})
        short = ar._build_goal_based_investing(s, m)
    by_label = {g["label"]: g for g in short["goals"]}
    before = {g["label"]: g for g in full["goals"]}
    pension = by_label["Einkommensbrücke Pension"]
    assert before["Einkommensbrücke Pension"]["status"] != "ausserhalb_horizont"
    assert pension["payment_last_date"] == "2042-01-01" and pension["date_text"] == "01.01.2033\u00a0– 01.01.2042"
    assert pension["status"] == "ausserhalb_horizont" and pension["probability_bps"] is None
    assert pension["outside_simulation_horizon"] is True and pension["goal_shortfall"] is None
    for label in ("Eigenmittel Ferienhaus 2028", "Familienvermögen 2035"):  # bis 2035 unveraendert
        assert by_label[label]["status"] == before[label]["status"], label
    buf = BytesIO()
    SimpleDocTemplate(buf).build([_goals_table(short["goals"], make_advisory_styles())])
    text = _flat(" ".join(p.extract_text() or "" for p in PdfReader(BytesIO(buf.getvalue())).pages))
    row = text[text.index("Einkommensbrücke Pension"):text.index("Mindestrendite")]
    assert "ausserhalb Horizont" in row and "nicht bewertet" in row and "erreichbar" not in row, row
    assert "01.01.2033 – 01.01.2042" in text.replace("\u00a0", " ") and "31.12.2042" not in text
