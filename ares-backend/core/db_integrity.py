"""Erkennung von CHECK-Verletzungen in Integritaetsfehlern (RC-CH-1-F1).

Blattmodul ohne Importe: arbeitet per Duck-Typing auf ``exc.orig`` und ist
damit fuer Middleware und Router gleichermassen nutzbar.

* PostgreSQL (psycopg 3 ``sqlstate``, psycopg2 ``pgcode``): SQLSTATE 23514
  (check_violation).
* SQLite/SQLCipher: Meldung "CHECK constraint failed".
"""
from __future__ import annotations

PG_CHECK_VIOLATION_SQLSTATE = "23514"


def is_check_constraint_violation(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        return sqlstate == PG_CHECK_VIOLATION_SQLSTATE
    return "CHECK constraint failed" in str(orig if orig is not None else exc)


def check_constraint_label(exc: BaseException) -> str:
    """Log-taugliche Bezeichnung des verletzten CHECK, NIE Zeilenwerte.

    PostgreSQL: ``tabelle.constraint`` aus ``diag`` (das ``DETAIL`` mit
    "Failing row contains (...)" bleibt aussen vor). SQLite: der Constraint-
    Ausdruck bzw. -Name aus der Meldung "CHECK constraint failed: <...>" (die
    Meldung enthaelt keine Zeilenwerte), auf 200 Zeichen gekuerzt.
    """
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    table = getattr(diag, "table_name", None)
    if name or table:
        return f"{table or '?'}.{name or '?'}"
    lines = str(orig if orig is not None else exc).splitlines()
    text = lines[0] if lines else ""
    prefix = "CHECK constraint failed:"
    if prefix in text:
        return text.split(prefix, 1)[1].strip()[:200]
    return "?"


def raise_if_check_violation(exc: BaseException) -> None:
    """In ``except IntegrityError``-Zweigen, die einen Konflikt melden (409
    usw.), ZUERST aufrufen (nach dem Rollback): eine CHECK-Verletzung ist kein
    Konflikt, sondern ein Wert ausserhalb der Werteliste. Sie wird unveraendert
    weitergeworfen und vom zentralen Handler als 422
    ``DB_CHECK_CONSTRAINT_VIOLATION`` (ohne Werte) beantwortet. UNIQUE-, FK-
    und NOT-NULL-Fehler kehren zurueck -> bisheriges Verhalten der Aufrufstelle.
    """
    if is_check_constraint_violation(exc):
        raise exc

# ---------------------------------------------------------------------------
# Codex H-287 («K-users-E-Mail»)
#
# Eindeutigkeit der E-Mail-Adresse von Benutzerkonten -- ein Vertrag fuer
# alle drei Schemaquellen (Codex H-287, Pflichtarbeit «K-users-E-Mail»).
#
# Vertrag: unter den NICHT geloeschten Konten EINER Firma ist die normalisierte
# Adresse (ohne Rand-Leerzeichen, ohne Gross-/Kleinschreibung) eindeutig.
# Dieselbe Adresse in einer anderen Firma ist erlaubt. Ein geloeschtes Konto
# gibt seine Adresse frei. Konten ohne Firma bilden eine eigene Gruppe (leerer
# Firmenschluessel) -- sie werden nie automatisch einer Firma zugeschlagen, wenn
# das eine Adresse doppelt vergaebe.
#
# Vorher widersprachen sich die Quellen:
#   * ``ares_schema.sql`` (SQLite-Auslieferung): ``ux_users_email_active`` --
#     GLOBAL ueber alle Firmen; die zweite Firma mit derselben Adresse scheiterte
#     am Index.
#   * ORM (``models/users.py``) und Alembic (PostgreSQL): gar kein Index -- die
#     Regel galt nur als Vorpruefung, zwei gleichzeitige Anlagen kamen durch.
#
# Jetzt traegt jede Quelle denselben Index ``ux_users_email_firm_active``:
# ORM (``User.__table_args__``), SQLite-Bestand (``ensure_sqlite_users_email_
# firm_index``, nach dem Mandanten-Backfill) und PostgreSQL (Alembic
# ``a24e1f7c5b90``). Ohne Importe (Duck-Typing auf der SQLAlchemy-Connection).
# ---------------------------------------------------------------------------
INDEX_NAME = "ux_users_email_firm_active"
LEGACY_GLOBAL_INDEX_NAME = "ux_users_email_active"

FIRM_KEY_SQL = "coalesce(tenant_id, '')"
EMAIL_KEY_SQL = "lower(trim(email))"
PREDICATE_SQL = "email IS NOT NULL AND trim(email) <> '' AND deleted_at IS NULL"

USERS_EMAIL_INDEX_PARTS = {"name": INDEX_NAME, "firm_key": FIRM_KEY_SQL, "email_key": EMAIL_KEY_SQL, "predicate": PREDICATE_SQL}

CREATE_INDEX_SQL = (
    f"CREATE UNIQUE INDEX {INDEX_NAME} ON users ({FIRM_KEY_SQL}, {EMAIL_KEY_SQL}) "
    f"WHERE {PREDICATE_SQL}"
)

# Gruppen, die den Index verletzen wuerden: (Firmenschluessel, Anzahl, Konto-IDs).
# Bewusst OHNE die Adresse selbst -- sie gehoert nicht in Logs/Fehlermeldungen.
CONFLICT_SQL = (
    f"SELECT {FIRM_KEY_SQL} AS firm_key, count(*) AS n, min(id) AS first_id, max(id) AS last_id "
    f"FROM users WHERE {PREDICATE_SQL} "
    f"GROUP BY {FIRM_KEY_SQL}, {EMAIL_KEY_SQL} HAVING count(*) > 1 ORDER BY 1, 3"
)


class UserEmailConflictError(RuntimeError):
    """Der Bestand enthaelt in einer Firma mehrere aktive Konten mit derselben
    Adresse. Keine automatische Zusammenlegung: eine Person entscheidet."""

    code = "USER_EMAIL_FIRM_DUPLICATES"

    def __init__(self, conflicts: list[dict]):
        self.conflicts = conflicts
        groups = "; ".join(
            f"Firma {c['firm_key'] or '(ohne Firma)'}: {c['n']} Konten (u. a. {c['first_id']}, {c['last_id']})"
            for c in conflicts
        )
        super().__init__(
            f"{self.code}: {len(conflicts)} E-Mail-Adresse(n) sind innerhalb einer Firma mehrfach an "
            f"aktive Benutzerkonten vergeben ({groups}). Bitte je Gruppe die Adresse eines Kontos ändern "
            "oder ein Konto löschen und die Migration erneut starten. Es wird nichts automatisch "
            "zusammengelegt."
        )


def find_email_conflicts(conn) -> list[dict]:
    """``conn``: SQLAlchemy-Connection (Duck-Typing, ``exec_driver_sql``)."""
    keys = ("firm_key", "n", "first_id", "last_id")
    return [dict(zip(keys, row)) for row in conn.exec_driver_sql(CONFLICT_SQL)]


def is_user_email_unique_violation(exc: BaseException) -> bool:
    """Erkennt die Verletzung des Firmen-Index (und des alten globalen Index
    eines noch nicht umgestellten SQLite-Bestands) an der Treibermeldung."""
    message = str(getattr(exc, "orig", None) or exc).lower()
    return INDEX_NAME in message or LEGACY_GLOBAL_INDEX_NAME in message or "users.email" in message


def _canonical(ddl: str | None) -> str:
    return " ".join(str(ddl or "").lower().replace('"', "").split()).replace("( ", "(").replace(" (", "(")


def ensure_sqlite_users_email_firm_index(engine) -> list[dict]:
    """SQLite-Bestand auf den Firmen-Index umstellen. Idempotent.

    Reihenfolge: erst pruefen, dann den alten globalen Index entfernen, dann
    den neuen anlegen -- in EINER Transaktion. Enthaelt der Bestand Dubletten
    innerhalb einer Firma, bleibt alles unveraendert (der alte, strengere
    globale Index bleibt bestehen), der Start laeuft weiter und die Regel gilt
    ueber die Vorpruefung; zurueck kommen die Konfliktgruppen (Konto-IDs, der
    Aufrufer protokolliert sie als ERROR). Leere Liste = Index steht.
    Der Desktop-Start scheitert daran bewusst nicht (PostgreSQL: Alembic
    bricht in diesem Fall mit ``UserEmailConflictError`` ab)."""
    if engine.dialect.name != "sqlite":
        return []
    with engine.begin() as conn:
        columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(users)")}
        if not {"tenant_id", "email", "deleted_at"} <= columns:
            return []
        lookup = "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?"
        existing = conn.exec_driver_sql(lookup, (INDEX_NAME,)).scalar_one_or_none()
        legacy = conn.exec_driver_sql(lookup, (LEGACY_GLOBAL_INDEX_NAME,)).first()
        current = existing is not None and _canonical(existing) == _canonical(CREATE_INDEX_SQL)
        if current and legacy is None:
            return []
        if not current:
            conflicts = find_email_conflicts(conn)
            if conflicts:
                return conflicts
            if existing is not None:
                conn.exec_driver_sql(f"DROP INDEX {INDEX_NAME}")
            conn.exec_driver_sql(CREATE_INDEX_SQL)
        if legacy is not None:
            conn.exec_driver_sql(f"DROP INDEX {LEGACY_GLOBAL_INDEX_NAME}")
        return []


# Konten ohne Firma, die der Backfill nach 'main' NICHT uebernehmen darf, weil
# ihre Adresse dort (oder bei einem weiteren firmenlosen Konto) schon aktiv ist.
BACKFILL_USERS_SQL = (
    "UPDATE users SET tenant_id = :tid WHERE tenant_id IS NULL AND NOT ("
    "deleted_at IS NULL AND email IS NOT NULL AND trim(email) <> '' AND ("
    "EXISTS (SELECT 1 FROM users o WHERE o.tenant_id = :tid AND o.deleted_at IS NULL "
    "AND o.email IS NOT NULL AND lower(trim(o.email)) = lower(trim(users.email))) "
    "OR EXISTS (SELECT 1 FROM users o WHERE o.tenant_id IS NULL AND o.deleted_at IS NULL "
    "AND o.id <> users.id AND o.email IS NOT NULL AND lower(trim(o.email)) = lower(trim(users.email)))))"
)
