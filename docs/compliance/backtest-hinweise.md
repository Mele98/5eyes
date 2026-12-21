# Pflichthinweise Strategie-Backtest (H-292 BT-07, Entscheid D5)

Status: **Owner-/Rechtsfreigabe ausstehend.** Die Texte unten sind ein Vorschlag vom 21.12.2026. Sie gelten im Backtest-PDF (Hauptseite unter der Meta-Zeile), im JSON (`required_notices` von `GET /mandates/{id}/backtest/strategy`) und in der App (Backtest-Dialog, Meta-Zeile). Eine Quelle: `ares-backend/services/backtest_notices.py`. Texte nur dort ändern und diese Liste nachführen.

| Schlüssel | Wann | Text |
|---|---|---|
| `simulated` | immer | Simulierte, hypothetische Wertentwicklung auf Basis historischer Indexdaten – keine tatsächlich erzielte Rendite. |
| `past_performance` | immer | Frühere Wertentwicklung ist kein verlässlicher Indikator für künftige Ergebnisse. |
| `costs` | keine Kosten | Wertentwicklung vor Gebühren (brutto). |
| `costs` | Kosten aus der Gebührenvereinbarung (`fee_basis = "fee_agreement"`, D2) | Wertentwicklung nach Gebühren gemäss Vereinbarung (‹x.xx %› p.a.); die Wertentwicklung vor Gebühren steht im Kostenvergleich. |
| `costs` | Kosten ohne Vereinbarung | Wertentwicklung vor Gebühren (brutto). Der Kostenvergleich zeigt zusätzlich angenommene Kosten von ‹x.xx %› p.a.; eine Gebührenvereinbarung ist nicht hinterlegt. |
| `currency` | umgerechnet (D1) | Renditen in ‹Währung› umgerechnet, Währungsrisiko ungesichert. |
| `currency` | Daten bereits in Referenzwährung | Renditen in ‹Währung›, keine Währungsumrechnung erforderlich. |
| `currency` | Umrechnung nicht belegt | Renditen der Indexdaten ohne Umrechnung in ‹Währung›; Währungseffekte sind nicht berücksichtigt. |
| `resolution` | jährlich / täglich | Auflösung: Jahresrenditen je Kalenderjahr. / Auflösung: tägliche Schlusskurse. |
| `drawdown_basis` | jährlich | Maximaler Verlust auf Jahresendwerten berechnet; Verluste innerhalb eines Jahres sind nicht erfasst und können grösser sein. |
| `drawdown_basis` | täglich | Maximaler Verlust auf Tageswerten berechnet. |

## Abhängigkeiten

- Währung (D1, BT-01) und Kostenbasis aus der Gebührenvereinbarung (D2, BT-02) liefert die Engine (`return_currency`, `fx_conversion.converted_currencies`, `fee_basis`). Solange diese Felder fehlen, zeigen PDF, JSON und App den ehrlichen Fallback («ohne Umrechnung», «vor Gebühren»). Es wird kein «netto» behauptet.
- Der Methodentext im PDF nennt keine feste Datenwährung mehr. Bisher stand dort «Gesamtrendite in US-Dollar», auch wenn die Beträge in CHF ausgewiesen waren.

## Zu klären durch Owner/Recht

1. Wortlaut aller Texte, insbesondere «simuliert/hypothetisch» und die Kostenformulierung.
2. Ob der Kostenvergleich bei angenommenen Kosten ohne Vereinbarung im Kunden-PDF bleiben darf. Er heisst seit BT-06 «Brutto und netto nach Kosten».
3. Ob die Hinweise zusätzlich im Disclaimer-Abschnitt stehen müssen.
