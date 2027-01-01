# Runbook H-328: Renditereihen nach dem Deploy neu laden

Gilt ab dem Stand mit Tagesreihen-Herkunft (H-328 P0-1a/b, Migration
`c4d8e2a6f9b1`) und der Regel «nur Gesamtrenditen in Backtest und Benchmark».

## Warum

- Tageskurse und Jahresrenditen aus der Zeit vor diesem Stand tragen keine
  Herkunft (Anbieter, Renditebasis, Bereinigungsstand). Ihre Renditebasis gilt
  als «unbekannt».
- Backtest, Benchmark und Sub-Asset-Benchmark rechnen nur mit belegten
  Gesamtrenditen. Eine gewichtete Reihe mit Basis «unbekannt» sperrt den
  Backtest (fail-closed, Grund im Ergebnis und im PDF).
- Altbestand und neue Zeilen werden nie verkettet (Nahtsperre).

## Schritte (Administration, Rolle Admin)

1. **Status prüfen:** System-Administration → Tageskurse → «Status laden».
   Die Meldung «Renditebasis «unbekannt» …» nennt alle betroffenen Reihen
   (Tageskurse je Quelle und Zeitraum, Jahresrenditen je Klasse und Jahre).
   API: `GET /admin/system/asset-class-prices/status`, Felder
   `unknown_basis` und `unknown_basis_notice`.
2. **Jahresrenditen neu laden, mit «überschreiben»:**
   `POST /admin/system/annual-returns/backfill?overwrite=true`
   (optional `from_year`, `to_year`). Jede Zeile erhält Währung und Basis.
3. **Tageskurse neu laden, mit «überschreiben»:** Tageskurse → «Aus
   Marktdaten füllen» ohne «nur Lücken füllen»
   (`POST /admin/system/asset-class-prices/backfill?overwrite=true`). Der
   Abruf deckt das gespeicherte Fenster ab und ersetzt die Reihe atomar.
4. **Ablehnung «reload_incomplete»:** Der neue Abruf ist kürzer als der
   Altbestand (z. B. früherer Abruf eines anderen Anbieters). Die Reihe
   bewusst verwerfen:
   - Vier-Augen-Antrag «Gespeicherte Tagesreihe verwerfen»
     (`daily_price_series_discard`; Anlageklasse, Quelle, Begründung) unter
     System-Administration → Vier-Augen-Entscheide;
   - Freigabe durch ein zweites Admin-Konto einer zweiten Person. Die Reihe
     wird nur gelöscht, wenn sie noch dem Stand des Antrags entspricht;
     Audit-Eintrag mit altem Stand, Grund und beiden Personen;
   - danach Schritt 3 wiederholen (die Reihe wird neu angelegt).
5. **Kontrolle:** Status erneut laden. Die Meldung zur Basis «unbekannt»
   ist leer; jedes Segment zeigt Anbieter, Basis und Bereinigungsstand.
   Ein Backtest im Tagesmodus zeigt im Datenhinweis die Herkunft der
   Tageskurse.

## Hinweise

- Eine Admin-Eingabe einer einzelnen Jahresrendite
  (`PUT /admin/system/annual-returns/{Jahr}/{Klasse}`) trägt die feste Quelle
  `manual:<Konto>`. Sie gilt nie als Instrument ohne Ausschüttung
  (Positivliste je Reihe, Anbieter und Symbol); eine Kursrendite (`PR`)
  aus einer Admin-Eingabe sperrt daher den Backtest, wenn die Reihe gewichtet ist.
- Gold-Futures sind keine Gesamtrendite. Für Gold gelten nur Kassakurs oder
  physisch hinterlegte Produkte der Positivliste; fehlen sie, sperrt der
  Sub-Asset-Benchmark für die betroffenen Jahre.
- Der tägliche Abruf schreibt weiterhin eigene Zeilen (`daily:<Symbol>`).
  Neben der historischen Reihe ist das der erwartete Normalfall und ergibt
  keinen Kundenhinweis. Die Einzelheiten stehen für die Beratung in der App
  (`advisor_notes`) und in der API (`price_source_conflicts`).

## Nachtrag d1chf2 (H-354): Schweizer Reihen für CHF-Mandate

Ab diesem Stand rechnet ein CHF-Mandat Obligationen, Immobilien und Liquidität
nur mit Schweizer Reihen in CHF:

- Anleihen Schweiz: veröffentlichte Jahreswerte aus dem Referenzpaket;
- Immobilien Schweiz: Gesamtrendite-ETF in CHF, belegt ab 2015;
- Geldmarkt Schweiz: SARON über Nacht der SNB, über Kalendertage aufgezinst.

Fehlt eine dieser Reihen, ist der Backtest gesperrt. Der Sperrgrund nennt alle
fehlenden Reihen. Fehlt eine Reihe ganz, steht für die Beratung der
Handlungsweg in `advisor_notes`.

1. **Automatisch beim Start bzw. Deploy:** Die Desktop-App (beim Start) und
   im Serverprofil der Migrator (`scripts/server_migrate.py`, Feld
   `reference_data`) legen die Jahresrenditen der Schweizer Anleihen aus dem
   Referenzpaket `ares-backend/config/reference_returns_sbi_aaa_bbb_tr.json`
   an. Das geschieht ohne Netz. Zeilen eines lizenzierten Anbieters oder
   manuelle Zeilen bleiben unverändert. Zeilen aus einem älteren Paket werden
   auf den Paketstand gebracht.
2. **Einmal nach dem Update:** Jahresrenditen «Aus Marktdaten füllen»
   (`POST /admin/system/annual-returns/backfill?overwrite=true`). Dieser
   Schritt lädt Geldmarkt Schweiz (SNB-Datenportal) und Immobilien Schweiz
   (Kursanbieter); beide Ziele stehen im Egress-Manifest
   (`macro_data.snb`, `market_data.yfinance`).
3. **Kontrolle:** Ein CHF-Backtest 2019–2025 mit Obligationen, Immobilien und
   Liquidität läuft. Die Tabelle «Datengrundlage» zeigt die drei Schweizer
   Reihen «keine (in CHF)».
