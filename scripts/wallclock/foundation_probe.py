"""Messeinheit des gepaarten Foundation-Laufzeit-Sentinels (H-351 #1176).

Diese Datei wird NICHT von der normalen Suite gesammelt (liegt ausserhalb von
``ares-backend/tests``). ``scripts/wallclock/paired_sentinel.py`` kopiert sie
byte-identisch als ``tests/_ares_wallclock_probe.py`` in den Basis- UND in den
Kopf-Baum und ruft sie dort je Messung in einem frischen, seriellen
pytest-Prozess auf (``-p no:xdist``). So laufen Basis und Kopf mit identischem
Messgeschirr, identischem Foundation-Input und der jeweiligen ``conftest.py``
(Wegwerf-DB, nie die Live-DB). Gemessen wird ausschliesslich der Produktcode
des jeweiligen Baums.

Ergebnis je Lauf: JSON nach ``$ARES_WALLCLOCK_PROBE_OUT`` mit ``elapsed_ms``
(echte Wanduhr des Optimierers, wie im bisherigen Sentinel), ``verdict`` und
``payload_sha256`` (kanonischer Hash des Shadow-Payloads ohne fluechtige
Felder) -- der Vergleich Basis/Kopf verlangt Ergebnisgleichheit.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base  # noqa: E402
from models import (  # noqa: E402,F401
    allocation, clients, mandates, profiling, review, snapshots, users, wealth,
)

configure_mappers()

import services.portfolio_engine as pe  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.users import User  # noqa: E402
from services.foundation_example import (  # noqa: E402
    FOUNDATION_MANDATE_NUMBER,
    upsert_foundation_example_case,
)
from services.portfolio_engine import (  # noqa: E402
    ensure_runtime_reference_data,
    generate_target_allocation,
)
from services.shadow_comparison import build_shadow_comparison_payload  # noqa: E402

# Fluechtige Felder: Laufzeit (und das allein daraus abgeleitete Verdikt),
# zufaellige IDs, Zeitstempel und der ueber Ziel-IDs/Zeitstempel gebildete
# goal_snapshot_hash. Alles andere ist Fachergebnis und muss zwischen Basis
# und Kopf identisch sein.
VOLATILE_KEYS = frozenset({"id", "verdict", "verdict_notes", "verdict_detail", "goal_snapshot_hash"})
VOLATILE_SUFFIXES = ("_at", "_id", "_ids", "_timestamp", "_ms")


def _strip_volatile(value):
    if isinstance(value, dict):
        return {
            k: _strip_volatile(v)
            for k, v in value.items()
            if k not in VOLATILE_KEYS and not k.endswith(VOLATILE_SUFFIXES)
        }
    if isinstance(value, list):
        return [_strip_volatile(v) for v in value]
    if isinstance(value, float):
        return repr(value)
    return value


def canonical_payload(payload: dict) -> str:
    return json.dumps(_strip_volatile(payload), sort_keys=True, separators=(",", ":"), default=str)


def payload_sha256(payload: dict) -> str:
    return hashlib.sha256(canonical_payload(payload).encode("utf-8")).hexdigest()


def test_ares_wallclock_probe(tmp_path, monkeypatch):
    out = os.environ["ARES_WALLCLOCK_PROBE_OUT"]
    engine = create_engine(
        f"sqlite:///{tmp_path / 'wallclock_probe.db'}",
        connect_args={"check_same_thread": False},
    )
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        advisor_id = "advisor-foundation-smoketest"
        with sf() as s:
            advisor = User(
                id=advisor_id,
                username="advisor-foundation",
                password_hash="h",
                full_name="Foundation Advisor",
                role="advisor",
                is_active=1,
                created_at="2026-05-24T00:00:00.000Z",
                updated_at="2026-05-24T00:00:00.000Z",
            )
            s.add(advisor)
            s.commit()
            upsert_foundation_example_case(s, advisor)
            ensure_runtime_reference_data(s, advisor_id)
            s.commit()
            mandate_id = (
                s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one().id
            )
        monkeypatch.setattr(pe.settings, "optimizer_mode", "shadow_stochastic")
        with sf() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mandate_id).first()
            result = generate_target_allocation(s, mandate, advisor_id, preferences=None)
            assert result["target_allocation"].shadow_optimization_json, "kein Stochastic-Pass"
            s.commit()
        with sf() as s:
            payload = build_shadow_comparison_payload(s, mandate_id)
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()
    dump = os.environ.get("ARES_WALLCLOCK_PROBE_DUMP")
    if dump:
        Path(dump).write_text(canonical_payload(payload), encoding="utf-8")
    Path(out).write_text(
        json.dumps(
            {
                "elapsed_ms": int(payload["elapsed_ms"]["stochastic"]),
                "verdict": payload["verdict"],
                "verdict_notes": payload.get("verdict_notes") or [],
                "payload_sha256": payload_sha256(payload),
            }
        ),
        encoding="utf-8",
    )
