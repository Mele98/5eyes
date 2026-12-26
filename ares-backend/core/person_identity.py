"""Natuerliche Person hinter einem Konto (Vier-Augen-Pruefungen).

Stdlib-Blatt (keine Projektkopplung): eine Regel fuer alle Vier-Augen-Wege.
``services/auth.py::same_person`` und die IC-Freigabe der Referenzpakete
(``services/optimizer_policy_lifecycle.py``) lesen dieselbe Normalisierung.
"""
from __future__ import annotations

from typing import Any, Iterable


def normalize_email_identity(value: Any) -> str:
    """N-897-02: Postfach-Identitaet fuer die Vier-Augen-Pruefung -- Gross-/
    Kleinschreibung und Leerzeichen egal, ``+alias`` im lokalen Teil entfernt
    (``Max+kyc@Firma.ch`` == ``max@firma.ch``). Gleiche Regel wie
    services/recommendation_release_gate.py::_email_identity (Test)."""
    raw = str(value or "").strip().lower()
    if "@" not in raw:
        return raw
    local, _, domain = raw.rpartition("@")
    return local.split("+", 1)[0] + "@" + domain


def same_natural_person(first_id: Any, first_email: Any, second_id: Any, second_email: Any) -> bool:
    """Dieselbe Person, soweit technisch erkennbar: gleiche Konto-ID oder
    (zweites Konto) dieselbe normalisierte E-Mail-Adresse."""
    if not first_id or not second_id:
        return False
    if str(first_id) == str(second_id):
        return True
    a = normalize_email_identity(first_email)
    b = normalize_email_identity(second_email)
    return bool(a) and a == b


def is_compromised_at(compromised_since: Any, decided_at: Any) -> bool:
    """H11 (N-897-19): ein als kompromittiert gemeldetes Konto entwertet jede
    Handlung ab ``compromised_since`` (ISO-Zeitstempel, Textvergleich wie
    services/recommendation_release_gate.py). Ohne Entscheidzeit gilt das
    Konto ab Meldung als gesperrt."""
    if not compromised_since:
        return False
    return decided_at is None or str(decided_at) >= str(compromised_since)


def any_same_person(candidate: tuple[Any, Any], others: Iterable[tuple[Any, Any]]) -> bool:
    """True, wenn ``candidate`` (ID, E-Mail) dieselbe Person wie eines der
    ``others`` ist."""
    return any(same_natural_person(candidate[0], candidate[1], oid, omail) for oid, omail in others)


__all__ = [
    "any_same_person",
    "is_compromised_at",
    "normalize_email_identity",
    "same_natural_person",
]
