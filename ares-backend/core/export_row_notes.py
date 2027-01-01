"""H-389 (A1210b-06): Vermerke je Zeile der DSG-Auskunft.

Stdlib-Blatt ohne Projektkopplung. Die Auskunft (``services/data_export.py``)
gibt die gespeicherten Daten vollstaendig aus; ein Fachdienst, der
gespeicherte Werte beim Lesen sperrt, meldet hier eine Regel an, die je Zeile
einen Vermerk liefert (z. B. «zurückgehalten, Grund …»). Abhaengigkeit
umgedreht: der Export kennt den Dienst nicht, der Dienst nicht den Export.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

_NOTES: dict = {}


def register_row_note(table: str, note: Callable[[Any, dict], Optional[dict]]) -> None:
    """Regel je Tabelle (eine Quelle: die letzte Anmeldung gilt)."""
    _NOTES[str(table)] = note


def row_note(table: str) -> Optional[Callable[[Any, dict], Optional[dict]]]:
    return _NOTES.get(str(table))


__all__ = ["register_row_note", "row_note"]
