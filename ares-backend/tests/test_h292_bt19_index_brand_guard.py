"""H-292 BT-19 / Entscheid D7: keine geschuetzten Indexnamen Dritter in App
und Kunden-PDF.

Die Benchmark-Auswahl des Strategie-Backtests nannte Indexmarken Dritter
(Labels der Sub-Asset-Benchmarks, Vorgaben, Hilfetexte), obwohl Lizenz und
Herkunft nicht belegt sind und die Daten teils andere Proxy-Reihen sind.
Ares zeigt neutrale Bezeichnungen, z. B. «Aktien Welt (Proxy)».

Wie die uebrigen Marken-Guards enthaelt dieser Test die verbotenen Namen
nicht im Klartext: jedes Muster ist mit einer Zeichenklasse aufgebrochen
(z. B. ``M[S]CI``), sodass der Quelltext des Guards selbst nicht trifft.

Geltungsbereich:
* alle Nicht-Vendor-Frontendquellen der Berater-App (Monolith-Bundle +
  eigenstaendige Module) und die Quellen der Reporting-App (ohne Tests,
  Testfixtures und generierte API-Typen);
* alle Kunden-PDF-Module (``services/pdf``).
Der Referenzzinssatz-Name (Muster ``_RATE_NAME``) ist nur im Backtest-Teil
verboten: als Hypothekarart («… / variabel») ist er eine Produktbezeichnung
und nicht Gegenstand von BT-19.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.monolith_source import read_frontend_sources, read_monolith_bundle

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "ares-desktop" / "frontend"
REPORTING_SRC = FRONTEND / "reporting" / "src"
PDF_DIR = REPO / "ares-backend" / "services" / "pdf"

# Index-Marken, die BT-19 in der Benchmark-Auswahl gefunden hat (aufgebrochen).
INDEX_BRANDS = re.compile(
    r"M[S]CI"
    r"|S&(?:amp;)?[P] ?500"
    r"|Russel[l] ?2000"
    r"|Stox[x] ?600"
    r"|\bSP[I](?: Extra)?\b"
    r"|\bSM[I]\b"
)
_RATE_NAME = re.compile(r"\bSARO[N]\b")


def _hits(pattern: re.Pattern, text: str) -> list[str]:
    return sorted(set(m.group(0) for m in pattern.finditer(text)))


def _reporting_sources() -> str:
    parts = []
    for path in sorted(REPORTING_SRC.rglob("*")):
        if path.suffix not in {".ts", ".tsx", ".js", ".jsx", ".css", ".html"}:
            continue
        rel = path.relative_to(REPORTING_SRC).as_posix()
        if ".test." in path.name or rel.startswith(("test/", "api/generated/")):
            continue
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _backtest_ui_sections() -> str:
    bundle = read_monolith_bundle()
    start = bundle.index("var BT_SUB_ASSET_CATALOG")
    end = bundle.index("function btSetHorizonPreset", start)
    h_start = bundle.index('id="bt-start-year"')
    h_end = bundle.index('id="bt-fee-benchmark"', h_start)
    return bundle[start:end] + "\n" + bundle[h_start:h_end]


def test_no_third_party_index_brands_in_frontend_sources():
    hits = _hits(INDEX_BRANDS, read_frontend_sources())
    assert hits == [], f"Indexmarken Dritter in der Berater-App: {hits}"


def test_no_third_party_index_brands_in_reporting_app():
    hits = _hits(INDEX_BRANDS, _reporting_sources())
    assert hits == [], f"Indexmarken Dritter in der Reporting-App: {hits}"


def test_no_third_party_index_brands_in_customer_pdf_modules():
    hits = {}
    for path in sorted(PDF_DIR.rglob("*.py")):
        found = _hits(INDEX_BRANDS, path.read_text(encoding="utf-8"))
        if found:
            hits[path.relative_to(PDF_DIR).as_posix()] = found
    assert hits == {}, f"Indexmarken Dritter in Kunden-PDF-Modulen: {hits}"


def test_backtest_benchmark_selection_has_no_reference_rate_brand():
    hits = _hits(_RATE_NAME, _backtest_ui_sections()) + _hits(INDEX_BRANDS, _backtest_ui_sections())
    assert hits == [], f"Backtest-Benchmark-Auswahl nennt Marken Dritter: {hits}"


def test_backtest_catalog_uses_neutral_proxy_labels():
    section = _backtest_ui_sections()
    # D1-8/D1-9: Bezeichnungen aus core.customer_terms.SUB_ASSET_CLASS_LABELS.
    assert "['Aktien_Welt','Aktien','Aktien Welt (Industrieländer)']," in section
    assert "['Liquiditaet_CHF','Liquiditaet','Geldmarkt Schweiz']," in section
    assert "btSetSubAssetPreset('ch100')" in section
    # Vorgabe-Schluessel und Knopf zeigen auf dieselbe Funktion
    assert "if(preset === 'ch100'){" in section


def test_gegenprobe_patterns_detect_the_old_labels():
    # Die alten Labels werden zur Laufzeit zusammengesetzt (kein Klartext im Guard).
    old = [
        "Aktien Welt (" + "MS" + "CI World)",
        "Aktien US Large Cap (S&" + "P 500)",
        "Aktien US Small Cap (Rus" + "sell 2000)",
        "Aktien EU Large Cap (Sto" + "xx 600)",
        "Aktien CH Small/Mid Cap (SP" + "I Extra)",
        ">100% SM" + "I</button>",
    ]
    for label in old:
        assert INDEX_BRANDS.search(label), label
    assert _RATE_NAME.search("Liquidität CHF (SA" + "RON)")
    # keine Fehltreffer auf neutralen Texten oder Bezeichnern
    for neutral in ("Aktien Welt (Industrieländer)", "equitiesSmid", "smid", "SMIC", "Geldmarkt Schweiz",
                    "Aktien Schweiz (Gesamtmarkt)"):
        assert not INDEX_BRANDS.search(neutral) and not _RATE_NAME.search(neutral), neutral
