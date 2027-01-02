"""zielwk2 (CIO 01.01.2027, Punkt 7): Lage der Ziele im Vermoegensfaecher --
EINE Regel fuer Bericht-PDF und Reporting-App.

Spalte des Ziel-Markers (Kalenderjahr-Bucket der Engine: Spalte t = Vermoegen
am Ende des Kalenderjahres Startjahr + t - 1; GOAL-CALENDAR-HORIZON-PARITY-001)
und Zeitmarke eines Zahlungsstroms (erste bis letzte Zahlung, ueberlappende
Stroeme je in eigener Bahn). Das PDF zeichnet damit
(``services.pdf.components.goal_classification`` / ``mc_paths_chart``), der
Bericht-Payload liefert ``fan_t_index`` und ``payment_span_mark`` an die
Reporting-App; das Frontend rechnet nichts nach.

Stdlib-Blattmodul (FAN_OUT_EXEMPT_LEAVES).
"""
from __future__ import annotations

from typing import Any, Iterable

FAN_COLUMN_OK = "ok"
FAN_COLUMN_PAST = "past"
FAN_COLUMN_BEYOND_HORIZON = "beyond_horizon"
FAN_COLUMN_UNKNOWN = "unknown"


def _year(value: Any) -> int | None:
    """Jahr aus den ersten vier Ziffern («2035-12-31», «2035»), sonst None."""
    head = str(value or "")[:4]
    return int(head) if len(head) == 4 and all(c in "0123456789" for c in head) else None


def _amount(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fan_column(target_date: Any, target_amount: Any, time_axis: Any) -> tuple[str, int | None]:
    """(Zustand, Spalte) eines Ziels mit Datum und Betrag: ``ok`` mit der
    Spalte ``Jahr - Startjahr + 1``; ``past`` vor der Achse; ``beyond_horizon``
    hinter der letzten Spalte; ``unknown`` ohne Jahr, ohne positiven Betrag
    oder ohne lesbare Achse."""
    axis = list(time_axis or [])
    start, end = (_year(axis[0]), _year(axis[-1])) if axis else (None, None)
    year = _year(target_date)
    amount = _amount(target_amount)
    if start is None or end is None or year is None or amount is None or amount <= 0:
        return FAN_COLUMN_UNKNOWN, None
    if year < start:
        return FAN_COLUMN_PAST, None
    column = year - start + 1
    if year > end or column > len(axis) - 1:
        return FAN_COLUMN_BEYOND_HORIZON, None
    return FAN_COLUMN_OK, column


def payment_span_years(goal: Any) -> list[int] | None:
    """Erstes und letztes Zahlungsjahr eines Zahlungsstroms (Server-Feld
    ``payment_span_years``), sonst None."""
    span = goal.get("payment_span_years") if isinstance(goal, dict) else None
    if not isinstance(span, (list, tuple)) or len(span) != 2:
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) for v in span) or span[0] > span[1]:
        return None
    return [int(span[0]), int(span[1])]


def goal_span_indices(goal: Any, time_axis: Any) -> tuple[int, int] | None:
    """Spalten der ersten und letzten Zahlung, auf den Horizont begrenzt;
    None ohne Strom oder ausserhalb des Horizonts."""
    span = payment_span_years(goal)
    axis = list(time_axis or [])
    start = _year(axis[0]) if axis else None
    if span is None or len(axis) < 2 or start is None:
        return None
    first, last = span[0] - start + 1, span[1] - start + 1
    if last < 1 or first > len(axis) - 1:
        return None
    return max(1, first), min(len(axis) - 1, last)


def goal_span_marks(goals: Iterable[Any], time_axis: Any) -> dict[str, dict[str, int]]:
    """Je Zahlungsstrom erste und letzte Spalte und die Bahn: ueberlappende
    Stroeme je in eigener Bahn, in der Folge der ersten Zahlung, bei
    Gleichstand in der Folge von ``goals``."""
    spans = []
    for position, goal in enumerate(goals or []):
        span = goal_span_indices(goal, time_axis)
        if span is not None:
            spans.append((span[0], position, str(goal.get("goal_id") or ""), span))
    placed: list[tuple[int, int, int]] = []
    out: dict[str, dict[str, int]] = {}
    for _first, _position, goal_id, span in sorted(spans):
        busy = {lane for first, last, lane in placed if first <= span[1] and span[0] <= last}
        lane = next(lane for lane in range(len(placed) + 1) if lane not in busy)
        placed.append((span[0], span[1], lane))
        out[goal_id] = {"first": span[0], "last": span[1], "lane": lane}
    return out


def fan_marks(goals: Iterable[Any], time_axis: Any) -> dict[str, dict[str, Any]]:
    """goal_id -> ``fan_t_index`` (Spalte des Markers, None ohne) und
    ``payment_span_mark`` (Zeitmarke eines Stroms, None ohne) -- die Felder,
    die der Bericht-Payload der Reporting-App liefert."""
    goals = [g for g in goals or [] if isinstance(g, dict)]
    spans = goal_span_marks(goals, time_axis)
    out: dict[str, dict[str, Any]] = {}
    for goal in goals:
        goal_id = str(goal.get("goal_id") or "")
        _state, column = fan_column(goal.get("target_date"), goal.get("target_amount_rappen"), time_axis)
        out[goal_id] = {"fan_t_index": column, "payment_span_mark": spans.get(goal_id)}
    return out


__all__ = [
    "FAN_COLUMN_BEYOND_HORIZON", "FAN_COLUMN_OK", "FAN_COLUMN_PAST", "FAN_COLUMN_UNKNOWN",
    "fan_column", "fan_marks", "goal_span_indices", "goal_span_marks", "payment_span_years",
]
