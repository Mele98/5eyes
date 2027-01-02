# Ares – Notfall und Wiederherstellung

Stand: 2026-12-12 (K-29). Teil A gilt für die Desktop-Version am Einzelplatz,
Teil B für den Serverbetrieb durch ein Institut.

Verwandte Handbücher: [Administrator](administrator.md),
[Installation](installation.md).

## Das Wichtigste zuerst

1. **Nichts löschen.** Weder den Ordner `%USERPROFILE%\ares` (Datenbank und
   Sicherungen) noch den Ordner `%APPDATA%\Ares` (Schlüssel). Ohne die
   Schlüsseldateien ist jede Datenbank und jede Sicherung unlesbar.
2. **Erst kopieren, dann handeln.** Kopieren Sie beide Ordner vollständig auf
   einen zweiten Datenträger, bevor Sie etwas reparieren, neu installieren
   oder Windows zurücksetzen.
3. **Windows-Konto nicht zurücksetzen und nicht löschen.** Die Schlüssel sind
   an das Windows-Konto auf diesem Gerät gebunden. Ein neu angelegtes Konto
   kann sie nicht lesen; auch ein von aussen zurückgesetztes Windows-Passwort
   kann den Zugriff auf die Schlüssel zerstören.
4. **Vorfall festhalten:** Zeitpunkt, was beobachtet wurde, was bereits
   unternommen wurde.

## Teil A – Desktop (Einzelplatz)

### A1. Was diese Version kann und was nicht

| Fähigkeit | Stand |
|---|---|
| Sicherung von Hand («Backup erstellen») | vorhanden |
| Tägliche Sicherung um 03:00 Uhr, wenn Ares läuft | vorhanden |
| Verpasste Sicherung beim nächsten Start nachholen | nicht in dieser Version (Befund K-11, in Prüfung) |
| Sicherung vor einer Datenbankanpassung beim Update | nicht in dieser Version (Befund K-11) |
| Wiederherstellung einer Sicherung im Produkt | nicht in dieser Version; ab Version mit K-06 (in Prüfung) |
| Wiederherstellungsschlüssel exportieren | nicht in dieser Version; ab Version mit K-05 (in Prüfung) |
| Wiederherstellung auf einem anderen Gerät oder Windows-Konto | nicht in dieser Version; ab Version mit K-05/K-06 (in Prüfung) |

Folge für heute: Geht das Gerät verloren, wird es gestohlen, fällt die
Festplatte aus oder geht das Windows-Konto verloren, sind die Daten **trotz
Sicherung nicht wiederherstellbar**, wenn der Ordner `%APPDATA%\Ares` mit den
Schlüsseln nicht mehr unter demselben Windows-Konto verfügbar ist. Planen Sie
bis zur Version mit K-05/K-06 entsprechend (zum Beispiel Kundendokumente
zusätzlich ausserhalb von Ares ablegen).

### A2. Wo was liegt

| Was | Wo |
|---|---|
| Datenbank | `%USERPROFILE%\ares\ares.db` |
| Sicherungen | `%USERPROFILE%\ares\backups` (je Sicherung `.db`, `.db.sha256`, `.db.json`) |
| Support-Pakete | `%USERPROFILE%\ares\support-bundles` |
| Schlüssel | `%APPDATA%\Ares\db-key.dpapi`, `tenant-master-kek.dpapi`, `jwt-key.dpapi` |
| Protokolldateien | `%APPDATA%\Ares\logs` |

Die tatsächlichen Pfade zeigt Ares unter System-Administration > Wartung &
Betrieb > Datenbank > «Speicherorte».

### A3. Ares startet nicht

1. Meldung beim Start notieren.
2. Beide Ordner aus «Das Wichtigste zuerst» kopieren.
3. Gerät neu starten und Ares erneut öffnen (ein hängengebliebener Prozess
   kann die Datenbank blockieren).
4. Bleibt der Fehler: Protokolldateien aus `%APPDATA%\Ares\logs` sichern und
   den Lieferanten kontaktieren.

Typische Meldung: «Die Datenbank … existiert, aber es gibt keine Ablage des
Datenbankschlüssels.» Ares erzeugt dann bewusst keinen neuen Schlüssel und
öffnet nichts. Ursache ist ein fehlender oder fremder Ordner `%APPDATA%\Ares`
(anderes Windows-Konto, zurückgesetztes Profil, gelöschter Ordner). Legen Sie
keine neue Datenbank an und benennen Sie nichts um; stellen Sie den Ordner
aus einer Dateisicherung desselben Windows-Kontos zurück, sofern Sie eine
haben.

### A4. Datenbank beschädigt oder Daten versehentlich verändert

Voraussetzung: gleiches Gerät, gleiches Windows-Konto, Schlüsselordner
vorhanden.

1. Falls Ares noch startet: System-Administration > Wartung & Betrieb >
   Datenbank > «Integrity Check» ausführen und das Ergebnis notieren. Danach
   «Support-Bundle erstellen».
2. Ares beenden.
3. Die Ordner `%USERPROFILE%\ares` und `%APPDATA%\Ares` kopieren.
4. Die gewünschte Sicherung bestimmen (Dateiname enthält Datum und Uhrzeit in
   koordinierter Weltzeit, UTC).
5. Wiederherstellen:
   - **Ab Version mit K-06:** im Produkt, gemäss der dann gültigen Fassung
     dieses Handbuchs.
   - **In dieser Version:** Die installierte Version enthält kein Werkzeug
     dafür. Das vorhandene Werkzeug (`scripts/backup_now.py --restore`,
     prüft die Prüfsumme der Sicherung und ersetzt die Datenbank) gehört zum
     Quelltext und setzt eine Entwicklungsumgebung voraus. Wenden Sie sich an
     den Lieferanten und führen Sie die Wiederherstellung nicht mit eigenen
     Dateikopien über die laufende Datenbank durch.
6. Nach der Wiederherstellung: anmelden, «Integrity Check» ausführen,
   Stichprobe an einem Kunden und einem Dokument, Vorgang im eigenen
   Sicherungsprotokoll festhalten.

Alles, was nach dem Zeitpunkt der Sicherung erfasst wurde, fehlt danach und
muss neu erfasst werden.

### A5. Gerät verloren, gestohlen oder defekt

- Die Datenbank und die Sicherungen sind verschlüsselt. Die Schlüssel sind
  durch Windows an das Benutzerkonto gebunden. Wie gut das Gerät gegen
  fremden Zugriff geschützt ist, hängt damit von der Windows-Anmeldung und
  der Geräteverschlüsselung ab.
- Eine Wiederherstellung auf einem Ersatzgerät ist in dieser Version nicht
  möglich (Abschnitt A1).
- Prüfen Sie, ob eine meldepflichtige Verletzung der Datensicherheit
  vorliegt. Sobald Ares wieder verfügbar ist, erfassen Sie den Vorfall unter
  System-Administration > Compliance > Datenschutz > «Vorfall erfassen».
  Die rechtliche Beurteilung liegt bei der Firma; dieses Handbuch ist keine
  Rechtsberatung.

### A6. Passwort vergessen oder Konto gesperrt

- Ein anderes Administratorkonto setzt das Passwort zurück:
  System-Administration > Benutzer & Zugriff > Benutzerliste > Konto öffnen >
  «Passwort zurücksetzen».
- Zu viele Fehlversuche sperren die Anmeldung vorübergehend; warten Sie die
  angezeigte Zeit ab.
- Gibt es nur ein Administratorkonto und dessen Passwort ist verloren, gibt
  es am Einzelplatz keinen Weg im Produkt: Das Zurücksetzen per E-Mail setzt
  einen eingerichteten E-Mail-Versand voraus, und die installierte
  Desktop-Version hat dafür keine Einstellung. Legen Sie deshalb von Anfang an
  ein zweites Administratorkonto an, sofern Ihre Lizenz das zulässt, und
  verwahren Sie dessen Zugangsdaten getrennt.

### A7. Fehler nach einem Update

1. Ares beenden, beide Ordner kopieren.
2. Meldung und Protokolldateien sichern.
3. Lieferanten kontaktieren. Installieren Sie nicht auf eigene Faust eine
   ältere Version über eine bereits angepasste Datenbank.

Deshalb gilt: vor jedem Update «Backup erstellen».

### A8. Marktdaten, Updates oder E-Mail funktionieren nicht

Zeigt Ares das Band «Datenübermittlung gesperrt», fehlt die Freigabe oder
eine Angabe: System-Administration > Compliance > Datenschutz > «Manifest
freigeben». Bis dahin bleibt der letzte Datenstand stehen; das Band nennt
sein Datum. Das ist kein Datenverlust.

### A9. Was Sie dem Lieferanten mitgeben

- Version und Build-Kennung (stehen im Anmeldefenster),
- Zeitpunkt und genaue Meldung,
- Support-Bundle (enthält bereinigte Logs und Statusdaten, keine Tokens und
  keine Schlüssel) oder die Protokolldateien,
- **nie**: die Datenbank, Sicherungen oder Schlüsseldateien ohne
  ausdrückliche Vereinbarung – sie enthalten Kundendaten.

## Teil B – Serverbetrieb durch ein Institut

Sicherung, Wiederherstellung auf einen Zeitpunkt, Replikation und
Ausfallsicherheit betreibt die Plattform des Instituts. Wiederanlauf- und
Datenverlustziele sind Werte des Instituts (`ops.service_targets`,
`ops.restore_drill`); Ares erzwingt sie nicht. Massgebend sind
`docs/bank/README.md` und `docs/deploy/disaster-recovery-plan.md`.

### B1. Prozess ausgefallen

- Bereitschaft prüfen: `/health/live` (Prozess läuft) und `/health/ready`
  (Datenbank und abhängige Dienste erreichbar).
- Startet ein Prozess nicht, nennt er den Sperrcode. Die Codes der
  Betriebswerte stehen im [Installationshandbuch](installation.md),
  Abschnitt 3.4. Ares ergänzt nie einen fehlenden Wert selbst.
- Es arbeitet höchstens ein Worker je Schema; ein zweiter wird mit
  `WORKER_LEASE_HELD` abgewiesen. Ein Worker, der seine Lease verliert,
  beendet sich.

### B2. Schlüsselprovider (HSM) ausgefallen

Jeder Zugriff, der einen Schlüssel braucht, wird mit HTTP 503 abgelehnt. Es
gibt keinen Rückfall auf Klartext oder einen Ersatzschlüssel. Web und Worker
prüfen den Provider beim Start. Vorgehen: HSM wiederherstellen, danach die
Prozesse neu starten. Alarmierung und Eskalation legt das Institut fest
(`kms.outage_behaviour`).

### B3. Datenbank wiederherstellen

1. Vorfall eröffnen (Zeit, Umfang, betroffene Mandanten).
2. Web und Worker stoppen.
3. Datenbank mit den Mitteln der Plattform in eine isolierte Umgebung
   wiederherstellen.
4. Restore-Probe gegen die wiederhergestellte Datenbank ausführen:

   ```
   SERVER_PROFILE=true PROCESS_ROLE=migrator python scripts/server_restore_probe.py
   ```

   Sie prüft Schema-Revision und Mandantentrennung, die Auditkette, die
   Zählung je Mandant, den Zugriff auf jeden Mandantenschlüssel, die
   Integrität der Beratungsentscheide und offene Löschungen aus dem
   Löschjournal. Exit 0 heisst bestanden, Exit 2 heisst: **nicht produktiv
   setzen**.
5. Meldet die Probe offene Löschungen: mit `--apply-erasures` erneut
   anwenden. Kundendaten, die nach dem Zeitpunkt der Sicherung gelöscht
   wurden, werden so wieder gelöscht. Dafür muss das Löschjournal
   (`ERASURE_JOURNAL_DIR`) ausserhalb der Datenbanksicherung erhalten sein.
6. Zählung je Mandant mit dem Stand vor der Sicherung vergleichen.
7. Datenbank produktiv setzen, Web und Worker starten, Bereitschaft prüfen,
   Anmeldung und eine Stichprobe zur Mandantentrennung durchführen.
8. Vorfall abschliessen; Meldepflichten prüfen.

### B4. Löschjournal beschädigt oder nicht lesbar

Fehlt das Journal, ist es gekürzt, umsortiert oder verändert, sperrt Ares
Löschung und Wiederherstellung mit einem Code `ERASURE_JOURNAL_*`. Fehlt der
Abschluss eines Vorgangs (zum Beispiel nach einem Absturz), lautet der Code
`ERASURE_RECONCILIATION_REQUIRED`; der Migrator gleicht dann gegen die
lebende Datenbank ab. Das Journal nie von Hand bearbeiten.

### B5. Fehlerhaftes oder kompromittiertes Release

- Rückweg: das zuvor freigegebene Image per Digest ausrollen. Beachten Sie
  die Schema-Revision (`SCHEMA_COMPATIBLE_REVISIONS`); die Bereitschaft
  migriert nie selbst.
- Nach einer Sicherheitslücke: in der Freigabedatei des Instituts
  `minimum_release_sequence` erhöhen; ältere Images scheitern dann in
  `scripts/container_release.py verify`, auch wenn ihr Digest noch
  freigegeben ist.
- Signierschlüssel des Herstellers kompromittiert: Status `revoked` in der
  Freigabedatei sperrt rückwirkend alles, was damit signiert wurde.

### B6. Restore-Generalprobe

Üben Sie die Wiederherstellung regelmässig in einer isolierten Umgebung und
protokollieren Sie Datum, Stand der Sicherung, gemessene Zeiten und Befunde.
Die Häufigkeit ist ein Wert des Instituts (`ops.restore_drill`); Ares erzwingt
sie nicht. Eine Probe gegen eine echte Zielumgebung ist laut
`docs/deploy/disaster-recovery-plan.md` noch offen.
