"""Sprint 2026-08-15 (DSG Art. 32 -- Recht auf Loeschung / Erasure).

Gesetzlicher Hintergrund
-------------------------
Das Schweizer Datenschutzgesetz (DSG, in Kraft seit 2023) Art. 32 gibt
einer betroffenen Person das Recht, von jedem Verantwortlichen die
Loeschung ihrer Personendaten zu verlangen. Dieses Recht ist -- wie das
strukturell verwandte "Recht auf Vergessenwerden" der DSGVO (Art. 17) --
NICHT absolut: es steht zurueck, wo eine gesetzliche Aufbewahrungspflicht
entgegensteht. Fuer Ares als Vermoegensverwaltungs-/Beratungs-Software
sind das insbesondere:

- FIDLEG Art. 15 (Dokumentationspflicht Beratung, Eignungspruefung,
  Kostenoffenlegung) -- keine eigene Frist; 10 Jahre aus Beweissicherung
  (OR Art. 127) ab Mandatsende.
- GwG Art. 7 Abs. 3 (Sorgfaltspflicht-Belege) -- mindestens 10 Jahre nach
  Ende der Geschaeftsbeziehung.
- OR Art. 958f (Buecher und Buchungsbelege) -- 10 Jahre.

Die bestehende, bereits vor diesem Sprint gepflegte Aufstellung in
``services/data_export.py::RETENTION_NOTES`` dokumentiert diese Fristen
pro Tabelle und wird hier als Single Source of Truth fuer "was ist
retention-geschuetzt" wiederverwendet (nicht dupliziert).

Design-Entscheidung: Zwei-Stufen-Modell statt Alles-oder-Nichts
-----------------------------------------------------------------
Ein voller Hard-Delete des gesamten Kunden-Fussabdrucks wuerde die oben
genannten 10-Jahres-Pflichten verletzen, solange die Frist laeuft
(genau das ist die "Retention-Abwaegung FIDLEG 10 Jahre vs. OR 962" (heute: OR 958f), die
in docs/planning/2026-08-03-launch-readiness-update.md als offener
Punkt gelistet ist). Ein reiner Soft-Delete (nur ``deleted_at`` setzen,
wie der bestehende ``DELETE /clients/{id}``) loescht dagegen faktisch
GAR NICHTS -- das ist im Mega-Audit vom 2026-08-04 explizit als
Compliance-Luecke benannt ("der DELETE-Endpoint taeuscht eine Loeschung
vor, die er nicht ausfuehrt").

Dieser Service waehlt einen dritten Weg, der beide Pflichten so weit wie
technisch moeglich gleichzeitig erfuellt:

TIER A -- irreversible Anonymisierung (JETZT, bei jedem Aufruf):
    Direkt identifizierende Felder (Name, Geburtsdatum, Partnerdaten,
    Adresse, Bankverbindungs-/Depotnummern, freie Notizfelder,
    Signatur-Bildartefakte, Login-E-Mail) werden auf einen fixen
    Redaction-Marker gesetzt. Seit DSG-ERASURE-APPEND-ONLY-001 (2026-10-21)
    zusaetzlich: die Freitext-Projektion am Risikoprofil (override_reason,
    Berater-Notiz in client_signed_ref) wird redigiert und der Kunden-
    schluessel in client_pii_keys vernichtet (Crypto-Shredding der
    versiegelten Freitexte in risk_override_decisions/risk_profile_signoffs
    und ihren audit_log-Snapshots, services/pii_vault.py) -- ohne die
    Unveraenderlichkeits-Trigger dieser Tabellen anzufassen. Diese Felder sind selbst NICHT der
    gesetzlich vorgeschriebene "Beleg" (das ist die Beratungsleistung,
    der Entscheid, der Betrag, das Datum) -- sie sind Metadaten UEBER
    die Person, die den Beleg betrifft. Nach dieser Stufe ist die
    natuerliche Person aus den verbleibenden Datensaetzen praktisch
    nicht mehr identifizierbar, obwohl die Datensaetze selbst (Betraege,
    Allokationen, Entscheide, Datum) fuer die Aufbewahrungsfrist
    bestehen bleiben.

TIER B -- unveraendert belassen (bewusst NICHT Teil dieses Services):
    FIDLEG-Pflichtdokumentationen mit eigenem Integritaets-/Versions-
    Vertrag (``advisory_log`` -- Beratungsprotokoll, eigener
    ``integrity_hash`` + ``retain_until``; ``portfolio_handoffs`` --
    laut Docstring "UNVERAENDERLICHER Snapshot"; ``risk_assessments``/
    ``suitability_checks``/``conflict_of_interest_disclosures``/
    ``recommendation_runs``/``target_allocations``/``strategy_snapshots``/
    ``mandate_report_notes``/``mandate_baustein_selections``) werden NICHT
    angefasst. Diese Tabellen sind laut RETENTION_NOTES durchgehend
    10-Jahre-pflichtig und enthalten primaer strukturierte Compliance-
    Entscheide, keine primaeren Identitaetsmerkmale -- die betroffene
    Person bleibt darin nur ueber die (jetzt anonymisierte) client_id/
    mandate_id-Verkettung referenziert, nicht mehr über Klartextnamen.
    Bekannter Restrisiko-Punkt (siehe docs/planning/2026-08-15-dsg-
    art32-erasure-workflow.md): einzelne freie Textfelder in diesen
    Tabellen (z.B. AdvisoryLog.description/participants_json,
    ConflictOfInterestDisclosure.description) KOENNEN Namen enthalten.
    Eine feldweise Redaktion dieser Tabellen wuerde ihre eigenen
    Integritaets-/Versionsvertraege brechen und ist eine Rechtsfrage
    (Aufbewahrungspflicht vs. Loeschungsanspruch), keine rein
    technische -- ausdruecklich zur menschlichen/juristischen
    Pruefung vermerkt, nicht autonom entschieden.

``audit_log`` (Tabelle) wird ebenfalls NICHT angefasst -- und zwar nicht
nur aus Rechtsgruenden, sondern weil es technisch gar nicht geht: die
Tabelle traegt harte SQLite-Trigger (``trg_audit_log_no_update``,
``trg_audit_log_no_delete``, siehe database.py::ensure_audit_log_triggers),
die JEDES UPDATE/DELETE mit ``RAISE(ABORT, 'audit_log is immutable')``
verwerfen. Dieser Trigger war selbst Gegenstand eines kritischen
Bugfixes (2026-08-07 CEO/CFO/CIO-Audit: ging bei jeder Neuinstallation
verloren) -- ihn fuer die Erasure zu umgehen wuerde exakt die
Sicherheits-Eigenschaft aufweichen, die dort gerade repariert wurde.
Die Erasure-Aktion selbst wird stattdessen als GANZ NORMALER, neuer
Audit-Log-Eintrag geschrieben (siehe routers/clients.py::erase_client)
-- foerdert die Nachvollziehbarkeit ("wer hat wann wen aus welchem
Grund geloescht"), statt sie zu untergraben.

Was dieser Service NICHT tut
------------------------------
- Kein Hard-Delete von Zeilen (ausser es gibt in Zukunft einen
  separaten, retention-Ablauf-gesteuerten Purge-Job -- out of scope
  hier, siehe Doku).
- Keine Dateisystem-Bereinigung: ``ContractDocument.pdf_path`` ist ein
  definiertes, aber nirgends beschriebenes Legacy-Feld (PDFs werden
  serverseitig on-demand gerendert und nie auf Platte persistiert,
  siehe routers/pdf_reports.py) -- es gibt keine Binärdatei zu loeschen.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from fastapi import HTTPException

from config import settings
from core.evidence import SCHEME_V1, canonical_json
from sqlalchemy import event, inspect as sa_inspect, text
from sqlalchemy.orm import Session


# Fixer, wiedererkennbarer Redaction-Marker -- bewusst ASCII-only (keine
# Mojibake-Risiken in Exporten/Logs, siehe frueherer Test-Fixture-Bugfix).
REDACTION_MARKER = "[ERASED-DSG-ART-32]"

# PRIV-005 (Codex-Audit): Ein DB-Backup ist ein volles Datei-Snapshot
# (siehe services/backup.py::backup_database/_perform_atomic_copy). Ein
# Restore ueberschreibt GENAU die eine Ziel-Datenbankdatei (os.replace auf
# `target_db_path`) -- kein weiteres Verzeichnis, keine anderen Dateien.
# Wuerde ``erased_at`` NUR in der Client-Zeile selbst leben, wuerde das
# Wiedereinspielen eines Backups von VOR einer Erasure die geloeschten
# Personendaten stillschweigend und spurlos wiederherstellen (der Restore
# ueberschreibt ja exakt die Zeile, die den Loeschvermerk trug).
#
# Deshalb wird JEDE Erasure zusaetzlich in ein schreibendes, append-only
# Ledger-File NEBEN der DB-Datei protokolliert (gleiches Verzeichnis wie
# die DB, aber ein eigener Dateiname) -- dieses File liegt ausserhalb
# dessen, was ein Restore ueberschreibt, und uebersteht ihn deshalb
# unveraendert. services/maintenance.py::restore_backup() liest dieses
# Ledger direkt NACH jedem Restore und wendet jede dort protokollierte
# Erasure erneut an, falls die wiederhergestellte DB sie (weil das
# restaurierte Backup aelter als die Loeschung ist) noch nicht enthaelt.
# Tier-1-Normalfall (nie eine Erasure durchgefuehrt): Ledger existiert
# nicht/ist leer -> reines No-Op, unveraendertes Restore-Verhalten.
ERASURE_LEDGER_FILENAME = "erasure_ledger.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _table_exists(db: Session, table: str) -> bool:
    """H-226 B5e: dialektneutral ueber die Verbindung der Session (gleiche
    Transaktion, gleicher Suchpfad). Vorher ``sqlite_master`` -- unter
    PostgreSQL brach jede DSG-Loeschung mit UndefinedTable ab."""
    return bool(sa_inspect(db.connection()).has_table(table))


def _columns(db: Session, table: str) -> set[str]:
    if not _table_exists(db, table):
        return set()
    return {str(column["name"]) for column in sa_inspect(db.connection()).get_columns(table)}


def _quote_ident(identifier: str) -> str:
    if not identifier.replace("_", "").isalnum():
        raise ValueError(f"Unsafe SQL identifier: {identifier!r}")
    return '"' + identifier + '"'


def _in_params(prefix: str, values: list[str]) -> tuple[str, dict[str, str]]:
    params = {f"{prefix}_{i}": value for i, value in enumerate(values)}
    return ", ".join(f":{key}" for key in params), params


def _redact_external_holding_labels(db: Session, client_id: str) -> int:
    """K3 / N-937-05: ``wealth_positions.external_holdings_json`` behaelt seine
    Struktur (ISIN, Anlageklasse, Waehrung, Marktwert, Stichtag = RECORD); die
    freie Bezeichnung je Titel wird durch den Marker ersetzt. Unlesbarer Inhalt
    wird ganz markiert (kein Freitext bleibt stehen). Returns Anzahl Zeilen."""
    if "external_holdings_json" not in _columns(db, "wealth_positions"):
        return 0
    rows = db.execute(
        text("SELECT id, external_holdings_json FROM wealth_positions "
             "WHERE client_id = :cid AND external_holdings_json IS NOT NULL"),
        {"cid": client_id},
    ).all()
    count = 0
    for row_id, raw in rows:
        try:
            items = json.loads(raw)
        except (TypeError, ValueError):
            items = None
        if isinstance(items, list):
            redacted_items = [
                {**item, "label": REDACTION_MARKER} if isinstance(item, dict) else REDACTION_MARKER
                for item in items
            ]
            new_raw = json.dumps(redacted_items, ensure_ascii=False, sort_keys=True)
        else:
            new_raw = REDACTION_MARKER
        if new_raw != raw:
            db.execute(text("UPDATE wealth_positions SET external_holdings_json = :v WHERE id = :id"),
                       {"v": new_raw, "id": row_id})
            count += 1
    return count


def _redact(
    db: Session,
    table: str,
    filter_column: str,
    values: list[str],
    *,
    marker_columns: Iterable[str] = (),
    null_columns: Iterable[str] = (),
) -> int:
    """UPDATEs directly-identifying columns to a fixed marker (strings) or
    NULL (numeric/typed columns), scoped to rows matching filter_column IN
    values. Defensive against schema drift (missing table/column -> no-op,
    same pattern as services/foundation_purge.py). Returns affected rowcount.
    """
    if not values:
        return 0
    cols = _columns(db, table)
    if filter_column not in cols:
        return 0
    set_parts: list[str] = []
    params: dict[str, Any] = {}
    for i, col in enumerate(marker_columns):
        if col in cols:
            key = f"marker_{i}"
            set_parts.append(f"{_quote_ident(col)} = :{key}")
            params[key] = REDACTION_MARKER
    for col in null_columns:
        if col in cols:
            set_parts.append(f"{_quote_ident(col)} = NULL")
    if not set_parts:
        return 0
    clause, id_params = _in_params(filter_column, values)
    params.update(id_params)
    sql = (
        f"UPDATE {_quote_ident(table)} SET {', '.join(set_parts)} "
        f"WHERE {_quote_ident(filter_column)} IN ({clause})"
    )
    result = db.execute(text(sql), params)
    return int(result.rowcount or 0)


def _configured_journal_dir() -> str | None:
    value = getattr(settings, "erasure_journal_dir", None)
    return str(value) if value else None


def _ledger_path(db: Session) -> Path:
    """Bestimmt den Ledger-Pfad relativ zur tatsaechlich gebundenen DB-Datei
    dieser Session (nicht relativ zu globalen Settings) -- so landet das
    Ledger in Tests (die pro Test eine eigene tmp_path-DB verwenden) neben
    der jeweiligen Test-DB, und in Produktion neben der echten DB-Datei,
    unabhaengig davon, wie ``settings.db_path`` konfiguriert ist.
    """
    journal_dir = _configured_journal_dir()
    if journal_dir:  # H-226 B8: Serverbetrieb -- festes Verzeichnis ausserhalb der Datenbank
        return Path(journal_dir).expanduser() / ERASURE_LEDGER_FILENAME
    bind = db.get_bind()
    url = getattr(bind, "url", None) if bind is not None else None
    # Nur eine SQLite-Datei ist ein lokaler Pfad; ein PostgreSQL-Datenbankname nie.
    is_sqlite = bool(url is not None and str(url.drivername).startswith("sqlite"))
    db_file = url.database if is_sqlite else None
    if db_file and db_file != ":memory:":
        return Path(db_file).expanduser().resolve().parent / ERASURE_LEDGER_FILENAME
    # Fallback (In-Memory-DB oder PostgreSQL): neben der aktiven SQLite-Datei,
    # sonst im Datenverzeichnis (``DB_PATH``-Ordner, nur als Ablageort).
    from database import ActiveDatabaseNotFileBacked, active_sqlite_file, resolve_db_file

    try:
        return active_sqlite_file().parent / ERASURE_LEDGER_FILENAME
    except ActiveDatabaseNotFileBacked:
        return resolve_db_file(settings.db_path).parent / ERASURE_LEDGER_FILENAME


# --- C-H272-02: signiertes Loeschjournal im Serverbetrieb ----------------------
# Jede Zeile: {"v": 2, "seq": n, "prev": <mac der Vorzeile>, "entry": {...},
# "mac": HMAC-SHA256(Journal-Schluessel, kanonisch(v, seq, prev, entry))}.
# Der Kopf (letzte Sequenz + MAC, selbst per MAC gesichert) liegt in einem
# getrennten Verzeichnis (``erasure_journal_head_dir``, WORM-geeignet). Lesen
# prueft Lueckenlosigkeit, Reihenfolge, Verkettung, jede Signatur und den Kopf;
# jede Abweichung -- auch eine fehlende Datei -- ist ``ErasureJournalError``.
# Ohne Schluessel (Desktop) bleibt das bisherige JSONL; eine unlesbare Zeile
# ist auch dort ein Fehler, nie ein stilles Auslassen.
ERASURE_JOURNAL_HEAD_FILENAME = "erasure_journal_head.json"
_GENESIS = "0" * 64


class ErasureJournalError(RuntimeError):
    """Loeschjournal fehlt, ist beschaedigt, gekuerzt, umsortiert oder manipuliert."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code


def _journal_key() -> bytes | None:
    raw = str(getattr(settings, "erasure_journal_key", "") or "").strip()
    if not raw:
        return None
    import base64
    import binascii

    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ErasureJournalError("ERASURE_JOURNAL_KEY_MISSING", "Journal-Schluessel ist kein Base64.") from exc
    if len(key) < 32:
        raise ErasureJournalError("ERASURE_JOURNAL_KEY_MISSING", "Journal-Schluessel braucht mindestens 32 Byte.")
    return key


def _journal_head_path() -> Path:
    head_dir = str(getattr(settings, "erasure_journal_head_dir", "") or "").strip()
    if not head_dir:
        raise ErasureJournalError("ERASURE_JOURNAL_HEAD_MISSING", "erasure_journal_head_dir fehlt.")
    return Path(head_dir).expanduser() / ERASURE_JOURNAL_HEAD_FILENAME


def _mac(key: bytes, payload: dict[str, Any]) -> str:
    import hashlib
    import hmac

    body = canonical_json(payload, scheme=SCHEME_V1).encode("utf-8")
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def _head_record(key: bytes, seq: int, last_mac: str) -> dict[str, Any]:
    return {"seq": seq, "mac": last_mac, "head_mac": _mac(key, {"head": True, "seq": seq, "mac": last_mac})}


def _write_head(key: bytes, seq: int, last_mac: str) -> None:
    head = _journal_head_path()
    head.parent.mkdir(parents=True, exist_ok=True)
    tmp = head.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(_head_record(key, seq, last_mac), sort_keys=True))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, head)


def _read_head(key: bytes) -> tuple[int, str]:
    head = _journal_head_path()
    try:
        data = json.loads(head.read_text(encoding="utf-8"))
        seq, last_mac = int(data["seq"]), str(data["mac"])
    except FileNotFoundError as exc:
        raise ErasureJournalError("ERASURE_JOURNAL_HEAD_MISSING", "Kopf des Loeschjournals fehlt.") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ErasureJournalError("ERASURE_JOURNAL_INVALID", "Kopf des Loeschjournals ist unlesbar.") from exc
    if data != _head_record(key, seq, last_mac):
        raise ErasureJournalError("ERASURE_JOURNAL_INVALID", "Kopf des Loeschjournals ist nicht authentisch.")
    return seq, last_mac


def initialize_erasure_journal(path: Path) -> bool:
    """Legt Journal und Kopf (Sequenz 0) an, wenn beide fehlen (Migrator,
    Erstinstallation). Existiert eines von beiden, wird nichts veraendert.
    Rueckgabe: neu angelegt."""
    key = _journal_key()
    if key is None:
        raise ErasureJournalError("ERASURE_JOURNAL_KEY_MISSING", "erasure_journal_key fehlt.")
    if path.exists() or _journal_head_path().exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    _write_head(key, 0, _GENESIS)
    return True


# C-H276-02: jede Fortschreibung des Journals ist prozess- und
# rechneruebergreifend serialisiert -- fuer ALLE Aufrufer (Kunden-Loeschung,
# Privacy-Vorgang, Aufbewahrungsablauf, Marker). Datei-Lock neben dem Journal
# (mehrere Prozesse, auch Desktop) und unter PostgreSQL derselbe Advisory-Lock
# (mehrere Rechner): in einer Transaktion transaktionslokal, sonst fuer die
# Dauer der Fortschreibung auf einer eigenen Verbindung.
ERASURE_JOURNAL_LOCK_FILENAME = "erasure_ledger.lock"
JOURNAL_LOCK_TIMEOUT_SECONDS = 30
_PG_JOURNAL_LOCK_KEY = "hashtext('ares-erasure-journal')"
_THREAD_LOCK = threading.Lock()
logger = logging.getLogger("ares.erasure_journal")


@contextmanager
def _journal_file_lock(path: Path) -> Iterator[None]:
    """Exklusiver OS-Lock auf ``erasure_ledger.lock``; Zeitueberschreitung ist
    ein Schreibfehler (OSError), nie ein ungesperrtes Weiterschreiben."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + JOURNAL_LOCK_TIMEOUT_SECONDS
    if not _THREAD_LOCK.acquire(timeout=JOURNAL_LOCK_TIMEOUT_SECONDS):
        raise OSError("Loeschjournal: Sperre nicht erhalten (Zeitueberschreitung).")
    try:
        with open(path.with_name(ERASURE_JOURNAL_LOCK_FILENAME), "a+b") as fh:
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            try:
                yield
            finally:
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        _THREAD_LOCK.release()


def _is_postgres(bind: Any) -> bool:
    return bind is not None and getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"


def _pg_journal_xact_lock(db: Session) -> None:
    """Transaktionslokal (bis Commit/Rollback der Sitzung) -- reentrant."""
    if _is_postgres(db.get_bind()):
        db.execute(text(f"SELECT pg_advisory_xact_lock({_PG_JOURNAL_LOCK_KEY})"))


@contextmanager
def _journal_serialization_lock(path: Path, *, db: Session | None = None, bind: Any = None) -> Iterator[None]:
    """C-H276-02: Sperre fuer jede Fortschreibung (siehe oben)."""
    connection = None
    if db is not None:
        _pg_journal_xact_lock(db)
    elif _is_postgres(bind):
        engine = getattr(bind, "engine", bind)
        connection = engine.connect()
        connection.execute(text(f"SELECT pg_advisory_lock({_PG_JOURNAL_LOCK_KEY})"))
    try:
        with _journal_file_lock(path):
            yield
    finally:
        if connection is not None:
            try:
                connection.execute(text(f"SELECT pg_advisory_unlock({_PG_JOURNAL_LOCK_KEY})"))
            finally:
                connection.close()


def _append_unlocked(path: Path, entry: dict[str, Any]) -> None:
    """Nur unter ``_journal_serialization_lock`` aufrufen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    key = _journal_key()
    if key is None:
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    else:
        records = _verified_records(path, key)
        seq = len(records) + 1
        prev = records[-1]["mac"] if records else _GENESIS
        signed = {"v": 2, "seq": seq, "prev": prev, "entry": entry}
        signed["mac"] = _mac(key, signed)
        line = json.dumps(signed, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    if key is not None:
        _write_head(key, seq, signed["mac"])


def _append_ledger_entry(path: Path, entry: dict[str, Any], *, db: Session | None = None,
                         bind: Any = None) -> None:
    """Haengt einen Eintrag ans Erasure-Ledger an (append-only, fsync).
    Mit Journal-Schluessel: signierte, verkettete Zeile und neuer Kopf; das
    bestehende Journal wird vorher vollstaendig geprueft. C-H276-02: immer
    unter der zentralen Serialisierungssperre."""
    with _journal_serialization_lock(path, db=db, bind=bind):
        _append_unlocked(path, entry)


# --- C-H276-03: Pending/Committed-Protokoll ------------------------------------
# Eine Loeschung schreibt zuerst eine signierte Absicht ``phase=pending`` mit
# eindeutiger ``op_id``; dieselbe op_id steht in derselben DB-Transaktion in
# ``erasure_journal_operations``. Nach dem Commit folgt ``phase=committed``,
# nach einem Rollback ``phase=aborted``. Fehlt der Marker (Absturz, Schreib-
# fehler), entscheidet der Abgleich deterministisch anhand der DB-Zeile -- unter
# derselben Schreibsperre, unter der jede noch laufende Loeschung ihre Absicht
# geschrieben hat (PostgreSQL: Advisory-Lock bis Transaktionsende; SQLite:
# Schreibsperre der Datenbank). Restore und Probe werten nur ``committed``
# (bzw. Eintraege ohne Phase aus der Zeit vor dem Protokoll); eine ungeklaerte
# Absicht sperrt mit ERASURE_RECONCILIATION_REQUIRED.
PENDING, COMMITTED, ABORTED = "pending", "committed", "aborted"


def _raw_entries(path: Path) -> list[dict[str, Any]]:
    """Alle Zeilen (Absichten und Marker), vollstaendig geprueft."""
    return _read_ledger_entries(path, authoritative=False)


def _markers(entries: list[dict[str, Any]]) -> dict[str, set[str]]:
    markers: dict[str, set[str]] = {}
    for entry in entries:
        if entry.get("phase") in (COMMITTED, ABORTED) and entry.get("op_id"):
            markers.setdefault(str(entry["op_id"]), set()).add(entry["phase"])
    return markers


def _unresolved_operations(entries: list[dict[str, Any]]) -> list[str]:
    markers = _markers(entries)
    return [str(e["op_id"]) for e in entries
            if e.get("phase") == PENDING and len(markers.get(str(e.get("op_id")), set())) != 1]


def _reconcile_unlocked(db: Session, path: Path) -> dict[str, list[str]]:
    """Nur unter Journal-Sperre UND Schreibsperre der Datenbank aufrufen."""
    out: dict[str, list[str]] = {COMMITTED: [], ABORTED: []}
    entries = _raw_entries(path)
    markers = _markers(entries)
    for op_id in _unresolved_operations(entries):
        if len(markers.get(op_id, set())) > 1:
            raise ErasureJournalError("ERASURE_RECONCILIATION_REQUIRED",
                                      f"Loeschvorgang {op_id}: widerspruechliche Marker.")
        bound = db.execute(text("SELECT 1 FROM erasure_journal_operations WHERE op_id = :id"),
                           {"id": op_id}).first()
        phase = COMMITTED if bound is not None else ABORTED
        _append_unlocked(path, {"op_id": op_id, "phase": phase, "reconciled": True})
        out[phase].append(op_id)
    return out


def _db_write_lock(db: Session) -> None:
    """Schreibsperre, unter der keine andere Loeschung mehr offen ist."""
    _pg_journal_xact_lock(db)
    # SQLite: jede schreibende Anweisung erwirbt die (exklusive) Schreibsperre.
    db.execute(text("UPDATE erasure_journal_operations SET kind = kind WHERE op_id = ''"))


def reconcile_erasure_journal(db: Session) -> dict[str, list[str]]:
    """Ungeklaerte Absichten gegen DIESE (lebende) Datenbank entscheiden und
    die Marker nachtragen (Migrator, vor einem Restore). Der Aufrufer committet."""
    path = _ledger_path(db)
    _db_write_lock(db)
    with _journal_file_lock(path):
        return _reconcile_unlocked(db, path)


def _write_marker(path: Path, bind: Any, op_id: str, phase: str) -> None:
    try:
        _append_ledger_entry(path, {"op_id": op_id, "phase": phase}, bind=bind)
    except (OSError, ErasureJournalError):
        logger.critical("Loeschjournal: Marker %s fuer Vorgang %s nicht geschrieben; Abgleich noetig.",
                        phase, op_id)
        if phase == COMMITTED:
            from core.reason_codes import DomainError, ReasonCode

            raise DomainError(ReasonCode.ERASURE_RECONCILIATION_REQUIRED,
                              "Loeschung festgeschrieben, Journal-Abschluss fehlt; Abgleich erforderlich.",
                              http_status=503, extra={"operation_id": op_id}) from None


def record_pending_erasure_until_committed(db: Session, entry: dict[str, Any]) -> str:
    """C-H276-03: Absicht (pending) schreiben, op_id in derselben DB-Transaktion
    binden; nach Commit ``committed``, nach Rollback ``aborted``."""
    path = _ledger_path(db)
    op_id = str(uuid.uuid4())
    _pg_journal_xact_lock(db)
    db.execute(text("INSERT INTO erasure_journal_operations (op_id, kind, created_at) VALUES (:id, :kind, :at)"),
               {"id": op_id, "kind": str(entry.get("kind") or "client_erasure"), "at": _now()})
    with _journal_serialization_lock(path, db=db):
        _reconcile_unlocked(db, path)  # Altlasten (Absturz) vor der eigenen Absicht klaeren
        _append_unlocked(path, {**entry, "op_id": op_id, "phase": PENDING})
    bind = db.get_bind()
    done: list[str] = []

    def _finish(phase: str) -> None:
        if done:
            return
        done.append(phase)  # der jeweils andere Listener bleibt danach wirkungslos
        _write_marker(path, bind, op_id, phase)

    def _committed(_session: Session) -> None:
        _finish(COMMITTED)

    def _aborted(_session: Session) -> None:
        _finish(ABORTED)

    event.listen(db, "after_commit", _committed, once=True)
    event.listen(db, "after_rollback", _aborted, once=True)
    return op_id


def _authoritative_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unresolved = _unresolved_operations(entries)
    if unresolved:
        raise ErasureJournalError("ERASURE_RECONCILIATION_REQUIRED",
                                  f"{len(unresolved)} Loeschvorgang/-vorgaenge ohne Abschluss im Journal; "
                                  "zuerst gegen die lebende Datenbank abgleichen.")
    markers = _markers(entries)
    out: list[dict[str, Any]] = []
    for entry in entries:
        phase = entry.get("phase")
        if phase is None:  # Eintraege aus der Zeit vor dem Protokoll
            out.append(entry)
        elif phase == PENDING and markers.get(str(entry.get("op_id"))) == {COMMITTED}:
            out.append({k: v for k, v in entry.items() if k not in ("op_id", "phase")})
    return out


def _parsed_lines(path: Path) -> list[Any]:
    lines = path.read_text(encoding="utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # abschliessender Zeilenumbruch
    out = []
    for number, line in enumerate(lines, start=1):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ErasureJournalError("ERASURE_JOURNAL_INVALID", f"Zeile {number} ist unlesbar.") from exc
    return out


def _verified_records(path: Path, key: bytes) -> list[dict[str, Any]]:
    head_seq, head_mac = _read_head(key)
    if not path.exists():
        raise ErasureJournalError("ERASURE_JOURNAL_MISSING", "Loeschjournal fehlt.")
    prev = _GENESIS
    records = _parsed_lines(path)
    for number, record in enumerate(records, start=1):
        if not isinstance(record, dict) or set(record) != {"v", "seq", "prev", "entry", "mac"}:
            raise ErasureJournalError("ERASURE_JOURNAL_INVALID", f"Zeile {number}: unbekanntes Format.")
        unsigned = {k: record[k] for k in ("v", "seq", "prev", "entry")}
        if record["v"] != 2 or record["seq"] != number or record["prev"] != prev:
            raise ErasureJournalError("ERASURE_JOURNAL_INVALID", f"Zeile {number}: Folge oder Verkettung bricht.")
        if record["mac"] != _mac(key, unsigned):
            raise ErasureJournalError("ERASURE_JOURNAL_INVALID", f"Zeile {number}: Signatur ungueltig.")
        prev = record["mac"]
    if (len(records), prev) != (head_seq, head_mac):
        raise ErasureJournalError("ERASURE_JOURNAL_INVALID",
                                  "Journal passt nicht zum Kopf (gekuerzt, ergaenzt oder ersetzt).")
    return records


def _read_ledger_entries(path: Path, *, authoritative: bool = True) -> list[dict[str, Any]]:
    """Liest die verbindlichen Ledger-Eintraege (C-H276-03: nur abgeschlossene
    Vorgaenge; ``authoritative=False`` liefert alle Zeilen). Mit
    Journal-Schluessel (Serverbetrieb) vollstaendig geprueft; fehlende
    Datei/Kopf, unlesbare Zeile, Luecke, Umsortierung oder falsche Signatur ->
    ``ErasureJournalError``. Ohne Schluessel (Desktop): fehlendes File -> leere
    Liste (nie eine Loeschung); eine unlesbare Zeile ist ebenfalls
    ``ErasureJournalError``. Ungeklaerte Absicht -> ERASURE_RECONCILIATION_REQUIRED."""
    key = _journal_key()
    if key is not None:
        entries = [record["entry"] for record in _verified_records(path, key)]
    elif not path.exists():
        entries = []
    else:
        entries = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ErasureJournalError("ERASURE_JOURNAL_INVALID", f"Zeile {number} ist unlesbar.") from exc
    return _authoritative_entries(entries) if authoritative else entries


def erase_client_personal_data(
    db: Session, client_id: str, *, reason: str, shred_pii_keys: bool = True,
) -> dict[str, Any]:
    """Irreversibly anonymizes Tier-A personal-data fields for one client.

    ``shred_pii_keys=False`` (PRIVACY-001) laesst den Kundenschluessel
    bestehen, wenn versiegelte Evidenz gesperrt aufbewahrt werden muss.
    Der Standard vernichtet ihn wie bisher.

    Raises HTTPException(404) if the client does not exist, and
    HTTPException(409) if the client was already DSG-erased (idempotency
    guard -- re-running is harmless but almost always signals a caller bug
    or a duplicate request, so we surface it rather than silently no-op).
    """
    client_row = db.execute(
        text("SELECT id, erased_at FROM clients WHERE id = :id"),
        {"id": client_id},
    ).first()
    if client_row is None:
        raise HTTPException(status_code=404, detail="Kunde nicht gefunden")
    if client_row[1]:
        raise HTTPException(
            status_code=409,
            detail="Kunde wurde bereits nach DSG Art. 32 geloescht (anonymisiert)",
        )

    now = _now()
    if db.get_bind().dialect.name == "sqlite":
        # DSG-ERASURE-APPEND-ONLY-001: freigegebene Zelleninhalte der
        # folgenden Redaktionen mit Nullen ueberschreiben, statt sie als
        # forensischen Rest in den DB-Seiten liegen zu lassen.
        db.execute(text("PRAGMA secure_delete = ON"))
    mandate_rows = db.execute(
        text("SELECT id FROM mandates WHERE client_id = :client_id"),
        {"client_id": client_id},
    ).all()
    mandate_ids = [str(r[0]) for r in mandate_rows]

    redacted: dict[str, int] = {}

    def _apply(table: str, filter_column: str, values: list[str], **kwargs: Any) -> None:
        n = _redact(db, table, filter_column, values, **kwargs)
        if n:
            redacted[table] = redacted.get(table, 0) + n

    # --- Kernidentitaet des Kunden ---
    _apply(
        "clients", "id", [client_id],
        marker_columns=[
            "salutation", "first_name", "last_name", "date_of_birth", "canton",
            "civil_status", "profession", "employer", "partner_salutation",
            "partner_first_name", "partner_last_name", "partner_date_of_birth",
            "partner_profession", "notes",
        ],
    )
    _apply("client_opt_history", "client_id", [client_id], marker_columns=["notes"])

    # --- ERASE-01 (Audit-Finding, 2026-10-07): Staatsangehoerigkeiten ---
    # client_nationalities wurde bislang von keiner Erasure-Stufe erfasst --
    # country_code (ISO-Laendercode) blieb nach einer "Loeschung" unveraendert
    # in der DB stehen. country_code ist NOT NULL (models/clients.py), daher
    # marker_columns statt null_columns (wie bei den anderen direkt
    # identifizierenden String-Spalten in dieser Funktion, z.B. depot_bank).
    # is_primary/created_at tragen kein Re-Identifikationsrisiko (keine
    # Personendaten) und bleiben deshalb erhalten.
    _apply("client_nationalities", "client_id", [client_id], marker_columns=["country_code"])

    # --- KYC-01: GwG/FINMA-Sorgfaltspflicht-Erfassung + Steuerdomizile ---
    # pep_status/acting_for_own_account/fatca_crs_self_certified (Booleans)
    # und id_document_type bleiben erhalten -- sie tragen kein Re-
    # Identifikationsrisiko (kein Freitext/keine Personendaten), analog
    # dazu, dass is_active/Flags auf anderen Tabellen hier ebenfalls nie
    # angefasst werden. Die direkt identifizierenden Freitextfelder werden
    # genullt.
    _apply(
        "client_due_diligence", "client_id", [client_id],
        null_columns=[
            "pep_details", "beneficial_owner_name", "source_of_wealth",
            "id_document_number",
        ],
    )
    _apply("client_tax_residencies", "client_id", [client_id], null_columns=["tax_id_number"])
    # H8 N-890-09: KYC-Bestaetigungen bleiben als Nachweis erhalten (append-only,
    # Trigger erlauben nur diese Redaktion); Freitexte werden markiert.
    _apply("kyc_confirmations", "client_id", [client_id],
           marker_columns=["external_reference", "note"])
    _apply("kyc_confirmation_approvals", "client_id", [client_id], marker_columns=["note"])
    _apply("kyc_confirmation_rejections", "client_id", [client_id], marker_columns=["reason"])
    # H8 N-890-09: Vertretung -- Name der vertretenden Person (Dritter) und
    # Freitexte redigiert; Art, Wirksamkeit und Widerruf bleiben als Nachweis.
    _apply("client_representations", "client_id", [client_id],
           marker_columns=["representative_name", "scope", "evidence_reference"],
           null_columns=["note", "revocation_reason"])

    # --- Mandat: redundante PII-Kopien + Bankverbindung ---
    if mandate_ids:
        _apply(
            "mandates", "id", mandate_ids,
            marker_columns=["depot_bank", "depot_account_number", "client_sex"],
            null_columns=["client_birth_year"],
        )

    # --- Vermoegen/Cashflow: Adressen, Kontonummern, freie Notizen ---
    _apply(
        "wealth_positions", "client_id", [client_id],
        marker_columns=[
            "property_address", "property_zip_city", "depot_bank",
            "depot_account_number", "mortgage_bank", "notes",
        ],
    )
    # K3 / N-937-05: Bezeichnungen der Titel ausserhalb der Empfehlung sind
    # Freitext in einer RECORD-Spalte -- nur ``label`` wird geschwaerzt.
    n_external = _redact_external_holding_labels(db, client_id)
    if n_external:
        redacted["wealth_positions.external_holdings_json"] = n_external
    _apply("cashflows", "client_id", [client_id], marker_columns=["notes"])
    _apply("wealth_inflows", "client_id", [client_id], marker_columns=["notes"])
    if mandate_ids:
        _apply("goals", "mandate_id", mandate_ids, marker_columns=["notes"])
        _apply("planning_assumptions", "mandate_id", mandate_ids, marker_columns=["notes"])

    # --- Vertragsdokumente: Signatur-Artefakte + gerenderter Inhalt ---
    if mandate_ids:
        _apply(
            "contract_documents", "mandate_id", mandate_ids,
            marker_columns=[
                "title", "content_json", "pdf_path", "checksum_sha256",
                "signature_advisor_image", "signature_advisor_signer_name",
                "signature_advisor_ip",
                "signature_client_image", "signature_client_signer_name",
                "signature_client_ip",
            ],
            # Vollaudit H-224 (DSG Art. 32): die archivierten PDF-Bytes tragen
            # denselben Inhalt wie content_json (Name, Vertrag, Risikoprofil)
            # und blieben vorher lesbar, obwohl der Beleg APPLIED meldete.
            # NULL statt Marker: alle Leser pruefen ``pdf_base64`` vor dem Dekodieren.
            null_columns=["pdf_base64"],
        )

    # --- DSG-ERASURE-APPEND-ONLY-001: Freitexte der Risikoprofil-Evidence ---
    # risk_override_decisions.reason / risk_profile_signoffs.note (append-only,
    # UPDATE/DELETE per Trigger verboten) und ihre audit_log-Snapshots tragen
    # den Freitext nur versiegelt (services/pii_vault.py). Crypto-Shredding:
    # der Kundenschluessel wird vernichtet -> Zeilen und Hashes bleiben
    # unveraendert und verifizierbar, der Klartext ist nicht mehr herstellbar.
    # Die veraenderbare Projektion am Assessment (override_reason; bei
    # Berater-Signaturen client_signed_ref = Notiz) wird redigiert; Score,
    # Profil, Pointer und Hashes (die strukturierte FIDLEG-Evidence) bleiben.
    # Rechtsfrage (Aufbewahrung vs. Loeschung der Begruendung): Owner-/Legal-
    # Entscheid, siehe docs/planning/2026-08-15-dsg-art32-erasure-workflow.md.
    from services.pii_vault import count_unsealed_rows, shred_client_keys

    ra_columns = _columns(db, "risk_assessments") if mandate_ids else set()
    for column, extra in (
        ("override_reason", ""),
        ("client_signed_ref", " AND COALESCE(client_signed_method, '') <> 'portal'"),
    ):
        if column not in ra_columns:
            continue
        clause, id_params = _in_params("ra_m", mandate_ids)
        n = db.execute(
            text(
                f"UPDATE risk_assessments SET {_quote_ident(column)} = :marker "
                f"WHERE mandate_id IN ({clause}) AND {_quote_ident(column)} IS NOT NULL"
                f"{extra}"
            ),
            {"marker": REDACTION_MARKER, **id_params},
        ).rowcount
        if n:
            redacted[f"risk_assessments.{column}"] = int(n)
    pii_keys_shredded = (
        shred_client_keys(db, client_id)
        if shred_pii_keys and _table_exists(db, "client_pii_keys") else 0
    )
    unsealed_append_only_rows = count_unsealed_rows(db, client_id, mandate_ids)

    # --- Kundenportal-Login (falls vorhanden): eigenes User-Konto des Kunden ---
    login_row = db.execute(
        text("SELECT user_id FROM client_logins WHERE client_id = :client_id"),
        {"client_id": client_id},
    ).first()
    if login_row is not None:
        user_id = str(login_row[0])
        _apply(
            "users", "id", [user_id],
            marker_columns=["full_name", "email"],
            null_columns=[
                "totp_secret", "reset_token_hash", "reset_token_expires_at",
                "invite_token_hash", "invite_expires_at",
            ],
        )
        if "is_active" in _columns(db, "users"):
            db.execute(
                text("UPDATE users SET is_active = 0 WHERE id = :id"),
                {"id": user_id},
            )
        if _table_exists(db, "client_logins"):
            db.execute(
                text("UPDATE client_logins SET is_active = 0 WHERE client_id = :client_id"),
                {"client_id": client_id},
            )
        if _table_exists(db, "refresh_tokens"):
            db.execute(
                text(
                    "UPDATE refresh_tokens SET revoked_at = :now "
                    "WHERE user_id = :user_id AND revoked_at IS NULL"
                ),
                {"now": now, "user_id": user_id},
            )

    # --- Client-Zeile final markieren (unabhaengig vom gewoehnlichen Soft-Delete) ---
    db.execute(
        text(
            "UPDATE clients SET deleted_at = COALESCE(deleted_at, :now), "
            "erased_at = :now, erasure_reason = :reason, updated_at = :now "
            "WHERE id = :id"
        ),
        {"now": now, "reason": reason, "id": client_id},
    )
    db.flush()

    # PRIV-005: Ledger-Eintrag NEBEN der DB-Datei, damit die Erasure einen
    # Restore einer aelteren DB-Sicherung ueberlebt (siehe Modul-Docstring
    # von ERASURE_LEDGER_FILENAME oben und reapply_erasures_after_restore()).
    # Desktop: ein Ledger-Schreibfehler (z.B. schreibgeschuetztes Verzeichnis)
    # bricht die Loeschung nicht ab (best-effort, wie bisher).
    # H-226 B8 (AC-68): Im Serverbetrieb liegt das Journal im festgelegten
    # Verzeichnis ausserhalb der Datenbank (erasure_journal_dir). Ein
    # Schreibfehler ist dort ein Fehler der Loeschung (die Transaktion wird
    # nicht festgeschrieben) -- sonst kaeme der Kunde nach einem Restore zurueck.
    # C-H276-02/03: zentrale, serialisierte Fortschreibung; das Journal haelt
    # zuerst nur die Absicht (pending), die DB-Transaktion bindet dieselbe
    # op_id, committed/aborted folgt nach dem Commit des Aufrufers.
    try:
        record_pending_erasure_until_committed(
            db,
            {
                "client_id": client_id, "reason": reason, "erased_at": now,
                "pii_keys_shredded": bool(shred_pii_keys),
            },
        )
    except OSError:
        if _configured_journal_dir():
            raise

    return {
        "status": "erased",
        "client_id": client_id,
        "mandate_ids": mandate_ids,
        "redacted": redacted,
        "erased_at": now,
        "pii_keys_shredded": pii_keys_shredded,
        "unsealed_append_only_rows": unsealed_append_only_rows,
    }
