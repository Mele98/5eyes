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
* Freigabe (h357b, A1210-01..03): die Kalibrierungsgrenzen sind
  Entwicklungsdiagnostik, keine unabhaengige Validierung. Modellwerte
  erreichen den Kundenkanal nur mit einem gueltigen Freigabe-DATENSATZ
  (``stress_model_release_decisions``, services/stress_model_release.py):
  Antrag und Freigabe durch zwei Benutzer (IDs, Rolle aus der DB, CHECK +
  Trigger), Pruefwert HMAC mit dem Installationsschluessel, strukturiert
  fixierte Punkte (``RELEASE_TERMS_SCHEMA``), die Ares mit genau diesen Werten
  nachrechnet -- inklusive eines Pruefzeitraums mit unbenutzten Daten. Geprueft
  bei jedem Lesen. Sonst «nicht berechnet: Modell nicht freigegeben».
"""
from __future__ import annotations

import hashlib
import re
import json
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from services.market_data.symbol_catalog import (
    PROVIDER_REFERENCE,
    ReferencePackageInvalid,
    REFERENCE_PACKAGE_SHA256,
    REFERENCE_PACKAGE_VERSION,
    SUB_ASSET_CATALOG,
    load_reference_package,
    reference_annual_return_bps,
)

STRESS_BOND_MODEL_FILE = "stress_model_bonds_chf.json"
STRESS_BOND_MODEL_SCHEMA_VERSION = 2  # h357b: feste Jahresmenge, MAE, gebundene Referenz
# Hash-Pin der Paketdatei (Bytes). Jede Aenderung braucht eine Review und
# einen neuen Pin; ein abweichender Inhalt liefert keine Modellwerte.
STRESS_BOND_MODEL_SHA256 = "8b2a0f4912e65ddbdb643d5f920953bd92278e641e3f395549d85b6010c98ddf"


class StressBondModelInvalid(ValueError):
    """Modellpaket fehlt, weicht vom Hash-Pin ab oder ist unvollständig."""


def _reject_duplicate_keys(pairs):
    """A1210-04: ``object_pairs_hook`` -- ein doppelter Schluessel ist ein
    Fehler (sonst gewaenne still der letzte, die Review saehe den ersten)."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"doppelter Schlüssel {key!r}")
        out[key] = value
    return out


def strict_json_loads(text: str) -> Any:
    """JSON ohne doppelte Schluessel (A1210-04)."""
    return json.loads(text, object_pairs_hook=_reject_duplicate_keys)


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
        data = strict_json_loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise StressBondModelInvalid(f"Modellpaket kein gültiges JSON: {exc}") from exc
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
        raise StressBondModelInvalid("Modellpaket: Abrufdatum der Quelle ungültig") from exc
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
        raise StressBondModelInvalid("Modellpaket: Kalibrierungsjahre fehlen, sind nicht lückenlos oder unsortiert")
    limits = []
    for field in ("max_abs_deviation_bps", "max_mean_abs_deviation_bps"):
        value = cal.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise StressBondModelInvalid(f"Modellpaket: Kalibrierungsgrenze {field} fehlt oder ungültig")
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
        raise StressBondModelInvalid(f"Modellpaket: Fenster {window.get('start')} bis {window.get('end')} unvollständig")
    levels = []
    for point in points:
        day = date.fromisoformat(point["date"])
        observed = point.get("observed") or {}
        if set(observed) != set(categories):
            raise StressBondModelInvalid(f"Modellpaket: Stützstelle {point['date']} ohne alle Kategorien")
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
            raise StressBondModelInvalid("Modellpaket: Stützstellen nicht aufsteigend")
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
            raise StressBondModelInvalid(f"Modellpaket: Kalibrierungsjahr {year} ohne veröffentlichten Indexwert")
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
            f"Modellreihe verfehlt die Kalibrierung (grösste Abweichung "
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
        # A1210-03: das geladene Paket (Pruefung der fixierten Punkte und des
        # Pruefzeitraums gegen genau diese Fassung).
        "package_data": data,
    }, None


STRESS_BOND_MODEL, STRESS_BOND_MODEL_ERROR = _evaluate()


# ---------------------------------------------------------------------------
# h357b / A1210-01..04 (Pruefer H-380): Freigabe der Modellreihe fuer den
# Kundenkanal -- reine Regeln (ohne DB). Der Datensatz liegt in der DB
# (services/stress_model_release.py, Tabelle ``stress_model_release_decisions``):
# Antrag und Freigabe durch zwei Benutzer-IDs (CHECK + Trigger, wie die
# Gebuehrenvereinbarung #1197), Pruefwert HMAC mit Installationsschluessel.
# Die Datei ``config/stress_model_releases.json`` ist nur noch der VORSCHLAG
# (Modellfassung und vorgeschlagene Punkte); sie gibt nie frei.
#
# A1210-03: die acht Punkte sind strukturiert. Ares prueft mit genau den
# freigegebenen Werten; weichen sie vom Paket ab, gibt es keine Freigabe. Der
# Pruefzeitraum (``validation_period``) muss disjunkt zu den
# Kalibrierungsjahren sein und wird out-of-sample mit der freigegebenen
# Toleranz gerechnet -- fehlen dort Modellfenster oder Indexwerte, gibt es
# keine Freigabe (ehrlich: erst mit geliefertem Pruefzeitraum).
# ---------------------------------------------------------------------------
STRESS_MODEL_PACKAGE = "stress-model-bonds-chf"
STRESS_MODEL_RELEASES_FILE = "stress_model_releases.json"
STRESS_MODEL_PROPOSAL_SCHEMA_VERSION = 2
RELEASE_STATUS_PENDING = "pending_approval"
RELEASE_STATUS_RELEASED = "released"
RELEASE_STATUS_REJECTED = "rejected"
RELEASE_STATUS_REVOKED = "revoked"
RELEASE_STATUSES = (RELEASE_STATUS_PENDING, RELEASE_STATUS_RELEASED, RELEASE_STATUS_REJECTED, RELEASE_STATUS_REVOKED)
RELEASE_FIXED_TERMS = (
    "model", "universe", "tolerance", "validation_period", "stress_windows",
    "comparison_frequency", "coverage_rule", "abort_criteria",
)
RELEASE_TERMS_FIELDS = frozenset((*RELEASE_FIXED_TERMS, "calibration_years"))
RELEASE_COMPARISON_FREQUENCY = "calendar_year"
RELEASE_ABORT_ACTION = "withhold"
RELEASE_ABORT_CRITERIA = ("year_limit_breach", "mae_limit_breach", "missing_data", "package_change")
# A1210-10: Rundung der veroeffentlichten Jahresrendite (eine Nachkommastelle).
REFERENCE_ROUNDING_BPS = 5
_DECISION_REFERENCE = re.compile(r"^(ic-protokoll|dokument):[A-Za-z0-9._-]+$")
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ZURICH = ZoneInfo("Europe/Zurich")


class StressModelReleaseInvalid(ValueError):
    """Freigabedatensatz oder Vorschlag ungueltig (fail-closed)."""


def current_stress_bond_model() -> Optional[dict]:
    """Die (gueltige) Modellreihe dieses Builds -- zur Laufzeit gelesen."""
    return STRESS_BOND_MODEL


def zurich_today() -> date:
    """Kalendertag in Zuerich (A1210-01; nie UTC-``[:10]``)."""
    return datetime.now(_ZURICH).date()


def _strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _gapless_years(value: Any) -> bool:
    return (isinstance(value, list) and bool(value) and all(_strict_int(y) for y in value)
            and value == list(range(value[0], value[0] + len(value))))


def _reference_package_day() -> Optional[date]:
    """A1210-01: Datum des Referenzpakets = juengster Abruf einer Jahreszeile."""
    try:
        data = load_reference_package()
    except ReferencePackageInvalid:
        return None
    days = [date.fromisoformat(str(row["retrieved"])) for row in data["years"].values()]
    return max(days) if days else None


REFERENCE_PACKAGE_DAY = _reference_package_day()


def _stress_windows(data: Mapping) -> list[list[str]]:
    """Fenster des Pakets ausser den Kalibrierungs-Kalenderjahren (sortiert)."""
    calendar = {(f"{y - 1}-12-31", f"{y}-12-31") for y in data["calibration"]["years"]}
    return sorted([w["start"], w["end"]] for w in data["windows"] if (w["start"], w["end"]) not in calendar)


def package_release_terms(data: Mapping, sha256: str, validation_years: list[int]) -> dict:
    """Die acht Punkte, wie sie das Paket festlegt (Vorschlag); nur der
    Pruefzeitraum ist eine Eingabe des Gremiums."""
    cal = data["calibration"]
    return {
        "model": {"package": STRESS_MODEL_PACKAGE, "version": str(data["version"]), "sha256": sha256},
        "universe": {"series_key": str(data["series_key"]), "currency": str(data.get("currency") or "CHF"),
                     "categories": sorted(data["categories"])},
        "tolerance": {"year_limit_bps": int(cal["max_abs_deviation_bps"]),
                      "mae_limit_bps": int(cal["max_mean_abs_deviation_bps"])},
        "calibration_years": list(cal["years"]),
        "validation_period": {"years": list(validation_years)},
        "stress_windows": _stress_windows(data),
        "comparison_frequency": RELEASE_COMPARISON_FREQUENCY,
        "coverage_rule": {"every_year_required": True,
                          "max_staleness_days": int(data["method"]["max_staleness_days"])},
        "abort_criteria": {k: RELEASE_ABORT_ACTION for k in RELEASE_ABORT_CRITERIA},
    }


def check_release_terms(terms: Any, data: Mapping, sha256: str) -> None:
    """A1210-03: strukturierte Punkte pruefen -- Form, Typen und Gleichheit
    mit dem Paket (Toleranz, Universum, Kalibrierung, Stressfenster,
    Abdeckung). ``StressModelReleaseInvalid`` mit Grund."""
    if not isinstance(terms, Mapping) or set(terms) != RELEASE_TERMS_FIELDS:
        raise StressModelReleaseInvalid("Fixierte Punkte: Felder fehlen oder unbekannt")
    vp = terms["validation_period"]
    if not isinstance(vp, Mapping) or set(vp) != {"years"} or not _gapless_years(vp["years"]):
        raise StressModelReleaseInvalid("Prüfzeitraum: lückenlose Jahresliste verlangt")
    tol = terms["tolerance"]
    if (not isinstance(tol, Mapping) or set(tol) != {"year_limit_bps", "mae_limit_bps"}
            or not all(_strict_int(tol[k]) and tol[k] >= 0 for k in tol)):
        raise StressModelReleaseInvalid("Toleranz: year_limit_bps und mae_limit_bps als ganze Zahlen verlangt")
    if set(vp["years"]) & set(data["calibration"]["years"]):
        raise StressModelReleaseInvalid("Prüfzeitraum überschneidet die Kalibrierungsjahre (keine unbenutzten Daten)")
    expected = package_release_terms(data, sha256, vp["years"])
    for field in sorted(RELEASE_TERMS_FIELDS):
        if terms[field] != expected[field] or _typed(terms[field]) != _typed(expected[field]):
            raise StressModelReleaseInvalid(f"Fixierter Punkt {field} weicht vom Modellpaket ab")


def _typed(value: Any) -> Any:
    """Typ-Spur (bool != int), damit True nicht als 1 durchgeht."""
    if isinstance(value, Mapping):
        return {k: _typed(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_typed(v) for v in value]
    return type(value).__name__


def check_decided_on(value: Any, data: Mapping, *, today: Optional[date] = None) -> date:
    """A1210-01: Entscheiddatum streng ``JJJJ-MM-TT``, nicht nach heute
    (Zuerich), nicht vor dem Abruf der Modelldaten und nicht vor dem Datum des
    Referenzpakets."""
    if not isinstance(value, str) or not _ISO_DAY.match(value):
        raise StressModelReleaseInvalid("Entscheiddatum: Format JJJJ-MM-TT verlangt")
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise StressModelReleaseInvalid("Entscheiddatum ungültig") from exc
    if day > (today or zurich_today()):
        raise StressModelReleaseInvalid("Entscheiddatum liegt in der Zukunft")
    retrieved = date.fromisoformat(str(data["source"]["retrieved"]))
    if day < retrieved:
        raise StressModelReleaseInvalid("Entscheiddatum liegt vor dem Abruf der Modelldaten")
    if REFERENCE_PACKAGE_DAY is None or day < REFERENCE_PACKAGE_DAY:
        raise StressModelReleaseInvalid("Entscheiddatum liegt vor dem Datum des Referenzpakets")
    return day


def check_decision_reference(value: Any) -> str:
    if not isinstance(value, str) or not _DECISION_REFERENCE.match(value):
        raise StressModelReleaseInvalid("Protokollreferenz ungültig (ic-protokoll:… oder dokument:…)")
    return value


def validation_verdict(data: Mapping, terms: Mapping, index_bps=published_index_bps) -> dict:
    """A1210-03: Out-of-sample-Urteil im Pruefzeitraum mit der freigegebenen
    Toleranz. Fehlt ein Modellfenster oder ein Indexwert -> ``passes`` False
    mit Grund (``missing``), nie ein Urteil aus einem Teil der Jahre."""
    years = list(terms["validation_period"]["years"])
    try:
        exact = model_window_returns_exact(data)
    except StressBondModelInvalid as exc:
        return {"years": years, "passes": False, "missing": [], "reason": str(exc)}
    missing = [y for y in years if (f"{y - 1}-12-31", f"{y}-12-31") not in exact or index_bps(y) is None]
    if missing:
        return {"years": years, "passes": False, "missing": missing,
                "reason": "Prüfzeitraum ohne Daten: " + ", ".join(str(y) for y in missing)
                          + " (Modellfenster oder veröffentlichter Indexwert fehlt)"}
    tol = terms["tolerance"]
    table = calibration_table(exact, years, index_bps)
    verdict = calibration_verdict(table, tol["year_limit_bps"], tol["mae_limit_bps"])
    passes = verdict["passes_year_limit"] and verdict["passes_mae_limit"]
    return {"years": years, "passes": passes, "missing": [], "table": table, "verdict": verdict,
            "reason": None if passes else "Modellreihe verfehlt die Toleranz im Prüfzeitraum"}


_OUT_OF_SAMPLE_CACHE: dict[str, tuple[int, ...]] = {}


def out_of_sample_years(data: Mapping, sha256: Optional[str] = None, index_bps=published_index_bps) -> list[int]:
    """Jahre ausserhalb der Kalibrierung mit Modellfenster (ganzes
    Kalenderjahr) und veroeffentlichtem Indexwert -- nur sie koennen einen
    Pruefzeitraum bilden (``validation_verdict``). Leer: das Paket ist nicht
    freigebbar, gleich welcher Datensatz vorliegt (A1210-03)."""
    if sha256 is not None and sha256 in _OUT_OF_SAMPLE_CACHE and index_bps is published_index_bps:
        return list(_OUT_OF_SAMPLE_CACHE[sha256])
    try:
        exact = model_window_returns_exact(data)
    except StressBondModelInvalid:
        return []
    calibration = set(data["calibration"]["years"])
    years = sorted({int(end[:4]) for start, end in exact
                    if start == f"{int(end[:4]) - 1:04d}-12-31" and end.endswith("-12-31")
                    and int(end[:4]) not in calibration and index_bps(int(end[:4])) is not None})
    if sha256 is not None and index_bps is published_index_bps:
        _OUT_OF_SAMPLE_CACHE[sha256] = tuple(years)
    return years


def _releases_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / STRESS_MODEL_RELEASES_FILE


def load_release_proposal(path: Optional[Path] = None) -> dict:
    """Vorschlagsdatei (nur Modellfassung und Vorschlag, nie eine Freigabe);
    streng gelesen (doppelte Schluessel = Fehler)."""
    target = Path(path) if path is not None else _releases_path()
    try:
        data = strict_json_loads(target.read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise StressModelReleaseInvalid(f"Vorschlagsdatei nicht ladbar: {exc}") from exc
    if (not isinstance(data, dict) or data.get("schema_version") != STRESS_MODEL_PROPOSAL_SCHEMA_VERSION
            or data.get("ledger") != "stress-model-release-proposal"
            or set(data) != {"schema_version", "ledger", "note", "package", "model_version", "model_sha256",
                             "validation_years"}):
        raise StressModelReleaseInvalid("Vorschlagsdatei: Schema fehlt oder unbekannt")
    if not _gapless_years(data["validation_years"]):
        raise StressModelReleaseInvalid("Vorschlagsdatei: Prüfzeitraum ungültig")
    return data


def reference_rounding_interval(deviation_exact_bps: Fraction) -> tuple[Fraction, Fraction]:
    """A1210-10: die Referenz ist auf 0.1 % gerundet (+-5 bp) -- die wahre
    Abweichung liegt in [d - 5, d + 5] bp."""
    d = Fraction(deviation_exact_bps)
    return d - REFERENCE_ROUNDING_BPS, d + REFERENCE_ROUNDING_BPS


def rounding_band(verdict: Mapping, table: list[dict]) -> dict:
    """A1210-10: Maximum und MAE als Intervall unter der Rundung der Referenz.
    Untergrenze je Jahr max(0, |d| - 5), Obergrenze |d| + 5 (exakt)."""
    lo = [max(Fraction(0), abs(Fraction(r["deviation_exact_bps"])) - REFERENCE_ROUNDING_BPS) for r in table]
    hi = [abs(Fraction(r["deviation_exact_bps"])) + REFERENCE_ROUNDING_BPS for r in table]
    n = len(table)
    return {"rounding_bps": REFERENCE_ROUNDING_BPS,
            "max_abs_deviation_bps": (max(lo), max(hi)),
            "mean_abs_deviation_bps": (sum(lo, Fraction(0)) / n, sum(hi, Fraction(0)) / n),
            "passes_year_limit_worst_case": max(hi) <= verdict["year_limit_bps"],
            "passes_mae_limit_worst_case": sum(hi, Fraction(0)) <= n * verdict["mae_limit_bps"]}
