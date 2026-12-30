# Ares – Handbuch für Administratorinnen und Administratoren

Stand: 2026-12-12 (K-29). Gilt für die installierte Desktop-Version und, wo
vermerkt, für den Serverbetrieb durch ein Institut.

Dieses Handbuch beschreibt nur, was im Produkt vorhanden ist. Jede Angabe
nennt den Ort in der Oberfläche. Wo eine Funktion erst mit einer späteren
Version kommt, steht das ausdrücklich dabei.

Verwandte Handbücher: [Installation](installation.md),
[Notfall und Wiederherstellung](notfall.md),
[Berater-Handbuch](../handbook/berater-handbuch.md).

## 1. Was Sie als Administrator nie tun müssen

Die installierte Desktop-Version hat keine Konfigurationsdatei.

- Es gibt keine `.env`-Datei. Die installierte Version liest keine solche
  Datei, auch nicht neben dem Programm.
- Sie brauchen keine Kommandozeile, kein `git` und kein Python.
- Ports, Datenbankpfad, Verschlüsselung und Schlüsselablage setzt Ares selbst.
  Die installierte Version übernimmt aus der Windows-Umgebung nur
  Betriebssystemvariablen (zum Beispiel Benutzerprofil und Temp-Ordner).

Anleitungen, die `.env`, `git pull`, `pip install` oder `python scripts/...`
nennen, gelten nur für die Entwicklung aus dem Quelltext und für den
Serverbetrieb, nicht für die installierte Desktop-Version.

## 2. Die System-Administration öffnen

Melden Sie sich mit einem Konto der Rolle Administrator an. Oben rechts
erscheint das Zahnrad «System-Administration». Andere Rollen sehen es nicht
oder nur mit den für sie freigegebenen Bereichen (Portfolio Management:
Jurisdiktionen, Kapitalmarkt-Annahmen, IC-Freigabe).

Die Administration ist in sieben Gruppen gegliedert:

| Gruppe | Bereiche |
|---|---|
| Dashboard | Übersicht |
| Compliance | Protokoll, Rechtliche Angaben, KYC-Wiedervorlage, Vier-Augen-Entscheide, Vertragsschicht, Datenschutz, Produktnachweise, Schattenvergleich (nur Betreiberkonto) |
| Daten & Marktdaten | Kurse & Mapping, Datenpipeline, Override, Jahresrenditen, Tageskurse, Fonds-Universum, Jurisdiktionen, Home-Bias-Defaults |
| Kapitalmarkt-Annahmen | Annahmen, Rendite & Vol., Inflation & Korr., Sub-Anlageklassen, House-Matrix |
| Hauspolitik & Freigaben | IC-Freigabe, Gebührenvereinbarung |
| Benutzer & Zugriff | Firma, Benutzerliste, Neuer Benutzer |
| Wartung & Betrieb | Datenbank, Update |

Kritische Aktionen fragen vor dem Speichern nach einer Bestätigung.

## 3. Erste Schritte nach der Installation

Die Reihenfolge ist wichtig, weil Ares ohne diese Angaben bewusst sperrt.

1. **Firma** (Benutzer & Zugriff > Firma): Angaben zur eigenen Firma prüfen.
2. **Rechtliche Angaben** (Compliance > Rechtliche Angaben): Pflichtangaben
   der Firma für die Kundeninformation erfassen.
3. **Datenschutz** (Compliance > Datenschutz): Angaben des Verantwortlichen
   erfassen und die Datenübermittlung freigeben («Manifest freigeben»).
   Solange das fehlt, sind Marktdaten, Updates und E-Mail pausiert; Ares zeigt
   dazu ein Band mit dem Hinweis «Datenübermittlung gesperrt».
4. **IC-Freigabe** (Hauspolitik & Freigaben > IC-Freigabe): Referenzpaket
   importieren und freigeben. Die installierte Version bringt keine
   Hausannahmen, keinen Muster-Fondskatalog und keine Gebühren-Vorgabe mit;
   ohne freigegebenes Referenzpaket rechnet Ares keine Empfehlung.
5. **Benutzer** (Benutzer & Zugriff > Neuer Benutzer): weitere Konten
   anlegen (Abschnitt 4).
6. **Sicherung prüfen** (Wartung & Betrieb > Datenbank): einmal «Backup
   erstellen» auslösen und den Ablageort notieren (Abschnitt 6).

## 4. Benutzer und Rollen

Ort: Benutzer & Zugriff > Benutzerliste und > Neuer Benutzer.

| Rolle | Wirkung |
|---|---|
| Administrator | Globale Kundensicht, Benutzer und Systemdaten verwalten, Kapitalmarkt-Annahmen und House-Matrix ändern |
| Berater | Eigene Kunden und Mandate anlegen und bearbeiten, keine Systemverwaltung |
| Portfolio Management | Pflege von Jurisdiktionen, Kapitalmarkt-Annahmen und IC-Freigabe |
| Lesend | Nur Ansicht, keine Schreibrechte |

- Ein neues Konto braucht vollständigen Namen, Benutzernamen, Passwort und
  Rolle; die E-Mail-Adresse ist freiwillig. Die Maske nennt die verlangte
  Mindestlänge des Passworts.
- Deaktivierte Benutzer können sich nicht mehr anmelden. Ihre Einträge im
  Protokoll bleiben erhalten. Konten werden deaktiviert, nicht gelöscht.
- Für die normale Beratung ist die Rolle Berater vorgesehen.
- Die Zahl der Konten ist durch die Lizenz der Firma begrenzt. Ist die Grenze
  erreicht, lehnt Ares ein weiteres Konto ab.

Zwei-Faktor-Anmeldung: Am Einzelplatz ist sie wählbar; jede Person richtet
sie im eigenen Benutzermenü ein. Im Serverbetrieb mit Zugriff über das Netz
ist sie Pflicht oder wird durch die Anmeldung über den Identitätsdienst des
Instituts ersetzt.

## 5. Protokoll und Nachvollziehbarkeit

Ort: Compliance > Protokoll.

Das Protokoll zeigt sicherheits- und fachrelevante Vorgänge (Anmeldungen,
Passwortänderungen, Sicherungen, Freigaben, Änderungen an Annahmen). Die
Einträge sind miteinander verkettet; Ares prüft die Kette bei jedem Start.
Einträge lassen sich über die Oberfläche weder ändern noch löschen.

Vier-Augen-Entscheide (Compliance > Vier-Augen-Entscheide) zeigen offene
Anträge, die eine zweite Person freigeben oder ablehnen muss.

## 6. Datensicherung

Ort: Wartung & Betrieb > Datenbank. Der Stand der letzten Sicherung steht
zusätzlich in der Übersicht.

**Was Ares von selbst tut**

- Täglich um 03:00 Uhr (Zeitzone Europe/Zurich) entsteht eine Sicherung –
  aber nur, wenn Ares zu diesem Zeitpunkt läuft. Eine verpasste Sicherung
  wird in dieser Version nicht nachgeholt. Das Nachholen beim nächsten Start
  kommt mit der Version, die den Befund K-11 behebt (in Prüfung).
- Sicherungen, die älter als 30 Tage sind, werden entfernt; die drei
  neuesten bleiben immer erhalten.

**Was Sie tun**

- «Backup erstellen» legt sofort eine Sicherung an. Tun Sie das vor jedem
  Update und vor grösseren Datenänderungen. Wenn Ares nachts nicht läuft, ist
  das Ihre einzige Sicherung.
- Der Ablageort steht im selben Bereich unter «Speicherorte». Standard:
  `%USERPROFILE%\ares\backups`. Ist die letzte Sicherung älter als sieben
  Tage, markiert der Bereich das als Hinweis.
- Eine Sicherung besteht aus drei Dateien mit gleichem Namen:
  `ares-backup-JJJJMMTT-HHMMSS.db`, dazu `.sha256` (Prüfsumme) und `.json`
  (Manifest). Kopieren Sie immer alle drei.
- Kopieren Sie die Sicherungen regelmässig auf einen zweiten Datenträger
  ausserhalb des Geräts. Ares kopiert am Einzelplatz nichts von selbst nach
  aussen.

**Wichtige Grenze: Sicherung und Schlüssel**

Die Datenbank und jede Sicherung sind verschlüsselt. Der Schlüssel liegt im
Ordner `%APPDATA%\Ares` und ist an Ihr Windows-Benutzerkonto auf diesem Gerät
gebunden. Eine Sicherung allein lässt sich deshalb auf einem anderen Gerät
oder unter einem anderen Windows-Konto **nicht** öffnen.

- In dieser Version gibt es keinen Export eines Wiederherstellungsschlüssels.
- Der Export und die Wiederherstellung im Produkt kommen ab der Version mit
  K-05/K-06 (in Prüfung). Bis dahin gilt: Geht das Gerät oder das
  Windows-Konto verloren, sind die Daten trotz Sicherung nicht lesbar.
- Einzelheiten und das Vorgehen im Ernstfall: [Notfall](notfall.md).

**Weitere Werkzeuge im selben Bereich**

| Knopf | Wirkung |
|---|---|
| Integrity Check | prüft die Datenbank auf Beschädigung |
| DB Optimieren | räumt die Datenbankdatei auf |
| Logs anzeigen | zeigt die letzten Logzeilen |
| Support-Bundle erstellen | legt ein Paket mit bereinigten Logs und technischen Statusdaten an (keine Tokens, keine Schlüssel); Ablage unter `%USERPROFILE%\ares\support-bundles` |

## 7. Marktdaten und Datenpipeline

Ort: Daten & Marktdaten.

- «Datenpipeline» zeigt, welche Quellen eingerichtet sind und ob sie
  antworten.
- «Kurse & Mapping» zeigt den Stand der Kurse und fehlende Zuordnungen und
  löst eine Aktualisierung aus.
- Kurse werden nur abgerufen, wenn die Datenübermittlung freigegeben ist
  (Abschnitt 3, Punkt 3). Ohne Freigabe bleibt der letzte Stand stehen; das
  Band nennt das Datum des Datenstands.
- Die installierte Desktop-Version hat in dieser Version keine Maske, um
  Zugangsschlüssel für lizenzierte Datenquellen zu erfassen, und übernimmt
  solche Schlüssel auch nicht aus der Windows-Umgebung. Ob die
  Standardquelle gewerblich genutzt werden darf, ist ein Entscheid der Firma
  (Befund K-16).

## 8. Kapitalmarkt-Annahmen und Hauspolitik

- Kapitalmarkt-Annahmen (Gruppe Kapitalmarkt-Annahmen) und House-Matrix
  wirken auf jede Empfehlung. Neue Kapitalmarkt-Annahmen gelten erst nach
  ihrer Freigabe, eine geänderte House-Matrix erst nach ihrer Aktivierung.
- IC-Freigabe und Gebührenvereinbarung stehen unter Hauspolitik & Freigaben.
- Die fachliche Pflege beschreibt das
  [Berater-Handbuch](../handbook/berater-handbuch.md).

## 9. Update

Ort: Wartung & Betrieb > Update (nur Desktop).

- Automatische Updates sind in dieser Version abgeschaltet. Der Bereich zeigt
  das an. Ares fragt keinen Update-Server ab.
- Eine neue Version erhalten Sie als Installationsdatei. Vorgehen:
  offene Arbeit abschliessen, «Backup erstellen», Ares beenden, neue
  Installationsdatei ausführen, Ares starten.
- Ihre Daten liegen nicht im Programmordner und bleiben beim Update und
  auch bei einer Deinstallation erhalten.
- Beim ersten Start der neuen Version passt Ares die Datenbank selbst an.
  Eine automatische Sicherung vor dieser Anpassung gibt es in dieser Version
  nicht (Befund K-11) – deshalb die Sicherung von Hand.

## 10. Serverbetrieb durch ein Institut

Im Serverbetrieb gelten andere Wege:

- Konfiguration nur über Umgebung und Secret-Speicher der Plattform, nie über
  die Oberfläche.
- Menschen melden sich über den Identitätsdienst des Instituts an. Eine
  lokale Anmeldung gibt es daneben nur für das Betreiberkonto und nur, wenn
  das Institut sie ausdrücklich zulässt (`OIDC_LOCAL_LOGIN=super_admin_only`).
- Sicherung, Wiederherstellung auf einen Zeitpunkt und Ausfallsicherheit
  betreibt die Plattform des Instituts. «Backup erstellen» ist dort gesperrt,
  weil es keine Datenbankdatei gibt.
- Welche Betriebswerte Ares technisch erzwingt und welche das Institut
  organisatorisch nachweist, steht im
  [Installationshandbuch](installation.md), Abschnitt 3.4.

Die vollständige Beschreibung steht in `docs/bank/README.md`.

## 11. Regelmässige Aufgaben

| Rhythmus | Aufgabe | Ort |
|---|---|---|
| Vor jedem Update | Backup erstellen, Kopie nach aussen | Wartung & Betrieb > Datenbank |
| Wöchentlich | Stand der letzten Sicherung prüfen; Sicherungen auf zweiten Datenträger kopieren | Dashboard > Übersicht |
| Monatlich | Protokoll durchsehen; Benutzerliste auf nicht mehr benötigte Konten prüfen | Compliance > Protokoll; Benutzer & Zugriff |
| Quartalsweise | Kapitalmarkt-Annahmen und Referenzpaket prüfen | Kapitalmarkt-Annahmen; IC-Freigabe |
| Nach einem Update | Datenübermittlung neu freigeben, wenn das Band es verlangt | Compliance > Datenschutz |
