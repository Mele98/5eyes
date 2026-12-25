"""H-317b: SNB-Monatsendkurse (Wuerfel devkum) als eingebettete Referenzdaten.

Aufruf aus ``ares-backend``:

    python scripts/import_snb_devkum.py --check          # Pruefsumme + Modul == Rohdatei
    python scripts/import_snb_devkum.py --write-module   # core/snb_fx_reference.py erzeugen

Die Rohdatei (``scripts/reference_data/snb_devkum_m1_usd1_eur1.csv``) wird von Hand vom
SNB-Datenportal geladen (``SNB_DEVKUM_URL``). Eine neue Ausgabe heisst: Datei
ersetzen, ``SNB_DEVKUM_SHA256``/``SNB_DEVKUM_PUBLISHING_DATE`` hier nachfuehren,
Modul neu erzeugen, Blatt-Pin nachfuehren
(``scripts/check_architecture_ratchets.py --update-leaf-pins``). Das Skript
selbst laedt nichts aus dem Netz.

Muster wie die BFS-Sterbetafel (``services/mortality/bfs.py``): die Werte liegen
als Python-Daten im Code -- kein Netz und keine Laufzeitdatei in der gepackten
Anwendung; die Rohdatei mit gepinnter Pruefsumme belegt sie
(``tests/test_h317b_snb_fx_reference.py``).
"""
from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import io
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW_FILE = ROOT / "scripts" / "reference_data" / "snb_devkum_m1_usd1_eur1.csv"
MODULE = ROOT / "core" / "snb_fx_reference.py"

SNB_DEVKUM_URL = (
    "https://data.snb.ch/api/cube/devkum/data/csv/de"
    "?dimSel=D0(M1),D1(USD1,EUR1)&fromDate=1970-01"
)
SNB_DEVKUM_PUBLISHING_DATE = "2026-12-01 14:30"
SNB_DEVKUM_SHA256 = "7338586253adb1cd0bc688579e0f4eb906ce255d4370cfc9c5923b458da89cbe"
# D1-Kennung -> (ISO-Waehrung, Einheiten je Notierung). «USD1» = CHF fuer USD 1.-;
# Waehrungen in 100er-Einheiten («JPY100») fuehrt die Datei nicht.
SNB_DEVKUM_UNITS = {"USD1": ("USD", 1), "EUR1": ("EUR", 1)}


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _month_end(month: str) -> str:
    year, mon = (int(x) for x in month.split("-"))
    return f"{year:04d}-{mon:02d}-{calendar.monthrange(year, mon)[1]:02d}"


def _publishing_date(lines: list[str]) -> str:
    for line in lines[:3]:
        if line.startswith('"PublishingDate"'):
            return line.split(";", 1)[1].strip().strip('"')
    raise ValueError("PublishingDate fehlt")


def parse_devkum_csv(raw: bytes) -> dict[str, tuple[tuple[str, str], ...]]:
    """Rohdatei -> ``{ccy: ((Monatsende-ISO, CHF je 1 Einheit als Text), ...)}``.

    Leere Werte (z. B. 1972-06) entfallen; andere Dimensionen als M1 bzw. als
    die bekannten Waehrungskennungen lehnen ab (keine stille Einheitenwahl)."""
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or lines[0] != '"CubeId";"devkum"':
        raise ValueError("keine SNB-devkum-Datei")
    start = next(i for i, line in enumerate(lines) if line.startswith('"Date"'))
    reader = csv.reader(io.StringIO("\n".join(lines[start:])), delimiter=";")
    if next(reader) != ["Date", "D0", "D1", "Value"]:
        raise ValueError("unerwarteter Kopf")
    out: dict[str, list[tuple[str, str]]] = {}
    for date, d0, d1, value in reader:
        if d0 != "M1":
            raise ValueError(f"nicht Monatsende: {d0}")
        if d1 not in SNB_DEVKUM_UNITS:
            raise ValueError(f"unbekannte Waehrungseinheit {d1}")
        if value == "":
            continue
        ccy, units = SNB_DEVKUM_UNITS[d1]
        per_unit = Decimal(value) / Decimal(units)
        out.setdefault(ccy, []).append((_month_end(date), format(per_unit, "f")))
    return {ccy: tuple(sorted(rows)) for ccy, rows in sorted(out.items())}


def render_module(raw: bytes) -> str:
    lines_raw = raw.decode("utf-8-sig").splitlines()
    published = _publishing_date(lines_raw)
    if published != SNB_DEVKUM_PUBLISHING_DATE:
        raise ValueError(f"PublishingDate {published} != {SNB_DEVKUM_PUBLISHING_DATE}")
    series = parse_devkum_csv(raw)
    cover = "; ".join(f"{c} {rows[0][0]} bis {rows[-1][0]} ({len(rows)} Monate)" for c, rows in series.items())
    as_of = SNB_DEVKUM_PUBLISHING_DATE[:10]
    out = [
        '"""H-317b: Amtliche Wechselkurse der Schweizerischen Nationalbank, Monatsende.',
        "",
        "GENERIERT von ``scripts/import_snb_devkum.py`` aus der Rohdatei",
        "``scripts/reference_data/snb_devkum_m1_usd1_eur1.csv`` -- nicht von Hand aendern.",
        "",
        "Quelle: SNB-Datenportal, Wuerfel ``devkum`` (Devisenkurse Monatsmittel/-ende),",
        "D0 = ``M1`` (Monatsende), D1 = ``USD1`` / ``EUR1`` (Einheit: CHF fuer 1 USD bzw.",
        "1 EUR). Vor 1999 fuehrt der Wuerfel weder EUR noch DEM.",
        f"Ausgabe (PublishingDate): {SNB_DEVKUM_PUBLISHING_DATE}; Abdeckung: {cover}.",
        "",
        "Reines Blatt (nur Daten): Datum = letzter Kalendertag des Monats (die SNB",
        "fixiert am letzten Handelstag), Wert wie geliefert (Text, volle Stellen).",
        "Gespeichert wird je Zeile mit ``source = SNB_FX_SOURCE`` (Ausgabe im Namen).",
        '"""',
        "from __future__ import annotations",
        "",
        f'SNB_DEVKUM_URL = "{SNB_DEVKUM_URL}"',
        f'SNB_DEVKUM_PUBLISHING_DATE = "{SNB_DEVKUM_PUBLISHING_DATE}"',
        f'SNB_DEVKUM_AS_OF = "{as_of}"',
        f'SNB_DEVKUM_SHA256 = "{SNB_DEVKUM_SHA256}"',
        'SNB_FX_SOURCE_PREFIX = "reference:snb-devkum-m1@"',
        f'SNB_FX_SOURCE = "reference:snb-devkum-m1@{as_of}"',
        'SNB_FX_FIXING = "month_end"',
        "",
        "SNB_DEVKUM_M1 = {",
    ]
    for ccy, rows in series.items():
        out.append(f'    "{ccy}": (')
        out.extend(f'        ("{d}", "{v}"),' for d, v in rows)
        out.append("    ),")
    out.append("}")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-module", action="store_true")
    args = ap.parse_args()
    raw = RAW_FILE.read_bytes()
    digest = sha256_bytes(raw)
    if digest != SNB_DEVKUM_SHA256:
        print(f"Pruefsumme weicht ab: {digest} != {SNB_DEVKUM_SHA256}")
        return 1
    text = render_module(raw)
    if args.write_module:
        MODULE.write_text(text, encoding="utf-8", newline="\n")
        print(f"geschrieben: {MODULE}")
        return 0
    if MODULE.read_text(encoding="utf-8") != text:
        print("core/snb_fx_reference.py entspricht nicht der Rohdatei")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
