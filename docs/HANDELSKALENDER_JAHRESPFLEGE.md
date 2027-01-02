# Handelskalender: Jahrespflege

Der Tagesbacktest zählt ein Kalenderjahr nur dann als voll, wenn für jede Kursreihe zwei Tage in ihrem eigenen Kalender belegt sind: der letzte Handelstag des Vorjahres als Basis und der letzte Handelstag des Jahres als Ende. Die Regeln stehen in `ares-backend/services/trading_calendar.py`.

**Bewertung je Reihe (H-345 N6).** Jede Reihe wird an ihrem eigenen letzten Handelstag bewertet, wie es bei der Performancemessung für den letzten Bewertungskurs je Instrument am Periodenende üblich ist. Schliessen die Kalender das Jahr an verschiedenen Tagen, ist der Jahresschluss des Backtests der späteste dieser Tage. Beispiel: SIX schliesst am 30.12., ein Fonds bewertet per 31.12. Eine Reihe mit früherem letztem Handelstag trägt dort ihren Kurs von diesem Tag.
- Hat eine Reihe an ihrem letzten Handelstag keinen Kurs, ist das Jahr ein Teiljahr; nichts wird geraten.
- Ebenso ist das Jahr ein Teiljahr, wenn eine Reihe danach noch einen abweichenden Kurs hat («Kurs einer Kursreihe nach ihrem letzten Handelstag weicht ab»).
- Der Bewertungstag je Reihe steht in `period_dates.year_coverage.years[].series_year_end`.

Bestätigt ist der Kalender je Platz bis `CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE` (H-359); `CALENDAR_CONFIRMED_THROUGH_YEAR` ist das letzte Jahr, das an allen Plätzen bestätigt ist. Für ein späteres Jahr eines Platzes gibt es keinen belegten Handelstag (`is_trading_day` und `last_trading_day` liefern «nicht belegt»). Backtests weisen dieses Jahr deshalb als Teiljahr aus («Handelskalender für dieses Jahr noch nicht bestätigt»), und die Kennzahlen sind gesperrt, wenn dadurch die Mindestdauer fehlt. Neue Tageskurse an solchen Tagen haben keinen Beobachtungsstatus, der NAV-Import sperrt mit `NAV_CALENDAR_UNPROVEN`.

Ab dem **1.10.** des letzten bestätigten Jahres eines Platzes (`CALENDAR_MAINTENANCE_LEAD`) zeigt die Administration unter «Tageskurse» einen Hinweis mit Platz, Jahr und Frist. Er bleibt, bis die Bestätigung ausgeliefert ist. Grundlage ist `calendar_maintenance_status`. Der wöchentliche Wartungslauf `.github/workflows/calendar_maintenance.yml` (montags von September bis Januar, `scripts/calendar_maintenance_check.py`) ruft `calendar_maintenance_status(calendar_today())` auf und eröffnet bei Fälligkeit ein Issue «Handelskalender-Jahrespflege fällig» mit demselben Hinweis, ohne Personendaten (A1208b-04). Ein offenes Issue mit genau diesem Titel verhindert ein zweites (`--open-issues-json`, A1208c-03). Kein Test liest die Systemzeit: das Skript ist der einzige Wächter, seine Datumslogik ist mit eingefrorener Uhr getestet (`tests/test_h388_a1208b_kalender.py`), damit kein Pull Request am Datum rot wird (Zeitbombe 01.01.2027, H-359 A1190-05; A1208c-01).

**Release-Schritt (A1208c-02):** `schedule` wirkt nur für Workflows auf dem Default-Branch (`main`). Der Wartungslauf muss deshalb **spätestens am 1.9.2027 auf `main`** ausgeliefert sein, sonst gibt es 2027 keine Erinnerung und es bleibt nur der Hinweis in der Administration. Nach der Auslieferung einmal von Hand starten (`workflow_dispatch`, Reiter «Actions») und den Lauf prüfen: «due=false» vor dem 1.10.

**Erneuter Abgleich (A1208b-03, alle Plätze).** Jedes bestätigte Jahr ab 2027 wird im vierten Quartal des Vorjahres (ab 1.10.) erneut gegen den veröffentlichten Jahreskalender abgeglichen; die Börsen behalten sich Änderungen vor. Der letzte Abgleich steht je Platz und Jahr in `CALENDAR_YEAR_CHECKED_ON`, ein Abgleich vor dem 1.10. des Vorjahres zählt nicht. Fällig ist er in `calendar_maintenance_status` (`recheck_years`), der Hinweis lautet «Handelskalender 2028 (…) erneut abgleichen». **Hat das Jahr begonnen (Kalendertag Europe/Zurich), ohne dass abgeglichen wurde, sind seine Tage an diesem Platz unbestimmt**, weder offen noch geschlossen (`is_trading_day`/`last_trading_day` → `None`): Backtests werten das Jahr als Teiljahr mit dem Grund `calendar_recheck_overdue`, neue Tageskurse erhalten keinen Beobachtungsstatus, der NAV-Import sperrt mit `NAV_CALENDAR_RECHECK_OVERDUE`. Nach dem Abgleich das Datum in `CALENDAR_YEAR_CHECKED_ON` und die Fundstelle in `CALENDAR_YEAR_SOURCES` nachführen.

## Stand der Jahrespflege (H-359, abgerufen 30.12.2026)

| Platz | bestätigt bis | 2027 (Schliesstage Mo–Fr) | 2028 (Schliesstage Mo–Fr) | Quelle |
|---|---|---|---|---|
| NYSE (XNYS) | 2028 | 10: 1.1., 18.1., 15.2., 26.3., 31.5., 18.6., 5.7., 6.9., 25.11., 24.12. | 9: 17.1., 21.2., 14.4., 29.5., 19.6., 4.7., 4.9., 23.11., 25.12. (Neujahr 2028 an einem Samstag: kein Ersatztag, 31.12.2027 ist Handelstag) | NYSE «Holidays & Trading Hours» (Tabelle 2027–2029) |
| SIX (XSWX) | **2027** | 7: 1.1., 26.3., 29.3., 6.5., 17.5., 24.12., 31.12. | **nicht veröffentlicht – bleibt unbestätigt** | SIX «Trading Calendar 2027» (Trading Guide S. 38) |
| LSE (XLON) | 2028 | 8: 1.1., 26.3., 29.3., 3.5., 31.5., 30.8., 27.12., 28.12. | 8: 3.1., 14.4., 17.4., 1.5., 29.5., 28.8., 25.12., 26.12. | LSE «Business days» (Tabelle 2026–2029) |
| Xetra (XETR) | 2028 | 5: 1.1., 26.3., 29.3., 24.12., 31.12. | 5: 14.4., 17.4., 1.5., 25.12., 26.12. | Deutsche Börse «Trading Calendar 2027»; Tabelle «Non-trading days» 2027–2033 |

Fundstellen (abgerufen 30.12.2026; SHA-256 der Abrufe gekürzt):
- NYSE: https://www.nyse.com/markets/hours-calendars («All NYSE markets observe U.S. holidays as listed below for 2027, 2028, and 2029»; HTML `c7f175cb…07d2`). Frühschluss 13:00: 26.11.2027, 3.7.2028, 24.11.2028 (Handelstage).
  - **Historische Extraktion, kein Quellenfehler (C-H357-06):** Die Textextraktion des Abrufs vom 30.12.2026 ergab für Independence Day 2028 «Tuesday, July 5» (und 2029 «Wednesday, July 5»); der 5.7.2028 wäre ein Mittwoch. Die Seite zeigt beim Gegenabruf (Codex H-357, 30.12.2026) «Tuesday, July 4» mit hochgestellter Fussnote 5; die «5» der Extraktion ist mit grosser Wahrscheinlichkeit diese Fussnotenmarke. Ein Originalbeleg des ersten Abrufs (Bild oder Rohtext) liegt nicht vor, deshalb wird der Quelle kein Fehler unterstellt. Belegt ist der **4.7.2028**: Wochentag der Tabelle, Frühschluss am Montag, 3.7.2028 (Fussnote 5, «the day before»), und NYSE Rule 7.2 («The Exchange will not be open for business on … Independence Day …»; an einem Dienstag keine Verschiebung), Federal Register Bd. 86 Nr. 190 S. 55068 vom 5.10.2021, SEC Release No. 34-93183, SR-NYSE-2021-56: https://www.govinfo.gov/content/pkg/FR-2021-10-05/html/2021-21742.htm. Test `test_nyse_independence_day_2028_is_july_4`.
- SIX: Übersicht https://www.six-group.com/en/products-services/the-swiss-stock-exchange/trading/trading-provisions/regulation.html (verlinkt nur «Trading Calendar 2026» und «Trading Calendar 2027»); 2027: https://www.six-group.com/dam/download/the-swiss-stock-exchange/trading/trading-provisions/regulation/trading-guides/trading-calendar-2027.pdf (PDF `cd2fdca6…8037`, Kalenderblatt «Market Holiday», dunkle Felder per Zeichnung ausgelesen und am Bild geprüft). Die gleiche Adresse für 2028 liefert HTTP 404 → SIX 2028 bleibt unbestätigt, nichts aus der Regel geraten. Halbtage führt die SIX nicht.
- LSE: https://www.londonstockexchange.com/equities-trading/business-days (HTML `f994c711…3883`). Halbtage («Markets closing process commences from 12:30 London time»): 24.12. und 31.12.2027, 22.12. und 29.12.2028 – Handelstage, letzter Handelstag 31.12.2027 bzw. 29.12.2028.
- Xetra: https://cashmarket.deutsche-boerse.com/cash-en/trading/trading-calendar-and-trading-hours (HTML `e8bb5f23…9bac`, Tabelle «Non-trading days … 2027–2033», Vorbehalt «Changes for future years are not excluded»); 2027: https://www.cashmarket.deutsche-boerse.com/resource/blob/5674438/db983db1c0f7a3819ff84f8460793062/data/deutsche-boerse-trading-calendar-2027.pdf (PDF `8fbec47b…f851`, «trading Mondays to Fridays in 2027, with the exception of January 1, March 26, March 29, December 24 and December 31»). Handel an Auffahrt, Pfingstmontag, Fronleichnam 2027 (6.5., 17.5., 27.5.) und am 30.12.2027 ggf. andere Zeiten – Handelstage. Den Vorbehalt deckt der erneute Abgleich im vierten Quartal 2027 gegen den «Trading Calendar 2028» ab (Regel oben, C-H357-06).
- Orakel: `ares-backend/tests/fixtures/trading_calendar_official_2027_2028.json` (von Hand aus den Quellen abgeschrieben), Tag für Tag gegen den Code; die Referenzbibliothek (Fixture 2000–2030) stimmt für alle Plätze und beide Jahre überein (Gegenprobe, keine Quelle).
- Halbtage: Das Modell führt nur Schliesstage. Ein verkürzter Handelstag ist ein Handelstag; der letzte Handelstag eines Jahres ändert sich dadurch nie.

## Checkliste (jährlich, ab 1.10., spätestens bis 31.12. des letzten bestätigten Jahres)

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
4. **Bestätigte Folgejahre erneut abgleichen.** Für jedes bestätigte Jahr, das am 1.1. beginnt, den veröffentlichten Jahreskalender erneut prüfen und das Prüfdatum in `CALENDAR_YEAR_CHECKED_ON` setzen (Regel oben).
5. **Grenze und Version anheben.** Je Platz `CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE` auf das letzte veröffentlichte Jahr setzen (nie ein Jahr ohne Veröffentlichung), `CALENDAR_YEAR_SOURCES` um die Fundstelle je Platz und Jahr ergänzen (ohne Link im Code), das Orakel `tests/fixtures/trading_calendar_official_2027_2028.json` nachführen und `TRADING_CALENDAR_VERSION` auf das Prüfdatum setzen.
6. **Tests laufen lassen.** `tests/test_h359_kalender_2027_2028.py` und `tests/test_cdx02_trading_calendar_year_end.py` laufen lassen und den Prüfbeleg ablegen: Quelle, Abrufdatum, Abweichungen. Danach mit dem nächsten Release ausliefern.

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
  - Jeder Sondertag hat in `trading_calendar.SPECIAL_DAY_SOURCES` eine Fundstelle (H-345 N10), ehrlich gekennzeichnet: **primär** (LSE: London/Belfast Gazette mit Notice-Nummer; NYSE: 9.1.2025, ICE-Pressemitteilung, und seit H-352 die MLK-Regel ab 1998), **sekundär** (NYSE 1985, 1994, 2001, 2004, 2007, 2012, 2018: Presse bzw. SIFMA, weil die historische NYSE-Schliessungsliste nicht mehr abrufbar ist; Xetra: Eurex-Rundschreiben der Gruppe, seit H-352 auch Pfingstmontag 2007 und 3.10.2018), **Beleg offen** (nur noch Xetra Pfingstmontag 2019–2021 und 3.10. 2014/2019): dort ist die einzige Gegenprobe der Tagesvergleich der zwei Referenzbibliotheken. Ein Test verlangt für jeden Sondertag einen Eintrag. Der 3.10.2015 war ein Samstag und ist kein Sondertag (H-349 P3-5).
  - **«Beleg offen» gilt im Code nicht als bestätigter Schliesstag** (H-349): `is_trading_day` liefert dort «nicht belegt», und hängt der letzte Handelstag eines Jahres an einem solchen Tag (zwischen ihm und dem 31.12.), ist das Jahr gesperrt: im Jahresmodus `RETURN_TRADING_CALENDAR_MISSING` mit Datum der unbelegten Schliessung, im Tagesmodus Teiljahr mit Grund «Börsenschliessung am TT.MM.JJJJ nicht belegt» (H-352: der Tag steht in `unproven_closures` der Jahresentscheidung und in der Meldung). Heute liegt kein solcher Tag am Jahresende (Test); wird ein Beleg gefunden, Eintrag in `SPECIAL_DAY_SOURCES` als primär/sekundär nachtragen.
  - **Unbestimmte Tage unter dem Jahr** (H-352, `trading_calendar.undetermined_day`, auch über `NAV-CAL:<MIC>+DEC31`): Hat eine Reihe an einem «Beleg offen»-Tag selbst einen beobachteten Kurs bzw. NAV, ist er für diese Reihe ein Bewertungstag (die Reihe belegt ihn selbst). Ohne Kurs zählt er weder als Lücke noch als bestätigter Schliesstag; er ist «unbestimmt» und wird mit Datum gemeldet (NAV-Import: Hinweis je Tag). Am Jahresende bleibt die Sperre (fail-closed). Im Tagesmodus des Backtests entfernt die Phantom-Bereinigung nur Kurse an bestätigten Schliesstagen; ein unbestimmter Tag mit Kurs bleibt (Nullrendite, nie still verworfen).
  - **Belege H-352 (abgerufen 29.12.2026, im Wortlaut geprüft):**
    - MLK-Regel NYSE (primär): SEC Release No. 34-38818, SR-NYSE-97-22, Federal Register Bd. 62 Nr. 136 S. 38179 vom 16.7.1997, FR Doc. 97-18607 («to include Martin Luther King, Jr. Day among the holidays on which the Exchange will not be open for business … The Exchange will observe the holiday on the third Monday in January», Rule 51.10; wirksam mit der Einreichung vom 20.6.1997): https://www.govinfo.gov/content/pkg/FR-1997-07-16/html/97-18607.htm. SEC-Pressemitteilung 97-45 vom 5.6.1997 («its floor will close every January on the annual Martin Luther King, Jr. holiday»): https://www.sec.gov/news/press/pressarchive/1997/97-45.txt. Gegenprobe (sekundär, NASD): Notice to Members 97-93 («… will be closed on Monday, January 19, 1998, in observance of Martin Luther King, Jr., Day»): https://www.finra.org/sites/default/files/NoticeDocument/p004328.pdf; NtM 97-94 und 99-08 (Feiertagslisten 1998/1999).
    - NYSE 27.4.1994 (sekundär): NBC News wbna5157726 («On April 27, 1994, the exchange closed for Nixon's funeral»), https://www.nbcnews.com/news/amp/wbna5157726. Primär nur für Bundesbehörden: Executive Order 12910, FR Doc. 94-10249 (keine Börsenquelle).
    - Xetra Pfingstmontag 28.5.2007 (sekundär, Gruppe): Eurex-Rundschreiben 030/07 vom 14.2.2007, Anhang «Group-wide Customer Information … Whit Monday 2007», Kapitel 2.2 Xetra («in 2007 only, trading will be closed on Whit Monday 2007 … all instruments of Xetra Frankfurt will be set to the status HALT»): https://www.eurex.com/resource/blob/324544/a1356dec8cfd876fb6541eeabe32dbba/data/cf0302007e.pdf.pdf
    - Xetra 3.10.2018 (sekundär, Gruppe): Eurex-Rundschreiben 055/2018 vom 17.7.2018 («dass am 3. Oktober 2018 (Tag der Deutschen Einheit) an der FWB kein Handel stattfindet»): https://www.eurex.com/ex-de/ressourcen/rundschreiben/Handelskalender-Anpassung-f-r-den-3.-Oktober-2018-Tag-der-Deutschen-Einheit--205356
    - Weiterhin **Beleg offen**: Xetra Pfingstmontag 10.6.2019, 1.6.2020, 24.5.2021 und 3.10.2019 (die Eurex-Handelskalender 2019–2021 nennen nur «kein Handel in deutschen Aktienderivaten … ETF- und ETC-Derivaten, die auf Xetra-Börsennotierungen basieren»; das ist kein Beleg für den Kassahandel); 3.10.2014 (Rundschreiben 164/2014 regelt nur Derivate: «For all other products, trading will take place as usual»). Bei der Jahrespflege Kassamarkt-Handelskalender bzw. Xetra-Rundschreiben dieser Jahre suchen.
  - Links zu den Fundstellen (abgerufen 28.12.2026; im Code ohne Host-Literale wegen des Egress-Manifests):
    - London/Belfast Gazette: `https://www.thegazette.co.uk/notice/<Notice>` mit L-55541-3 (1999), L-56043-1001 (2002), L-59637-1268656 (2011), L-59806-1377705 (2012), 3326938 (2020), 3673202 (Juni 2022), 4158896 (19.9.2022), 4203714 (2023).
    - Fox Business: https://www.foxbusiness.com/markets/nyse-closings-are-rare-a-historic-look-back
    - NBC News: https://www.nbcnews.com/id/wbna5157726 (Reagan), https://www.nbcnews.com/id/wbna16384589 (Ford)
    - Fortune: https://fortune.com/2018/12/01/nyse-closed-wednesday-bush/
    - SIFMA: https://www.sifma.org/wp-content/uploads/2017/08/Misc-US-Historical-Holiday-Market-Recommendations-SIFMA.pdf
    - ICE/NYSE-Pressemitteilung 30.12.2024: ir.theice.com
    - FINRA (NASD) Notice to Members 97-94 und 99-08: https://www.finra.org/rules-guidance/notices/97-94, https://www.finra.org/rules-guidance/notices/99-08
    - Eurex-Rundschreiben (Gruppe Deutsche Börse, Handelskalender), Übersicht https://www.eurex.com/ex-de/ressourcen/rundschreiben/ (abgerufen 28.12.2026):
      - 164/2014 (Pfingstmontag 25.5.2015): https://www.eurex.com/ex-de/ressourcen/rundschreiben/Handelskalender-Feiertagsregelung-f-r-den-25.-Mai-2015-Pfingstmontag-Anpassung-f-r-den-3.-Oktober-2014-Tag-der-Deutschen-Einheit--185976
      - 004/2016 (16.5. und 3.10.2016): https://www.eurex.com/resource/blob/183502/731c21cb61b555f81eb8a97897cbb847/data/er16004d.pdf
      - 128/2016 (5.6., 3.10. und 31.10.2017): https://www.eurex.com/resource/blob/206348/1ffa620e00b3d18c47fc815efa1bb931/data/er16128d.pdf
      - 148/2017 (Pfingstmontag 21.5.2018): https://www.eurex.com/resource/blob/217576/6f083f53dda95981c68292faa4181ca1/data/er17148d.pdf
      - Die Rundschreiben regeln den Handel an Eurex; für Xetra gelten sie als Beleg der Gruppe (sekundär).
  - 1985 bis 1999 sind Tag für Tag gegen exchange_calendars und pandas_market_calendars geprüft.
  - Die letzten Handelstage 1985 bis 2026 stehen als Referenztabelle im Test, 2027 und 2028 in `tests/test_h359_kalender_2027_2028.py` (`LAST_DAY`).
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
