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

## Jahresmodus (D1-12): Folgen der Kalenderbindung

Der Jahres-Backfill (`annual_returns_backfill`, `sub_asset_backfill`) speichert eine Jahresrendite nur, wenn zwei Kurse belegt sind: der Basiskurs genau am letzten Handelstag des Vorjahres und der Endkurs genau am letzten Handelstag des Jahres. Massgebend ist der Handelsplatz der Reihe. Dieser ist festgehalten in `ProviderSymbol.trading_venue` bzw. in `PROXY_TRADING_VENUES`.

Mit jeder Zeile werden der Handelsplatz und die Kalenderversion gespeichert (`trading_venue`, `calendar_version`). Fehlt der Platz oder liegt ein Jahr ausserhalb des bestätigten Kalenders, wird nichts geschrieben. Der Grund wird typisiert gemeldet (`RETURN_TRADING_CALENDAR_MISSING`).

Bereits gespeicherte Werte bleiben unverändert, bis sie neu geladen werden.

Auswahl: Reihen mit hinterlegtem Handelsplatz gehen in der Anbieterfolge vor (`_provider_available_for_year`). Eine Reihe ohne Platz wird nur noch gewählt, wenn es keine belegbare gibt, und dann gesperrt. Beispiel Gold: GLD wird vor GC=F gewählt.

Folgen der Regel, nur aus dem Katalog bestimmt (keine Datenbank gelesen):

- **Erstes schreibbares Jahr ist 2001.** Der Kalender beginnt 2000, und für 2000 wird der Basiskurs vom 31.12.1999 gebraucht. Betroffen sind:
  - SMI, S&P 500 und Russell 2000 vor 2001;
  - SXI Real Estate (Bloomberg) vor 2001.
- **Ganz weg fallen** (kein Handelsplatz, keine belegbare Alternative):
  - **Europa-Aktien (STOXX 600, alle Anbieter):** Der Indexkalender ist nicht hinterlegt.
  - **Krypto (BTC-USD, XBT Curncy):** Gehandelt wird täglich, ein Kalender fehlt.
  - **CHF-Geldmarkt (SARON, 1M-Satz):** Das sind Zinssätze ohne Kalender.
- **Gekürzt** (Jahre vor der ersten Reihe mit Handelsplatz fallen weg):
  - **Gold:** erst ab 2005 (GLD ab Ende 2004). Davor stehen GC=F, XAU/USD und XAU Curncy, alle ohne Kalender.
  - **US-Geldmarkt:** erst ab 2008 (BIL ab 2007). Davor stehen ^IRX und USGG3M, Zinssätze ohne Kalender des US-Anleihenmarkts.
  - **Nur mit Bloomberg** (Indizes mit eigenem Indexkalender, ersetzt durch die ETF-Reihe ab deren Start):
    - MSCI EM ab 2004 (EEM) und MSCI World ab 2013 (URTH);
    - US HY und EM-Anleihen ab 2008;
    - FTSE Nareit ab 2005 (VNQ);
    - LPX 50 ab 2007.

Alle anderen Sub-Anlageklassen sind unverändert schreibbar. Bereits gespeicherte Werte bleiben unverändert, bis sie neu geladen werden.

Weggefallene Jahre lassen sich nur auf zwei Wegen wiederherstellen:
- den Kalender des Platzes in `services/trading_calendar.py` hinterlegen und gegen eine Referenz prüfen;
- den Beginn des Kalenders vor 2000 verlegen und ebenso prüfen.

Geraten wird nie.
