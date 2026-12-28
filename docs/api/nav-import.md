# NAV-Historie eigener Fonds – Schnittstelle für Vermögensverwalter

Stand: D1-6 (H-328 P0-2a), Schnittstellenversion `v1`, Format `ares-nav-import/1`.

Diese Schnittstelle importiert die NAV- oder Kurshistorie einer Anteilsklasse, die Ihre Firma in Ares
erfasst hat (eigener Fonds, ausserbörsliche Anteilsklasse, Mandatslösung). Sie prüft jede Zeile,
bevor etwas gespeichert wird. Schreiben ist nur mit Vier-Augen-Freigabe möglich, und es gilt alles
oder nichts. Für jede Zahl hält Ares fest, woher sie stammt: Quelle, Importauftrag, einreichende
Person, freigebende Person und Zeitpunkt.

Die gespeicherten Reihen werden mit diesem Stand noch nicht in Bewertung und Backtest verwendet. Das
folgt mit Paket 7 (P0-2b). Die Lese-Schnittstelle dafür steht am Schluss.

## Ablauf

1. **Vorlage holen:** `GET /nav-history/v1/template.csv`
2. **Probelauf:** `POST /nav-history/v1/dry-run` (JSON) oder `…/dry-run/csv` (CSV). Der Probelauf
   prüft alles und schreibt nichts.
3. **Einreichen:** `POST /nav-history/v1/imports` (JSON) oder `…/imports/csv` (CSV), jeweils mit
   `Idempotency-Key`. Ein fehlerfreier Auftrag wird zwischengespeichert, und Ares legt einen
   Vier-Augen-Antrag an.
4. **Freigabe** durch eine zweite Person, die Firmen-Admin ist:
   `POST /admin/dual-control/requests/{dual_control_request_id}/approve`. Alternativ in Ares unter
   «Administration > NAV-Historie eigener Fonds».
   - Ares prüft den Auftrag erneut gegen den aktuellen Stand.
   - Geschrieben wird nur, wenn die Reihe noch genau den Stand vom Einreichen hat.
   - Alles wird in einer Transaktion geschrieben.
   - Ablehnen: `…/reject`.
5. **Export:** `GET /nav-history/v1/series/{series_id}/export.csv`. Der Export hat das Format der
   Vorlage. Wer ihn mit denselben Angaben wieder einliest, erhält denselben Stand, bitgleich.

Alle Pfade sind versioniert (`/nav-history/v1/…`). Das OpenAPI-Schema steht unter `/openapi.json`.
Die Schnittstelle gilt für angemeldete Personen (Sitzungstoken). Die Maschinen-Schnittstelle `/api/v1`
nimmt ausschliesslich Integrationsclients an und enthält den NAV-Import nicht.

## Anmeldung, Rollen, Grenzen

| Aufruf | Rolle |
|---|---|
| Vorlage, Probelauf, Liste der Aufträge, Reihen, Export, Einreichen | Firmen-Admin |
| Freigabe, Ablehnung | Firmen-Admin; eine **andere Person** als die einreichende |

- **Mandant:** Ares nimmt den Mandanten immer aus der Anmeldung (Sitzungstoken) und nie aus dem Auftrag.
  Ein Feld `tenant_id` im Auftrag wird als unbekanntes Feld abgelehnt.
- **Anteilsklasse:** Ares sucht sie nur unter den Produkten, die für Ihre Firma sichtbar sind, also
  eigene Produkte und gemeinsamer Katalog. Eine ISIN ist je Firma eindeutig, nicht global. Zwei Firmen
  können dieselbe Anteilsklasse unabhängig voneinander führen. Meldungen nennen nie eine andere Firma.
- **Grössengrenzen:** Ein Auftrag umfasst höchstens 5 000 000 Bytes und höchstens 20 000 Werte. Die
  Grenze greift vor dem vollständigen Einlesen (Content-Length und gestreamtes Lesen). CSV-Uploads
  brauchen eine Content-Length.
- **Anfragegrenze:** Probelauf, Einreichen und Export zusammen höchstens 30 Anfragen je Person und Minute.
  Darüber antwortet Ares mit `429` und `Retry-After`.
- **Idempotenz:** Der Kopf `Idempotency-Key` ist beim Einreichen Pflicht (8 bis 128 Zeichen aus `A–Z`,
  `a–z`, `0–9`, `-`, `_`). Er ist je Firma eindeutig.
  - Gleicher Schlüssel und gleicher Inhalt: Ares liefert den ersten Auftrag zurück (`200`,
    `Idempotent-Replayed: true`), es entsteht nichts doppelt.
  - Gleicher Schlüssel und anderer Inhalt: `409`.

## Auftrag (JSON)

```json
{
  "share_class": {"isin": "CH9990001115"},
  "currency": "CHF",
  "nav_frequency": "daily",
  "return_basis": "PR",
  "source": "Fondsleitung, NAV-Mitteilung",
  "valuation_calendars": [
    {"calendar": "XSWX", "reference": "Fondsvertrag § 16 Ziff. 1", "valid_from": "2020-01-01"}
  ],
  "mode": "auto",
  "rows": [
    {"date": "2022-08-09", "nav": "67.36"},
    {"date": "2022-08-10", "nav": "66.49", "distribution": "0.68"},
    {"date": "2022-08-11", "nav": "66.71"}
  ]
}
```

| Feld | Pflicht | Bedeutung |
|---|---|---|
| `share_class.isin` / `share_class.internal_id` | eines davon | ISIN mit gültiger Prüfziffer oder interne Produkt-ID Ihrer Firma. Bei mehrdeutiger ISIN die interne ID angeben. |
| `currency` | ja | ISO-Code. Er muss der Währung der Anteilsklasse entsprechen. |
| `nav_frequency` | ja | `daily`, `weekly`, `monthly`, `quarterly`. Er muss dem erfassten Rhythmus der Anteilsklasse entsprechen. |
| `return_basis` | ja | `TR`: thesaurierend bzw. Ausschüttungen reinvestiert, die Reihe ist bereits Gesamtrendite. `PR`: Anteilswert ohne Ausschüttungen, Ausschüttungen getrennt erfasst. |
| `source` | ja | Herkunft der Werte, höchstens 200 Zeichen. |
| `valuation_calendars` | ja | Bewertungskalender mit Fundstelle und Gültig-ab, aufsteigend. Erlaubt sind ein Handelsplatz (`XSWX`, `XETR`, `XLON`, `XNYS`), `NAV-CAL:CALENDAR_DAYS` (jeder Kalendertag) oder `NAV-CAL:<MIC>+DEC31` (Handelstage plus 31.12.). Ändert der Fondsvertrag den Kalender, wird ein weiterer Eintrag mit späterem `valid_from` angefügt. |
| `mode` | nein | `auto`: neue Reihe oder verlängern (Standard). `replace`: ersetzen. |
| `rows[].date` | ja | Bewertungstag `JJJJ-MM-TT`. |
| `rows[].nav` | ja | NAV als Dezimalzahl mit Punkt, höchstens 6 Nachkommastellen, als Text oder exakte JSON-Zahl. |
| `rows[].distribution` | nein | Ausschüttung je Anteil, nur bei `PR`. |
| `rows[].ex_date` | nein | Ex-Tag der Ausschüttung. Leer bedeutet der Bewertungstag der Zeile. Der Ex-Tag muss nach dem vorherigen Wert und spätestens am Bewertungstag liegen. |
| `rows[].jump_reason` | nein | Begründung einer Bewegung über der Plausibilitätsschranke, höchstens 300 Zeichen. |

Zahlen werden exakt gespeichert, als Dezimaltext und als ganze Millionstel. Ares rechnet mit ihnen nie
in Gleitkomma.

## Auftrag (CSV)

Der Aufruf ist `multipart/form-data` mit zwei Feldern:

- `metadata`: JSON-Objekt wie oben ohne `rows`;
- `file`: CSV-Datei.

```
date;nav;distribution;ex_date;jump_reason
2022-08-09;67.36;;;
2022-08-10;66.49;0.68;;
2022-08-11;66.71;;;
```

- Die Kopfzeile muss genau `date;nav;distribution;ex_date;jump_reason` lauten. Ares prüft sie strikt
  und rät nie Spalten.
- Trennzeichen ist `;` oder `,`. Das Komma ist nie Dezimalzeichen, deshalb ist es als Trennzeichen
  eindeutig.
- Kodierung UTF-8, mit oder ohne BOM. Leere Zeilen werden übersprungen.
- Dezimalpunkt ist Pflicht: `1'000.00`, `100,25`, `1e2` und `+100` werden abgelehnt.

Der Export hat dasselbe Format: `;`, Zeilenende LF, UTF-8 ohne BOM. Eine Zelle, die mit `=`, `+`, `-`,
`@`, Tabulator oder Wagenrücklauf beginnt, wird mit einem vorangestellten `'` entschärft
(CSV-Injection). Solche Texte nimmt schon der Import nicht an.

## Prüfregeln

Jede Regel ist fail-closed. Der Prüfbericht nennt je Zeile den Grund im Klartext (`message`) und
zusätzlich einen stabilen Code für Ihre Software (`code`). **Fehler** verhindern das Speichern.
**Hinweise** stehen im Bericht und in der Freigabe.

| Code | Art | Regel |
|---|---|---|
| `NAV_DATE_INVALID` | Fehler | Datum nicht `JJJJ-MM-TT` oder nicht existent. |
| `NAV_DATE_FUTURE` | Fehler | Datum nach heute (Zeitzone Europe/Zurich). |
| `NAV_DATE_DUPLICATE` | Fehler | Datum doppelt. |
| `NAV_DATE_NOT_ASCENDING` | Fehler | Datum nicht aufsteigend. |
| `NAV_DATE_BEFORE_CALENDAR` | Fehler | Datum vor dem ersten `valid_from`. |
| `NAV_DATE_NOT_VALUATION_DAY` | Fehler | Kein Bewertungstag des gültigen Kalenders, z. B. 24.12., 26.12. oder 31.12. bei SIX. |
| `NAV_CALENDAR_UNPROVEN` | Fehler | Für das Jahr ist der Kalender nicht belegt (SIX ab 1998). Der Wert ist nicht prüfbar. |
| `NAV_VALUE_MISSING` / `NAV_VALUE_FORMAT` / `NAV_VALUE_NOT_POSITIVE` | Fehler | NAV fehlt, ist kein Dezimaltext mit Punkt oder ist nicht grösser als 0. |
| `NAV_DISTRIBUTION_FORMAT` / `NAV_DISTRIBUTION_NOT_POSITIVE` | Fehler | Ausschüttung ungültig. |
| `NAV_DISTRIBUTION_ON_TR` | Fehler | Ausschüttung bei Basis `TR`. Dort ist sie bereits im NAV enthalten. |
| `NAV_DISTRIBUTION_WITHOUT_PREVIOUS` | Fehler | Ausschüttung am ersten Wert der Reihe. Es gibt keinen Vortag für die Wiederanlage. |
| `NAV_DISTRIBUTION_NOT_BELOW_NAV` | Fehler | Ausschüttung nicht kleiner als der vorherige NAV. |
| `NAV_GAP` | Fehler | Lücke gemessen am Rhythmus und am Kalender (siehe unten). |
| `NAV_JUMP_UNEXPLAINED` | Fehler | Bewegung über der Schranke der Anlageklasse, durch keine Ausschüttung erklärt und ohne Begründung. |
| `NAV_JUMP_EXPLAINED` | Hinweis | Der Abschlag ist durch die Ausschüttung erklärt. |
| `NAV_JUMP_CONFIRMED` | Hinweis | Die Bewegung über der Schranke ist mit `jump_reason` begründet. |
| `NAV_JUMP_REASON_UNUSED` | Fehler | `jump_reason` ist angegeben, aber es gibt keine Bewegung über der Schranke. |
| `NAV_CURRENCY_MISMATCH` / `NAV_FREQUENCY_MISMATCH` | Fehler | Angabe weicht von der Anteilsklasse ab. |
| `NAV_ASSET_CLASS_UNSUPPORTED` | Fehler | Für die Anlageklasse der Anteilsklasse ist keine Schranke hinterlegt. |
| `NAV_NO_TOTAL_RETURN` | Hinweis | Basis `PR` ohne jede Ausschüttung: Die Reihe ist keine Gesamtrendite und erhält keine TR-Zulassung. |
| `NAV_OVERLAP_SAME` | Hinweis | Der Wert ist bereits gespeichert (Abweichung höchstens 1 bp) und bleibt unverändert. |
| `NAV_OVERLAP_OTHER_SOURCE` | Fehler | Der gespeicherte Wert dieses Tages hat eine andere Herkunft (geprüft je Zeile). Übernehmen geht nur mit `mode: replace`. |
| `NAV_OVERLAP_DIFFERS` | Fehler | Der gespeicherte Wert weicht um mehr als 1 bp ab, oder Ausschüttung bzw. Ex-Tag weichen ab. Übernehmen geht nur mit `mode: replace`. |
| `NAV_SERIES_METADATA_DIFFERS` | Fehler | Herkunft, Währung, Rhythmus, Basis oder Kalender weichen von der gespeicherten Reihe ab. Übernehmen geht nur mit `mode: replace`. |
| `NAV_TEXT_FORMULA` / `NAV_TEXT_TOO_LONG` | Fehler | Der Text beginnt mit `=`, `+`, `-`, `@` oder einem Steuerzeichen, oder er ist zu lang. |
| `NAV_BODY_INVALID` / `NAV_CALENDAR_INVALID` / `NAV_ROWS_EMPTY` / `NAV_CSV_COLUMNS` | Fehler | Der Auftrag oder die Zeile ist unvollständig oder ungültig. |
| `NAV_SHARE_CLASS_UNKNOWN` / `NAV_SHARE_CLASS_AMBIGUOUS` | Fehler | Die Anteilsklasse ist in Ihrer Verwaltung nicht erfasst oder nicht eindeutig. |

**Lücken.** Massgebend sind die Bewertungstage des Kalenders. Ein geschlossener Tag wie Karfreitag ist
nie eine Lücke.

| Rhythmus | Was als Lücke zählt |
|---|---|
| täglich | ein Bewertungstag ohne NAV |
| wöchentlich | eine ISO-Kalenderwoche mit Bewertungstagen, aber ohne NAV |
| monatlich | ein Kalendermonat mit Bewertungstagen, aber ohne NAV |
| quartalsweise | ein Kalenderquartal mit Bewertungstagen, aber ohne NAV |

Die Wochen, Monate oder Quartale der beiden benachbarten Werte zählen nicht mit.

**Sprungschranke.** Sie gilt je Anlageklasse wie im Tagesmodus des Backtests:

| Anlageklasse | Schranke je Bewertungstag |
|---|---|
| Aktien | 15 % |
| Obligationen | 6 % |
| Immobilien | 25 % |
| Alternative | 15 % |
| Liquidität | 2 % |

- Die Schranke ist symmetrisch in der Log-Rendite und wächst mit der Wurzel der Bewertungstage
  zwischen zwei Werten (n):
  `|ln((NAV_t + Ausschüttung_t) / NAV_t-1)| <= ln(1 + Schranke) · √n`.
- Ares entscheidet ohne binäres Gleitkomma: mit `x = max(r, 1/r)` und `q = 1 + Schranke`
  (z. B. 53/50) gilt bei einem Quadrat `n = k²` (täglich `n = 1`) der Ganzzahlvergleich `x <= q^k`;
  der Wert genau auf der Schranke (106.00 auf 100.00) ist zulässig. Sonst kann der Wert nie genau auf
  der Schranke liegen; Ares vergleicht dann dezimal mit korrekt gerundetem Logarithmus und verdoppelt
  die Genauigkeit (ab 60 Stellen), bis die Entscheidung feststeht.
- Beispiel Obligationen, täglich, Vortag 100.00: 105.99 und 94.34 sind zulässig, 106.01 und 94.33
  sind Fehler.
- Eine Ausschüttung erklärt nur ihren eigenen Betrag. 100.00 auf 90.00 mit 10.00 Ausschüttung ist
  erklärt. 100.00 auf 80.00 mit 10.00 Ausschüttung ist ein Fehler.

**Gesamtrendite.** Ares bildet sie aus NAV und Ausschüttung, wiederangelegt zum NAV des Bewertungstags,
exakt gerechnet: `TR_t = TR_t-1 · (NAV_t + Ausschüttung_t) / NAV_t-1`.

## Verlängern und Ersetzen

- **Verlängern** (`mode: auto`): Neue Tage werden angefügt. Tage, die schon gespeichert sind, müssen
  dieselbe Herkunft und dieselben Angaben haben und dürfen höchstens 1 bp abweichen
  (`|neu − alt| ≤ 0.0001 · alt`). Der gespeicherte Wert bleibt dann stehen. Beispiel bei gespeichert
  100.00: 100.010 und 99.990 gelten als gleich, 100.011 und 99.989 nicht.
- **Ersetzen** (`mode: replace`):
  - Gleiche Angaben: Ares ersetzt den Zeitraum vom ersten bis zum letzten Datum des Auftrags.
    Gespeicherte Tage in diesem Zeitraum, die im Auftrag fehlen, werden entfernt.
  - Geänderte Angaben (Herkunft, Währung, Rhythmus, Basis, Kalender): Ares ersetzt die ganze Reihe.
  - Der Prüfbericht nennt neu, geändert, entfernt und unverändert.
  - Geprüft wird immer die ganze Reihe nach dem Ersetzen.
- **Prüfspur:** Jeder Import, jede Freigabe und jedes Ersetzen steht im Audit-Log.
  - Einreichen: Tabelle `fund_nav_import_batches`, Aktion `CREATE`.
  - Freigabe: Tabelle `fund_nav_series`, Aktion `APPROVE`, beim Ersetzen `REPLACE`.
  - Jeder Eintrag enthält den Prüfwert (SHA-256) vorher und nachher sowie die einreichende und die
    freigebende Person.
  - Der Export wird mit Aktion `EXPORT` protokolliert.

## Antworten

**Probelauf** (`200`):

```json
{
  "ok": false,
  "mode": "extend", "mode_label": "verlängern",
  "summary": {"rows": 3, "errors": 1, "notes": 0, "added": 3, "changed": 0, "removed": 0, "unchanged": 0},
  "message": "Der Auftrag enthält 1 Fehler; nichts wurde gespeichert.",
  "share_class": {"product_id": "…", "product_name": "…", "isin": "CH9990001115", "internal_id": null, "currency": "CHF"},
  "return_basis": "PR",
  "total_return": {"admissible": true, "message": null},
  "series_state_before": "…", "series_state_after": null,
  "issues": [
    {"row": 3, "date": "2022-08-11", "field": "nav", "code": "NAV_JUMP_UNEXPLAINED", "severity": "error",
     "message": "Bewegung von +7.00 % gegenüber dem 10.08.2022 liegt über der Plausibilitätsschranke für Obligationen (-5.7 % bis +6.0 %) …"}
  ]
}
```

**Einreichen** (`201`): Ares liefert den Importauftrag mit `id`, `status` (`staged`, `applied`,
`rejected`, `expired`, `unchanged`), `dual_control_request_id`, `series_state_before`,
`series_state_after`, `submitted_by`/`submitted_at`, `decided_by`/`decided_at` (Benutzer-IDs,
Zeitpunkte UTC), `submitted_by_name`/`decided_by_name` (Anzeigename aus der eigenen Firma, nur zur
Anzeige) und dem Prüfbericht.

**Fehler** kommen im üblichen Format von Ares:
`{"detail": {"reason_code": "…", "message": "Klartext", …}}`. Bei einem abgelehnten Auftrag steht
zusätzlich der Prüfbericht in `detail.report`.

| Status | `reason_code` | Bedeutung |
|---|---|---|
| 400 | `NAV_IDEMPOTENCY_KEY_MISSING` | `Idempotency-Key` fehlt oder ist ungültig. |
| 401 / 403 | – | Nicht angemeldet oder Rolle nicht berechtigt. |
| 404 | `NAV_BATCH_UNKNOWN` / `NAV_SERIES_UNKNOWN` | Auftrag oder Reihe ist in Ihrer Firma unbekannt. |
| 409 | `NAV_IDEMPOTENCY_CONFLICT` | Der Schlüssel ist schon für einen anderen Inhalt vergeben. |
| 409 | `NAV_BATCH_NOT_STAGED` / `NAV_BATCH_STATE_CHANGED` / `DUAL_CONTROL_STATE_CHANGED` | Es wurde bereits entschieden, oder die Reihe hat sich seit dem Einreichen geändert. Bitte neu einreichen. |
| 403 | `DUAL_CONTROL_SAME_PERSON` | Freigabe durch die einreichende Person. |
| 413 | `NAV_PAYLOAD_TOO_LARGE` / `NAV_TOO_MANY_ROWS` | Grössengrenze überschritten. |
| 422 | `NAV_IMPORT_INVALID` | Der Auftrag enthält Fehler. Der Prüfbericht steht in `detail.report`. |
| 422 | `NAV_BODY_INVALID` / `NAV_CSV_HEADER` / `NAV_CSV_ENCODING` | Kein gültiges JSON, die Kopfzeile entspricht nicht der Vorlage, oder die Datei ist nicht UTF-8. |
| 429 | `NAV_RATE_LIMITED` | Zu viele Anfragen. Die Wartezeit steht in `Retry-After`. |

## Beispiel mit curl

```sh
curl -s -X POST "$ARES/nav-history/v1/dry-run/csv" -H "Authorization: Bearer $TOKEN" \
  --form-string "metadata=$(cat metadata.json)" -F "file=@nav.csv;type=text/csv"
curl -s -X POST "$ARES/nav-history/v1/imports/csv" -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: fonds-a-2026-12-27-01" \
  --form-string "metadata=$(cat metadata.json)" -F "file=@nav.csv;type=text/csv"
# zweite Person:
curl -s -X POST "$ARES/admin/dual-control/requests/$REQUEST_ID/approve" -H "Authorization: Bearer $TOKEN_B"
```

## Lese-Schnittstelle für Paket 7 (Bewertung, Backtest)

`services.nav_history_import.read_nav_series(db, tenant_id, product_id=… | series_id=…)` liefert eine
Reihe des Mandanten als `NavSeriesView` oder `None`. `tenant_id` ist Pflicht, mandantenübergreifend
wird nie gelesen.

- `points`: je Bewertungstag `NavPointView` mit:
  - `nav` und `distribution` als `Fraction` (exakt);
  - `ex_date`, `jump_reason`;
  - Herkunft: `source`, `batch_id`, `submitted_by`, `approved_by`, `created_at`.
- `total_return_gap`: `None`, wenn die Reihe als Gesamtrendite zugelassen ist. Sonst `price_return`
  (TR-Regel #1177: PR ohne Ausschüttungen).
- `total_return_index()`: Gesamtrendite-Index exakt als `Fraction`, Start 1. Ohne Zulassung wird
  `ValueError` ausgelöst.
- `calendar_source(datum)`: Quellenangabe mit erklärtem Kalender
  (`nav:<ISIN>@<Kalender>[;fundstelle=…;ab=…]`), lesbar mit
  `services.market_data.return_provenance.series_calendar`.
- `state_sha256`, `version`: Prüfwert und Version der Reihe, für Snapshots und Nachvollzug.
