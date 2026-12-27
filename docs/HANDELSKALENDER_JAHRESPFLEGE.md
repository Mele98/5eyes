# Handelskalender: Jahrespflege

Der Tagesbacktest zählt ein Kalenderjahr nur dann als voll, wenn zwei Tage im Handelskalender des Handelsplatzes jeder Kursreihe belegt sind: der letzte Handelstag des Vorjahres als Basis und der letzte Handelstag des Jahres als Ende. Die Regeln stehen in `ares-backend/services/trading_calendar.py`.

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

In beiden Bewertungskalendern ist der 31.12. der letzte Bewertungstag. Ein unbekannter Kalender, eine leere Quelle oder ein zweites «@» wird abgelehnt (Import) bzw. gilt als nicht belegt (Backtest). Widerspricht ein erklärter Platz dem hinterlegten Platz des Symbols, ist der Kalender nicht belegt. Die Fundstelle (Fondsvertrag, Prospekt) hält der Import fest.

## Kurse an Schliesstagen (H-341)

Anbieter führen manche Reihen auch an Tagen, an denen der Platz geschlossen ist, mit dem Vortageskurs (z. B. den SMI am 24. und 31.12.). Im Tagesmodus werden solche Tage entfernt, wenn sich keine Reihe gegenüber dem Vortag bewegt, und in `period_dates.non_session_dates_ignored` vermerkt. Bewegt sich eine Reihe an einem Schliesstag, bleibt der Tag, und das Jahr wird ein Teiljahr.
