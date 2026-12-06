# Ares im Selbstbetrieb durch ein Institut

Stand: 2026-12-06 (H-226 B0). Dieses Dokument richtet sich an Architektur,
Informationssicherheit, Betrieb und Compliance eines Instituts, das Ares in
der eigenen Infrastruktur betreiben und an eigene Systeme anbinden will.

**Status:** Architekturgrundsätze gemäss ADR-016, Umsetzung in Paketen B1–B9.
Die Verantwortungsmatrix (§4) ist ein **Vorschlag** bis zur Freigabe durch
Owner und Institut (`governance.responsibility_matrix_approval`).

**Zulassungsgates (ADR-016 E16):** echte Kundendaten eines Instituts erst nach
abgeschlossenem B5 (Integrationskernel mit Fremdzuordnung und Sync-Ledger),
Importe aus Fremdsystemen erst nach abgeschlossenem B6. Menschen nur über B3,
Maschinen nur über B4. Vorher ist der Selbstbetrieb nur mit synthetischen
Testdaten zulässig.

## 1. Bausteine

| Baustein | Quelle |
|---|---|
| Grundsatzentscheide E1–E16 | `docs/adr/ADR-016-bank-selbstbetrieb-integration.md` |
| Betriebswerte des Instituts | `ares-backend/config/bank_operating_values.json` |
| Datenhoheit je Feldgruppe | `ares-backend/config/bank_data_authority.json` |
| Bedrohungsmodell und Missbrauchsfälle | `ares-backend/config/bank_threat_model.json` |
| Prüfung der Register | `ares-backend/tests/test_h226_b0_bank_foundations.py` |

Die Register sind maschinenlesbar und die einzige Quelle. Dieses Dokument
erklärt sie, wiederholt aber keine Einzelwerte.

## 2. Zielbild und Vertrauensgrenzen

```text
 Identitätsdienst ─(TB-02 OIDC)──┐            Verzeichnisdienst ─(TB-03 SCIM)─┐
                                 v                                            v
 Mitarbeitende ─(TB-01)──> [ Web-Replikate ]  <──(TB-04 mTLS + OAuth)── CRM / Kernsystem
                                 │   /api/v1 Command Layer                    ^
                                 │   Fachservices · Gates · RLS · Audit       │
                                 v                                            │
                         [ PostgreSQL ] <─(TB-06)── [ Worker ] ──(TB-05 signierte Webhooks)
                                 ^                       │
                         [ Migrator, einmalig ]          │
                                                         v
            Schlüsselprovider (TB-07)    SIEM / Telemetrie (TB-08)
            Betrieb & Support (TB-09)    Build & Registry (TB-10)
```

Jede Grenze TB-01 bis TB-10 hat im Bedrohungsmodell mindestens einen
Missbrauchsfall mit Gegenmassnahme und Bau-Paket.

## 3. Prozessarten

| Prozess | Aufgabe | Rechte |
|---|---|---|
| Web | Benutzeroberfläche, interne API, `/api/v1` | App-Rolle, kein DDL, keine Scheduler |
| Worker | Outbox, Importjobs, Betriebsjobs | Worker-Rolle, DB-Lease mit Fencing |
| Migrator | Schemaänderung pro Release (Expand/Contract) | Migrator-Rolle, nur im Deployment-Job |

## 4. Verantwortungen (Vorschlag, nicht freigegeben)

| Thema | Ares-Lieferant | Institut |
|---|---|---|
| Fachlogik, Gates, Auditkette, RLS-Richtlinien | verantwortlich | prüft |
| Container-Image, SBOM, Provenienz, Sicherheitsupdates | verantwortlich | prüft und rollt aus |
| Infrastruktur, Netz, Cluster, Datenbankplattform | berät | verantwortlich |
| Backup, PITR, Replikation, Failover | liefert Restore-Probe | verantwortlich |
| Identitätsdienst, Gruppen, MFA-Richtlinie | liefert Abbildung | verantwortlich |
| Schlüsselprovider, Schlüsselzeremonie, Dual Control | liefert Schnittstelle | verantwortlich |
| Betriebswerte im Register | stellt Felder und Sperren | entscheidet und belegt |
| Rechtliche Einordnung, Aufbewahrung, Auslagerung | – | verantwortlich (mit Rechtsberatung) |
| Zugriff des Lieferanten auf die Installation | nur nach Freigabe | entscheidet |

Die Zuordnung ist eine vorgeschlagene Betriebsaufteilung, keine Zusage. Sie
wird erst mit Evidenz zu `governance.responsibility_matrix_approval`
verbindlich.

## 5. Betriebswerte

Das Register enthält absichtlich keine Werte. Jeder Eintrag nennt, wer
entscheidet (`institute`, `owner`, `legal`, `owner_and_institute`), wofür
der Wert dient und welcher Reason-Code sperrt, solange er fehlt. Ein Institut
liefert die Werte in seiner Installation zusammen mit einer
Evidenzreferenz (z. B. Richtliniennummer). Ares übernimmt keinen Wert
stillschweigend.

## 6. Datenhoheit

- `ares_exclusive`: Beratung, Risikoprofil, Planung, KYC-Entscheide,
  signierte Dokumente, Auditkette, Produktzulassung. Fremdsysteme lesen über
  den Export, schreiben nie.
- `external_claim`: KYC-Angaben aus dem Kernsystem werden als Behauptung mit
  Quelle, Zeitpunkt, Gültigkeit und Evidenz übernommen. Sie ersetzen keine
  Freigabe in Ares.
- `connector_matrix`: Stammdaten, Beziehungen, Positionen, Kurse. Je
  Connector wird pro Feld vereinbart, wer führt. Ohne Freigabe: Quarantäne.
- Konten/Depots und Transaktionen sind eigene Gruppen mit
  `model_status=planned`: Das kanonische Modell entsteht in B6; bis dahin
  sperrt jeder Fremdwert (`IMPORT_MODEL_PENDING`).

Konflikte, Tombstones, veraltete Quellversionen und unbekannte Kombinationen
haben feste Regeln mit eigenem Reason-Code; die Auffangregel ist immer
Quarantäne.

## 7. Bedrohungsmodell

STRIDE je Vertrauensgrenze: Jede Grenze deckt alle sechs Klassen ab, entweder
mit Missbrauchsfällen oder mit einer begründeten Disposition
(`stride_dispositions`, mit Verweis auf die tragenden Fälle). Status
`existing` heisst: Gegenmassnahme gebaut und durch die genannten
Testfunktionen (`evidence_tests`) belegt. Status `planned` heisst: wird im
genannten Paket mit Negativtest geschlossen. Ein Paket ist erst abgeschlossen,
wenn alle seine Fälle auf `existing` stehen.

## 8. Was dieses Dokument nicht ist

Keine Rechtsberatung, keine Zusage von Serviceleveln, keine Konformitäts-
bescheinigung für OIDC, SCIM oder FAPI. Konformität wird erst mit den
jeweiligen Testberichten in B3, B4 und B9 behauptet.

Technischer RC noch nicht vorbereitet – NO-GO für echte Kunden.
