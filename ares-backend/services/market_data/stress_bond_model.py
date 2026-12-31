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
* Kalibrierung (h357b, Codex C-H357-04): die Jahresmenge steht fest im
  Paket (``calibration.years``, lueckenlos); jedes Jahr braucht sein
  Kalenderjahresfenster UND den veroeffentlichten Wert der gebundenen
  Referenzfassung (``reference_package_version``/``_sha256``) -- fehlt eines,
  ist das Paket ungueltig (nie «einzelne Jahre genuegen»). Geprueft wird exakt
  (Fraction, ohne Anzeigerundung): je Jahr |Abweichung| <= ``max_abs_deviation_bps``
  und Summe der Absolutfehler <= Anzahl Jahre x ``max_mean_abs_deviation_bps``
  (MAE). Der Mittelwert mit Vorzeichen (Bias) wird nur ausgewiesen. Verfehlt
  die Reihe eine Grenze, rechnet Ares nicht mit ihr (``STRESS_BOND_MODEL_ERROR``).
* Eine Stuetzstelle ohne Beobachtung innerhalb ``max_staleness_days`` macht
  das Paket ungueltig.
* Freigabe (h357b): die Kalibrierungsgrenzen sind Entwicklungsdiagnostik,
  keine unabhaengige Validierung. Modellwerte erreichen den Kundenkanal nur mit
  einem gueltigen Eintrag in ``config/stress_model_releases.json`` (Gremium,
  Datum, Version, Hash, zwei Personen), geprueft bei jedem Lesen
  (``stress_bond_model_release``). Sonst «nicht berechnet: Modell nicht
  freigegeben».
"""
from __future__ import annotations

import hashlib
import re
import json
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Optional

from services.market_data.symbol_catalog import (
    PROVIDER_REFERENCE,
    REFERENCE_PACKAGE_SHA256,
    REFERENCE_PACKAGE_VERSION,
    SUB_ASSET_CATALOG,
    reference_annual_return_bps,
)

STRESS_BOND_MODEL_FILE = "stress_model_bonds_chf.json"
STRESS_BOND_MODEL_SCHEMA_VERSION = 2  # h357b: feste Jahresmenge, MAE, gebundene Referenz
# Hash-Pin der Paketdatei (Bytes). Jede Aenderung braucht eine Review und
# einen neuen Pin; ein abweichender Inhalt liefert keine Modellwerte.
STRESS_BOND_MODEL_SHA256 = "8b2a0f4912e65ddbdb643d5f920953bd92278e641e3f395549d85b6010c98ddf"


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
    for field in ("title", "locator", "retrieved", "series", "publisher"):
        if not data["source"].get(field):
            raise StressBondModelInvalid(f"Modellpaket: Quelle ohne {field}")
    # h357b: jede Stuetzstellen-Kategorie hat genau eine versionierte Quellreihe.
    if sorted(data["source"]["series"]) != sorted(f"EPB@SNB.rendoblid{{{c}}}" for c in data["categories"]):
        raise StressBondModelInvalid("Modellpaket: Quellreihen passen nicht zu den Kategorien")
    try:
        date.fromisoformat(str(data["source"]["retrieved"]))
    except ValueError as exc:
        raise StressBondModelInvalid("Modellpaket: Abrufdatum der Quelle ungueltig") from exc
    _calibration_terms(data["calibration"])
    return data


def _calibration_terms(cal: Any) -> tuple[tuple[int, ...], int, int]:
    """(Jahre, Jahresgrenze, MAE-Grenze) -- Jahresmenge lueckenlos und
    aufsteigend, Referenzfassung gebunden; sonst ``StressBondModelInvalid``."""
    if not isinstance(cal, Mapping):
        raise StressBondModelInvalid("Modellpaket: Kalibrierung fehlt")
    if "max_abs_mean_deviation_bps" in cal:
        # Altfeld (|Mittel|, Bias) -- nie stillschweigend als MAE gelesen.
        raise StressBondModelInvalid("Modellpaket: Altfeld max_abs_mean_deviation_bps (Bias) statt MAE-Grenze")
    years = cal.get("years")
    if (not isinstance(years, list) or not years
            or any(not isinstance(y, int) or isinstance(y, bool) for y in years)
            or years != list(range(years[0], years[0] + len(years)))):
        raise StressBondModelInvalid("Modellpaket: Kalibrierungsjahre fehlen, sind nicht lueckenlos oder unsortiert")
    limits = []
    for field in ("max_abs_deviation_bps", "max_mean_abs_deviation_bps"):
        value = cal.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise StressBondModelInvalid(f"Modellpaket: Kalibrierungsgrenze {field} fehlt oder ungueltig")
        limits.append(value)
    if (cal.get("reference_package_version") != REFERENCE_PACKAGE_VERSION
            or cal.get("reference_package_sha256") != REFERENCE_PACKAGE_SHA256):
        raise StressBondModelInvalid("Modellpaket: Kalibrierung an eine andere Fassung des Referenzpakets gebunden")
    return tuple(years), limits[0], limits[1]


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


def model_window_returns_exact(data: Mapping) -> dict[tuple[str, str], Fraction]:
    """Exakte Rendite (Anteil) je Fenster ``(Beginn, Ende)``; doppelte Fenster
    machen das Paket ungueltig."""
    categories = tuple(data["categories"])
    out: dict[tuple[str, str], Fraction] = {}
    for w in data["windows"]:
        key = (w["start"], w["end"])
        if key in out:
            raise StressBondModelInvalid(f"Modellpaket: Fenster {key[0]} bis {key[1]} doppelt")
        out[key] = _window_return(w, data["method"], categories)
    return out


def model_window_returns(data: Mapping) -> dict[tuple[str, str], int]:
    """bp je Fenster ``(Beginn, Ende)``, aus den gespeicherten Renditen gerechnet."""
    return {key: round_bps(value) for key, value in model_window_returns_exact(data).items()}


def _index_row():
    sub = SUB_ASSET_CATALOG.get("Obligationen_CH_IG")
    return next((ps for ps in (sub.provider_symbols if sub else ()) if ps.provider == PROVIDER_REFERENCE), None)


def published_index_bps(year: int) -> Optional[int]:
    """Veroeffentlichte Jahresrendite des Index (Referenzpaket) in bp."""
    row = _index_row()
    return reference_annual_return_bps(row, year) if row is not None else None


def calibration_table(exact: Mapping[tuple[str, str], Fraction], years, index_bps=published_index_bps) -> list[dict]:
    """Modell gegen veroeffentlichte Jahresrendite fuer GENAU die Jahre ``years``.
    Fehlt ein Kalenderjahresfenster oder ein Vergleichswert: ``StressBondModelInvalid``
    (h357b, C-H357-04: nie nur die Jahre, die zufaellig beides haben).
    ``deviation_exact_bps`` ist exakt (Fraction, ohne Rundung); ``deviation_bps``
    die Anzeige (gerundetes Modell minus Index)."""
    out = []
    for year in years:
        key = (f"{year - 1}-12-31", f"{year}-12-31")
        if key not in exact:
            raise StressBondModelInvalid(f"Modellpaket: Kalibrierungsjahr {year} ohne Kalenderjahresfenster")
        index = index_bps(year)
        if index is None:
            raise StressBondModelInvalid(f"Modellpaket: Kalibrierungsjahr {year} ohne veroeffentlichten Indexwert")
        model = round_bps(exact[key])
        out.append({"year": year, "model_bps": model, "index_bps": int(index), "deviation_bps": model - int(index),
                    "deviation_exact_bps": exact[key] * 10000 - int(index)})
    return out


def calibration_verdict(table: list[dict], year_limit: int, mae_limit: int) -> dict:
    """Exakte Pruefung: max |Abweichung| <= Jahresgrenze und Summe |Abweichung|
    <= N x MAE-Grenze. Bias (Mittel mit Vorzeichen) und MAE als Fraction."""
    n = len(table)
    devs = [Fraction(r["deviation_exact_bps"]) for r in table]
    worst = max(table, key=lambda r: abs(Fraction(r["deviation_exact_bps"])))
    abs_sum = sum((abs(d) for d in devs), Fraction(0))
    return {
        "years": [r["year"] for r in table],
        "max_abs_deviation_bps": abs(Fraction(worst["deviation_exact_bps"])),
        "max_abs_deviation_year": worst["year"],
        "abs_deviation_sum_bps": abs_sum,
        "mean_abs_deviation_bps": abs_sum / n,
        "bias_bps": sum(devs, Fraction(0)) / n,
        "year_limit_bps": year_limit,
        "mae_limit_bps": mae_limit,
        "passes_year_limit": all(abs(d) <= year_limit for d in devs),
        "passes_mae_limit": abs_sum <= n * mae_limit,
    }


def _evaluate(path: Optional[Path] = None, *, index_bps=published_index_bps) -> tuple[Optional[dict], Optional[str]]:
    try:
        data = load_stress_bond_model(path)
        exact = model_window_returns_exact(data)
        years, year_limit, mae_limit = _calibration_terms(data["calibration"])
        table = calibration_table(exact, years, index_bps)
    except StressBondModelInvalid as exc:
        return None, str(exc)
    verdict = calibration_verdict(table, year_limit, mae_limit)
    if not (verdict["passes_year_limit"] and verdict["passes_mae_limit"]):
        return None, (
            f"Modellreihe verfehlt die Kalibrierung (groesste Abweichung "
            f"{float(verdict['max_abs_deviation_bps']):.2f} bp {verdict['max_abs_deviation_year']}, "
            f"MAE {float(verdict['mean_abs_deviation_bps']):.2f} bp, Bias {float(verdict['bias_bps']):.2f} bp; "
            f"Grenzen {year_limit} bp je Jahr / MAE {mae_limit} bp)")
    raw = (Path(path) if path is not None else _package_path()).read_bytes()
    return {
        "version": str(data["version"]),
        "series_key": str(data["series_key"]),
        "sha256": hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest(),
        "reference_version": REFERENCE_PACKAGE_VERSION,
        "source": {"publisher": data["source"]["publisher"], "retrieved": data["source"]["retrieved"],
                   "series": list(data["source"]["series"])},
        "windows": {key: round_bps(value) for key, value in exact.items()},
        "calibration": table,
        "verdict": verdict,
        "mean_deviation_bps": verdict["bias_bps"],
    }, None


STRESS_BOND_MODEL, STRESS_BOND_MODEL_ERROR = _evaluate()


# ---------------------------------------------------------------------------
# h357b (Codex C-H357-04): Freigabe der Modellreihe fuer den Kundenkanal.
#
# Minimaler Mechanismus: ein versioniertes Freigabeverzeichnis im Produkt
# (``config/stress_model_releases.json``, Review im Pull Request), geprueft bei
# JEDEM Lesen. Ein Eintrag gilt nur, wenn er genau diese Paketversion und
# diesen Paket-Hash bindet, Gremium, Entscheiddatum und Protokollreferenz
# traegt, die vom Gremium fixierten Punkte (``RELEASE_FIXED_TERMS``) nennt und
# von zwei verschiedenen Personen stammt (Antrag, Freigabe). ``record_sha256``
# bindet den Eintrag. Ein ungueltiger Eintrag macht das ganze Verzeichnis
# ungueltig (fail-closed, nie still weggefiltert). Die Freigabe selbst ist
# eine Owner-Aufgabe; Ares legt nie selbst einen Eintrag an.
# ---------------------------------------------------------------------------
STRESS_MODEL_RELEASES_FILE = "stress_model_releases.json"
STRESS_MODEL_RELEASES_SCHEMA_VERSION = 1
RELEASE_RECORD_DOMAIN = b"Ares\x00ares/stress-model-release/1\x00"
RELEASE_STATUS_RELEASED = "released"
RELEASE_STATUS_REVOKED = "revoked"
RELEASE_FIXED_TERMS = (
    "model", "universe", "tolerance", "validation_period", "stress_windows",
    "comparison_frequency", "coverage_rule", "abort_criteria",
)
RELEASE_RECORD_FIELDS = frozenset({
    "package", "model_version", "model_sha256", "status", "committee", "decided_on",
    "decision_reference", "fixed_terms", "proposed_by", "approved_by", "record_sha256",
})
_DECISION_REFERENCE = re.compile(r"^(ic-protokoll|dokument):[A-Za-z0-9._-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class StressModelReleaseInvalid(ValueError):
    """Freigabeverzeichnis nicht lesbar oder ein Eintrag ungueltig."""


def _releases_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / STRESS_MODEL_RELEASES_FILE


def release_record_sha256(record: Mapping) -> str:
    """Pruefwert eines Eintrags (kanonisch, ohne ``record_sha256``)."""
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(RELEASE_RECORD_DOMAIN + canonical.encode("utf-8")).hexdigest()


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _person(value: Any, field: str, idx: int) -> str:
    if not isinstance(value, Mapping) or set(value) != {"name", "role"}:
        raise StressModelReleaseInvalid(f"Freigabe {idx}: {field} braucht genau name und role")
    name, role = _text(value.get("name")), _text(value.get("role"))
    if not name or not role:
        raise StressModelReleaseInvalid(f"Freigabe {idx}: {field} ohne Name oder Rolle")
    return name.casefold()


def _check_record(record: Any, idx: int) -> None:
    if not isinstance(record, Mapping) or set(record) != RELEASE_RECORD_FIELDS:
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Felder fehlen oder unbekannt")
    if record["package"] != "stress-model-bonds-chf" or not _text(record["model_version"]):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Paket oder Version ungueltig")
    if not isinstance(record["model_sha256"], str) or not _SHA256.match(record["model_sha256"]):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Paket-Hash ungueltig")
    if record["status"] not in (RELEASE_STATUS_RELEASED, RELEASE_STATUS_REVOKED):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Status ungueltig")
    if not _text(record["committee"]):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Gremium fehlt")
    try:
        date.fromisoformat(str(record["decided_on"]))
    except ValueError as exc:
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Entscheiddatum ungueltig") from exc
    if not isinstance(record["decision_reference"], str) or not _DECISION_REFERENCE.match(record["decision_reference"]):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Protokollreferenz ungueltig")
    terms = record["fixed_terms"]
    if not isinstance(terms, Mapping) or set(terms) != set(RELEASE_FIXED_TERMS) or not all(
            _text(terms[t]) for t in RELEASE_FIXED_TERMS):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: fixierte Punkte unvollstaendig")
    if _person(record["proposed_by"], "proposed_by", idx) == _person(record["approved_by"], "approved_by", idx):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Antrag und Freigabe von derselben Person")
    if record["record_sha256"] != release_record_sha256(record):
        raise StressModelReleaseInvalid(f"Freigabe {idx}: Pruefwert passt nicht zum Eintrag")


def load_release_ledger(path: Optional[Path] = None) -> list[dict]:
    """Alle Eintraege; ``StressModelReleaseInvalid`` bei jedem Fehler."""
    target = Path(path) if path is not None else _releases_path()
    try:
        data = json.loads(target.read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise StressModelReleaseInvalid(f"Freigabeverzeichnis nicht ladbar: {exc}") from exc
    if (not isinstance(data, dict) or data.get("schema_version") != STRESS_MODEL_RELEASES_SCHEMA_VERSION
            or data.get("ledger") != "stress-model-releases" or not isinstance(data.get("releases"), list)):
        raise StressModelReleaseInvalid("Freigabeverzeichnis: Schema fehlt oder unbekannt")
    for idx, record in enumerate(data["releases"]):
        _check_record(record, idx)
    return [dict(r) for r in data["releases"]]


def stress_bond_model_release(model: Optional[Mapping] = None, path: Optional[Path] = None) -> dict:
    """Freigabestand der (gueltigen) Modellreihe, bei jedem Aufruf neu gelesen.

    ``released`` nur mit einem gueltigen Eintrag ``status=released`` fuer genau
    Version und Hash des Pakets und ohne Widerruf (``status=revoked``) dafuer."""
    model = STRESS_BOND_MODEL if model is None else model
    out = {"released": False, "release": None,
           "model_version": (model or {}).get("version"), "model_sha256": (model or {}).get("sha256")}
    if not model:
        return {**out, "status": "model_invalid", "reason": STRESS_BOND_MODEL_ERROR or "Modellreihe ungueltig"}
    try:
        records = load_release_ledger(path)
    except StressModelReleaseInvalid as exc:
        return {**out, "status": "ledger_invalid", "reason": str(exc)}
    match = [r for r in records if r["model_version"] == model["version"] and r["model_sha256"] == model["sha256"]]
    if any(r["status"] == RELEASE_STATUS_REVOKED for r in match):
        return {**out, "status": "revoked", "reason": "Freigabe widerrufen"}
    released = [r for r in match if r["status"] == RELEASE_STATUS_RELEASED]
    if not released:
        return {**out, "status": "not_released", "reason": "kein Freigabeeintrag fuer Version und Hash des Pakets"}
    return {**out, "released": True, "status": "released", "reason": None, "release": released[-1]}


def released_stress_bond_model(path: Optional[Path] = None) -> Optional[dict]:
    """Die Modellreihe fuer den Kundenkanal: nur mit gueltiger Freigabe, sonst ``None``."""
    return STRESS_BOND_MODEL if stress_bond_model_release(path=path)["released"] else None


def _bp_text(value: Fraction) -> str:
    return f"{float(value):.2f}"


def stress_bond_model_admin_view(path: Optional[Path] = None) -> dict:
    """Nur lesende Sicht fuer die Administration (Diagnose): Freigabestand,
    Kalibrierung mit Bias und MAE und die Modellwerte je Fenster -- immer mit
    dem Vermerk «nicht freigegeben», solange keine Freigabe gilt."""
    release = stress_bond_model_release(path=path)
    model = STRESS_BOND_MODEL
    view = {
        "series_key": model["series_key"] if model else None,
        "model_version": release["model_version"], "model_sha256": release["model_sha256"],
        "released": release["released"], "status": release["status"], "reason": release["reason"],
        "release": release["release"],
        "label": "freigegeben" if release["released"] else "nicht freigegeben",
        "model_error": STRESS_BOND_MODEL_ERROR,
    }
    if model:
        v = model["verdict"]
        view["calibration"] = {
            "years": v["years"], "year_limit_bps": v["year_limit_bps"], "mae_limit_bps": v["mae_limit_bps"],
            "max_abs_deviation_bps": _bp_text(v["max_abs_deviation_bps"]),
            "max_abs_deviation_year": v["max_abs_deviation_year"],
            "mean_abs_deviation_bps": _bp_text(v["mean_abs_deviation_bps"]),
            "bias_bps": _bp_text(v["bias_bps"]),
            "rows": [{"year": r["year"], "model_bps": r["model_bps"], "index_bps": r["index_bps"],
                      "deviation_bps": _bp_text(r["deviation_exact_bps"])} for r in model["calibration"]],
        }
        view["windows"] = [{"start": s, "end": e, "model_bps": bps} for (s, e), bps in sorted(model["windows"].items())]
    return view
