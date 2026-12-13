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
