"""A1210-02 (Pruefer H-380): DB-Vertrag des Freigabedatensatzes der
Stress-Modellreihe (Tabelle ``stress_model_release_decisions``).

Reines Stdlib-Blatt: Modell (``models/stress_model_release.py``) und Tests
lesen die Regeln von hier; die Migration ``d4b8e2c6a9f3`` friert dieselben
Texte ein (Test vergleicht).

Vier-Augen wie die Gebuehrenvereinbarung #1197: Antrag (``created_by``) und
Freigabe (``decided_by``) sind Benutzer-IDs; «freigegeben» bzw. «widerrufen»
nie durch die beantragende Person (CHECK). Einfuegen nur als Antrag; Inhalt
unveraenderlich; Uebergaenge nur Antrag -> freigegeben/abgelehnt und
freigegeben -> widerrufen; kein Loeschen (Trigger).
"""
from __future__ import annotations

TABLE = "stress_model_release_decisions"
IMMUTABLE_ERROR = f"{TABLE} is immutable"
DECISION_ERROR = f"{TABLE} decision invalid"

STATUSES = ("pending_approval", "released", "rejected", "revoked")

# Inhalt des Antrags: ab dem Einfuegen unveraenderlich.
CONTENT_COLUMNS = (
    "id", "package", "model_version", "model_sha256", "terms_json", "terms_sha256", "committee",
    "decided_on", "decision_reference", "created_by", "created_by_role", "created_at",
)
# Entscheid: einmal gesetzt unveraenderlich.
DECISION_COLUMNS = ("decided_by", "decided_by_role", "decided_at", "decision_key_id", "decision_sha256")
REVOCATION_COLUMNS = ("revoked_by", "revoked_at", "revocation_reason")

DECISION_CHECK = (
    "status IN ('pending_approval', 'released', 'rejected', 'revoked') AND ("
    "(status = 'pending_approval' AND decided_by IS NULL AND decided_by_role IS NULL AND decided_at IS NULL "
    "AND decision_key_id IS NULL AND decision_sha256 IS NULL AND revoked_by IS NULL AND revoked_at IS NULL "
    "AND revocation_reason IS NULL) "
    "OR (status = 'rejected' AND decided_by IS NOT NULL AND decided_by_role IS NOT NULL AND decided_at IS NOT NULL "
    "AND decision_key_id IS NOT NULL AND decision_sha256 IS NOT NULL AND revoked_by IS NULL AND revoked_at IS NULL "
    "AND revocation_reason IS NULL) "
    "OR (status IN ('released', 'revoked') AND decided_by IS NOT NULL AND decided_by_role IS NOT NULL "
    "AND decided_at IS NOT NULL AND decision_key_id IS NOT NULL AND decision_sha256 IS NOT NULL "
    "AND decided_by <> created_by "
    "AND ((status = 'released' AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL) "
    "OR (status = 'revoked' AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL))))"
)

# Hoechstens ein offener oder freigegebener Datensatz je Modellfassung (A1210-04).
OPEN_INDEX = f"ux_{TABLE}_open_per_model"
OPEN_INDEX_WHERE = "status IN ('pending_approval', 'released')"

_INSERT_NOT_PENDING = (
    "NEW.status <> 'pending_approval' OR " + " OR ".join(
        f"NEW.{c} IS NOT NULL" for c in (*DECISION_COLUMNS, *REVOCATION_COLUMNS))
)
_TRANSITION_OK = (
    "(OLD.status = 'pending_approval' AND NEW.status IN ('released', 'rejected')) "
    "OR (OLD.status = 'released' AND NEW.status = 'revoked')"
)


def _changed(columns, distinct: str) -> str:
    return " OR ".join(f"NEW.{c} {distinct} OLD.{c}" for c in columns)


def _update_forbidden(distinct: str) -> str:
    """Bedingung, unter der ein UPDATE abgelehnt wird."""
    return (
        f"NOT ({_TRANSITION_OK}) OR {_changed(CONTENT_COLUMNS, distinct)} "
        f"OR (OLD.status <> 'pending_approval' AND ({_changed(DECISION_COLUMNS, distinct)}))"
    )


SQLITE_TRIGGERS: tuple[str, ...] = (
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_insert_pending BEFORE INSERT ON {TABLE} FOR EACH ROW "
    f"WHEN {_INSERT_NOT_PENDING} BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_update BEFORE UPDATE ON {TABLE} FOR EACH ROW "
    f"WHEN {_update_forbidden('IS NOT')} BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_no_delete BEFORE DELETE ON {TABLE} FOR EACH ROW "
    f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
)

POSTGRES_FUNCTION = (
    f"CREATE OR REPLACE FUNCTION {TABLE}_guard() RETURNS trigger AS $$\n"
    "BEGIN\n"
    "    IF TG_OP = 'DELETE' THEN\n"
    f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
    "    ELSIF TG_OP = 'INSERT' THEN\n"
    f"        IF {_INSERT_NOT_PENDING} THEN RAISE EXCEPTION '{IMMUTABLE_ERROR}'; END IF;\n"
    "    ELSIF " + _update_forbidden("IS DISTINCT FROM") + " THEN\n"
    f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
    "    END IF;\n"
    "    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;\n"
    "    RETURN NEW;\n"
    "END;\n"
    "$$ LANGUAGE plpgsql"
)
POSTGRES_TRIGGER = (
    f"CREATE TRIGGER trg_{TABLE}_guard BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} "
    f"FOR EACH ROW EXECUTE FUNCTION {TABLE}_guard()"
)
