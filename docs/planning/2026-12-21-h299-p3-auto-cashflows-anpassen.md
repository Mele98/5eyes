# H-299 P3 – Automatisch erzeugte Cashflows anpassen (Konzept, 21.12.2026)

Owner-Wunsch: Betrag, Beginn und Ende automatisch erzeugter Cashflows
(Hypothekarzins, Amortisation, Mietertrag, Liquiditätszins, Vermögenssteuer;
Vorsorge-Auszahlungen 3a/BVG/AHV) durch den Berater überschreibbar, Herkunft
nachvollziehbar: «automatisch vorgeschlagen: X · angepasst von <Benutzer> am
<Datum>» plus «zurücksetzen».

## Ist-Zustand (Base 53792250)

Abgeleitete Cashflows haben keinen DB-Eintrag; sie entstehen bei jedem Lauf neu
aus den Vermögenspositionen (`services/wealth_cashflows.py`,
`DerivedCashflow`, Id `derived:<art>:<position>`). Dieselbe Ableitung wird an
mehreren Stellen unabhängig aufgerufen:

| Pfad | Stelle |
|---|---|
| Anzeige Cashflow-Liste | `routers/clients.py::_derived_cashflows_for_client` → `GET /clients/{id}/cashflows-derived` |
| IST-Tabelle | `routers/clients.py` cashflow-projection (+ `mortgage_*_adjustment_series`, `pension_payout_view`) |
| Engine/Reserve/Optimizer | `services/portfolio_engine.py` (Laden ~2248, Refi-Zins-/Amortisations-Korrektur ~2393/2412; Rebuild ~5574/5649) |
| Beratungsbericht | `services/advisory_report.py` ~4657 |
| Risikofähigkeit | `services/risk_capacity_plausibility.py` ~1131 |
| Vorsorge-Auszahlungen | Ledger `PensionTransferLedgerV1` via `pension_payout_view` (eigene Quelle, kein `DerivedCashflow`) |

Wichtig: Hypothekarzins und Amortisation werden in der Projektion zusätzlich
über `mortgage_interest_adjustment_series` / `mortgage_amortization_adjustment_series`
direkt aus der Position korrigiert (Refinanzierung, Schuldabbau). Ein
Überschreiben nur der statischen Zeile würde diese Korrektur weiter auf den
Positionswerten rechnen – Betrag in der Liste und in der Engine liefen
auseinander.

## Entscheid

1. **Speicherung: append-only Tabelle `derived_cashflow_overrides`** (tenant_id,
   client_id, derived_id, amount_rappen, valid_from, valid_until, suggested_*
   Schnappschuss des Vorschlags, created_by, created_at, reset_at/reset_by,
   supersedes_id). Jede Anpassung und jedes Zurücksetzen ist eine neue Zeile;
   die Ableitung selbst wird nie überschrieben. Audit-Log-Eintrag je Aktion.
2. **Eine Anwendungsstelle:** `apply_derived_overrides(derived, overrides)` in
   `services/wealth_cashflows.py`, aufgerufen in einer gemeinsamen Ladefunktion,
   die alle Pfade der Tabelle oben verwenden (heute fünf unabhängige Aufrufe).
   Für eine Position mit angepasstem Hypothekarzins bzw. angepasster
   Amortisation liefern die Korrektur-Serien 0 (der Berater hat den Betrag
   festgelegt). Vorsorge-Auszahlungen: Override im Ledger-Pfad
   (`pension_payout_view`) mit derselben Tabelle, Schlüssel = Ledger-Id.
3. **Vorschlag ändert sich** (Position bearbeitet): Override bleibt, die Liste
   zeigt «Vorschlag geändert: neu Y» – kein stilles Übernehmen, kein stilles
   Verwerfen.
4. **UI:** Zeile `renderDerivedRow` erhält «anpassen» (Dialog Betrag/Beginn/Ende)
   und bei Anpassung die Herkunftszeile + «zurücksetzen».

## Umfang / Folgekosten

Migration (Kette nach den vier Tester-Migrationen ausrichten, sonst zwei
Alembic-Köpfe bei der Integration), `ares_schema.sql`, Mandanten-/Lösch-
inventare (`tenant_scope_inventory`, `privacy_erasure_inventory`,
`client_erasure`, `processing_activities.json`), zwei neue Endpunkte
(openapi.json + TS-Typen über `openapi-typescript`, Reporting-`node_modules`
nötig), Routen-Auth-Inventar h180, Engine-Gleichheitstests (Liste = IST-Tabelle
= Engine) je Art, Browsertest anpassen → Neuladen → zurücksetzen.

Bis dahin gilt: Beträge der vermögensabgeleiteten Cashflows werden an der
Quelle geändert (Klick auf ⚙ AUTO öffnet die Position: Mietertrag, Zinssatz,
Amortisation, Liquiditätszins) – dort wirken sie bereits überall gleich.

## Umsetzung (21.12.2026 abends, ux5) – Entscheid geändert

Umgesetzt ohne neue Tabelle und ohne Migration, weil die Anpassung fachlich
ein erfasster Cashflow ist und die bestehende Tabelle `cashflows` schon alles
mitbringt (Mandanten-Trennung, Löschinventare, Export, Audit-Log,
Ein-/Ausschluss-Schalter, Editor). Kein zweiter Alembic-Kopf bei der
Integration.

1. **Übernehmen:** `POST /clients/{id}/cashflows-derived/adjust {derived_id}`
   legt eine Cashflow-Zeile mit genau dem heutigen Vorschlag an (Betrag,
   Währung, Indexierung, Bezeichnung; Kategorie passend). Die Id trägt die
   Herkunft strukturiert: `auto.<art>.<positions-id>.<token>`.
2. **Eine Regel für alle Pfade:** `derive_wealth_cashflows(..., adjusted_ids=…)`
   lässt ersetzte Posten weg; `mortgage_interest_adjustment_series` lässt die
   Refinanzierungs-Korrektur der übernommenen Zinszeile weg. Alle Aufrufe in
   `services/` und `routers/` übergeben die Ids (Liste, Summe, IST-Tabelle,
   Engine Generate + Rebuild, Bericht, Risikofähigkeit); eine AST-Probe hält das
   fest. Eine vorübergehend ausgeschlossene Anpassung ersetzt den Vorschlag
   trotzdem (der Schalter schliesst den Posten aus, er holt nicht den
   Vorschlag zurück).
3. **Bearbeiten / Zurücksetzen** über die bestehenden Cashflow-Endpunkte;
   Zurücksetzen = Zeile löschen, dann gilt der Vorschlag wieder.
4. **Quelle weg:** Löschen oder Deaktivieren der Vermögensposition beendet die
   Anpassung mit (eigener Audit-Eintrag), sonst liefe etwa die Miete eines
   verkauften Hauses weiter.
5. **Vorschlag geändert:** die Liste zeigt neben der Anpassung immer den
   aktuellen automatischen Vorschlag («Automatischer Vorschlag: CHF Y p.a.»);
   nichts wird still übernommen oder verworfen.
6. **Anpassbar:** Hypothekarzins, Mietertrag, Liquiditätszins. **Nicht** (an
   der Quelle bearbeiten): Amortisation (Tilgungslogik: endet mit der
   Restschuld bzw. der Pensionierung, senkt die Schuld), Vermögenssteuer-
   Schätzung (folgt dem Gesamtvermögen) und Vorsorgebezüge (Ledger: Kapital
   wechselt genau einmal ins freie Vermögen; ein freier Betrag würde es
   doppelt oder gar nicht zählen). AHV, BVG-Renten und Lohn sind erfasste
   Cashflows und waren schon bisher mit ✎ bearbeitbar.
