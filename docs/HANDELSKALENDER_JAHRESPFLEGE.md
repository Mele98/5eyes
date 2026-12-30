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

## Jahresmodus (D1-12, H-341): Folgen der Kalenderbindung

Der Jahres-Backfill (`annual_returns_backfill`, `sub_asset_backfill`) speichert eine Jahresrendite nur aus zwei Kursen: dem Kurs **am** letzten Handelstag des Vorjahres und dem Kurs **am** letzten Handelstag des Jahres, per Datum nachgeschlagen (`year_end_points`). Massgebend ist der Handelsplatz der Reihe (`ProviderSymbol.trading_venue` bzw. `PROXY_TRADING_VENUES`). Mit jeder Zeile werden Platz und Kalenderversion gespeichert (`trading_venue`, `calendar_version`).

- **Kurse an Schliesstagen.** Führt die Quelle an einem Schliesstag den Kurs des letzten Handelstags davor (z. B. SMI am 24. und 31.12., Volumen 0), wird die Bar ignoriert und im Ergebnis unter `non_session_bars_ignored` vermerkt. Weicht ihr Kurs ab, widerspricht die Quelle dem Kalender: `RETURN_NON_SESSION_BAR_CONFLICT`, nichts gespeichert.
- **Kalender ist Voraussetzung, keine Rangfolge.** Die Anbieterfolge ist unverändert: Gesamtrendite vor Kursindex, früherer Datenbeginn zuerst. Hat die gewählte Reihe keinen belegten Kalender, wird für sie nichts geschrieben (`RETURN_TRADING_CALENDAR_MISSING`). Es wird nie still auf eine andere Reihe gewechselt.
- **Nie eine Reihe anderer Währung oder Absicherung.** `series_matches_sub_asset` prüft jede Katalogzeile gegen ihre Anlageklasse. Abweichende Reihen werden mit `RETURN_SERIES_CURRENCY_MISMATCH` gemeldet und nie gerechnet: AGGG.L (USD, Kurse ab 2017) für «Obligationen Welt IG CHF gehedgt», LPX 50 TR (EUR) für «Private Equity USD».
- **Alte Zeilen ohne Nachweis.** Automatisch abgerufene Jahreszeilen (Quelle `backfill:`) ohne `calendar_version` stammen aus der Zeit vor D1-12 und sind nicht belegt. Ein Backtest, der sie braucht, wird gesperrt (`BACKTEST_YEAR_END_UNPROVEN`, Reihen und Jahre genannt). Die Administration nennt sie im Statushinweis unter «Tageskurse» (wie den Kalenderhinweis), und `GET /admin/system/annual-returns` trägt je Zeile `year_end_unproven`. Manuell erfasste Zeilen sind nicht betroffen.

### Runbook: Deploy von D1-12 (H-345 N1)

Nach dem Deploy sind alle Jahres-Backtests gesperrt, die eine alte automatische Zeile brauchen (`BACKTEST_YEAR_END_UNPROVEN`), bis neu geladen ist. Reihenfolge:

1. Deploy, Migration auf einen Kopf (`alembic heads`).
2. Administration → Tageskurse: der Statushinweis «Marktdaten: Jahresrenditen ohne Nachweis …» nennt Reihen und Jahre (Kundenbezeichnungen).
3. Administration → Jahresrenditen → «Aus Marktdaten füllen», **ohne** «nur Lücken» (= «überschreiben»). Derselbe Lauf füllt die Hauptreihen **und** die Sub-Anlageklassen (bisher hatte der Sub-Asset-Backfill keinen Aufrufer im Produkt).
4. Was «überschreiben» bewirkt:
   - Jahre, die nach der Regel «Kurs am letzten Handelstag» belegbar sind, werden neu geschrieben und tragen Platz und Kalenderversion.
   - Jahre, die nicht mehr belegbar sind (`RETURN_TRADING_CALENDAR_MISSING`, `RETURN_YEAR_END_BAR_MISSING` bei erfolgreichem Abruf, `RETURN_NON_SESSION_BAR_CONFLICT`, Reihe in falscher Währung, kein Katalogeintrag für das Jahr), und zwar nur, wenn **keine** Katalogzeile gleich welchen Anbieters das Jahr belegen könnte (H-349 P3-3: Daten ab dem Vorjahr und belegter letzter Handelstag; ein nicht konfigurierter Anbieter zählt mit, ein echter Abruf ohne Kurs widerlegt nur seine eigene Zeile): die alte Zeile wird vollständig mit Grund in `asset_class_annual_return_quarantine` verschoben (`reason_code = RETURN_LEGACY_ROW_RETIRED`, `row_json.retired_because`) und zählt nicht mehr. Das Jahr fehlt danach; Backtests über dieses Jahr melden die fehlende Rendite.
   - Vorübergehende Abruffehler (Anbieter nicht erreichbar) nehmen nie eine Zeile ausser Gebrauch. Ohne «überschreiben» wird nie etwas verschoben.
   - Manuell erfasste Zeilen bleiben unberührt.
5. Die Meldung nennt «Sub-Anlageklassen: n Werte geschrieben» und die verschobenen Reihen und Jahre; die Prüfspur (Audit) hält `sub_asset_rows_written` und `legacy_rows_retired` fest.
6. Kontrolle: der Statushinweis «Marktdaten: …» ist weg; Backtests rechnen wieder bzw. melden die fehlenden Jahre.

### Kalenderbeginn

- **NYSE und LSE ab 1985.**
  - Jeder Sondertag hat in `trading_calendar.SPECIAL_DAY_SOURCES` eine Fundstelle (H-345 N10), ehrlich gekennzeichnet: **primär** (LSE: London/Belfast Gazette mit Notice-Nummer; NYSE: nur 9.1.2025, ICE-Pressemitteilung), **sekundär** (NYSE 1985, 2001, 2004, 2007, 2012, 2018: Presse bzw. SIFMA, weil die historische NYSE-Schliessungsliste nicht mehr abrufbar ist; Xetra: Eurex-Rundschreiben der Gruppe), **Beleg offen** (NYSE 27.4.1994 Nixon, MLK-Regel ab 1998, Xetra Pfingstmontag 2007/2019–2021, 3.10. 2014/2018/2019): dort ist die einzige Gegenprobe der Tagesvergleich der zwei Referenzbibliotheken. Ein Test verlangt für jeden Sondertag einen Eintrag. Der 3.10.2015 war ein Samstag und ist kein Sondertag (H-349 P3-5).
  - **«Beleg offen» gilt im Code nicht als bestätigter Schliesstag** (H-349): `is_trading_day` liefert dort «nicht belegt», und hängt der letzte Handelstag eines Jahres an einem solchen Tag (zwischen ihm und dem 31.12.), ist das Jahr gesperrt: im Jahresmodus `RETURN_TRADING_CALENDAR_MISSING` mit Datum der unbelegten Schliessung, im Tagesmodus Teiljahr mit Grund «Börsenschliessung vor dem Jahresende nicht belegt». Heute liegt kein solcher Tag am Jahresende (Test); wird ein Beleg gefunden, Eintrag in `SPECIAL_DAY_SOURCES` als primär/sekundär nachtragen.
  - Links zu den Fundstellen (abgerufen 28.12.2026; im Code ohne Host-Literale wegen des Egress-Manifests):
    - London/Belfast Gazette: `https://www.thegazette.co.uk/notice/<Notice>` mit L-55541-3 (1999), L-56043-1001 (2002), L-59637-1268656 (2011), L-59806-1377705 (2012), 3326938 (2020), 3673202 (Juni 2022), 4158896 (19.9.2022), 4203714 (2023).
    - Fox Business: https://www.foxbusiness.com/markets/nyse-closings-are-rare-a-historic-look-back
    - NBC News: https://www.nbcnews.com/id/wbna5157726 (Reagan), https://www.nbcnews.com/id/wbna16384589 (Ford)
    - Fortune: https://fortune.com/2018/12/01/nyse-closed-wednesday-bush/
    - SIFMA: https://www.sifma.org/wp-content/uploads/2017/08/Misc-US-Historical-Holiday-Market-Recommendations-SIFMA.pdf
    - ICE/NYSE-Pressemitteilung 30.12.2024: ir.theice.com
    - FINRA Notice to Members 97-94 und 99-08: https://www.finra.org/rules-guidance/notices
    - Eurex-Rundschreiben (Gruppe Deutsche Börse, Handelskalender), Übersicht https://www.eurex.com/ex-de/ressourcen/rundschreiben/ (abgerufen 28.12.2026):
      - 164/2014 (Pfingstmontag 25.5.2015): https://www.eurex.com/ex-de/ressourcen/rundschreiben/Handelskalender-Feiertagsregelung-f-r-den-25.-Mai-2015-Pfingstmontag-Anpassung-f-r-den-3.-Oktober-2014-Tag-der-Deutschen-Einheit--185976
      - 004/2016 (16.5. und 3.10.2016): https://www.eurex.com/resource/blob/183502/731c21cb61b555f81eb8a97897cbb847/data/er16004d.pdf
      - 128/2016 (5.6., 3.10. und 31.10.2017): https://www.eurex.com/resource/blob/206348/1ffa620e00b3d18c47fc815efa1bb931/data/er16128d.pdf
      - 148/2017 (Pfingstmontag 21.5.2018): https://www.eurex.com/resource/blob/217576/6f083f53dda95981c68292faa4181ca1/data/er17148d.pdf
      - Die Rundschreiben regeln den Handel an Eurex; für Xetra gelten sie als Beleg der Gruppe (sekundär).
  - 1985 bis 1999 sind Tag für Tag gegen exchange_calendars und pandas_market_calendars geprüft.
  - Die letzten Handelstage 1985 bis 2026 stehen als Referenztabelle im Test.
- **SIX ab 1998** (H-345 N2). Für 1996 und 1997 fand sich kein Primärbeleg der SIX-Feiertage (die Referenzbibliotheken sind keine Primärquelle). Erste SIX-Jahresrendite ist deshalb 1999 (Basis L(1998) = 30.12.1998). Echte SMI-Schlusskurse 31.12.1996 = 3942.2 und 31.12.1997 = 6265.5 liegen im Test: 1997 und 1998 werden mit `RETURN_TRADING_CALENDAR_MISSING` gesperrt, nie aus diesen Kursen gerechnet.
- **Xetra ab 2000** wie bisher.

### Folgen (Katalog, Anbieter yfinance und stooq = Standard)

| Sub-Anlageklasse | schreibbar | gesperrt (Grund) |
|---|---|---|
| Aktien CH Large (SMI) | 1999–2025 | 1989–1998 (SIX-Kalender vor 1998 nicht belegt) |
| Aktien US Large | 1986–1987 (Kursindex), 1989–2025 (Gesamtrendite) | 1988 Anbieterwechsel |
| Aktien US Small | 1988–1999 (Russell 2000), 2001–2025 (IWM) | 2000 Anbieterwechsel |
| Aktien EU Large (STOXX 600) | – | alle Jahre (Indexkalender nicht hinterlegt) |
| Aktien EM, Aktien Welt | ab 2004 (EEM) bzw. 2013 (URTH), «(ETF, nach Fondskosten)» | bis 2003 bzw. 2012 (keine Reihe: EEM-Kurse ab 2003, URTH ab 2012) |
| Obligationen Welt IG CHF gehedgt | – | alle (AGGG.L: Absicherung nicht belegt, zählt als abweichend; Bloomberg-Index ohne Kalender) |
| Gold | 2005–2025 (GLD, «Gold (ETF, nach Fondskosten)») | 1986–2004 (GC=F ohne Kalender) |
| Krypto, CHF-Geldmarkt | – | alle (kein Kalender) |
| US-Geldmarkt | ab 2008 (BIL) | 1986–2006 (^IRX, Zinssatz ohne Kalender) |

**Gold: Methodikentscheid (H-345).** stooq `xauusd` und Bloomberg `XAU Curncy` sind aus der Folge entfernt: für beide ist der Schlusszeitpunkt nicht belegt (Spot ohne Börsenschluss). Mit den Gratisquellen wird Gold aus GLD gerechnet und überall als «Gold (ETF, nach Fondskosten)» bezeichnet; die Rendite liegt um die Fondskosten unter dem Goldpreis. Davor steht GC=F, das als Future keine Gesamtrendite ist (H-328 P2-8) und keinen Kalender hat. LBMA PM mit IBA-Kalender ist Folgepaket **D1-12c** (zuerst Lizenz, dann Owner-Liste), nicht gebaut.

**Gold GC=F → GLD.** Echte Kurse am letzten NYSE-Handelstag, 2006–2025 (20 Jahre):
- Die Jahresrendite weicht in jedem Jahr ab, im Mittel −50 bp, höchstens 101 bp (2019).
- Beispiel 2008: GC=F +5.83 %, GLD +4.92 % (−91 bp).
- GLD enthält die Fondskosten. Der Future enthält Roll- und Zinseffekte.

Je Jahr (Yahoo, bereinigter Schlusskurs am letzten NYSE-Handelstag, abgerufen 28.12.2026):

| Jahr | GC=F (bp) | GLD (bp) | Abweichung (bp) |
|---|---:|---:|---:|
| 2006 | 2284 | 2255 | -29 |
| 2007 | 3144 | 3045 | -98 |
| 2008 | 583 | 492 | -91 |
| 2009 | 2395 | 2403 | 8 |
| 2010 | 2976 | 2927 | -49 |
| 2011 | 1018 | 957 | -62 |
| 2012 | 696 | 660 | -36 |
| 2013 | -2824 | -2833 | -9 |
| 2014 | -150 | -219 | -69 |
| 2015 | -1044 | -1067 | -23 |
| 2016 | 846 | 803 | -43 |
| 2017 | 1359 | 1281 | -78 |
| 2018 | -214 | -194 | 20 |
| 2019 | 1887 | 1786 | -101 |
| 2020 | 2472 | 2481 | 10 |
| 2021 | -351 | -415 | -64 |
| 2022 | -13 | -77 | -64 |
| 2023 | 1345 | 1269 | -76 |
| 2024 | 2747 | 2666 | -82 |
| 2025 | 6437 | 6368 | -70 |

**Mit Bloomberg (Folge je Reihe, H-349 P2-1):**

| Sub-Anlageklasse | Reihe und Bezeichnung | schreibbar | gesperrt (Grund) |
|---|---|---|---|
| Aktien EM | bis 2002 MXEF «(Index, Kursrendite)», ab 2003 EEM «(ETF, nach Fondskosten)» | ab 2004 (EEM) | bis 2002 (MXEF ohne Kalender, Kursindex), 2003 (Wechsel MXEF → EEM) |
| Aktien Welt | bis 2011 MXWO «(Index, Kursrendite)», ab 2012 URTH «(ETF, nach Fondskosten)» | ab 2013 (URTH) | bis 2011 (MXWO ohne Kalender, Kursindex), 2012 (Wechsel MXWO → URTH) |
| Aktien US Large | SPXT «(Index, Gesamtrendite)» (ohne Bloomberg ^SP500TR, ebenfalls Index), davor SPX «(Index, Kursrendite)» | 1986–1987 (Kursindex), ab 1989 | 1988 Anbieterwechsel |
| Aktien CH Large | SMIC «(Index, Gesamtrendite)» statt ^SSMI «(Index, Kursrendite)» | ab 2000 | bis 1999 (SIX-Kalender bzw. Wechsel) |
| Obligationen CH | SBR14T «(Index, Gesamtrendite)» statt CSBGC.SW «(ETF, nach Fondskosten)» | ab 2008 | 2007 |

Jede Katalogzeile trägt ihre Instrumentart (`instrument_kind`: ETF, Index, Terminkontrakt, Kassakurs, Zinssatz; ohne Angabe ist die Zeile ein Fehler). Daraus folgen Bezeichnung und Kostenbasis je Reihe in App, PDF und Reporting: «nach Fondskosten» nur, wenn alle gezeigten Reihen ETF sind; mit einer Indexreihe (z. B. SPXT) heisst der Benchmark «vor Gebühren», und der Kostensatz nennt den gemischten Stand.

**MSCI EM und MSCI World** (MXEF, MXWO) sind Kursindizes (`is_total_return=False`), nicht Gesamtrendite (H-345 N9). Folge mit Bloomberg: nach der Regel «Gesamtrendite vor Kursindex» gehen die ETF vor, sobald es sie gibt: Aktien EM aus EEM (Jahresrenditen ab 2004), Aktien Welt aus URTH (ab 2013). Davor bleibt der MSCI-Kursindex die Wahl und sperrt (kein Kalender). Bisher war mit Bloomberg der (falsch als Gesamtrendite geführte) MSCI-Index die Wahl und sperrte alle Jahre. Das ist eine Methodikänderung und wird hier offen ausgewiesen.

**Mit Bloomberg** (Indizes vor den ETF in der Folge) sind folgende Reihen ganz gesperrt, solange ihr Indexkalender nicht belegt ist:
- MSCI EM bis 2003, MSCI World bis 2012 (siehe oben);
- Bloomberg Global Aggregate CHF hedged;
- US HY, EM-Anleihen;
- FTSE Nareit;
- XBT. (SF0001M ist seit d1chf2 nicht mehr im Katalog: CHF-Geldmarkt = SARON der SNB für alle Firmen.)

**Private Equity mit Bloomberg** (H-345 N8): LPX 50 TR (EUR) passt nicht zu «Private Equity USD» und wird nie gerechnet; die Reihe wechselt deshalb auf PSP (USD, Kurse ab 2006, Jahresrenditen ab 2007), 1999–2006 gesperrt (bisher aus LPX 50 TR in EUR). Das ist eine Methodikänderung gegenüber dem bisherigen Stand und wird hier offen ausgewiesen.

**Jede Katalogzeile trägt ihre Währung** (H-345 N9). Eine Zeile ohne Währung oder mit nicht belegter Absicherung passt zu keiner Anlageklasse (Test über alle 47 Zeilen).

Bisher sprang der Backfill dort auf den ETF. Diese Methodikänderung wird nicht still ersetzt.

**Echte Daten** (Prüferabzug, nur yfinance, 1999–2025):
- SMI: 27 Jahre, auch 2008–2010.
- Gold: 2005–2025.
- SPI Extra und SBI ohne Kurse in der Quelle.

### Folgepaket D1-12b (nicht gebaut)

Zinssatzreihen (SARON, 1M-Satz, T-Bill-Diskont) haben einen eigenen Fixing-Kalender. Für sie fehlen eine eigene Fixing-Regel (Fixing-Tag, Publikationszeit) und die Zinsabgrenzung nach Marktkonvention. Bis dahin werden sie gesperrt.

Weggefallene Jahre lassen sich nur wiederherstellen, indem man den Kalender des Platzes bzw. Index in `services/trading_calendar.py` hinterlegt und gegen eine Referenz prüft. Geraten wird nie.

## Referenzwerte Schweizer Anleihen (d1chf2, H-354): Jahrespflege

Die Jahresrenditen der Schweizer Anleihen (Investment Grade, Gesamtrendite) stammen aus den veröffentlichten Jahreskennzahlen des Indexanbieters. Sie stehen im versionierten Referenzpaket `ares-backend/config/reference_returns_sbi_aaa_bbb_tr.json`, nicht im Code.

Massgebend ist die veröffentlichte Jahresrendite (eine Nachkommastelle, ±5 bp). Der veröffentlichte Indexstand hat ebenfalls eine Nachkommastelle und ist damit gröber (etwa ±4 bp je Stand). Er dient nur der Konsistenzprüfung.

**Jährlich (nach der Veröffentlichung Anfang Januar):**

1. Das neue Jahr mit Wert, Stand, Fundstelle (Titel, Datum, Stelle), Wortlaut und Abrufdatum eintragen. `version` erhöhen.
2. Den Hash-Pin in `tests/test_d1chf2_reference_package.py` nachführen. Die Review im Pull Request ist die zweite Prüfung (vier Augen).
3. Nach dem Deploy übernimmt der Start den neuen Wert; ein Backfill ist nicht nötig.

**Fundstellen (Abruf 29.12.2026):**

| Jahr | Fundstelle |
|---|---|
| 2014 | https://www.six-group.com/dam/download/media/press-releases/2015/0105-e-keyfigures-2014.pdf |
| 2015 | https://www.six-group.com/dam/download/media/press-releases/2016/0104-e-keyfigures-2015.pdf |
| 2016 | https://www.six-group.com/dam/download/media/press-releases/2017/0103-e-keyfigures-2016.pdf |
| 2017 | https://www.six-group.com/en/newsroom/archive/2018/20180103-keyfigures-ssx-2017.html |
| 2018 | https://www.six-group.com/en/newsroom/media-releases/2019/20190103-keyfigures-2018.html |
| 2019 | https://www.six-group.com/en/newsroom/media-releases/2020/20200103-keyfigures-2019.html |
| 2020 | https://www.six-group.com/en/newsroom/media-releases/2021/20210104-keyfigures-exchange-2020.html |
| 2021 | https://www.six-group.com/en/newsroom/media-releases/2022/20220103-keyfigures-six-swiss-exchange-2021.html |
| 2022 | https://www.six-group.com/en/newsroom/media-releases/2023/20230103-keyfigures-six-swiss-exchange-2022.html |
| 2023 | https://www.six-group.com/en/newsroom/media-releases/2024/20240103-keyfigures-exchange-december-2023.html |
| 2024 | https://www.six-group.com/en/newsroom/media-releases/2025/20250103-keyfigures-exchange-december-2024.html |
| 2025 | https://www.six-group.com/dam/download/media/exchanges-figures/2512-six-exchanges-figures.pdf (Monatsstatistik Dezember 2025, Seite 2) |

Die Monatsstatistik bezeichnet nur die Zahlen der Handelssegmente als vorläufig. Für die Indizes nennt die Jahresspalte die Veränderung seit Jahresbeginn. Vor 2014 ist kein Jahreswert des Gesamtrendite-Index frei belegt. Mit einem lizenzierten Anbieter deckt dessen Indexreihe die Jahre ab 2007.

Die Lizenzfrage (Speicherung und Kundenanzeige der Jahreswerte) steht auf der Owner-Liste (H-354 P2-F).

## Modellreihe Obligationen Schweiz im Stress (d1chf3, H-354 B-1)

Für Stressphasen ohne veröffentlichte Jahresrendite des Index rechnet Ares eine kalibrierte Modellreihe. Das betrifft die Finanzkrise 2008/09 und Covid bis zum Tiefpunkt am 23.3.2020. Das Paket liegt in `ares-backend/config/stress_model_bonds_chf.json`, der Hash-Pin steht im Produkt (`services/market_data/stress_bond_model.py`, geprüft beim Laden) und im Test.

- **Quelle:** SNB-Datenportal, Würfel `rendoblid`, Renditen von CHF-Obligationen nach Schuldnerkategorie, täglich. Verwendet werden die acht Kategorien Eidgenossenschaft, Kantone, Pfandbriefinstitute, Geschäftsbanken, Industrie/Kraftwerke/Handel sowie ausländische Schuldner AAA, AA und A, gleich gewichtet. Abruf: https://data.snb.ch/api/cube/rendoblid/data/json/en
- **Formel:** Je Schritt gilt `r = y0·Δt − D·Δy + ½·C·Δy²` mit D = 7 (modifizierte Duration wie der Index), C = 56 und Δt = Tage/365. Die Stützstellen sind Fensterbeginn, jedes Monatsende und Fensterende, die Schritte werden verkettet. Gespeichert ist je Stützstelle und Kategorie das beobachtete Datum und der publizierte Wert.
- **Kalibrierung:** Für 2014–2024 wird die Modellreihe gegen die veröffentlichte Jahresrendite des Index gerechnet. Die Schwellen sind höchstens 200 bp je Jahr und höchstens 50 bp im Mittel. Wird eine Schwelle verfehlt, rechnet Ares nicht mit der Modellreihe; die Szenarien bleiben «nicht berechnet».
  - Stand 30.12.2026: grösste Abweichung +181 bp (2014), Mittel +0.1 bp.
  - Nur mit Bundesrenditen, also ohne Kreditaufschläge, würde die Reihe die Schwelle verfehlen: −246 bp im Jahr 2019, −72 bp im Mittel.
- **Covid:** Phase 1 ist modelliert. Phase 2 ist der Rest bis zur veröffentlichten Jahresrendite 2020, wie im Katalog.
- **Nicht berechnet:** 2000–2002, weil die Kategorienrenditen erst ab 29.12.2000 vorliegen, und 1973/74, weil die SNB-Tagesreihen erst 1988 beginnen.
- **Pflege:**
  1. Würfel neu abrufen.
  2. `python scripts/build_stress_model_bonds_chf.py rendoblid.json <Abrufdatum>` ausführen.
  3. Hash-Pin in Produkt und Test nachführen.
  4. Kalibrierungstabelle im Pull Request zeigen.

### Immobilien im Stress (H-354 B-2): Recherche

Für die Stresszeiträume (2000–2002, 2008/09, Covid bis zum 23.3.2020, 1973/74) wurde keine öffentlich abrufbare, belegte CH-Immobilienreihe gefunden.

| Quelle | Ergebnis (30.12.2026) |
|---|---|
| SIX, Real-Estate-Indizes | Historie nur über das Index Data Center (Lizenz). Die alten CSV-Pfade leiten auf die Startseite um. |
| SIX-Kennzahlen 2014–2025 | Keine Real-Estate-Indexwerte. |
| Yahoo `SWIIT.SW` | Nur der aktuelle Kurs, keine Historie. |
| Curvo | Nur Sekundärwerte in EUR. |
| SRECHA.SW | Belegt erst ab 2015. |

Covid bräuchte ohnehin einen Tageswert am 23.3.2020. Der Stress verwendet für Immobilien deshalb weiter die Ersatzreihe «Immobilienaktien USA (REIT)», beschriftet als Ersatzreihe und in CHF umgerechnet.
