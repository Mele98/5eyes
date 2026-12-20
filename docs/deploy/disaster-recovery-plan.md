# Disaster-Recovery-Plan (DRP)

**Roadmap #109** · Status: Plan (Ist-Stand 2026-06-15) · gilt für T2/T3 (betreiber-gehostet)

> Ziel: definierte Wiederherstellung nach Datenverlust/Ausfall, mit messbaren
> RTO/RPO und einem **regelmässig geübten** Restore. Ergänzt
> [provisioning-runbook.md](provisioning-runbook.md) und die Compliance-Vorlagen.

---

## 1. Schutzziele (RTO / RPO)
| Szenario | RTO (Wiederanlauf) | RPO (max. Datenverlust) |
|---|---|---|
| App-/Prozess-Absturz | < 15 min (Auto-Restart, systemd) | 0 |
| VPS-/Host-Ausfall | < 4 h (Neuaufsatz aus Backup) | ≤ 24 h (tägliches Backup) bzw. ≤ letzte WAL/Replikation |
| RZ-/Region-Ausfall | < 24 h (Off-Site-Restore CH) | ≤ 24 h |
| Datenkorruption/Fehlbedienung | < 4 h (Point-in-Time aus Backup) | ≤ 24 h |

> RPO ≤ 24 h gilt für das tägliche Backup; mit Postgres-WAL-Archivierung (#8/#15)
> auf nahe 0 senkbar. Werte mit der Mandantin im AVV/SLA bestätigen.

## 2. Was gesichert wird
- **Datenbank** (SQLite heute via `sqlite3.Connection.backup()` 03:00 lokal +
  On-Demand-Endpoint; Postgres-Ziel: `pg_dump`/PITR, Roadmap #8/#15).
- **Secrets/Config** (separat, verschlüsselt; nie im DB-Backup).
- **Anwendungsartefakte** (Code = Git; Build reproduzierbar).

## 3. Backup-Strategie
- Täglich automatisiert (Scheduler vorhanden) + vor Deploys ad-hoc.
- **Verschlüsselt**, **CH-Off-Site**: seit 2026-08-07 automatisiert
  (`services/backup.py::replicate_offsite`, opt-in via `backup_offsite_enabled`
  + `backup_offsite_target`, siehe unten). Kopiert das bereits SQLCipher-
  verschlüsselte lokale Backup + Sidecar per `rsync` über SSH an ein zweites
  CH-RZ, direkt im Anschluss an den täglichen lokalen Backup-Lauf. Fail-soft:
  ein Offsite-Fehler kann das bereits erfolgreiche lokale Backup nicht
  gefährden, wird aber geloggt (`Scheduled offsite-backup-replication failed`).
  **Voraussetzung zum Aktivieren:** SSH-Zugang zum Ziel-Host (Key-Auth)
  einmalig einrichten, dann die 4 Settings setzen — kein Deploy-Schritt sonst.
- Retention dokumentieren (z. B. 7 täglich / 4 wöchentlich / 12 monatlich).
- Integrität: Backup-Datei nach Erstellung verifizieren (Öffnen/Checksumme);
  die `.sha256`-Sidecar wird mit an den Off-Site-Standort kopiert, damit die
  Off-Site-Kopie unabhängig vom Primär-Host verifizierbar ist.

## 4. Restore-Prozedur (Kurz)
1. Ausfall feststellen, Incident eröffnen (Zeit, Umfang, betroffene Tenants).
2. App in Wartung/Read-Only setzen (falls erreichbar).
3. Jüngstes integres Backup wählen (Off-Site falls primär verloren).
4. DB wiederherstellen (Ziel-Host), Secrets/Config einspielen.
5. App starten, **Health prüfen**: `/health/live` + `/health/ready` (DB ok).
6. **Mandantentrennung-Stichprobe** + Login/2FA für einen Test-Account.
7. Incident schliessen, betroffene Mandantinnen informieren (AVV §4.7 — Meldepflicht
   bei Datensicherheitsverletzung).

## 4a. Desktop-Installation: Wiederherstellungsschlüssel und Wiederherstellung im Produkt (K-05/K-06)
Die Schlüssel der Desktop-Installation (Datenbankschlüssel, Master-KEK) liegen DPAPI-geschützt im
Windows-Benutzerprofil. Eine Sicherung allein genügt deshalb nicht: ohne diese Schlüssel lässt sie sich
auf einem anderen PC oder Windows-Konto nicht öffnen.

- **Einmalig (und nach jedem Schlüsselwechsel):** Administration → Datenbank & Wartung →
  «Wiederherstellungsschlüssel exportieren». Die Datei (`ares-wiederherstellung-….ares-recovery.json`)
  enthält die Schlüssel verschlüsselt (scrypt + AES-256-GCM) mit einer frei gewählten Passphrase.
  Datei getrennt vom PC aufbewahren, Passphrase getrennt von der Datei. Solange kein passender Export
  vorliegt, warnt die Administration (Compliance-Hinweis an erster Stelle).
- **Wiederherstellung:** Administration → Datenbank & Wartung → «Wiederherstellung aus Sicherung».
  Sicherung wählen bzw. Pfad angeben (die Begleitdateien `.sha256`/`.json` müssen im selben Ordner
  liegen); bei einer Sicherung von einem anderen PC zusätzlich Wiederherstellungsdatei und Passphrase.
  Ares prüft Prüfsumme, Signatur (falls konfiguriert), Integrität, Einzelfirmen-Regel und ob die
  Schlüssel die geschützten Daten öffnen. Erst beim nächsten Start wird eingespielt.
  Solange eine Wiederherstellung vorbereitet ist, nimmt Ares keine Änderungen an (Antwort 409,
  Banner «Eine Wiederherstellung ist vorbereitet. Bitte Ares jetzt neu starten oder die
  Wiederherstellung abbrechen.»): sie lägen nach dem Neustart nur noch in der Sicherheitskopie.
  Lesen und Abbrechen bleiben möglich. Die Sperre gilt an der Datenbankgrenze für jeden Schreiber
  dieser Installation: Anfragen, Kurs- und Marktdatenjobs, Ereigniszustellung sowie An- und Abmelden
  und Sitzungserneuerung (sie schreiben Sitzungs- und Protokollzeilen). Das Protokoll «vorbereitet»
  wird unmittelbar vor der Sperre geschrieben, das Protokoll «abgebrochen» unmittelbar danach.
  Abbrechen kann darum nur, wer noch als Administrator angemeldet ist. Wer nicht mehr angemeldet ist,
  hat zwei Wege: Ares neu starten (die Wiederherstellung wird eingespielt, der bisherige Stand liegt
  in der Sicherheitskopie) oder Ares beenden und den Ordner `restore-pending` neben der Datenbank
  vor dem nächsten Start entfernen (die Wiederherstellung ist damit verworfen, nichts wird eingespielt).
- **Sicherheitskopie:** der bisherige Stand (Datenbank und Schlüsselablagen) liegt danach im Ordner
  `pre-restore-<Zeit>` neben der Datenbank und wird nie automatisch gelöscht.
- **Neuer PC:** Ares installieren, ersten Admin anlegen, dann wie oben wiederherstellen. Nach dem
  Neustart gelten die Konten aus der Sicherung.
- Technik: `services/recovery.py`, `services/maintenance.py::stage_restore`,
  `config.py::apply_pending_restore`; Nachweis: `tests/test_k06_in_product_restore.py`.

## 5. Restore-Drill (PFLICHT, sonst ist das Backup nur eine Hoffnung)
- **Frequenz:** mindestens quartalsweise + nach jeder grösseren Infra-Änderung.
- **Ablauf:** Backup in eine **isolierte** Umgebung restoren, Health + Stichprobe,
  RTO/RPO messen, Abweichungen als Findings.
- **Protokoll:** Datum, Backup-Stand, gemessene RTO/RPO, Befunde, Massnahmen.
- **Werkzeug:** `python scripts/restore_drill.py` (RESTORE-DRILL-NEVER-PERFORMED-001,
  2026-09-27) automatisiert den Zyklus Backup → simulierter Verlust → Restore
  gegen dieselben Produktionsfunktionen (`services.backup.backup_database`,
  `services.maintenance.restore_backup`) in einer isolierten Sandbox (nie gegen
  echte Kunden-/Mandantendaten) und gibt eine fertige Protokollzeile aus.

| Datum | Backup-Stand | RTO gemessen | RPO gemessen | Befunde |
|---|---|---|---|---|
| 2026-09-27 | Dev-Sandbox (synthetisch, `scripts/restore_drill.py`) | 15 ms (synthetische Mini-DB, nicht kapazitätsrelevant) | ~0 (sofortiger Restore nach Backup) | keine — Backup-/Restore-Mechanismus (atomarer Restore, SHA256-Integritätsprüfung, Datenerhalt) end-to-end verifiziert. **Offen:** echter Drill gegen einen Tier-2/3-Zielhost mit realer Infrastruktur (Postgres+PITR, Off-Site-Ziel-Host, siehe Abschnitt 7) und gegen eine realistisch grosse DB (Timing hier nicht kapazitätsrelevant). |
| _…_ | _…_ | _…_ | _…_ | _…_ |

## 6. Rollen & Eskalation
- **Betreiber:** Restore-Durchführung, Health-Check, Drill-Protokoll.
- **Mandantin:** Information der Endkunden falls erforderlich.
- **Eskalation:** definierte Kontaktkette (auszufüllen), EDÖB-Meldung bei
  Datensicherheitsverletzung mit hohem Risiko (revDSG).

## 7. Offene technische Voraussetzungen (Roadmap)
Postgres + PITR (#8), Monitoring/Alerting (#14), Secret-Management (#13).
Off-Site-Replikation (#15) ist seit 2026-08-07 gebaut (siehe Abschnitt 3),
aber **noch nicht scharf geschaltet** — braucht einmalig einen echten
Ziel-Host + SSH-Zugang, dann `backup_offsite_enabled=true` setzen.
