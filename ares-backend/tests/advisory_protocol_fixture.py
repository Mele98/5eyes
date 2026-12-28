"""H-350 A1: ein erfasster Beratungsprotokoll-Eintrag fuer Tests, die die
finale Fassung des Beratungsberichts erzeugen (ohne Protokoll ist sie
gesperrt, FIDLEG Art. 15). Ueber den Dienst, wie in der Anwendung."""
from __future__ import annotations


def add_protocol_entry(db, mandate, advisor=None) -> None:
    from models.users import User
    from schemas.review import AdvisoryLogCreate
    from services import advisory_log_service as als

    if advisor is None or isinstance(advisor, str):
        advisor_id = advisor or getattr(mandate, "advisor_id", None)
        advisor = db.query(User).filter(User.id == advisor_id).one()
    als.create_advisory_log(db, mandate_id=mandate.id, advisor=advisor, mandate=mandate, payload=AdvisoryLogCreate(
        entry_type="Initialer Beratungsabschluss", title="Erstgespräch Anlagestrategie",
        description="Besprechung von Risikoprofil, Zielen und Anlagestrategie mit dem Kunden.",
        entry_datetime="2026-12-20T10:00:00.000Z", duration_minutes=60, communication_channel="persoenlich",
        language="de", location="Zürich", participants=[{"role": "client", "name": "Kunde"}],
        topics=["Risikoprofil", "Anlagestrategie"], risk_warnings_given=["Marktrisiko"], cost_disclosure_given=False,
    ))
    db.commit()
