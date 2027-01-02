"""d1chf3 (H-354 B-1): Baut das Modellpaket «Obligationen Schweiz» fuer den
historischen Stress (``config/stress_model_bonds_chf.json``) aus dem SNB-
Datenportal. Kein Teil des Produkts: das Produkt liest nur die Paketdatei
(Hash-Pin, ``services.market_data.stress_bond_model``) und rechnet die Werte
aus den gespeicherten Renditen selbst nach.

Eingabe: Abruf des Wuerfels ``rendoblid`` (Renditen von Obligationen nach
Schuldnerkategorie, taeglich) als JSON, z. B.

    curl -o rendoblid.json https://data.snb.ch/api/cube/rendoblid/data/json/en
    python scripts/build_stress_model_bonds_chf.py rendoblid.json 2026-12-30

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
WINDOWS = tuple((f"{y - 1}-12-31", f"{y}-12-31") for y in range(2014, 2025)) + (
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


def main(src: str, retrieved: str) -> None:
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
        "schema_version": 1,
        "package": "stress-model-bonds-chf",
        "version": f"snb-rendoblid-d7.{retrieved}.1",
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
            "reference": "veroeffentlichte Jahresrenditen des Index (Referenzpaket), Kalenderjahre 2014-2024",
            "max_abs_deviation_bps": 200,
            "max_abs_mean_deviation_bps": 50,
            "threshold_note": (
                "Je Jahr hoechstens 200 bp Abweichung (rund ein Drittel der Jahresschwankung des Index 2014-2024; "
                "bei 30 % Obligationen hoechstens 0.6 Prozentpunkte im Portfolio) und im Mittel hoechstens 50 bp "
                "(keine systematische Schoenung). Verfehlt die Modellreihe eine Schwelle, rechnet Ares mit ihr nicht."
            ),
        },
        "review": "Jede Aenderung dieser Datei braucht eine Review im Pull Request (Hash-Pin in services.market_data.stress_bond_model).",
        "windows": windows,
    }
    OUT.write_text(json.dumps(package, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(OUT)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
