"""d1chf3 (H-354 B-1): Modellreihe «Obligationen Schweiz» fuer den historischen
Stress eines CHF-Mandats.

Der Index (Anleihen Schweiz, Investment Grade) ist nur als veroeffentlichte
Jahresrendite 2014-2025 belegt (Referenzpaket). Fuer Stressphasen ohne diesen
Wert (Finanzkrise 2008/09, Covid bis zum Tiefpunkt) rechnet Ares eine klar
beschriftete Modellreihe aus Renditen von CHF-Anleihen nach Schuldnerkategorie
der Schweizerischen Nationalbank (Paket ``config/stress_model_bonds_chf.json``):

    je Schritt  r = y0*dt - D*(y1 - y0) + 1/2*C*(y1 - y0)^2,  Schritte verkettet

mit dem gleich gewichteten Mittel der Kategorienrenditen ``y`` (in Prozent /
100), ``dt`` = Tage/365, D = 7 und C = 56 (Paketfeld ``method``). Gerechnet
wird exakt (``Fraction`` aus den publizierten Dezimalwerten).

Fail-closed:
* Die Paketdatei muss ihren Hash-Pin tragen (``STRESS_BOND_MODEL_SHA256``),
  sonst gibt es keine Modellwerte.
* Kalibrierung: fuer jedes Kalenderjahr mit veroeffentlichtem Indexwert wird
  die Modellreihe gegen den Index gerechnet. Liegt eine Abweichung ueber der
  Schwelle des Pakets (je Jahr bzw. im Mittel), rechnet Ares nicht mit ihr
  (``STRESS_BOND_MODEL_ERROR``) -- lieber «nicht berechnet» als falsch.
* Eine Stuetzstelle ohne Beobachtung innerhalb ``max_staleness_days`` macht
  das Paket ungueltig.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Optional

from services.market_data.symbol_catalog import (
    PROVIDER_REFERENCE,
    REFERENCE_PACKAGE_VERSION,
    SUB_ASSET_CATALOG,
    reference_annual_return_bps,
)

STRESS_BOND_MODEL_FILE = "stress_model_bonds_chf.json"
STRESS_BOND_MODEL_SCHEMA_VERSION = 1
# Hash-Pin der Paketdatei (Bytes). Jede Aenderung braucht eine Review und
# einen neuen Pin; ein abweichender Inhalt liefert keine Modellwerte.
STRESS_BOND_MODEL_SHA256 = "b0e945bcd2d458216c0fd0972f5062c2885c963e8f42fee1642f9c28bd0c1c24"


class StressBondModelInvalid(ValueError):
    """Modellpaket fehlt, weicht vom Hash-Pin ab oder ist unvollstaendig."""


def _package_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / STRESS_BOND_MODEL_FILE


def _decimal(text: Any) -> Fraction:
    if not isinstance(text, str) or not text.strip():
        raise StressBondModelInvalid(f"Modellpaket: Wert {text!r} ist kein Dezimaltext")
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise StressBondModelInvalid(f"Modellpaket: Wert {text!r} ist kein Dezimaltext") from exc


def round_bps(value: Fraction) -> int:
    """Rendite (Anteil) in bp, Haelfte von null weg."""
    scaled = value * 10000
    whole = int(abs(scaled) + Fraction(1, 2))
    return whole if scaled >= 0 else -whole


def load_stress_bond_model(path: Optional[Path] = None, *, expected_sha256: Optional[str] = None) -> dict:
    """Liest das Paket; ohne ``path`` gilt der Hash-Pin des Produkts."""
    target = Path(path) if path is not None else _package_path()
    pin = STRESS_BOND_MODEL_SHA256 if path is None else expected_sha256
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise StressBondModelInvalid(f"Modellpaket nicht ladbar: {exc}") from exc
    if pin is not None and hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != pin:
        raise StressBondModelInvalid("Modellpaket weicht vom Hash-Pin ab")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise StressBondModelInvalid(f"Modellpaket kein gueltiges JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != STRESS_BOND_MODEL_SCHEMA_VERSION:
        raise StressBondModelInvalid("Modellpaket: Schema-Version fehlt oder unbekannt")
    for field in ("version", "series_key", "method", "categories", "source", "calibration", "windows"):
        if not data.get(field):
            raise StressBondModelInvalid(f"Modellpaket ohne {field}")
    for field in ("title", "locator", "retrieved", "series"):
        if not data["source"].get(field):
            raise StressBondModelInvalid(f"Modellpaket: Quelle ohne {field}")
    return data


def _window_return(window: Mapping, method: Mapping, categories) -> Fraction:
    duration = _decimal(method["modified_duration"])
    convexity = _decimal(method["convexity"])
    stale = int(method["max_staleness_days"])
    points = window["points"]
    if (len(points) < 2 or points[0]["date"] != window["start"]
            or points[-1]["date"] != window["end"]):
        raise StressBondModelInvalid(f"Modellpaket: Fenster {window.get('start')} bis {window.get('end')} unvollstaendig")
    levels = []
    for point in points:
        day = date.fromisoformat(point["date"])
        observed = point.get("observed") or {}
        if set(observed) != set(categories):
            raise StressBondModelInvalid(f"Modellpaket: Stuetzstelle {point['date']} ohne alle Kategorien")
        values = []
        for cat in categories:
            seen, value = observed[cat]
            lag = (day - date.fromisoformat(seen)).days
            if not 0 <= lag <= stale:
                raise StressBondModelInvalid(
                    f"Modellpaket: {cat} per {point['date']} zuletzt am {seen} beobachtet")
            values.append(_decimal(value) / 100)
        levels.append((day, sum(values, Fraction(0)) / len(values)))
    factor = Fraction(1)
    for (d0, y0), (d1, y1) in zip(levels, levels[1:]):
        if d1 <= d0:
            raise StressBondModelInvalid("Modellpaket: Stuetzstellen nicht aufsteigend")
        dy = y1 - y0
        factor *= 1 + y0 * Fraction((d1 - d0).days, 365) - duration * dy + convexity * dy * dy / 2
    return factor - 1


def model_window_returns(data: Mapping) -> dict[tuple[str, str], int]:
    """bp je Fenster ``(Beginn, Ende)``, aus den gespeicherten Renditen gerechnet."""
    categories = tuple(data["categories"])
    return {(w["start"], w["end"]): round_bps(_window_return(w, data["method"], categories))
            for w in data["windows"]}


def _index_row():
    sub = SUB_ASSET_CATALOG.get("Obligationen_CH_IG")
    return next((ps for ps in (sub.provider_symbols if sub else ()) if ps.provider == PROVIDER_REFERENCE), None)


def calibration_table(windows: Mapping[tuple[str, str], int]) -> list[dict]:
    """Modell gegen veroeffentlichte Jahresrendite je Kalenderjahr mit beidem."""
    row = _index_row()
    out = []
    for (start, end), model in sorted(windows.items()):
        year = int(end[:4])
        if not (start == f"{year - 1}-12-31" and end == f"{year}-12-31"):
            continue
        index = reference_annual_return_bps(row, year) if row is not None else None
        if index is None:
            continue
        out.append({"year": year, "model_bps": model, "index_bps": index, "deviation_bps": model - index})
    return out


def _evaluate(path: Optional[Path] = None) -> tuple[Optional[dict], Optional[str]]:
    try:
        data = load_stress_bond_model(path)
        windows = model_window_returns(data)
    except StressBondModelInvalid as exc:
        return None, str(exc)
    table = calibration_table(windows)
    cal = data["calibration"]
    limit, mean_limit = int(cal["max_abs_deviation_bps"]), int(cal["max_abs_mean_deviation_bps"])
    if not table:
        return None, "Modellreihe ohne Kalibrierungsjahr"
    worst = max(table, key=lambda r: abs(r["deviation_bps"]))
    mean = Fraction(sum(r["deviation_bps"] for r in table), len(table))
    if abs(worst["deviation_bps"]) > limit or abs(mean) > mean_limit:
        return None, (f"Modellreihe verfehlt die Kalibrierung (groesste Abweichung {worst['deviation_bps']} bp "
                      f"{worst['year']}, Mittel {float(mean):.1f} bp; Schwellen {limit} / {mean_limit} bp)")
    return {
        "version": str(data["version"]),
        "series_key": str(data["series_key"]),
        "reference_version": REFERENCE_PACKAGE_VERSION,
        "windows": windows,
        "calibration": table,
        "mean_deviation_bps": mean,
    }, None


STRESS_BOND_MODEL, STRESS_BOND_MODEL_ERROR = _evaluate()
