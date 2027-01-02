"""H-370 (mcdet): Probe fuer den Prozess-Determinismus der Allokations-MC.

Wird von ``tests/test_h370_mc_seed_determinism.py`` je Lauf in einem EIGENEN
Python-Prozess gestartet (eigener PYTHONHASHSEED, eigene Temp-DB, frische
uuid4-IDs fuer Mandat, Mandant und CMA). Legt den Fundament-Fall
(MX-FOUNDATION-01) unter dem festen Stichtag 2027-01-02 an und gibt Seed,
P10/P50/P90 je Jahr, das erste Jahr mit P50 < 0 und einen Digest des ganzen
``monte_carlo``-Payloads als eine JSON-Zeile ``H370 {...}`` aus.

Aufruf: ``python tests/h370_mc_seed_probe.py <tmp_dir> [<stichtag>]`` mit cwd =
ares-backend; ``<stichtag>`` im ISO-Format, Standard 2027-01-02 (mcq, H-375 F3:
zweite Probe mit anderem Stichtag im gleichen Jahr).
Die Live-DB wird nie beruehrt: DB_PATH zeigt vor jedem Import in ``tmp_dir``.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import date
from pathlib import Path


_REFERENCE_ID_KEYS = frozenset({"goal_id", "goal_ids"})
# mcq2 (A1212 A1/A3): neue Schluessel derselben Pfade (Zaehler/Nenner je Ziel,
# P25-Stufe, Kennzahl-Stufen, Plan-Solvenz, Bereich des Aufbrauchjahrs). ``mc_digest`` bleibt der Digest
# OHNE sie (Pin unveraendert = keine Zahl des Kerns hat sich bewegt);
# ``mc_digest_mcq2`` deckt den ganzen Payload und wird zwischen Prozessen verglichen.
_MCQ2_SUMMARY_KEYS = ("success_paths", "sample_paths", "shortfall_p25_display_step_rappen")


# H-399 D2: das exakte p = k/n neben jedem Ganzzahlfeld (dieselben Zaehler) -- wie
# mcq2 NICHT im ``mc_digest`` (Pin unveraendert = keine Zahl des Kerns bewegt).
_H399_EXACT_KEYS = ("target_loss_probability_1y", "current_loss_probability_1y", "target_downside_probability",
                    "target_depletion_probability", "current_depletion_probability")


def _without_mcq2_fields(mc: dict) -> dict:
    out = {k: v for k, v in mc.items() if k != "target_plan_solvency" and k not in _H399_EXACT_KEYS}
    for key in ("goal_summaries", "current_goal_summaries"):
        out[key] = [{k: v for k, v in row.items() if k not in _MCQ2_SUMMARY_KEYS} for row in mc.get(key) or []]
    precision = dict(mc.get("display_precision") or {})
    precision.pop("kpi_steps_bps", None)
    # A4/A5: Wilson-Bereich des Aufbrauchjahrs (first/last) je Verzehr-Spalte;
    # mcq3 (B4): ``open_end`` (Bereich am Horizont offen) ist ebenfalls neu.
    for key, columns in list(precision.items()):
        if key.endswith("depletion_columns") and isinstance(columns, dict):
            precision[key] = {q: {k: v for k, v in (entry or {}).items() if k not in ("first", "last", "open_end")}
                              for q, entry in columns.items()}
    out["display_precision"] = precision
    return out


def _without_reference_ids(value):
    """Der ``monte_carlo``-Payload ohne Datenbank-Verweise (``goal_id``): sie
    sind Etiketten der Zeilen, keine Rechenergebnisse. Alles andere -- jede
    Zahl, jeder Text, die Reihenfolge der Ziele -- bleibt im Digest."""
    if isinstance(value, dict):
        return {k: _without_reference_ids(v) for k, v in value.items() if k not in _REFERENCE_ID_KEYS}
    if isinstance(value, list):
        return [_without_reference_ids(v) for v in value]
    return value


def main(tmp_dir: str, valuation_iso: str = "2027-01-02") -> None:
    tmp = Path(tmp_dir)
    tmp.mkdir(parents=True, exist_ok=True)
    os.environ["DB_PATH"] = str(tmp / "h370.db")
    os.environ["BACKUP_DIR"] = str(tmp / "backups")
    os.environ["LOG_DIR"] = str(tmp / "logs")
    os.environ["TENANT_MASTER_KEK_FILE"] = ""
    os.environ["DB_KEY_FILE"] = ""
    os.environ["MARKET_DATA_EVENT_FOLLOWUP_ENABLED"] = "false"
    if not os.environ.get("TENANT_MASTER_KEK", "").strip():
        from cryptography.fernet import Fernet

        os.environ["TENANT_MASTER_KEK"] = Fernet.generate_key().decode("ascii")
    backend = Path(__file__).resolve().parents[1]
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))

    from sqlalchemy import create_engine
    from sqlalchemy.orm import configure_mappers, sessionmaker

    from database import Base
    from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: F401
    from models import tenant as _tenant  # noqa: F401
    from models.users import User
    import services.portfolio_engine_mc_simulation as sim
    from services.foundation_example import upsert_foundation_example_case
    from services.valuation_clock import bound_valuation_date

    captured: list[dict] = []
    original = sim._run_allocation_monte_carlo

    def capture(**kwargs):
        result = original(**kwargs)
        captured.append(result)
        return result

    sim._run_allocation_monte_carlo = capture
    configure_mappers()
    engine = create_engine(f"sqlite:///{tmp / 'h370.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    try:
        with bound_valuation_date(date.fromisoformat(valuation_iso)):
            advisor = User(
                id="h370-advisor", username="h370", password_hash="h", full_name="Advisor",
                role="advisor", is_active=1,
                created_at="2027-01-02T00:00:00.000Z", updated_at="2027-01-02T00:00:00.000Z",
            )
            session.add(advisor)
            session.commit()
            summary = upsert_foundation_example_case(session, advisor)
            session.commit()
    finally:
        session.close()
        engine.dispose()
    if not captured:
        raise SystemExit("keine Allokations-Simulation gelaufen")
    mc = captured[0]
    labels = list(mc.get("year_labels") or [])
    p50 = list(mc.get("target_p50_series_rappen") or [])
    print("H370 " + json.dumps({
        "mandate_id": summary.get("mandate_id"),
        "hashseed": os.environ.get("PYTHONHASHSEED"),
        "valuation_date": valuation_iso,
        "seed": mc.get("seed"),
        "year_labels": labels,
        "p10": mc.get("target_p10_series_rappen"),
        "p50": p50,
        "p90": mc.get("target_p90_series_rappen"),
        "first_negative_p50_year": next((labels[i] for i, v in enumerate(p50) if v < 0), None),
        "summary_terminal_p50": summary.get("target_terminal_p50_rappen"),
        # Ganzer Payload ohne die Verweis-IDs der Ziele (uuid4, keine Zahl).
        "mc_digest": hashlib.sha256(
            json.dumps(_without_reference_ids(_without_mcq2_fields(mc)), sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "mc_digest_mcq2": hashlib.sha256(
            json.dumps(_without_reference_ids(mc), sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "goal_count": len(mc.get("goal_summaries") or []),
    }, sort_keys=True))


if __name__ == "__main__":
    main(*sys.argv[1:3])
