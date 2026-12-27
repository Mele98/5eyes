"""H-306 Rest 1: Testhilfen fuer den Stress-Katalog in der Referenzwaehrung.

Seit die Stresszahlen mit den Kursen des Stresszeitraums in die
Referenzwaehrung umgerechnet werden (ohne Kurse: Szenario nicht ausgewiesen),
brauchen Tests der Katalog-Arithmetik bzw. der Kanaele (Pfad, Erholung,
Gate, Labels) Kurse. ``IDENTITY_FX`` und ``seed_flat_stress_fx`` liefern
unveraenderte Kurse (Kursverhaeltnis 1): die Zahlen entsprechen dann den
Katalogwerten, die Umrechnung selbst prueft tests/test_h306_bt_rest.py.
"""
from __future__ import annotations

import datetime
import uuid


class _IdentityFx:
    """Kursverhaeltnis 1 an allen Phasengrenzen (keine Waehrungswirkung)."""

    reference_currency = "CHF"

    def __init__(self):
        self.used: dict = {}

    def ratio(self, ccy: str, start: str, end: str) -> float:  # noqa: ARG002
        return 1.0


IDENTITY_FX = _IdentityFx()


def stress_window_dates() -> list[str]:
    from services.backtest_stress import _SCENARIOS, fx_windows

    return sorted({d for s in _SCENARIOS for window in fx_windows(s) for d in window})


def seed_flat_stress_fx(session, currencies=("USD", "EUR"), rate_x10000: int = 10000) -> None:
    """Kurse ``1 <ccy> = 1 CHF`` an allen Phasengrenzen des Katalogs."""
    from models.snapshots import AssetClassFxHistory

    now = datetime.datetime.now(datetime.UTC).isoformat()
    for ccy in currencies:
        for d in stress_window_dates():
            session.add(AssetClassFxHistory(
                id=str(uuid.uuid4()), currency=ccy, price_date=d, rate_to_chf_x10000=rate_x10000,
                source="test:flat", created_at=now, updated_at=now,
            ))
    session.flush()
