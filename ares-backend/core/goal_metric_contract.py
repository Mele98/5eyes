"""CCX P5 / M-3: eine kanonische Zielkennzahl (Vertrag 2026-11-13 §8.2).

Stdlib-Blatt (architecture ratchets): keine Projekt-Importe; die Ziele liest
der Aufrufer.

Primaere Kennzahl je Ziel ist die auf der unabhaengigen Validierungs-
stichprobe gemessene Zielerreichungswahrscheinlichkeit des Optimierers samt
einseitiger Wilson-Untergrenze (``services/optimizer/certification.py``).
Der Status kommt ausschliesslich aus diesem Payload: ``erreichbar`` nur, wenn
die effektive Stichprobe genuegt UND die Untergrenze die Schwelle ``tau``
erreicht -- ein guter Punktschaetzer mit unzureichender Untergrenze ist nie
gruen. Median, pessimistischer Fehlbetrag und Faecherquantile bleiben
Sekundaerwerte und erzeugen keinen eigenen Status.

Quelle ist die integritaetsgebundene Zielanalyse der Soll-Allokation
(``target_allocations.goal_achievability_json``; ihr Hash steht im
``allocation_context_hash``). Hat ein Ziel mit Betrag keine Optimierer-
Evidenz, gilt ``CCX_GOAL_METRIC_UNCERTIFIED`` (kein Ersatz aus der
Haupt-Simulation).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping

GOAL_METRIC_CONTRACT_VERSION = "ares-goal-metric/1"
# P5c / N-930-04: /2 = konservativer Status (ungerundete Werte und gespeicherte
# Optimierer-Zeile; bei Abweichung gilt die vorsichtigere Einstufung).
GOAL_STATUS_POLICY_VERSION = "ares-goal-status/2"
GOAL_METRIC_ID = "validation_success_probability_wilson_lb"
GOAL_METRIC_HASH_DOMAIN = b"Ares\x00ares/goal-metric/1\x00"
# P5b / N-925-03: Rundung der Wahrscheinlichkeiten (float -> ganze ppm,
# Python ``round`` = halb-gerade) -- Anzeige und Hash lesen dieselben Zahlen.
PPM_ROUNDING_POLICY = "ares-ppm-round-half-even/1"

# Statuskette (= services/optimizer/objective.py ``certify_success_indicator``
# mit ``certification.ESS_ABSOLUTE_FLOOR``/``ESS_FRACTION_FLOOR`` und
# ``objective.TAU_UNREACHABLE``; Gleichheit per Test gepinnt), hier auf den
# kanonischen Ganzzahlen des Payloads.
ESS_ABSOLUTE_FLOOR_X100 = 3_000
ESS_FRACTION_FLOOR_PPM = 100_000
TAU_UNREACHABLE_PPM = 500_000


# P5c / N-930-01 (CTO 2026-11-21): M-3 ist die EINZIGE Quelle des Zielstatus.
# Jede sichtbare Zielstatus-Anzeige (App-Payload, Classic, Beratungsbericht-PDF,
# Anlagestrategie-PDF, React-Faecher) liest Wort und Farbe aus DIESER Tabelle.
# Fehlt der M-3-Status fuer ein Ziel: "nicht bewertbar" (fail-closed), nie ein
# Ersatz aus der Ampel 70/45 oder den Faecherquantilen.
GOAL_STATUS_NOT_ASSESSABLE = "nicht_bewertbar"
GOAL_STATUS_LEGACY = "legacy_aggregate_unknown"
# status -> (Wort, Ton, Farbe, Hintergrund)
GOAL_STATUS_DISPLAY: dict[str, tuple[str, str, str, str]] = {
    "erreichbar": ("erreichbar", "good", "#166534", "#E5EEDF"),
    "knapp": ("knapp", "warn", "#92400E", "#F4EBD5"),
    "nicht_erreichbar": ("nicht erreichbar", "bad", "#7F1D1D", "#F0D9D9"),
    "unreliable": ("nicht beurteilbar", "neutral", "#475569", "#E9EBEE"),
    "ausserhalb_horizont": ("ausserhalb Horizont", "neutral", "#475569", "#E9EBEE"),
    GOAL_STATUS_NOT_ASSESSABLE: ("nicht bewertbar", "neutral", "#475569", "#E9EBEE"),
    GOAL_STATUS_LEGACY: ("Altbewertung", "neutral", "#475569", "#E9EBEE"),
}


def goal_status_display(status: Any) -> dict[str, str]:
    """Anzeige-Felder eines Zielstatus; unbekannt/leer -> nicht bewertbar."""
    key = str(status or "").strip()
    if key not in GOAL_STATUS_DISPLAY:
        key = GOAL_STATUS_NOT_ASSESSABLE
    label, tone, color, background = GOAL_STATUS_DISPLAY[key]
    return {"status": key, "status_label": label, "status_tone": tone,
            "status_color": color, "status_bg": background}


GOAL_STATUS_DISPLAY_KEYS = ("status_label", "status_tone", "status_color", "status_bg")


def goal_status_fields(row: Mapping[str, Any]) -> dict[str, str]:
    """Anzeige-Felder einer bereits kanonischen Zeile (ohne ``status``);
    fehlen sie, aus dem Status der Zeile (unbekannt -> nicht bewertbar)."""
    if all(row.get(k) for k in GOAL_STATUS_DISPLAY_KEYS):
        return {k: str(row[k]) for k in GOAL_STATUS_DISPLAY_KEYS}
    return {k: v for k, v in goal_status_display(row.get("status")).items() if k != "status"}


class GoalMetricUncertified(ValueError):
    reason_code = "CCX_GOAL_METRIC_UNCERTIFIED"


def _ppm(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(round(min(1.0, max(0.0, number)) * 1_000_000))


def _nfc(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _nfc(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_nfc(v) for v in value]
    return value


def goal_metric_hash(payload: Mapping[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "goal_metric_payload_hash"}
    canonical = json.dumps(_nfc(body), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(GOAL_METRIC_HASH_DOMAIN + canonical.encode("utf-8")).hexdigest()


# Zielindividuelle Evidenz (services/optimizer/goal_attribution.py:
# EVALUATION_SCOPE_PRIORITY_FUNDED); Plan-Solvenz und Altzeilen ohne Scope zaehlen nicht.
INDIVIDUAL_SCOPE = "priority_funded"


def _individual_rows(achievability: Any) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in achievability or []:
        if not isinstance(row, Mapping):
            continue
        scope = str(row.get("evaluation_scope") or "").strip()
        if scope == INDIVIDUAL_SCOPE and row.get("goal_id") and str(row["goal_id"]) not in out:
            out[str(row["goal_id"])] = dict(row)
    return out


# N-925-08: Revision = Fingerabdruck der fachlichen Zielfelder (nicht der
# Zeitstempel) -- eine reine Beruehrung (updated_at) aendert sie nicht.
# P5c / N-930-03: = "id" + die wirtschaftlichen Zielfelder des Optimierers
# (services/optimizer/solver.py GOAL_ECONOMIC_FIELDS, Gleichheit per Test
# gepinnt), also auch pension_pillar und lifecycle_decision. Die Liste steht
# nur hier; goal_revision liest sie.
# Je Feld ein Leser mit konstantem Attributnamen (Blatt-Vertrag: kein getattr mit
# variablem Namen); GOAL_REVISION_FIELDS sind genau die Schluessel dieser Tabelle.
_GOAL_REVISION_READERS = {
    "id": lambda g: getattr(g, "id", None),
    "goal_family": lambda g: getattr(g, "goal_family", None),
    "goal_type": lambda g: getattr(g, "goal_type", None),
    "goal_scope": lambda g: getattr(g, "goal_scope", None),
    "rank": lambda g: getattr(g, "rank", None),
    "weight_bps": lambda g: getattr(g, "weight_bps", None),
    "hardness": lambda g: getattr(g, "hardness", None),
    "value_mode": lambda g: getattr(g, "value_mode", None),
    "target_amount_rappen": lambda g: getattr(g, "target_amount_rappen", None),
    "target_wealth_rappen": lambda g: getattr(g, "target_wealth_rappen", None),
    "target_return_bps": lambda g: getattr(g, "target_return_bps", None),
    "success_probability_min_x100": lambda g: getattr(g, "success_probability_min_x100", None),
    "probability_pct": lambda g: getattr(g, "probability_pct", None),
    "start_date": lambda g: getattr(g, "start_date", None),
    "target_date": lambda g: getattr(g, "target_date", None),
    "horizon_years": lambda g: getattr(g, "horizon_years", None),
    "is_ongoing": lambda g: getattr(g, "is_ongoing", None),
    "frequency": lambda g: getattr(g, "frequency", None),
    "pension_pillar": lambda g: getattr(g, "pension_pillar", None),
    "is_active": lambda g: getattr(g, "is_active", None),
    "is_included": lambda g: getattr(g, "is_included", None),
    "lifecycle_decision": lambda g: getattr(g, "lifecycle_decision", None),
}
GOAL_REVISION_FIELDS = tuple(_GOAL_REVISION_READERS)
GOAL_REVISION_PREFIX = "goal-rev/2:"


def goal_revision(goal: Any) -> str:
    material = {name: read(goal) for name, read in _GOAL_REVISION_READERS.items()}
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return GOAL_REVISION_PREFIX + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def goal_status_from_metric(*, probability_ppm: int, lower_bound_ppm: int, tau_ppm: int,
                            ess_x100: int, n_paths: int, outside_horizon: bool) -> str:
    """N-925-03: Status ausschliesslich aus Untergrenze, tau und Stichprobe
    (nie aus der gespeicherten Zeile uebernommen)."""
    if outside_horizon:
        return "ausserhalb_horizont"
    ess_sufficient = ess_x100 >= ESS_ABSOLUTE_FLOOR_X100 and not (
        n_paths > 0 and ess_x100 * 10_000 < ESS_FRACTION_FLOOR_PPM * n_paths)
    if ess_sufficient and lower_bound_ppm >= tau_ppm:
        return "erreichbar"
    if not ess_sufficient and probability_ppm >= TAU_UNREACHABLE_PPM:
        return "unreliable"
    if probability_ppm >= TAU_UNREACHABLE_PPM:
        return "knapp"
    return "nicht_erreichbar"


# P5c / N-930-04: Vorsicht-Rang der Statuswerte (hoeher = vorsichtiger).
# "ausserhalb_horizont" ist keine Einstufung, sondern ein eigener Zustand.
_STATUS_CAUTION = {"erreichbar": 0, "knapp": 1, "unreliable": 2, "nicht_erreichbar": 3}


def _status_from_raw(*, probability: float, lower_bound: float, tau: float, ess: float,
                     n_paths: int, outside_horizon: bool) -> str:
    """Dieselbe Kette wie ``goal_status_from_metric``, aber auf den ungerundeten
    Werten der Optimierer-Zeile (ESS 29.995 ist nicht ausreichend, eine
    Untergrenze 0.7999996 erreicht tau 0.8 nicht)."""
    if outside_horizon:
        return "ausserhalb_horizont"
    ess_sufficient = ess >= ESS_ABSOLUTE_FLOOR_X100 / 100 and not (
        n_paths > 0 and ess < ESS_FRACTION_FLOOR_PPM / 1_000_000 * n_paths)
    if ess_sufficient and lower_bound >= tau:
        return "erreichbar"
    if not ess_sufficient and probability >= TAU_UNREACHABLE_PPM / 1_000_000:
        return "unreliable"
    if probability >= TAU_UNREACHABLE_PPM / 1_000_000:
        return "knapp"
    return "nicht_erreichbar"


def simulation_counts(summary) -> tuple[int, int] | None:
    """mcq2 (A1): (Erfolgspfade, Pfade) einer bewerteten Zielzeile der
    Simulation (``success_paths``/``sample_paths``), sonst None."""
    if not isinstance(summary, Mapping) or summary.get("evaluation_status", "evaluated") != "evaluated":
        return None
    count, n = summary.get("success_paths"), summary.get("sample_paths")
    if isinstance(count, bool) or isinstance(n, bool) or not isinstance(count, int) or not isinstance(n, int):
        return None
    if n <= 0 or not 0 <= count <= n:
        return None
    return count, n


def goal_status_from_counts(*, probability: float, lower_bound: float, tau: float, n_paths: int,
                            outside_horizon: bool = False) -> str:
    """mcq2 (A1): Status einer ungewichteten Nachbewertung (ESS = Pfadzahl) --
    dieselbe Kette wie die Optimizer-Zeile, auf Ganzzahlen UND Rohwerten, die
    vorsichtigere Einstufung gilt."""
    n = int(n_paths)
    ppm = lambda value: int(round(float(value) * 1_000_000))  # noqa: E731
    return conservative_goal_status(
        goal_status_from_metric(probability_ppm=ppm(probability), lower_bound_ppm=ppm(lower_bound),
                                tau_ppm=ppm(tau), ess_x100=n * 100, n_paths=n, outside_horizon=outside_horizon),
        _status_from_raw(probability=float(probability), lower_bound=float(lower_bound), tau=float(tau),
                         ess=float(n), n_paths=n, outside_horizon=outside_horizon),
    )


def reachable_at_tau(row: Mapping[str, Any]) -> bool:
    """Untere Wilson-Grenze >= tau der Zeile UND Status ``erreichbar`` (der
    Status verlangt zusaetzlich ausreichende ESS;
    ``objective.certify_success_indicator``). Fehlende Werte -> False.
    mcq3 (B3): aus ``optimizer.goal_reachability`` hierher (Optimierer-Zeile und
    angezeigte Nachbewertung lesen dieselbe Regel)."""
    lower = row.get("lower_confidence_bound")
    tau = row.get("tau")
    if lower is None or tau is None:
        return False
    return bool(float(lower) >= float(tau) and row.get("status") == "erreichbar")


def conservative_goal_status(*candidates: str | None) -> str:
    """N-930-04: bei Abweichung gilt die vorsichtigere Einstufung. Kandidaten
    ausserhalb der Rangliste (leer/unbekannt) zaehlen nicht; ein abweichender
    Horizont-Zustand gilt als nicht bewertbar statt als Einstufung."""
    known = [c for c in candidates if c in _STATUS_CAUTION or c == "ausserhalb_horizont"]
    if not known:
        return GOAL_STATUS_NOT_ASSESSABLE
    if "ausserhalb_horizont" in known:
        same = all(c == "ausserhalb_horizont" for c in known)
        return "ausserhalb_horizont" if same else GOAL_STATUS_NOT_ASSESSABLE
    return max(known, key=lambda c: _STATUS_CAUTION[c])


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _validation_anchor(target_allocation: Any) -> dict[str, Any] | None:
    """Seed, Wuerfel-Hash und Pfadzahl der unabhaengigen Validierung (der mit
    der Soll-Allokation verknuepfte Optimierer-Lauf); unvollstaendig -> None."""
    run = getattr(target_allocation, "optimization_run", None)
    seed = getattr(run, "validation_seed", None)
    cube_hash = str(getattr(run, "validation_cube_hash", None) or "")
    n_paths = getattr(run, "validation_n_paths", None)
    if not isinstance(seed, int) or isinstance(seed, bool) or len(cube_hash) != 64:
        return None
    if not isinstance(n_paths, int) or isinstance(n_paths, bool) or n_paths <= 0:
        return None
    return {"seed": seed, "cube_hash": cube_hash, "n_paths": n_paths}


def _requires_metric(goal: Any) -> bool:
    return bool(int(getattr(goal, "target_amount_rappen", 0) or 0) > 0
                or int(getattr(goal, "target_wealth_rappen", 0) or 0) > 0)


def build_goal_metric_payload(goals: Iterable[Any], *, mandate: Any, target_allocation: Any) -> dict[str, Any]:
    """Kanonischer Zielkennzahl-Payload einer Soll-Allokation (mit Hash).
    ``goals``: aktive Ziele des Mandats (Aufrufer liest sie aus der DB)."""
    raw = getattr(target_allocation, "goal_achievability_json", None)
    try:
        achievability = json.loads(raw) if raw else []
    except (TypeError, ValueError) as exc:
        raise GoalMetricUncertified("Die Zielanalyse der Soll-Allokation ist nicht lesbar.") from exc
    by_goal = _individual_rows(achievability)
    goals = [g for g in goals if int(getattr(g, "is_active", 1) or 0) == 1
             and int(getattr(g, "is_included", 1) or 0) == 1 and getattr(g, "deleted_at", None) is None]
    currency = str(getattr(mandate, "base_currency", None) or "").strip().upper()
    if not currency:  # N-925-08: kein stiller CHF-Default
        raise GoalMetricUncertified("Die Referenzwährung des Mandats fehlt; die Zielkennzahl wird nicht gebildet.")
    entries: list[dict[str, Any]] = []
    uncertified: list[str] = []
    anchor = _validation_anchor(target_allocation) if any(str(g.id) in by_goal for g in goals) else None
    for goal in goals:
        row = by_goal.get(str(goal.id))
        if row is None:
            if _requires_metric(goal):
                uncertified.append(str(getattr(goal, "label", "") or goal.id))
            continue
        ess = row.get("effective_sample_size")
        try:
            ess_x100 = int(round(float(ess) * 100)) if ess is not None else None
        except (TypeError, ValueError):
            ess_x100 = None
        probability = _ppm(row.get("probability"))
        lower = _ppm(row.get("lower_confidence_bound"))
        tau = _ppm(row.get("tau"))
        seed = row.get("validation_seed")
        # N-925-03: Seed ist Pflicht und muss der Validierung des Laufs entsprechen.
        seed_ok = isinstance(seed, int) and not isinstance(seed, bool) and anchor is not None \
            and seed == anchor["seed"]
        if probability is None or lower is None or tau is None or ess_x100 is None or not seed_ok:
            uncertified.append(str(getattr(goal, "label", "") or goal.id))
            continue
        outside = bool(row.get("outside_simulation_horizon"))
        entries.append({
            "goal_id": str(goal.id),
            "goal_revision": goal_revision(goal),
            "rank": int(getattr(goal, "rank", 0) or 0),
            "hardness": str(getattr(goal, "hardness", "") or ""),
            "target_amount_minor": int(getattr(goal, "target_amount_rappen", 0) or 0)
            or int(getattr(goal, "target_wealth_rappen", 0) or 0),
            "currency": currency,
            "target_date": str(getattr(goal, "target_date", "") or ""),
            "metric_id": GOAL_METRIC_ID,
            "validation_seed": int(seed),
            "effective_sample_size_x100": ess_x100,
            "probability_ppm": probability,
            "lower_bound_ppm": lower,
            "tau_ppm": tau,
            # N-930-04: Status auf den Ganzzahlen, auf den ungerundeten Werten und
            # laut gespeicherter Zeile -- bei Abweichung die vorsichtigere Einstufung.
            "status": conservative_goal_status(
                goal_status_from_metric(
                    probability_ppm=probability, lower_bound_ppm=lower, tau_ppm=tau, ess_x100=ess_x100,
                    n_paths=int(anchor["n_paths"]), outside_horizon=outside),
                _status_from_raw(
                    probability=_float(row.get("probability")), lower_bound=_float(row.get("lower_confidence_bound")),
                    tau=_float(row.get("tau")), ess=_float(ess), n_paths=int(anchor["n_paths"]),
                    outside_horizon=outside),
                *([str(row.get("status"))] if row.get("status") else []),
            ),
            "outside_horizon": outside,
        })
    if uncertified:
        raise GoalMetricUncertified(
            "Für folgende Ziele liegt keine zertifizierte Erfolgswahrscheinlichkeit vor: "
            + ", ".join(sorted(uncertified)) + ". Bitte die Strategie neu berechnen."
        )
    entries.sort(key=lambda item: (item["rank"], item["target_date"], item["goal_id"]))
    payload: dict[str, Any] = {
        "contract_version": GOAL_METRIC_CONTRACT_VERSION,
        "status_policy_version": GOAL_STATUS_POLICY_VERSION,
        "target_allocation_id": str(getattr(target_allocation, "id", "") or ""),
        # = services.goal_analysis_snapshot.goal_analysis_hash (sha256 der gespeicherten Bytes)
        "goal_analysis_hash": hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else None,
        "rounding_policy": PPM_ROUNDING_POLICY,
        # N-925-03: Anker der unabhaengigen Validierungsstichprobe.
        "validation": dict(anchor) if entries and anchor is not None else None,
        "goals": entries,
    }
    payload["goal_metric_payload_hash"] = goal_metric_hash(payload)
    return payload


def canonical_goal_rows(rows: list[dict], target_allocation: Any) -> list[dict]:
    """N-925-03: Anzeige (App, PDF) aus dem kanonischen Payload -- je Zielzeile
    Wahrscheinlichkeit, Untergrenze, tau und Status aus dem Payload (gleiche
    Rundung, neu berechneter Status) samt Payload-Hash.

    P5c / N-930-01: jede zielindividuelle Zeile traegt danach die Anzeige-Felder
    aus ``GOAL_STATUS_DISPLAY``. Ist keine Kennzahl bildbar (unzertifiziert,
    keine Validierung) oder fehlt ein Ziel im Payload, ist der Status
    ``nicht_bewertbar`` -- nie der gespeicherte Optimierer-Status und nie eine
    Ampel. Altbewertungen ohne Scope bleiben "Altbewertung"; die Plan-Solvenz
    bleibt unveraendert (kein Ziel)."""
    if not rows:
        return rows
    mandate = getattr(target_allocation, "mandate", None)
    payload = None
    if mandate is not None:
        try:
            payload = build_goal_metric_payload(
                list(getattr(mandate, "goals", None) or []), mandate=mandate, target_allocation=target_allocation)
        except GoalMetricUncertified:
            payload = None
    by_goal = {entry["goal_id"]: entry for entry in payload["goals"]} if payload else {}
    out: list[dict] = []
    for row in rows:
        scope = str(row.get("evaluation_scope") or "")
        if scope != INDIVIDUAL_SCOPE:
            # Altbewertung: nur Anzeige-Felder, der Rohstatus bleibt (keine Einstufung).
            legacy = {k: v for k, v in goal_status_display(GOAL_STATUS_LEGACY).items() if k != "status"}
            out.append({**row, **legacy} if not scope else row)
            continue
        entry = by_goal.get(str(row.get("goal_id") or ""))
        if entry is None:
            out.append({**row, **goal_status_display(GOAL_STATUS_NOT_ASSESSABLE)})
            continue
        out.append({
            **row,
            "probability": entry["probability_ppm"] / 1_000_000,
            "lower_confidence_bound": entry["lower_bound_ppm"] / 1_000_000,
            "tau": entry["tau_ppm"] / 1_000_000,
            **goal_status_display(entry["status"]),
            "metric_id": entry["metric_id"],
            "goal_metric_payload_hash": payload["goal_metric_payload_hash"],
        })
    return out


def m3_status_by_goal(rows: Iterable[Mapping] | None) -> dict[str, str]:
    """goal_id -> M-3-Status aus bereits kanonischen Zeilen (``canonical_goal_rows``).
    Nur Zeilen mit Payload-Hash zaehlen; alles andere ist nicht bewertbar."""
    out: dict[str, str] = {}
    for row in rows or []:
        if not isinstance(row, Mapping) or str(row.get("evaluation_scope") or "") != INDIVIDUAL_SCOPE:
            continue
        goal_id = str(row.get("goal_id") or "")
        if goal_id and goal_id not in out:
            out[goal_id] = str(row.get("status")) if row.get("goal_metric_payload_hash")                 else GOAL_STATUS_NOT_ASSESSABLE
    return out


# ---------------------------------------------------------------------------
# R-00d / Q4 (H-307): Zielanalyse-Snapshot mit dem Fehlbetrag je Ziel.
#
# Die App zeigte je Ziel den Fehlbetrag im unguenstigen Szenario (P25) aus der
# Simulation des Lesezeitpunkts, das Beratungs- und das Anlagestrategie-PDF
# zeigten ihn nicht (keine persistierte Quelle). Generate friert ihn jetzt je
# Ziel ein (``build_goal_shortfall_snapshot``); App, Reporting-App und beide PDF
# lesen denselben Snapshot (``goal_shortfall_entries``) statt neu zu rechnen.
# Jede Zielkennzahl traegt ihr eigenes Etikett: Erfolgswahrscheinlichkeit,
# Erreichungsgrad (Median) und Fehlbetrag (P25) sind nicht austauschbar.
# Kein Ersatzwert: ohne Bewertung "nicht bewertet", nie 0.
# ---------------------------------------------------------------------------
# H-310c (7.5): v2 friert je Ziel den Fehlbetrag DERSELBEN Auswertung wie die
# gezeigte Erfolgswahrscheinlichkeit ein (Quelle + Wahrscheinlichkeit als
# Bindung) und nennt die Bezugsgroesse. v1 (Fehlbetrag aus der Simulation neben
# der Wahrscheinlichkeit des Optimierers) wird nicht mehr gezeigt.
GOAL_SHORTFALL_SNAPSHOT_VERSION = "ares-goal-shortfall/2"
GOAL_SHORTFALL_METRIC_ID = "shortfall_p25_at_due"
GOAL_MEDIAN_ACHIEVEMENT_METRIC_ID = "median_achievement_pct"
GOAL_SHORTFALL_LABEL = "Fehlbetrag im ungünstigen Szenario (P25)"
GOAL_METRIC_LABELS: dict[str, str] = {
    GOAL_METRIC_ID: "Erfolgswahrscheinlichkeit (nach Priorität)",
    GOAL_MEDIAN_ACHIEVEMENT_METRIC_ID: "Erreichungsgrad im mittleren Szenario (Median)",
    GOAL_SHORTFALL_METRIC_ID: GOAL_SHORTFALL_LABEL,
}
# Die Pfade der Simulation sind nominal; ein real definiertes Ziel ist bis zur
# Faelligkeit mit der Teuerung fortgeschrieben. Der Fehlbetrag ist damit ein
# nominaler Betrag zum Zeitpunkt der Faelligkeit (Ziel minus P25-Wert).
GOAL_SHORTFALL_VALUE_BASIS = "nominal_at_due"
GOAL_SHORTFALL_VALUE_BASIS_LABEL = "nominal, zum Zeitpunkt der Fälligkeit"
GOAL_SHORTFALL_EVALUATED = "evaluated"
GOAL_SHORTFALL_NOT_EVALUATED = "not_evaluated"
GOAL_SHORTFALL_NOT_EVALUATED_TEXT = "nicht bewertet"
GOAL_SHORTFALL_UNAVAILABLE_TEXT = "nicht verfügbar"
# H-318c (Mindestrendite): ein Ziel ohne Betrag (Rendite-/Maximierungsziel)
# hat keinen Fehlbetrag -- «entfällt», nicht «nicht bewertet» neben einer
# bewerteten Erfolgswahrscheinlichkeit.
GOAL_SHORTFALL_NO_AMOUNT_TEXT = "entfällt (kein Betrag)"
GOAL_SHORTFALL_NO_AMOUNT_REASON = "no_amount_target"
# mcq3 (B9): Zieltypen ohne Betrag -- EINE Regel fuer SOLL und IST (beide «entfällt»).
GOAL_SHORTFALL_NO_AMOUNT_TYPES = ("Renditeziel", "Maximierung")
# R-00d (CIO 24.12.): die zwei Kopfkennzahlen der Zielanalyse stehen in
# jedem Kanal gleich prominent nebeneinander, je mit kurzer Definition --
# der gewichtete Mittelwert der Ziele ist kein Planerfolg.
GOAL_WEIGHTED_SUCCESS_LABEL = "Erfolgswahrscheinlichkeit je Ziel (gewichtet)"
GOAL_WEIGHTED_SUCCESS_NOTE = (
    "Nach Zielgewicht gemittelte Erfolgswahrscheinlichkeit der einzelnen Ziele; "
    "kein Mass für den Erfolg des ganzen Plans."
)
PLAN_SOLVENCY_LABEL = "Plan-Solvenz (alle Ziele gemeinsam)"
PLAN_SOLVENCY_NOTE = "Anteil der simulierten Verläufe, in denen alle Ziele gemeinsam finanziert sind."
# R-00d (CIO 24.12.): ein nicht bewertetes Ziel nennt seinen Grund.
GOAL_SHORTFALL_NOT_EVALUATED_REASONS = {
    "due_after_path_end": "die Fälligkeit liegt nach dem Ende der simulierten Verläufe",
    "no_simulation_value": "für dieses Ziel liegt kein Simulationswert vor",
    "invalid_entry": "der gespeicherte Wert ist nicht lesbar",
    "no_amount_target": "das Ziel hat keinen Betrag (Renditeziel oder Maximierung)",
}
# H-310c (7.1): Bezugsgroesse je Ziel -- beim Zahlungsstrom die Summe aller
# Zahlungen im Simulationshorizont (nominal), sonst der Zielbetrag.
GOAL_SHORTFALL_REFERENCE_STREAM = "payment_stream_total_nominal"
GOAL_SHORTFALL_REFERENCE_AMOUNT = "goal_amount_nominal"
GOAL_SHORTFALL_STREAM_SUFFIX = "(Summe)"
_STREAM_GOAL_TYPES = ("Wiederkehrende_Ausgabe", "Pensionsausgabe")
GOAL_SHORTFALL_SOURCES = ("optimizer", "simulation", "reevaluation")  # mcq2 (A1): Nachbewertung
# Kennungen der Kosten-/Renditebasis aus der Reporting-Modellbasis, soweit
# vorhanden (eine spaetere Netto-Prognose bringt ihre eigene Kennung mit).
GOAL_SHORTFALL_COST_BASIS_KEYS = (
    "cost_basis_id", "cost_basis", "fee_basis", "return_measure", "transaction_cost_bps",
    "cost_basis_label",
)
# [INT] 3d (#1159 x #1156): die Notiz nennt die Kostenbasis im Klartext der
# Prognose (``cost_basis_label`` = core.fee_agreement-Label, beim Lauf
# eingefroren), nie die interne Kennung (``mandate_cost_basis_v1``) oder den
# Vereinbarungs-Hash. Aeltere Snapshots ohne Label: Klartext je Status; ohne
# jede Kostenangabe = Lauf vor Einfuehrung der Kostenbasis (brutto). Die Texte
# sind wortgleich mit core.fee_agreement (Test test_int3d_shortfall_cost_text).
# H-340 C-H340-05: ein Netto-Snapshot ohne Etikett belegt keine Herkunft --
# wortgleich mit core.fee_agreement.forecast_cost_head(None).
GOAL_SHORTFALL_COST_TEXT_NET = "nach Mandatsgebühren (Herkunft nicht dokumentiert)"
# Eingefrorene Etikett-Koepfe -> heutiger Kopf (Spiegel von
# core.fee_agreement.FORECAST_LEGACY_HEADS/forecast_cost_head; beide reine
# Blaetter, tests/test_pk01_own_customer_texts.py haelt sie gleich).
GOAL_SHORTFALL_LEGACY_HEADS = (
    ("nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch)",
     "nach Mandatsgebühren gemäss Firmenvorgabe"),
    ("nach Mandatsgebühren gemäss Vereinbarung (Mandat)",
     "nach Mandatsgebühren gemäss Vereinbarung (Mandat)"),
    ("nach Mandatsgebühren gemäss Vereinbarung",
     "nach Mandatsgebühren (Herkunft nicht dokumentiert)"),
    # fee6b: heutige Koepfe (bleiben; die belegte Herkunft setzt der Leser).
    ("nach Mandatsgebühren gemäss Firmenvorgabe", "nach Mandatsgebühren gemäss Firmenvorgabe"),
    ("nach Mandatsgebühren (Herkunft nicht dokumentiert)", "nach Mandatsgebühren (Herkunft nicht dokumentiert)"),
)
GOAL_SHORTFALL_COST_TEXT_GROSS = "vor Mandatsgebühren"
GOAL_SHORTFALL_COST_TEXT_LEGACY = "vor Mandatsgebühren (Lauf vor Einführung der Kostenbasis berechnet)"
_COST_STATUS_TEXTS = {
    "net_of_mandate_fees": GOAL_SHORTFALL_COST_TEXT_NET,
    "gross_before_mandate_fees": GOAL_SHORTFALL_COST_TEXT_GROSS,
}


def goal_shortfall_cost_text(cost: Mapping[str, Any] | None) -> str | None:
    """Kundentext der Kostenbasis eines Fehlbetrags-Snapshots (nie eine Kennung)."""
    cost = cost if isinstance(cost, Mapping) else {}
    label = cost.get("cost_basis_label")
    if isinstance(label, str) and label.strip():
        label = label.strip()
        for head, current in GOAL_SHORTFALL_LEGACY_HEADS:  # H-340 C-H340-05
            if head in label:
                return label.replace(head, current, 1)
        return label
    if not any(cost.get(key) is not None for key in ("cost_basis_id", "cost_basis", "fee_basis")):
        return GOAL_SHORTFALL_COST_TEXT_LEGACY
    return _COST_STATUS_TEXTS.get(str(cost.get("cost_basis") or ""))


def _shortfall_value(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _probability_ppm(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= float(value) <= 1:
        return None
    return int(round(float(value) * 1_000_000))


def _snapshot_goal_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    # H-310c (7.5): der Wert der gezeigten Auswertung (``shortfall_p25_rappen``
    # mit ``shortfall_source``); Zeilen ohne diese Felder (direkte Aufrufer)
    # sind Simulationszeilen.
    sourced = "shortfall_source" in row
    source = row.get("shortfall_source") if sourced else "simulation"
    shortfall = _shortfall_value(row.get("shortfall_p25_rappen") if sourced else row.get("pessimistic_shortfall_rappen"))
    evaluated = (str(row.get("evaluation_status") or "") == GOAL_SHORTFALL_EVALUATED and shortfall is not None
                 and source in GOAL_SHORTFALL_SOURCES)
    reason = None if evaluated else str(
        row.get("shortfall_not_evaluated_reason") or row.get("not_evaluated_reason") or "") or "no_simulation_value"
    stream = str(row.get("goal_type") or "") in _STREAM_GOAL_TYPES
    return {
        "goal_id": str(row.get("goal_id") or ""),
        "label": str(row.get("label") or ""),
        "rank": int(row.get("rank") or 0),
        "target_value_mode": str(row.get("value_mode") or "nominal"),
        "evaluation_status": GOAL_SHORTFALL_EVALUATED if evaluated else GOAL_SHORTFALL_NOT_EVALUATED,
        "not_evaluated_reason": reason,
        "shortfall_p25_rappen": shortfall if evaluated else None,
        "source": source if source in GOAL_SHORTFALL_SOURCES else None,
        "success_probability_ppm": _probability_ppm(row.get("success_probability")),
        "reference_kind": GOAL_SHORTFALL_REFERENCE_STREAM if stream else GOAL_SHORTFALL_REFERENCE_AMOUNT,
        "reference_rappen": _shortfall_value(row.get("shortfall_reference_rappen")),
        # Offen-P2-1 (CIO 31.12.): Zielwert in heutiger Kaufkraft und bei
        # Faelligkeit (``portfolio_engine_payload._goal_value_pair``).
        "target_today_rappen": _shortfall_value(row.get("target_today_rappen")),
        "target_due_rappen": _shortfall_value(row.get("target_due_rappen")),
        # P3-3: Zeitmarke eines Zahlungsstroms (erstes, letztes Zahlungsjahr).
        "payment_span_years": _span_years(row.get("payment_span_years")),
        # mcq2 (P25): Anzeigewert auf die Genauigkeit der Simulation (>= 2 SE);
        # nur gueltig, wenn 0 genau bei 0 und ein positiver Wert positiv bleibt.
        "shortfall_p25_display_rappen": _display_shortfall(
            shortfall if evaluated else None, row.get("shortfall_p25_display_rappen")),
    }


def _span_years(value: Any) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) for v in value) or value[0] > value[1]:
        return None
    return [int(value[0]), int(value[1])]


def _display_shortfall(value: Any, display: Any) -> int | None:
    value, display = _shortfall_value(value), _shortfall_value(display)
    if value is None or display is None or (value == 0) != (display == 0):
        return None
    return display


def build_goal_shortfall_snapshot(goal_analysis: Iterable[Mapping[str, Any]] | None, *, currency: str,
                                  as_of: str, model_basis: Mapping[str, Any] | None = None,
                                  simulations: Any = None, seed: Any = None) -> dict[str, Any] | None:
    """Snapshot der SOLL-Zielanalyse beim Generate (ohne Ziele: None).

    ``goal_analysis``: die mit der Simulation zusammengefuehrten Zielzeilen
    (``pessimistic_shortfall_rappen``, ``evaluation_status``). Ein Ziel ohne
    Simulationswert ist "nicht bewertet" -- nie 0."""
    rows = [row for row in (goal_analysis or []) if isinstance(row, Mapping) and row.get("goal_id")]
    if not rows:
        return None
    code = str(currency or "").strip().upper()
    if not code:
        raise GoalMetricUncertified("Die Referenzwährung fehlt; der Fehlbetrag wird nicht gespeichert.")
    basis = model_basis if isinstance(model_basis, Mapping) else {}
    return {
        "version": GOAL_SHORTFALL_SNAPSHOT_VERSION,
        "metric_id": GOAL_SHORTFALL_METRIC_ID,
        "metric_label": GOAL_SHORTFALL_LABEL,
        "currency": code,
        "as_of": str(as_of or ""),
        "value_basis": GOAL_SHORTFALL_VALUE_BASIS,
        "basis_id": str(basis.get("basis_id") or "") or None,
        "cost_basis": {key: basis[key] for key in GOAL_SHORTFALL_COST_BASIS_KEYS if basis.get(key) is not None},
        "simulations": simulations if isinstance(simulations, int) and not isinstance(simulations, bool) else None,
        "seed": seed if isinstance(seed, int) and not isinstance(seed, bool) else None,
        "goals": sorted((_snapshot_goal_entry(row) for row in rows),
                        key=lambda item: (item["rank"], item["goal_id"])),
    }


def goal_shortfall_entries(raw: Any) -> dict[str, dict[str, Any]]:
    """goal_id -> Anzeige-Eintrag aus dem gespeicherten Snapshot (JSON-Text).

    Jeder Eintrag traegt Wert, Status, Waehrung, Stand, Bezugsgroesse,
    Etikett und Kostenbasis. Unlesbar, andere Version oder ein Wert, der dem
    Status widerspricht -> das Ziel ist "nicht bewertet" (nie 0)."""
    try:
        snapshot = json.loads(raw) if isinstance(raw, str) and raw else None
    except (TypeError, ValueError):
        snapshot = None
    if not isinstance(snapshot, Mapping) or snapshot.get("version") != GOAL_SHORTFALL_SNAPSHOT_VERSION:
        return {}
    currency = str(snapshot.get("currency") or "").strip().upper()
    meta = {
        "metric_id": GOAL_SHORTFALL_METRIC_ID,
        "metric_label": GOAL_SHORTFALL_LABEL,
        "currency": currency or None,
        "as_of": str(snapshot.get("as_of") or "") or None,
        "value_basis": GOAL_SHORTFALL_VALUE_BASIS,
        "value_basis_label": GOAL_SHORTFALL_VALUE_BASIS_LABEL,
        "cost_basis": dict(snapshot["cost_basis"]) if isinstance(snapshot.get("cost_basis"), Mapping) else {},
        "snapshot_version": GOAL_SHORTFALL_SNAPSHOT_VERSION,
    }
    out: dict[str, dict[str, Any]] = {}
    for goal in snapshot.get("goals") or []:
        if not isinstance(goal, Mapping) or not goal.get("goal_id") or str(goal["goal_id"]) in out:
            continue
        value = _shortfall_value(goal.get("shortfall_p25_rappen"))
        evaluated = goal.get("evaluation_status") == GOAL_SHORTFALL_EVALUATED and value is not None and bool(currency)
        out[str(goal["goal_id"])] = {
            **meta,
            "goal_id": str(goal["goal_id"]),
            "label": str(goal.get("label") or ""),
            "evaluation_status": GOAL_SHORTFALL_EVALUATED if evaluated else GOAL_SHORTFALL_NOT_EVALUATED,
            "not_evaluated_reason": None if evaluated else str(goal.get("not_evaluated_reason") or "invalid_entry"),
            "shortfall_p25_rappen": value if evaluated else None,
            "target_value_mode": str(goal.get("target_value_mode") or "nominal"),
            "source": goal.get("source") if goal.get("source") in GOAL_SHORTFALL_SOURCES else None,
            "success_probability_ppm": goal.get("success_probability_ppm")
            if isinstance(goal.get("success_probability_ppm"), int) else None,
            "reference_kind": str(goal.get("reference_kind") or GOAL_SHORTFALL_REFERENCE_AMOUNT),
            "reference_rappen": _shortfall_value(goal.get("reference_rappen")),
            "target_today_rappen": _shortfall_value(goal.get("target_today_rappen")),
            "target_due_rappen": _shortfall_value(goal.get("target_due_rappen")),
            "payment_span_years": _span_years(goal.get("payment_span_years")),
            "shortfall_p25_display_rappen": _display_shortfall(
                value if evaluated else None, goal.get("shortfall_p25_display_rappen")),
        }
    return out


def goal_shortfall_bound_to(entry: Mapping[str, Any] | None, *, source: Any, probability: Any) -> bool:
    """H-310c (7.3/7.5): gehoert der Snapshot-Eintrag zur gezeigten Auswertung?
    Quelle und Erfolgswahrscheinlichkeit (ppm) muessen gleich sein; sonst ist
    der Fehlbetrag in diesem Kanal «nicht verfügbar» (nie still daneben)."""
    if not isinstance(entry, Mapping):
        return False
    if entry.get("evaluation_status") != GOAL_SHORTFALL_EVALUATED:
        return True  # «nicht bewertet» traegt keine Zahl, die abweichen koennte
    ppm = _probability_ppm(probability)
    return entry.get("source") == source and ppm is not None and entry.get("success_probability_ppm") == ppm


def goal_shortfall_snapshot_matches_simulation(raw: Any, monte_carlo: Mapping[str, Any] | None) -> bool:
    """H-310c (7.3): Seed, Pfadzahl und Kostenbasis des Snapshots gegen die
    beim Lesen gerechnete Simulation. Ohne Simulation: keine Aussage (True)."""
    if not isinstance(monte_carlo, Mapping) or not monte_carlo:
        return True
    try:
        snapshot = json.loads(raw) if isinstance(raw, str) and raw else None
    except (TypeError, ValueError):
        return False
    if not isinstance(snapshot, Mapping):
        return False
    cost = monte_carlo.get("cost_basis") if isinstance(monte_carlo.get("cost_basis"), Mapping) else {}
    stored_cost = snapshot.get("cost_basis") if isinstance(snapshot.get("cost_basis"), Mapping) else {}
    live_cost = {"cost_basis_id": cost.get("version"), "cost_basis": cost.get("status"),
                 "fee_basis": cost.get("fee_agreement_sha256")}
    return (
        snapshot.get("seed") == monte_carlo.get("seed")
        and snapshot.get("simulations") == monte_carlo.get("simulations")
        and all(stored_cost.get(key) == value for key, value in live_cost.items() if value is not None)
    )


def goal_shortfall_cell_parts(entry: Mapping[str, Any] | None, format_amount: Any) -> tuple[str, str | None]:
    """(Hauptteil, Zusatz) der Zelle; Zusatz «(Summe)» beim Zahlungsstrom
    (H-310c 7.1: Summe aller fehlenden Zahlungen, nominal), sonst None."""
    if not isinstance(entry, Mapping):
        return GOAL_SHORTFALL_UNAVAILABLE_TEXT, None
    value = _shortfall_value(entry.get("shortfall_p25_rappen"))
    if entry.get("evaluation_status") != GOAL_SHORTFALL_EVALUATED or value is None or not entry.get("currency"):
        if entry.get("not_evaluated_reason") == GOAL_SHORTFALL_NO_AMOUNT_REASON:
            return GOAL_SHORTFALL_NO_AMOUNT_TEXT, None
        return GOAL_SHORTFALL_NOT_EVALUATED_TEXT, None
    stream = entry.get("reference_kind") == GOAL_SHORTFALL_REFERENCE_STREAM
    shown = _display_shortfall(value, entry.get("shortfall_p25_display_rappen"))  # mcq2 (P25)
    return (str(format_amount(value if shown is None else shown, str(entry["currency"]))),
            (GOAL_SHORTFALL_STREAM_SUFFIX if stream else None))


def goal_shortfall_cell_text(entry: Mapping[str, Any] | None, format_amount: Any) -> str:
    """Anzeige eines Snapshot-Eintrags in jedem Kanal: Betrag in der Waehrung
    des Snapshots (beim Zahlungsstrom mit «(Summe)»), "nicht bewertet" (nie 0)
    oder "nicht verfügbar" (kein Snapshot). ``format_amount(rappen, currency)``
    ist der Kanal-Formatierer."""
    main, suffix = goal_shortfall_cell_parts(entry, format_amount)
    return f"{main} {suffix}" if suffix else main


def _note_amount(rappen: int, currency: str) -> str:
    francs = int(round(int(rappen) / 100))
    return f"{currency} {francs:,}".replace(",", "'")


def goal_shortfall_reason_text(entry: Mapping[str, Any] | None) -> str | None:
    """Grund eines nicht bewerteten Fehlbetrags in Kundensprache, sonst ``None``."""
    if not isinstance(entry, Mapping) or entry.get("evaluation_status") == GOAL_SHORTFALL_EVALUATED:
        return None
    reason = str(entry.get("not_evaluated_reason") or "no_simulation_value")
    return GOAL_SHORTFALL_NOT_EVALUATED_REASONS.get(reason, GOAL_SHORTFALL_NOT_EVALUATED_REASONS["no_simulation_value"])


def _as_of_label(as_of: Any) -> str:
    parts = str(as_of or "")[:10].split("-")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        return f"{parts[2]}.{parts[1]}.{parts[0]}"
    return "unbekannt"


def goal_shortfall_note(entries: Iterable[Mapping[str, Any] | None], *, target_column: bool = True) -> str | None:
    """Definition und Bezug des gespeicherten Fehlbetrags (ein Satz je Kanal);
    None ohne Snapshot-Eintrag. ``target_column``: die Tabelle des Kanals hat
    eine Spalte Zielwert (P3-5, CIO 31.12.: sonst kein Satz ueber den
    Zielwert)."""
    entries = [item for item in entries or [] if isinstance(item, Mapping)]  # Generator nur einmal lesbar
    entry = entries[0] if entries else None
    if entry is None:
        return None
    cost_text = goal_shortfall_cost_text(entry.get("cost_basis"))
    return (
        f"{GOAL_SHORTFALL_LABEL}: Differenz zwischen Zielbetrag und dem Wert, der in 75 % "
        "der simulierten Verläufe mindestens erreicht wird. "
        f"Währung {entry.get('currency') or 'unbekannt'}, Stand {_as_of_label(entry.get('as_of'))}, "
        f"Bezugsgrösse {GOAL_SHORTFALL_VALUE_BASIS_LABEL}."
        + _stream_reference_sentence(entries, target_column=target_column)
        + (f" Kostenbasis: {cost_text.rstrip('.')}." if cost_text else "")
        + f" Ein Ziel ohne Bewertung ist als «{GOAL_SHORTFALL_NOT_EVALUATED_TEXT}» ausgewiesen."
    )


def _stream_reference_sentence(entries: Iterable[Mapping[str, Any] | None], *, target_column: bool = True) -> str:
    """H-310c (7.1): beim Zahlungsstrom ist der Fehlbetrag die Summe aller
    fehlenden Zahlungen (nominal), der Zielwert dagegen der Jahresbetrag --
    der Satz nennt die Bezugssumme je Strom."""
    streams = [
        item for item in entries or [] if isinstance(item, Mapping)
        and item.get("reference_kind") == GOAL_SHORTFALL_REFERENCE_STREAM
        and item.get("evaluation_status") == GOAL_SHORTFALL_EVALUATED
    ]
    if not streams:
        return ""
    totals = "; ".join(
        f"{item.get('label') or 'Zahlungsstrom'}: {_note_amount(item['reference_rappen'], str(item.get('currency') or ''))}"
        for item in streams if isinstance(item.get("reference_rappen"), int)
    )
    return (
        f" «{GOAL_SHORTFALL_STREAM_SUFFIX}»: beim Zahlungsstrom ist der Fehlbetrag die Summe aller "
        "fehlenden Zahlungen, nominal" + ("; der Zielwert ist dort der Jahresbetrag." if target_column else ".")
        + (f" Summe aller Zahlungen im Simulationshorizont – {totals}." if totals else "")
    )


__all__ = [
    "goal_shortfall_bound_to",
    "goal_shortfall_cell_parts",
    "goal_shortfall_cell_text",
    "goal_shortfall_snapshot_matches_simulation",
    "goal_shortfall_note",
    "goal_shortfall_reason_text",
    "build_goal_shortfall_snapshot",
    "goal_shortfall_entries",
    "GOAL_METRIC_LABELS",
    "GOAL_SHORTFALL_LABEL",
    "GOAL_SHORTFALL_METRIC_ID",
    "GOAL_SHORTFALL_NOT_EVALUATED_REASONS",
    "GOAL_WEIGHTED_SUCCESS_LABEL",
    "GOAL_WEIGHTED_SUCCESS_NOTE",
    "PLAN_SOLVENCY_LABEL",
    "PLAN_SOLVENCY_NOTE",
    "GOAL_SHORTFALL_NOT_EVALUATED_TEXT",
    "GOAL_SHORTFALL_SNAPSHOT_VERSION",
    "GOAL_SHORTFALL_UNAVAILABLE_TEXT",
    "GOAL_SHORTFALL_VALUE_BASIS_LABEL",
    "canonical_goal_rows",
    "conservative_goal_status",
    "goal_status_from_counts",
    "reachable_at_tau",
    "simulation_counts",
    "GOAL_SHORTFALL_NO_AMOUNT_TYPES",
    "GOAL_REVISION_FIELDS",
    "GOAL_STATUS_DISPLAY",
    "GOAL_STATUS_LEGACY",
    "GOAL_STATUS_NOT_ASSESSABLE",
    "goal_status_display",
    "goal_status_fields",
    "m3_status_by_goal",
    "goal_status_from_metric",
    "GOAL_METRIC_CONTRACT_VERSION",
    "GOAL_METRIC_ID",
    "GOAL_STATUS_POLICY_VERSION",
    "GoalMetricUncertified",
    "build_goal_metric_payload",
    "goal_metric_hash",
]
