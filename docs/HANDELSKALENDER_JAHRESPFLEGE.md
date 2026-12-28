# Handelskalender: Jahrespflege

Der Tagesbacktest zählt ein Kalenderjahr nur dann als voll, wenn für jede Kursreihe zwei Tage in ihrem eigenen Kalender belegt sind: der letzte Handelstag des Vorjahres als Basis und der letzte Handelstag des Jahres als Ende. Die Regeln stehen in `ares-backend/services/trading_calendar.py`.

**Bewertung je Reihe (H-345 N6).** Jede Reihe wird an ihrem eigenen letzten Handelstag bewertet, wie es bei der Performancemessung für den letzten Bewertungskurs je Instrument am Periodenende üblich ist. Schliessen die Kalender das Jahr an verschiedenen Tagen, ist der Jahresschluss des Backtests der späteste dieser Tage. Beispiel: SIX schliesst am 30.12., ein Fonds bewertet per 31.12. Eine Reihe mit früherem letztem Handelstag trägt dort ihren Kurs von diesem Tag.
- Hat eine Reihe an ihrem letzten Handelstag keinen Kurs, ist das Jahr ein Teiljahr; nichts wird geraten.
- Ebenso ist das Jahr ein Teiljahr, wenn eine Reihe danach noch einen abweichenden Kurs hat («Kurs einer Kursreihe nach ihrem letzten Handelstag weicht ab»).
- Der Bewertungstag je Reihe steht in `period_dates.year_coverage.years[].series_year_end`.

Bestätigt ist der Kalender bis `CALENDAR_CONFIRMED_THROUGH_YEAR`. Für ein späteres Jahr gibt es keinen belegten letzten Handelstag. Backtests weisen dieses Jahr deshalb als Teiljahr aus («Handelskalender für dieses Jahr noch nicht bestätigt»), und die Kennzahlen sind gesperrt, wenn dadurch die Mindestdauer fehlt.

Ab dem 1.12. des letzten bestätigten Jahres zeigt die Administration unter «Tageskurse» einen Hinweis. Er bleibt, bis die Bestätigung ausgeliefert ist. Grundlage ist `calendar_maintenance_status`.

## Checkliste (jährlich, bis spätestens 31.12. des Folgejahres)

1. **Veröffentlichte Kalender beschaffen.** Für das Folgejahr die Kalender der Börsen holen und Fundstelle sowie Abrufdatum notieren:
   - NYSE «Holidays and Trading Hours» (gilt auch für NYSE Arca);
   - SIX «Trading Calendar»;
   - London Stock Exchange «Business days»;
   - Deutsche Börse «Trading calendar Xetra».
2. **Abweichungen finden.** Jede Abweichung zu den Regeln in `trading_calendar.py` festhalten. Dazu gehören:
   - ausserordentliche Schliesstage, z. B. Staatstrauer, Jubiläen, Sturm;
   - verschobene Bank Holidays;
   - einzelne Xetra-Feiertage.

   Die Abweichungen werden als Regel bzw. Ausnahmeliste nachgetragen.
3. **Gegen Referenz prüfen.** Die Schliesstage des Folgejahres gegen eine unabhängige Referenz prüfen. Bisher wurde exchange_calendars verwendet, nur in der Prüfung und nicht als Produktabhängigkeit. Die Referenzdatei `ares-backend/tests/fixtures/trading_calendar_reference_2000_2030.json` bei Bedarf nachführen.
4. **Grenze und Version anheben.** `CALENDAR_CONFIRMED_THROUGH_YEAR` um 1 erhöhen und `TRADING_CALENDAR_VERSION` auf das Prüfdatum setzen.
5. **Tests laufen lassen.** `tests/test_cdx02_trading_calendar_year_end.py` laufen lassen und den Prüfbeleg ablegen: Quelle, Abrufdatum, Abweichungen. Danach mit dem nächsten Release ausliefern.

Gespeicherte Backtests behalten ihre Entscheidung mit der Kalenderversion (`period_dates.year_coverage`). Eine spätere Bestätigung ändert sie nicht.

## Eigene Fonds: Handelsplatz oder Bewertungskalender (H-341)

Beim Import einer eigenen Kursreihe (D1-6) wird ihr Kalender in der Quellenangabe erklärt, `<Quelle>@<Kalender>` (Funktion `source_with_trading_venue`):

- ein Handelsplatz, z. B. `nav:CH0012345678@XSWX`, wenn der Fonds an der Börse gehandelt wird und seine Kurse den Börsentagen folgen;
- ein Bewertungskalender laut Fondsvertrag, wenn der NAV nicht den Börsentagen folgt:
  - `NAV-CAL:CALENDAR_DAYS`: Bewertung an jedem Kalendertag;
  - `NAV-CAL:<MIC>+DEC31`: Bewertung an den Handelstagen des Platzes und zusätzlich per 31.12., auch an einem Wochenende (häufig bei CH-Fonds).

In beiden Bewertungskalendern ist der 31.12. der letzte Bewertungstag.

**Fundstelle und Gültig-ab sind Pflicht (H-345 N6).** Ein Bewertungskalender wird nur mit zwei Angaben geschrieben:
- der Fundstelle, d. h. Fondsvertrag oder Prospekt mit Paragraph;
- dem Datum, ab dem er gilt, denn Fondsverträge ändern den Bewertungskalender.

Aufruf: `source_with_trading_venue("nav:CH…", "NAV-CAL:XSWX+DEC31", reference="Fondsvertrag § 18 Ziff. 2", valid_from=date(2019, 1, 1))`. Gespeichert wird `nav:CH…@NAV-CAL:XSWX+DEC31;fundstelle=…;ab=2019-01-01`, gelesen von `series_calendar`.

Ein Jahr zählt für die Reihe erst, wenn der Kalender schon am Basistag galt. Davor gilt: «Bewertungskalender eines Fonds gilt für dieses Jahr noch nicht». Für die API und die CSV von D1-6 ist ein eigenes, aufgezähltes Feld vorgesehen, das mit `is_known_calendar` geprüft wird (D1-6-Spezifikation).

**Ein Auflöser für Schreiben und Lesen (H-345 N4).** Automatisch abgerufene Reihen (`backfill:…`, `daily:…`) haben ihren Kalender nur aus dem Katalog. Eine Angabe dazu muss ihm genau entsprechen:
- Ohne Katalogeintrag, im Widerspruch dazu (z. B. `backfill:^SSMI@XNYS`) oder als Bewertungskalender ist sie nicht belegt.
- `source_with_trading_venue` schreibt sie nicht, sondern lehnt sie ab.

Ebenso abgelehnt bzw. nicht belegt sind:
- ein unbekannter Kalender;
- eine leere Quelle;
- ein zweites «@»;
- fehlende, doppelte oder unbekannte Felder.

## Kurse an Schliesstagen (H-341)

Anbieter führen manche Reihen auch an Tagen, an denen der Platz geschlossen ist, mit dem Vortageskurs (z. B. den SMI am 24. und 31.12.). Im Tagesmodus werden solche Tage entfernt, wenn sich keine Reihe gegenüber dem Vortag bewegt, und in `period_dates.non_session_dates_ignored` vermerkt. Bewegt sich eine Reihe an einem Schliesstag, bleibt der Tag, und das Jahr wird ein Teiljahr.
