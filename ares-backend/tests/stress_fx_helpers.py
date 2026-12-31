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

    def reference_stress_catalog(self):
        # wie StressFx: Referenzreihen-Zellen fuer das Optimierer-Panel (d1chf2)
        from services.backtest_stress import reference_stress_catalog
        return reference_stress_catalog(self.reference_currency)


IDENTITY_FX = _IdentityFx()


class _IdentityFxUsd(_IdentityFx):
    """d1chf2 (H-354 P2-D): Katalog-Arithmetik in der Katalogwaehrung.

    Fuer eine CHF-Referenz rechnet der Stress die Obligationen mit der
    Schweizer Reihe des Backtests (nur Jahre mit Wert, sonst «nicht
    berechnet»). Tests, die die Katalogwerte selbst pruefen, rechnen deshalb
    mit Referenz USD (= Katalogwaehrung) und Kursverhaeltnis 1."""

    reference_currency = "USD"


IDENTITY_FX_USD = _IdentityFxUsd()

# Szenarien, die fuer ein CHF-Mandat mit Obligationen ohne Schweizer Reihe
# «nicht berechnet» sind. d1chf3 (H-354 B-1): 2008/09 und Covid rechnen mit der
# kalibrierten Modellreihe (SNB); 2000-2002 (Kategorienrenditen erst ab
# 29.12.2000) und 1973/74 (vor den SNB-Tagesreihen) bleiben ohne Reihe.
CHF_BOND_UNBACKED_SCENARIOS = frozenset({"dotcom_2000_2002", "stagflation_1973_1974"})


def stress_window_dates() -> list[str]:
    from services.backtest_stress import _SCENARIOS, fx_windows

    return sorted({d for s in _SCENARIOS for window in fx_windows(s) for d in window})


def seed_flat_stress_fx(session, currencies=("USD", "EUR"), rate_x10000: int = 10000) -> None:
    """Kurse ``1 <ccy> = 1 CHF`` an allen Phasengrenzen des Katalogs. A1199-01:
    am unterjaehrigen Ereignistag (``stress_event_dates``) mit Status
    ``observed`` -- dort zaehlt nur eine eigene Beobachtung; die Jahresenden
    bleiben ohne Status (Altbestand, kalenderbasiert)."""
    from core.stress_catalog import stress_event_dates
    from models.snapshots import AssetClassFxHistory

    now = datetime.datetime.now(datetime.UTC).isoformat()
    events = set(stress_event_dates())
    for ccy in currencies:
        for d in stress_window_dates():
            session.add(AssetClassFxHistory(
                id=str(uuid.uuid4()), currency=ccy, price_date=d, rate_to_chf_x10000=rate_x10000,
                source="test:flat", created_at=now, updated_at=now,
                observation="observed" if d in events else None,
            ))
    session.flush()


def mark_event_days_observed(session_factory) -> None:
    """A1199-01: Testkurse am unterjaehrigen Katalog-Ereignistag als beobachtet
    markieren (wie der heutige Kursabgleich bzw. der Nachlauf); Jahresenden und
    amtliche Monatszeilen bleiben unveraendert."""
    from core.stress_catalog import stress_event_dates
    from models.snapshots import AssetClassFxHistory

    with session_factory() as s:
        for row in s.query(AssetClassFxHistory).filter(
                AssetClassFxHistory.price_date.in_(stress_event_dates()),
                AssetClassFxHistory.observation.is_(None)).all():
            row.observation = "observed"
        s.commit()
