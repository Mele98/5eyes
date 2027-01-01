# Gebührenstaffel: Währung und Grenzen (H-329/H-336)

Stand 27.12.2026. Gilt für die Gebührenstaffel der Gebührenvereinbarung (Admin-Maske «Gebührenvereinbarung», Feld `schedule`).

## Regel

- Die Staffel ist in genau einer Währung vereinbart (`schedule.currency`, Standard CHF). Schwellen, Mindest- und Pauschalgebühr sind Beträge in dieser Währung.
- Die Staffel gilt nur für Mandate mit derselben Referenzwährung (`mandate.base_currency`). Ares rechnet die Beträge nie in eine andere Währung um.
- Bei anderer Referenzwährung ist das Verhalten fail-closed, mit dem Grund `FEE_SCHEDULE_CURRENCY_MISMATCH` in jedem Kanal:

| Kanal | Verhalten bei anderer Referenzwährung |
|---|---|
| Kostenausweis | kein Ausweis; «ausstehend» mit `pending_reason_code` und Kundentext |
| Backtest (Jahres- und Tagesmodus) | Strategie vor Gebühren; `fee_schedule_not_applied`; Grund in Warnung und im Kopf des PDF |
| Prognose, Monte Carlo, Optimierer, Zielsensitivität, manuelle Zielallokation | Kostenbasis «vor Mandatsgebühren (…)» mit Grund |
| A/B-Vergleich | kein Nettowert der Seite (`fee_reason_code`) |

## Grenze für den Betrieb

Die Gebührenvereinbarung gehört zur Hauspolitik der Firma und ist für alle Mandate dieselbe. Eine Firma mit Staffel und Mandaten in mehreren Referenzwährungen erhält deshalb für die Mandate in der anderen Währung keinen Kostenausweis mit Staffel. Backtest und Prognose rechnen dort vor Gebühren.

Das ist bewusst so gewählt, damit keine Umrechnung zu einem Stichtagskurs als vereinbarte Gebühr ausgewiesen wird. Wer Mandate in mehreren Währungen betreut, vereinbart für diese Firma einen linearen Satz (gilt in jeder Währung) oder führt die Staffel in der Währung der Mehrheit der Mandate. Eine Staffel je Währung ist als spätere Erweiterung vorgesehen.

Der Staffel-Editor weist unter dem Feld «Währung der Beträge» auf diese Grenze hin.

## Backtest: Feld `benchmark_net_bps`

In `annual_table.rows` steht `benchmark_net_bps` für die Benchmark-Rendite auf der Netto-Seite des Vergleichs. Hat der Benchmark keine eigene Gebühr (Index vor Kosten), ist der Wert gleich `benchmark_gross_bps` und als «Benchmark vor Gebühren» beschriftet. In diesem Fall ist der Vergleich nicht gleichwertig (`comparison.net_equivalent = false`), und `active_net_bps` ist `null`. Der Schlüssel bleibt aus Gründen der API-Stabilität bestehen; die Bedeutung ist im OpenAPI-Schema beschrieben.
