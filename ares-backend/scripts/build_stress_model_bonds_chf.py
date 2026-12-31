"""d1chf3 (H-354 B-1): Baut das Modellpaket «Obligationen Schweiz» fuer den
historischen Stress (``config/stress_model_bonds_chf.json``) aus dem SNB-
Datenportal. Kein Teil des Produkts: das Produkt liest nur die Paketdatei
(Hash-Pin, ``services.market_data.stress_bond_model``) und rechnet die Werte
aus den gespeicherten Renditen selbst nach.

Eingabe: Abruf des Wuerfels ``rendoblid`` (Renditen von Obligationen nach
Schuldnerkategorie, taeglich) als JSON, z. B.

    curl -o rendoblid.json https://data.snb.ch/api/cube/rendoblid/data/json/en
    python scripts/build_stress_model_bonds_chf.py rendoblid.json 2026-12-30 2

Das dritte Argument ist die Paketrevision bei gleichem Datenstand (h357b:
Revision 2 = Schema 2 mit fester Jahresmenge, MAE-Grenze und gebundener
Referenzversion; die Stuetzstellen sind unveraendert).

Je Fenster werden die Stuetzstellen (Fensterbeginn, jedes Monatsende im
Fenster, Fensterende) mit der letzten Beobachtung jeder Kategorie bis zu
diesem Datum gespeichert (Datum und Wert wie publiziert).
"""
from __future__ import annotations

import bisect
import calendar
import json
import sys
from pathlib import Path

CATEGORIES = ("E", "K", "P", "GK", "IKH", "AAA", "AA", "A")
CATEGORY_NAMES = {
    "E": "Eidgenossenschaft",
    "K": "Kantone",
    "P": "Pfandbriefinstitute",
    "GK": "Geschäftsbanken (inkl. Kantonalbanken)",
    "IKH": "Industrie, Kraftwerke und Handel",
    "AAA": "ausländische Schuldner AAA",
    "AA": "ausländische Schuldner AA",
    "A": "ausländische Schuldner A",
}
# Kalibrierung (Kalenderjahre mit veroeffentlichtem Indexwert), Stressphasen.
CALIBRATION_YEARS = tuple(range(2014, 2025))
# Gebundene Fassung des Referenzpakets (Vergleichswerte der Kalibrierung).
REFERENCE_VERSION = "sbi-aaa-bbb-tr.2026-12-29.1"
REFERENCE_SHA256 = "13f34fc4343c6d438d162da5c5d9b2b725271aeae4e252eaa81f699ce9c6903a"
WINDOWS = tuple((f"{y - 1}-12-31", f"{y}-12-31") for y in CALIBRATION_YEARS) + (
    ("2007-12-31", "2008-12-31"),
    ("2008-12-31", "2009-12-31"),
    ("2019-12-31", "2020-03-23"),
)
OUT = Path(__file__).resolve().parents[1] / "config" / "stress_model_bonds_chf.json"


def _grid(start: str, end: str) -> list[str]:
    points = [start]
    y, m = int(start[:4]), int(start[5:7])
    while True:
        m += 1
        if m > 12:
            y, m = y + 1, 1
        month_end = f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
        if month_end >= end:
            break
        points.append(month_end)
    points.append(end)
    return points


def main(src: str, retrieved: str, revision: str = "1") -> None:
    cube = json.loads(Path(src).read_text(encoding="utf-8"))
    series = {}
    for ts in cube["timeseries"]:
        key = ts["metadata"]["key"]
        cat = key.split("{", 1)[1].rstrip("}")
        if cat in CATEGORIES:
            series[cat] = [(v["date"], v["value"]) for v in ts["values"] if v.get("value") is not None]
    windows = []
    for start, end in WINDOWS:
        points = []
        for day in _grid(start, end):
            observed = {}
            for cat in CATEGORIES:
                dates = [d for d, _v in series[cat]]
                i = bisect.bisect_right(dates, day) - 1
                d, v = series[cat][i]
                observed[cat] = [d, repr(float(v))]
            points.append({"date": day, "observed": observed})
        windows.append({"start": start, "end": end, "points": points})
    package = {
        "schema_version": 2,
        "package": "stress-model-bonds-chf",
        "version": f"snb-rendoblid-d7.{retrieved}.{int(revision)}",
        "series_key": "Obligationen_CH_IG",
        "currency": "CHF",
        "method": {
            "kind": "duration_convexity",
            "formula": "je Schritt: y0*dt - D*(y1-y0) + 1/2*C*(y1-y0)^2; Schritte verkettet",
            "modified_duration": "7",
            "convexity": "56",
            "duration_note": "Modifizierte Duration 7 Jahre wie der Index (Anleihen Schweiz, Investment Grade, rund 7 Jahre); Konvexitaet eines Nullkupons mit 7 Jahren T*(T+1) = 56.",
            "day_count": "ACT/365",
            "grid": "Fensterbeginn, jedes Monatsende im Fenster, Fensterende; je Stuetzstelle die letzte Beobachtung bis zu diesem Datum",
            "yield": "Mittel der Renditen aller Kategorien, gleich gewichtet (keine Anpassung an den Index)",
            "max_staleness_days": 10,
            "rounding": "Rendite in Basispunkten, kaufmaennisch gerundet (Haelfte von null weg)",
        },
        "categories": {cat: CATEGORY_NAMES[cat] for cat in CATEGORIES},
        "source": {
            "title": "SNB Datenportal, Renditen von Obligationen nach Schuldnerkategorie (taeglich), Wuerfel rendoblid",
            "series": [f"EPB@SNB.rendoblid{{{cat}}}" for cat in CATEGORIES],
            "locator": "https://data.snb.ch/api/cube/rendoblid/data/json/en",
            "retrieved": retrieved,
            "publisher": "Schweizerische Nationalbank",
        },
        "calibration": {
            # h357b (Codex C-H357-04): feste, lueckenlose Jahresmenge; jedes Jahr
            # braucht ein Kalenderjahresfenster UND einen veroeffentlichten Wert.
            "reference": "veroeffentlichte Jahresrenditen des Index (Referenzpaket), Kalenderjahre 2014-2024",
            "years": list(CALIBRATION_YEARS),
            "reference_package_version": REFERENCE_VERSION,
            "reference_package_sha256": REFERENCE_SHA256,
            "max_abs_deviation_bps": 200,
            "max_mean_abs_deviation_bps": 50,
            "threshold_note": (
                "Je Jahr hoechstens 200 bp Abweichung und im Mittel der Absolutbetraege (MAE) hoechstens "
                "50 bp, exakt gerechnet: Summe der Absolutfehler <= Anzahl Jahre x 50 bp, ohne Rundung. "
                "Der Mittelwert mit Vorzeichen (Bias) wird nur ausgewiesen. Die Schwellen sind "
                "Entwicklungsdiagnostik (nach der Rechnung festgelegt), keine unabhaengige Freigabe; "
                "Kundenwerte erst nach Freigabe (config/stress_model_releases.json)."
            ),
        },
        "review": "Jede Aenderung dieser Datei braucht eine Review im Pull Request (Hash-Pin in services.market_data.stress_bond_model).",
        "windows": windows,
    }
    OUT.write_text(json.dumps(package, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(OUT)


if __name__ == "__main__":
    main(*sys.argv[1:4])
