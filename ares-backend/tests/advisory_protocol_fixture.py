"""H-350 A1: ein erfasster Beratungsprotokoll-Eintrag fuer Tests, die die
finale Fassung des Beratungsberichts erzeugen (ohne Protokoll ist sie
gesperrt, FIDLEG Art. 15). Ueber den Dienst, wie in der Anwendung.

Codex-Protokollentscheid (H-351/H-355): der Nachweis ist an Mandat, Lauf und
Fassung gebunden. Standard: an den aktuellen Lauf des Mandats gebunden.
``run_id`` bindet an einen bestimmten (auch fremden) Lauf, ``bind=False``
erfasst ohne Laufbindung zum Zeitpunkt ``entry_datetime`` (Standard: jetzt)."""
from __future__ import annotations

_UNSET = object()


def current_run_id(db, mandate) -> str | None:
    """Der Lauf, den der Bericht zeigt (gleiche Regel: Final, sonst Draft, an die
    aktuelle Zielallokation gebunden; Superseded nie)."""
    from models.allocation import TargetAllocation
    from services.recommendation_run_resolver import resolve_current_recommendation_run

    ta = (db.query(TargetAllocation)
          .filter(TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1,
                  TargetAllocation.deleted_at.is_(None))
          .first())
    run = resolve_current_recommendation_run(db, mandate.id, getattr(ta, "id", None))
    return str(run.id) if run is not None else None


def add_protocol_entry(db, mandate, advisor=None, *, run_id=_UNSET, bind: bool = True,
                       entry_datetime: str | None = None) -> None:
    from models.users import User
    from schemas.review import AdvisoryLogCreate
    from services import advisory_log_service as als

    if advisor is None or isinstance(advisor, str):
        advisor_id = advisor or getattr(mandate, "advisor_id", None)
        advisor = db.query(User).filter(User.id == advisor_id).one()
    if run_id is _UNSET:
        run_id = current_run_id(db, mandate) if bind else None
    if entry_datetime is None:  # jetzt erfasst: nach der aktuellen Fassung
        entry_datetime = als._now_iso()
    als.create_advisory_log(db, mandate_id=mandate.id, advisor=advisor, mandate=mandate, payload=AdvisoryLogCreate(
        entry_type="Initialer Beratungsabschluss", title="Erstgespräch Anlagestrategie",
        description="Besprechung von Risikoprofil, Zielen und Anlagestrategie mit dem Kunden.",
        entry_datetime=entry_datetime, duration_minutes=60, communication_channel="persoenlich",
        language="de", location="Zürich", participants=[{"role": "client", "name": "Kunde"}],
        topics=["Risikoprofil", "Anlagestrategie"], risk_warnings_given=["Marktrisiko"], cost_disclosure_given=False,
        recommendation_run_id=run_id,
    ))
    db.commit()
