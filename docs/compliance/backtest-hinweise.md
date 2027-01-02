# Pflichthinweise Strategie-Backtest (H-292 BT-07, Entscheid D5)

Status: **Owner-/Rechtsfreigabe ausstehend.** Die Texte unten sind ein Vorschlag vom 21.12.2026. Sie gelten im Backtest-PDF (Hauptseite unter der Meta-Zeile), im JSON (`required_notices` von `GET /mandates/{id}/backtest/strategy`) und in der App (Backtest-Dialog, Meta-Zeile). Eine Quelle: `ares-backend/core/customer_terms.py` (Abschnitt H-292 BT-07). Texte nur dort ändern und diese Liste nachführen.

| Schlüssel | Wann | Text |
|---|---|---|
| `simulated` | immer (H-318a F-2: nicht mehr «Indexdaten») | Simulierte, hypothetische Wertentwicklung auf Basis historischer Marktdaten (eine Ersatzreihe je Anlageklasse) – keine tatsächlich erzielte Rendite. |
| `past_performance` | immer | Frühere Wertentwicklung ist kein verlässlicher Indikator für künftige Ergebnisse. |
| `costs` | keine Kosten | Wertentwicklung vor Gebühren (brutto). |
| `costs` | Kosten aus der Gebührenvereinbarung (`fee_basis = "fee_agreement"`, D2) | Wertentwicklung nach Gebühren gemäss Vereinbarung (‹x.xx %› p.a.); die Wertentwicklung vor Gebühren steht im Kostenvergleich. |
| `costs` (Zusatz, H-306 AUD-BT-10) | Vereinbarung mit Sätzen > 0 | Abgezogen: ‹Bezeichnung› ‹x.xx %›, … p.a.; Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen. |
| `costs` (Zusatz, H-306 AUD-BT-10, C305-01) | Benchmark gezeigt, ohne Kosten / mit frei eingegebener Gebühr | Benchmark vor Gebühren (brutto). / Benchmark nach angenommener Gebühr von ‹x.xx %› p.a. (frei eingegeben). |
| Kostenvergleich im PDF (H-306 AUD-BT-10) | Block «Brutto und netto nach Kosten» | Die Reihe netto zieht die Gebühren gemäss Vereinbarung ab (‹Sätze› p.a.); Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen. Benchmark vor Gebühren (brutto). Spaltenköpfe der Kennzahlen nennen die Kostenbasis («SOLL-Strategie (nach Gebühren gemäss Vereinbarung)», «Benchmark (vor Gebühren)»). |
| `costs` | Kosten ohne Vereinbarung, Kunden-PDF | Wertentwicklung vor Gebühren (brutto). Das PDF zeigt nur Brutto-Werte, ohne den Block «Brutto und netto nach Kosten» und ohne Netto-Spalte (Owner-Entscheid 21.12. zu D2, strikt). |
| `costs` | Kosten ohne Vereinbarung, nur App/JSON (C305-01) | Wertentwicklung nach angenommener Gebühr von ‹x.xx %› p.a. (frei eingegeben, keine Gebührenvereinbarung; Kunden-PDF: vor Gebühren). |
| `costs` | Vereinbarung mit Nullsatz (C305-01) | Wertentwicklung nach Gebühren gemäss Vereinbarung (0.00 % p.a.); vereinbart ist kein jährlicher Satz, die Wertentwicklung netto entspricht der vor Gebühren. (Vereinbart 0 ist netto, nicht «vor Gebühren».) |

### Herkunft und Abzug der Kosten (C305-01, Codex H-305)

JSON (`GET /mandates/{id}/backtest/strategy`), Backtest-PDF, Depotcheck-Performancevergleich, Archiv-Manifest und Eingangs-Fingerabdruck (`ares.backtest.input.v4`) führen dieselben Felder je Seite (`strategy`, `benchmark`):

| Feld | Werte |
|---|---|
| `fee_origin` | `agreed_mandate` (Vereinbarung dieses Mandats, Empfehlungslauf) · `firm_policy_not_mandate_specific` (aktuelle Vereinbarung der Firma) · `assumed_user_input` (frei eingegeben) · `none` (keine Kosten). Vergleichsseite nur `assumed_user_input` oder `none`. |
| `fee_deduction` | `annual_bps` (Satz exkl. MWST), `vat_status` (`included` / `not_liable` / `rate_missing` / `unknown` für vereinbarte Sätze, wie die Prognose; `not_applicable` für freie Eingaben und die Vergleichsseite), `vat_rate_bps`, `vat_included`, `effective_annual_bps` (abgezogen: Satz × (1 + MWST), wie Prognose und Kostenausweis). |
| `costs` mit MWST | Vereinbarung, Firma MWST-pflichtig | Wertentwicklung nach Gebühren gemäss Vereinbarung (1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.) …; ohne gültigen Satz «(1.20 % p.a. ohne MWST)» – dieselbe Form wie die Prognose-Kostenbasis; dazu der MWST-Satz der Prognose wortgleich (z. B. «Keine Mehrwertsteuer: die Firma ist nicht mehrwertsteuerpflichtig.»). |
| Abzugskonvention ([INT] 3d) | Backtest mit Kosten | «Abzug: der Jahressatz auf den Jahresendwert vor Gebühren, d. h. Rendite netto = (1 + Rendite brutto) × (1 − Satz) − 1 (bei Tageswerten zeitanteilig); die Prognose zieht den Satz vom Vermögen zu Jahresbeginn ab.» (Hinweis `costs` und Kostenvergleich im PDF). |
| Prognose-Kostenbasis (#1152) | gleiche Herkunftsbegriffe (`fee_origin`) | «nach Mandatsgebühren gemäss Vereinbarung (Mandat) …» bzw. «(Firmen-Policy, nicht mandatsspezifisch) …», MWST-Zusatz wie oben. |
| `cost_basis` (Alt-Feld) | `net` nur mit Vereinbarung (auch Nullsatz) · `assumed` bei freier Eingabe · `gross` ohne Kosten. Nie `net` für die Vergleichsseite. |
| `currency` | umgerechnet (D1) | Renditen in ‹Währung› umgerechnet, Währungsrisiko ungesichert. |
| `currency` | Daten bereits in Referenzwährung | Renditen in ‹Währung›, keine Währungsumrechnung erforderlich. |
| `currency` | Umrechnung nicht belegt | Renditen der Ersatzreihen ohne Umrechnung in ‹Währung›; Währungseffekte sind nicht berücksichtigt. |
| `return_basis` (H-306 AUD-BT-03, D9/BT-12) | alle gezeigten Reihen gleiche Basis | Renditebasis: ‹Basis› für alle Reihen. |
| `return_basis` | unterschiedliche Basis | Renditebasis je Reihe: ‹Reihen› ‹Basis›; ‹Reihen› ‹Basis›. Basis-Texte: «Gesamtrendite (Erträge wieder angelegt)» (TR), «geschätzte Gesamtrendite (Kursrendite zuzüglich geschätzter Dividenden)» (TR_EST), «Kursrendite ohne Dividenden und Erträge» (PR), «Kursrendite eines Instruments ohne Ausschüttungen (entspricht der Gesamtrendite)» (PR eines Instruments ohne Ausschüttung, H-328), «modellierter Zinsertrag aus einer Zinssatzreihe» (MODEL_ACCRUAL), «gemischte Renditebasis (Gesamt- und Kursrenditen)», «Renditebasis unbekannt (Dividenden und Erträge nicht belegt)» (keine Basis). |
| Sperre `BACKTEST_SERIES_PRICE_RETURN_ONLY` (H-328, Koordinator-Entscheid 27.12.2026) | gewichtete Reihe (SOLL, Benchmark, Sub-Asset-Benchmark) ohne belegte Gesamtrendite, Jahres- und Tagesmodus | «Für ‹Reihe› (‹Zeitraum›) fehlt eine belegte Gesamtrendite (‹Ursache›). Backtest und Benchmark rechnen nur mit Gesamtrenditen (Erträge wieder angelegt), weil eine Kursrendite die Wertentwicklung ausschüttender Anlagen unterschätzt; der Backtest (bzw. Sub-Asset-Benchmark) wird deshalb nicht gerechnet.» (H-337 P2-6: ohne Handlungsanweisung; «Für diese Reihen in der Administration eine Gesamtrendite laden.» steht nur in `advisor_notes`/`advisor_action` für die Beratung.) Ursachen: «nur Kursrenditen ohne Dividenden und Erträge» (PR), «nur geschätzte Gesamtrenditen (Kursrendite zuzüglich geschätzter Dividenden)» (TR_EST), «Renditebasis nicht erfasst: ob Dividenden und Erträge enthalten sind, ist nicht belegt» (Altbestand). Zugelassen: TR, Modellertrag eines Geldmarktsatzes, PR nur für Instrumente ohne Ausschüttung auf ihrer Reihe, je (Reihe, Anbieter, Symbol) aus einer Systemquelle (`PRICE_EQUALS_TOTAL_RETURN_INSTRUMENTS`, H-337 P2-4); eine Admin-Eingabe (`manual:<Konto>`) und Gold-Futures zählen nie. |
| `currency`, `return_basis`, `data_source` (H-337) | Backtest gesperrt (keine Renditen gerechnet) | «Referenzwährung ‹Währung›; eine Umrechnung der Reihen entfällt, weil der Backtest nicht gerechnet ist.» / «Renditebasis: entfällt, weil der Backtest nicht gerechnet ist.» / «Datenquellen: entfällt, weil der Backtest nicht gerechnet ist.» |
| Hinweis (Warnung) Tageskurse aus mehreren Abrufen (H-337 A1) | eine Reihe mit mehreren Quellen, ausser dem erwarteten Fall «historische Reihe vor Tagesabruf» (dann kein Hinweis) | «Für die Tageskurse ‹Anlageklassen› lagen mehrere Abrufe vor; verwendet wurde je Reihe durchgehend der vollständigere Abruf (bzw. der Abruf mit Vorrang nach fester Regel), ohne tageweisen Wechsel zwischen den Abrufen.» Quellcodes und Ticker nur in `price_source_conflicts` (API) und `advisor_notes` (Beratung). |
| Hinweis (Warnung) Wechselkurse aus mehreren Abrufen (H-337 A1) | abweichende Kurse an verwendeten Stichtagen | «Für ‹n› verwendete Stichtage lagen Wechselkurse aus mehreren Abrufen mit abweichenden Werten vor; verwendet wurde je Stichtag der Kurs mit Vorrang nach fester Regel.» Einzelheiten in `fx_source_conflicts` und `advisor_notes`. |
| Hinweis (Warnung) ohne Tageskurse | Rückfall auf Jahresauflösung | «Keine ausreichenden täglichen Kursdaten vorhanden — der Backtest wird auf jährlicher Auflösung gerechnet.» (Anweisung «Tageskurse in der Administration pflegen.» nur in `advisor_notes`). |
| `return_basis` | Daten ohne Basisangabe (Tageskurse) | Renditebasis der Kursdaten nicht hinterlegt: ob Dividenden und Erträge enthalten sind, ist nicht belegt. |
| `resolution` | jährlich / täglich | Auflösung: Jahresrenditen je Kalenderjahr. / Auflösung: tägliche Schlusskurse. |
| `drawdown_basis` | jährlich | Jahresend-Drawdown: auf Jahresendwerten berechnet; Verluste innerhalb eines Jahres sind nicht erfasst und können grösser sein. |
| `drawdown_basis` | täglich | Max. Drawdown auf Tageswerten berechnet. |
| `method_limits` (H-311 WM-09) | immer | Rückschau: Die heute festgelegten Strategiegewichte werden rückwirkend auf die Vergangenheit angewendet. Transaktions- und Rebalancingkosten sind nicht abgezogen; Steuern des Anlegers sind nicht berücksichtigt. |
| Kennzahl-Bezeichnung (H-294) | jährlich / täglich | «Jahresend-Drawdown» / «Max. Drawdown (Tageswerte)» in Kennzahlen-Tabelle von App und PDF. |
| Nicht messbare Kennzahl (H-294, C294-03) | Wert `None` | «nicht messbar» plus Grund (Engine `metrics_status.message`, sonst «Für diese Kennzahl liegen nicht genügend Beobachtungen vor.»). Nie 0 %, 0.00 oder «0 Mt.». |

## Datenquelle je Renditereihe (H-306, CIO-Punkt)

Status: **Owner-/Rechtsfreigabe ausstehend.** Quelle: `core/customer_terms.py` (`data_source_notice`, `NOTICE_PROXY_METHOD`), neutrale Proxy-Namen in `services/market_data/return_provenance.py` (`PROXY_NEUTRAL_NAMES`, keine Marken). Hinweis-Schlüssel `data_source` (nach `return_basis`); gilt in JSON/App (`required_notices`, `data_source_series`), Backtest-PDF und Depotcheck-PDF.

| Wann | Text |
|---|---|
| je Reihe mit Gewicht | ‹Anlageklasse›: Ersatzreihe ‹neutraler Name› (‹Ursprungswährung›), ungesichert in ‹Referenzwährung› umgerechnet / ohne Umrechnung |
| Reihe ohne Standard-Proxy | ‹Anlageklasse›: erfasste Renditereihe (‹Währung›), … |
| alle Ersatzreihen Indexfonds (H-318a F-2) | Die Ersatzreihen sind Renditen börsengehandelter Indexfonds (nach deren laufenden Fondskosten), keine Indexwerte. Die Ersatzreihen bilden nicht die Anlageklassen des Mandats in ‹Referenzwährung› ab. |
| einige Ersatzreihen Indexfonds | Renditen börsengehandelter Indexfonds (nach deren laufenden Fondskosten), keine Indexwerte: ‹Anlageklassen›. Die Ersatzreihen bilden nicht … ab. |
| Ersatzreihen ohne Indexfonds (z. B. Sub-Anlageklassen, Zinssatzreihen) | Die Ersatzreihen sind repräsentative Marktreihen je Anlageklasse. Die Ersatzreihen bilden nicht … ab. |
| keine Herkunftsangabe | Datenquellen der Renditereihen nicht hinterlegt. |

Neutrale Namen: Aktien Welt (Industrieländer); Anleihen USA (Gesamtmarkt, Investment Grade); Immobilienaktien USA (REIT); Gold; Geldmarkt USA (Staatspapiere 1–3 Monate).

Art der Ersatzreihe (H-318a F-2, `data_source_series[i][3]`, `series_provenance.*.proxy_kind`): `index_fund` = Standardreihe einer Hauptanlageklasse aus `annual_returns_backfill.DEFAULT_SYMBOL_MAP` bzw. den Tageskursen (`asset_class_price_backfill`), d. h. Kurse eines börsengehandelten Indexfonds; deren laufende Fondskosten sind im Kurs bereits enthalten. `market_series` = andere benannte Ersatzreihe (Sub-Anlageklassen mit Index- oder Fondsdaten, Zinssatzreihen). Ohne Art (ältere Ergebnisse) gilt der neutrale Text «repräsentative Marktreihen».

## Zeitraum, Teiljahre und Begriffe (H-318a F-3, F-5, F-8)

| Wann | Text |
|---|---|
| Zeitraum, Jahresmodus | ‹Beginnjahr›–‹Endjahr› |
| Zeitraum, Tagesmodus (`period_label`) | ‹Beginnjahr›–‹Endjahr› (Kurse ‹Basis-Kurstag›–‹letzter Kurstag›), z. B. «2015–2024 (Kurse 09.01.2015–19.12.2024)» |
| Tagesmodus, Rand-Jahr unvollständig (Basis nach dem 1. Januar bzw. letzter Kurstag vor dem 28. Dezember) | Teiljahre: ‹Jahr› (ab ‹Datum›) / (bis ‹Datum›). Für diese Jahre liegen nicht alle Kurstage vor; ihre Rendite gilt nur für den genannten Abschnitt (nicht annualisiert) und zählt weder als bestes oder schlechtestes Jahr noch zum Anteil positiver Jahre. Die CAGR rechnet über die exakte Laufzeit vom ersten bis zum letzten Kurstag. |
| Pfad mit Rückführung (PDF, App) | «Jährliche Rückführung auf die Strategie» (Kurzform in Reihen: «jährliche Rückführung») |
| Pfad ohne Rückführung (nur App) | «Kaufen und Halten (ohne Rückführung)» (Kurzform: «Kaufen und Halten, ohne Rückführung») |
| Methodik im PDF | Berechnung: jährliche Rückführung auf die Strategie, d. h. die Gewichte werden zum Jahresende auf die SOLL-Quote zurückgesetzt (im Dokument gezeigt). Die Variante «Kaufen und Halten (ohne Rückführung)» lässt die Gewichte frei laufen und ist hier nicht dargestellt. |
| Nachkommastellen (`metric_display_decimals`) | Gesamtrendite 1, CAGR 2, Volatilität 2, Drawdown 1, bestes/schlechtestes Jahr 1, Anteil positiver Jahre 0 – App und PDF gleich. |

## «nicht messbar» mit Grund (H-306, nach Rechenkern-PR #1146)

Kennzahlen ohne Wert zeigen «nicht messbar: ‹Gesamtgrund› ‹Grund je Kennzahl›» (aus `metric_notes`). A/B-Vergleich: «nicht messbar» statt Sharpe 0, Grund `AB_SHARPE_NOT_MEASURABLE`: «Sharpe-Ratio nicht messbar: Für diese Strategie liegt kein risikofreier Satz in den Kapitalmarktannahmen vor.»

### Rauschgrenze der Sharpe-Ratio (A1201c-04, H-389)

Die Jahresrenditen sind auf q = 10^-6 bp gespeichert (`RETURN_BPS_DECIMALS = 6`,
`SHARPE_RESOLUTION_BPS` in `services/backtest_strategy.py`). Je Überrendite
e_t = r_t − rf_t ist der Rundungsfehler höchstens q. Eine Streuung allein aus
Rundung hat deshalb Σ(e_t − ē)² ≤ n · q² (n = Anzahl Perioden).

- Regel: Liegt die exakte Quadratsumme (Brüche der gespeicherten Werte, nie
  Gleitkomma) bei oder unter n · q², ist die Streuung nicht von der Rundung
  unterscheidbar. Die Sharpe-Ratio ist dann «nicht messbar» mit Grund, nie
  ein absurder Wert (vorher z. B. rund 710 Mio. bei Streuung 1e-6 bp).
- Darüber rechnet die Kennzahl wie bisher: Mittel(e) / Std(e) · √(Perioden p.a.).
- Belege: `tests/test_pk36d_a1201c_review.py` (Grenze genau und knapp darüber).

## Stress-Szenarien: Währungsbasis (H-306 AUD-BT-11)

Status: **Owner-/Rechtsfreigabe ausstehend.** Quelle: `core/customer_terms.py` (`STRESS_CURRENCY_NOTE`). Gilt in API (`GET /mandates/{id}/backtest/stress-replays`: `reference_currency`, `scenario_return_currency = "local_index_currency"`, `currency_converted = false`, `currency_note`), App (Fusszeile der Stress-Tabelle), Beratungsbericht (JSON und PDF, Sektion «Historische Stress-Szenarien») und Depotcheck-PDF.

| Wann | Text |
|---|---|
| immer, mit Referenzwährung des Mandats | Szenariorenditen in Lokalwährung der Referenzindizes des Ares-Szenariokatalogs, nicht in ‹Währung› umgerechnet; Währungseffekte gegenüber ‹Währung› sind nicht enthalten. |

Die Szenariozahlen selbst bleiben unverändert (keine Umrechnung im Darstellungs-PR). Ob die Katalogwerte in die Referenzwährung umgerechnet werden sollen, ist eine Rechenkern-Frage (an den Rechenkern-PR gemeldet).

## Gebühr je Vergleichsseite (H-316, Owner-Konzept H-315)

Status: **Owner-/Rechtsfreigabe ausstehend.** Quelle: `core/fee_agreement.py` (H-316-Block). Gilt in API (`benchmark_side_fee`, `comparison_equivalence` im Backtest-Ergebnis; `cost_comparison` im Depot-Check; `comparison_label` der Prognose), App, Beratungsbericht und PDFs. Der Satz zur Gleichwertigkeit wird an den Pflichthinweis «Kosten» angehängt.

| Wann | Text |
|---|---|
| beide Seiten mit Gebühr | Beide Seiten nach Vermögensverwaltungsgebühr: ‹Seite› ‹Satz›, ‹Seite› ‹Satz›. ‹Abzugskonvention› |
| eine Seite ohne Gebühr | Vergleich nicht gleichwertig: ‹Seite› vor Gebühren. Die Differenz ist kein Ergebnis nach Gebühren beider Seiten. |
| Benchmark mit Produktkosten | Produktkosten (TER) des Benchmarks ‹x› % p.a. offengelegt, nicht abgezogen (beide Reihen sind Indexreihen vor Produktkosten). |
| Prognose ohne Gebühr des heutigen Anbieters | IST mit derselben Mandatsgebühr wie SOLL gerechnet; die Vermögensverwaltungsgebühr des heutigen Anbieters ist nicht erfasst. … |

Ohne Gleichwertigkeit erscheint in keinem Kanal «netto», «Mehrwert», «Outperformance» (Wächter `tests/test_h316_comparison_wording.py`). MWST: Abzug = Satz × (1 + MWST). Produktkosten (TER) werden nie zusätzlich abgezogen.

## Abhängigkeiten

- Währung (D1, BT-01) und Kostenbasis aus der Gebührenvereinbarung (D2, BT-02) liefert die Engine (`return_currency`, `fx_conversion.converted_currencies`, `fee_basis`). Solange diese Felder fehlen, zeigen PDF, JSON und App den ehrlichen Fallback («ohne Umrechnung», «vor Gebühren»). Es wird kein «netto» behauptet.
- Der Methodentext im PDF nennt keine feste Datenwährung mehr. Bisher stand dort «Gesamtrendite in US-Dollar», auch wenn die Beträge in CHF ausgewiesen waren.

## Zu klären durch Owner/Recht

1. Wortlaut aller Texte, insbesondere «simuliert/hypothetisch» und die Kostenformulierung.
2. ~~Kostenvergleich ohne Vereinbarung im Kunden-PDF~~ — entschieden am 21.12.: D2 gilt strikt. Der Block «Brutto und netto nach Kosten» erscheint nur mit `fee_basis == "fee_agreement"`.
3. Ob die Hinweise zusätzlich im Disclaimer-Abschnitt stehen müssen.
