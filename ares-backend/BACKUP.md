# Ares — DB-Backup-Strategie

> Roadmap-Punkt 8 (2026-05-30): SQLite-Online-Backup via `sqlite3.Connection.backup()`,
> atomar + WAL-aware, kein Server-Stop notwendig.

---

## Für wen gilt was (K-29)

**Installierte Desktop-Version:** keine `.env`, keine Kommandozeile, kein
Python. Die Werte unten gelten dort fest mit ihren Standardwerten (täglich
03:00 Uhr Europe/Zurich – nur wenn Ares dann läuft, eine verpasste Sicherung
wird nicht nachgeholt; Aufbewahrung 30 Tage, mindestens 3 Sicherungen; Ziel
`%USERPROFILE%\ares\backups`).

- Sicherung von Hand: System-Administration > Wartung & Betrieb > Datenbank >
  «Backup erstellen» (`POST /admin/system/db/backup`, wird protokolliert).
- Stand und Ablageort: derselbe Bereich unter «Speicherorte» sowie die
  Übersicht.
- Wiederherstellung: in der installierten Version nicht enthalten (ab Version
  mit K-05/K-06, in Prüfung). Die Sicherung ist mit dem Schlüssel des
  Windows-Kontos verschlüsselt und auf einem anderen Gerät oder Konto nicht
  lesbar. Siehe `docs/handbuch/notfall.md`.

**Start aus dem Quelltext und Kleinserver (SQLite):** der Rest dieses
Dokuments (`.env`, `scripts/backup_now.py`, Restore per Kommandozeile).

**Serverprofil eines Instituts (PostgreSQL):** Sicherung und
Wiederherstellung betreibt die Plattform des Instituts; diese Datei gilt dort
nicht. Siehe `docs/bank/README.md` und `docs/handbuch/notfall.md`, Teil B.

---

## Architektur (One-Pager)

```
                       /------- APScheduler (taeglich 03:00 lokal)
                      /
services/backup.py --+------- scripts/backup_now.py (CLI, on-demand)
        |             \
        |              \------ POST /admin/system/db/backup (Administration, Knopf "Backup erstellen")
        v
sqlite3.Connection.backup()  ---> atomic WAL-aware copy
        |
        v
{backup_dir}/ares-backup-YYYYMMDD-HHMMSS.db
            + ares-backup-YYYYMMDD-HHMMSS.db.sha256  (Integritaets-Sidecar)
        |
        v
Retention: aelter als backup_retain_days -> geloescht
           ausser die top-N (backup_keep_minimum) bleiben immer erhalten
```

---

## Konfiguration

Alle Settings in `config.py` (nur beim Start aus dem Quelltext bzw. im Serverbetrieb per `.env`/Umgebung überschreibbar; die installierte Desktop-Version liest keine `.env`):

| Setting | Default | Bedeutung |
|---|---|---|
| `backup_enabled` | `true` | Master-Schalter |
| `backup_dir` | `~/ares/backups` | Zielverzeichnis. **In Production auf separates Volume zeigen.** |
| `backup_retain_days` | `30` | Backups aelter werden geloescht. `0` = nie aufraeumen. |
| `backup_keep_minimum` | `3` | Mindestens N neueste bleiben immer erhalten (Katastrophen-Schutz). |
| `backup_scheduler_enabled` | `true` | Daily-Cron an/aus |
| `backup_scheduler_timezone` | `Europe/Zurich` | Zeitzone fuer den Cron |
| `backup_scheduler_hour` | `3` | 0-23 |
| `backup_scheduler_minute` | `0` | 0-59 |

### Beispiel `.env`

```bash
# Production: Backups auf eingehaengte externe Platte
BACKUP_DIR=/mnt/backup-volume/ares
BACKUP_RETAIN_DAYS=90
BACKUP_KEEP_MINIMUM=7
BACKUP_SCHEDULER_HOUR=2
BACKUP_SCHEDULER_MINUTE=30
```

---

## On-Demand-Backup (CLI)

Vor jeder Migration / vor jedem Major-Update:

```bash
cd ares-backend
python scripts/backup_now.py
# -> BACKUP ok -> ~/ares/backups/ares-backup-20260530-081920.db
#    (1638400 bytes, sha256=64ec6f2a..., retained=1, pruned=0)
```

Mit explizitem Ziel:

```bash
python scripts/backup_now.py --target D:/secure-backups
```

Backup-Datei in einer anderen DB testen:

```bash
python scripts/backup_now.py --source ~/ares/ares.db --target /tmp/proben
```

---

## Restore

**Wichtig: Backend-Server vorher stoppen.** Schreibender Zugriff auf die
Ziel-DB waehrend des Restores wuerde die Konsistenz verletzen.

```bash
# Backend stoppen (Strg+C im uvicorn-Terminal, oder Electron-App schliessen)

cd ares-backend
# Owner-DB als Ziel nur mit ausdruecklicher Freigabe (H11); unter Tests/CI
# wird sie auch damit nie ueberschrieben.
ARES_OWNER_DB_OPT_IN=1 python scripts/backup_now.py \
    --restore ~/ares/backups/ares-backup-20260530-081920.db \
    --target  ~/ares/ares.db
# -> RESTORE ok -> ~/ares/ares.db (1638400 bytes, hash_verified=True)

# Backend wieder starten
uvicorn main:app --port 8000
```

Das Restore prueft per Default den SHA256-Sidecar gegen das Backup-File
und wirft einen `ValueError`, wenn etwas manipuliert wurde. Wenn der
Sidecar fehlt (z.B. manuelle Backup-Kopie), wird verifikationslos
restored. Mit `--no-verify-hash` ist die Pruefung explizit aus.

---

## Was bei laufendem Server passiert

Die `sqlite3.Connection.backup()`-API ist **WAL-aware**:

- Source-DB wird URI-mode read-only geoeffnet (`?mode=ro`)
- Schreibende Transaktionen anderer Verbindungen koennen WEITERLAUFEN
- Das Backup sieht einen konsistenten Snapshot zum Zeitpunkt-T des
  Backup-Beginns; spaetere Writes landen NICHT im Backup
- WAL-Journal wird mit-konsolidiert

Verifiziert durch `tests/test_backup.py::test_backup_works_with_concurrent_write_connection`.

---

## SQLCipher (verschluesselte DBs)

Wenn `db_use_sqlcipher=true` aktiv ist:

- Das Backup-File wird mit **demselben Key** verschluesselt wie das Original
- Der `sqlite3.Connection.backup()`-Aufruf kopiert die Bytes 1:1
- Restore funktioniert ohne Sonderbehandlung
- **Key-Rotation** erfordert ein separates Re-Encrypt-Verfahren (out-of-scope U-8)

---

## Nachholen und Sicherung vor einer Migration (K-11)

**Nachholen.** Das taegliche Backup laeuft zur konfigurierten Uhrzeit nur, wenn
die App dann offen ist. Ein verpasster Termin wird nachgeholt: beim Start und
danach alle 15 Minuten prueft der Scheduler (`backup_scheduler.run_backup_if_due`),
ob seit dem juengsten faelligen Termin eine erfolgreiche Sicherung vorliegt
(Backup-Datei mit SHA256-Sidecar, Zeitpunkt aus dem Dateinamen). Fehlt sie,
laeuft genau ein Backup; eine Sperre verhindert Doppellaeufe (Takt gegen
03:00-Job). Schlaegt das Nachholen fehl, wird fruehestens nach einer Stunde
erneut versucht (ein Alarm je Versuch, nicht je Takt).

**Vor einer Migration.** Jeder Einstieg, der das Schema migriert, hat dieselbe
Vorbedingung (`services.backup.ensure_pre_migration_backup`): der App-Start,
`setup.py`, der Server-Migrator (`scripts/server_migrate.py`) und der Demo-Seed.
Ohne belegte Sicherung läuft keine Migration (`PRE_MIGRATION_BACKUP_FAILED`), die
Datenbank bleibt unverändert.

- **SQLite-Datei:** Sie wird gesichert, BEVOR das Schema migriert wird, wenn sie
  Daten enthält und ihr Schema-Stand (`PRAGMA user_version`, gesetzt nach jeder
  erfolgreichen Migration) nicht dem Programmstand entspricht, also beim ersten
  Start nach einem Update. Die Sicherung wird geprüft (Datei, Prüfsumme,
  `integrity_check`). Gesichert wird die Datenbank, die migriert wird (beim
  Migrator die Ziel-Engine). `backup_enabled=false` schaltet nur den Zeitplan
  ab, nicht diese Sicherung. Eine Übersteuerung gibt es nicht.
- **PostgreSQL:** Dort sichert der Betreiber. Hat die Datenbank Bestand und ist
  eine Migration offen (`alembic_version` entspricht nicht dem Kopf), verlangt
  Ares vor der Migration einen Nachweis in der Umgebungsvariable
  `PRE_MIGRATION_BACKUP_EVIDENCE` (JSON, genau diese Felder):

  ```json
  {"backup_reference": "<Kennung der Sicherung beim Betreiber>",
   "database": "<Name der Zieldatenbank>",
   "schema_revision": "<alembic_version der gesicherten Datenbank>",
   "taken_at": "2026-12-18T08:30:00+00:00",
   "restore_verified_at": "2026-12-18T08:55:00+00:00"}
  ```

  Der Nachweis gilt nur für genau diese Datenbank im jetzt vorliegenden
  Schema-Stand. Nach der Migration passt `schema_revision` nicht mehr, ein
  alter Nachweis lässt sich nicht wiederverwenden. Zeitpunkte brauchen eine
  Zeitzone, liegen nicht in der Zukunft, und die Restore-Probe liegt nicht vor
  der Sicherung. Der angenommene Nachweis steht im Protokoll des Laufs und im
  JSON-Ergebnis des Migrators (`pre_migration_backup`). Ares prüft die Form
  und die Bindung des Nachweises, nicht die Sicherung selbst: Für ihren Inhalt
  bürgt der Betreiber. Eine leere Datenbank und ein Lauf ohne offene Migration
  brauchen keinen Nachweis.

---

## Was passiert wenn ein Backup fehlschlaegt

Im Scheduler-Pfad (`backup_scheduler._run_backup_job`):

- Exception wird ge`logger.exception()`et → landet in `electron.log` /
  Backend-Log
- Der Scheduler bleibt aktiv — naechster Lauf am naechsten Tag
- KEIN Crash des Backend-Servers

Im CLI-Pfad:

- Exception bubbled hoch -> Process exit != 0
- Der Berater sieht den Trace auf der Konsole

---

## Was U-8 NICHT abdeckt (Folge-Punkte)

| Feature | Status | Roadmap |
|---|---|---|
| Off-Site-Backup | opt-in per `rsync` über SSH (`backup_offsite_enabled`, `backup_offsite_target`); in der installierten Desktop-Version nicht einstellbar, dort Kopie von Hand | siehe `docs/deploy/disaster-recovery-plan.md` |
| Backup-Verschluesselung der Bytes (jenseits SQLCipher) | nicht implementiert | sinnvoll wenn `backup_dir` shared volume |
| Backup-Monitoring / Alert wenn ausgefallen | nur Log | siehe Punkt 64 (Telemetrie/Sentry) |
| GFS-Retention (Grandfather-Father-Son) | nicht implementiert | "retain_days + keep_minimum" reichen fuer V1 |
| Point-in-Time-Recovery via WAL-Replay | nicht implementiert | SQLite ist ein File-DB, kein Replication-Log |
| HTTP-Endpoint für die Sicherung | vorhanden: `POST /admin/system/db/backup` (nur Administrator) | Knopf "Backup erstellen" |
| Restore im Produkt | nicht in dieser Version | ab Version mit K-05/K-06 (in Prüfung); bis dahin nur `scripts/backup_now.py --restore` aus dem Quelltext |

---

## Test-Coverage

10 pytest-Cases in `tests/test_backup.py`, alle gruen (2026-05-30):

| Test | Verifiziert |
|---|---|
| `test_backup_creates_file_and_sidecar` | File + Sidecar entstehen, Filename-Pattern, Hash im Sidecar |
| `test_backup_restore_roundtrip_preserves_data` | Inhalt + Row-Count + Checksum 1:1 |
| `test_backup_works_with_concurrent_write_connection` | Live-Smoke: uncommitted Write ist NICHT im Backup |
| `test_retention_prunes_old_backups_but_keeps_minimum` | retain_days entfernt alte, keep_minimum schuetzt |
| `test_retention_zero_means_never_prune` | retain_days=0 = no-op |
| `test_backup_fails_when_source_missing` | Klarer `FileNotFoundError` |
| `test_restore_verifies_hash_and_rejects_tampered_backup` | SHA256-Mismatch -> `ValueError` |
| `test_restore_skips_hash_when_requested` | `verify_hash=False` Pfad |
| `test_list_backups_returns_newest_first` | Sort-Reihenfolge stabil |
| `test_list_backups_returns_empty_for_missing_dir` | Defensive |

**Live-Roundtrip:** `python scripts/backup_now.py` gegen die produktive
DB des laufenden Backends erzeugte ein 1.6 MB Backup mit gueltigem
SHA256-Sidecar, kein Konflikt mit dem aktiven Server.
