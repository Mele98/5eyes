# Sicherheitsrichtlinie – Ares

## Schwachstellen melden

Bitte melden Sie vermutete Sicherheitslücken **nicht** über öffentliche Issues,
Pull Requests oder Diskussionen.

Nutzen Sie ausschliesslich die private Meldefunktion von GitHub
(**Security → Report a vulnerability** in diesem Repository). Die Meldung ist
nur für die Verantwortlichen sichtbar.

Hilfreich sind:

- betroffene Version bzw. Commit-SHA,
- Beschreibung und Auswirkung,
- reproduzierbare Schritte mit **synthetischen** Daten (keine echten Kundendaten),
- ob die Lücke bereits öffentlich bekannt ist.

## Umgang mit Meldungen

- Eingangsbestätigung und erste Einschätzung so rasch wie möglich.
- Behebung nach Schweregrad; kritische und hohe Befunde haben Vorrang vor
  jeder Funktionsarbeit.
- Koordinierte Offenlegung erst nach verfügbarer Korrektur.

## Geltungsbereich

Unterstützt wird jeweils der aktuelle Stand der Integrationslinie und die
zuletzt freigegebene Version. Ältere Versionen erhalten keine Sicherheitskorrekturen.

## Grundsätze des Produkts

- Keine Kundendaten in Meldungen, Logs, Tickets oder Testfällen.
- Fehlende sicherheitsrelevante Angaben führen zu einem typisierten,
  fail-closed Abbruch – nie zu einem stillen Ersatzwert.

## Ausnahmen bei Abhängigkeits-Schwachstellen

Der Job «npm audit» prüft jedes Node-Verzeichnis vollständig (inkl. Build- und
Dev-Abhängigkeiten) über `scripts/dependency_audit_gate.py`. Funde mit
Schweregrad `high`/`critical` sind rot, ausser eine gültige Ausnahme in
`.github/dependency-exceptions.json` (CODEOWNERS-pflichtig) deckt sie.

Eine Ausnahme ist an das tatsächlich Geprüfte gebunden, nicht nur an eine Frist:

- `directory`, `package`: Verzeichnis und Paket.
- `installed`: jeder betroffene Installationsort im `package-lock.json` mit der
  exakten Version, z. B. `{"node_modules/tar": "7.5.24"}` – keine
  Versionsbereiche. Eine andere Version oder eine zusätzliche Kopie ist rot.
- `advisories`: die geprüften GHSA-/CVE-Kennungen. Meldet `npm audit` für das
  Paket eine Kennung, die nicht in der Liste steht, ist der Job rot – auch wenn
  das Paket bereits ausgenommen ist. Neue Meldungen fallen nie automatisch unter
  eine alte Freigabe.
- `severity`: der geprüfte Schweregrad des Pakets (`high` oder `critical`).
  Meldet `npm audit` einen höheren Schweregrad (z. B. `critical` statt `high`
  bei gleichen Kennungen), ist der Job rot.
- `owner`: die verantwortliche Rolle (z. B. «Release-Verantwortlicher»), keine
  Personennamen und keine E-Mail-Adressen.
- `reviewed`: Datum der Prüfung (nicht in der Zukunft, nicht nach Ablauf).
- `expires`: Ablaufdatum; danach ist der Job rot.
- `reason`, `exposure`, `compensation`, `upgrade_path`: Begründung,
  Exposition, Kompensation und Weg zur Behebung.

Fehlt ein Feld oder stimmt eine Bindung nicht, ist der Job rot (fail-closed).
Ausnahmen im alten Format ohne `installed`/`advisories`/`severity`/`reviewed` gelten als
unvollständig. Beim Erneuern einer Ausnahme werden Version und Kennungen aus
`npm audit --json` und dem Lockfile neu erhoben (ohne `npm audit fix`). Nicht
mehr gemeldete Kennungen und nicht mehr benötigte Ausnahmen meldet das Gate
zum Aufräumen.

Ein Paket, das nur über andere Pakete betroffen ist (`npm audit` nennt keine
eigene Kennung, nur Paketverweise), braucht keine eigene Ausnahme: Es ist genau
dann gedeckt, wenn jede blockierende Quelle gedeckt ist und der gemeldete
Schweregrad nicht über dem der Quelle liegt. Sonst ist der Job rot.

Python («pip-audit»): Jede Anforderungsdatei wird mit `pip-audit -f json`
geprüft und über dasselbe Gate bewertet (`--format pip-audit`). Hier ist jeder
Fund rot, unabhängig vom Schweregrad, ausser eine Ausnahme mit
`"ecosystem": "pypi"` und `"directory": "ares-backend"` deckt ihn. Zusätzlich zu
den Pflichtfeldern oben gilt: `installed` ist genau `{"paket": "exakte Version"}`,
jede Schwachstelle muss mit ihrer Kennung oder einem Alias in `advisories`
stehen, und meldet pip-audit eine Fix-Version, ist der Job rot (anheben statt
ausnehmen). `severity` ist der geprüfte Schweregrad der Advisory
(`low`/`moderate`/`high`/`critical`); pip-audit liefert keinen, er wird daher
nicht gegen den Bericht verglichen. Scannerfehler, ein leerer Bericht und
übersprungene Pakete sind rot.
