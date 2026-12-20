# ADR-016 – Selbstbetrieb durch Institute und Integration über offene Standards

**Status:** Accepted (Architektur); Betriebswerte offen, siehe Register
**Datum:** 2026-12-06
**Sprint:** H-226 B0 (Bank-Selbstbetrieb, Grundlagen)

## Kontext

Ares soll in der Infrastruktur einer Bank oder eines Vermögensverwalters
betrieben und an deren Identitäts-, Kunden- und Depotlandschaft angebunden
werden. Der heutige Stand ist ein Desktop- und Kleinserverprodukt. Er hat
belastbare Bausteine (RLS, Auditkette, Health, OpenAPI, SBOM), aber keinen
eigenen Server-Betriebsmodus, keine Maschinenidentität, keinen
Integrations-Datenvertrag, keine externe Schlüsselhaltung und keine
replizierbare Job-Koordination.

Viele Werte, die für den Betrieb nötig sind, gehören nicht Ares, sondern dem
Institut, dem Owner oder der Rechtsberatung: Token-Laufzeiten, Rate-Limits,
Aufbewahrung, Serviceziele, Schlüsselprovider. Würde Ares hier Standardwerte
setzen, hätte es Sicherheits- oder Fachentscheide erfunden.

## Entscheidung

| Nr | Entscheid |
|---|---|
| E1 | **PostgreSQL ist die einzige Server-Datenbank.** SQLite bleibt Desktop, Test und Migrationsquelle. Entfernte Verbindungen nur mit `sslmode=verify-full`. |
| E2 | **Drei Prozessarten:** zustandsloses Web ohne Scheduler und ohne DDL, Worker mit DB-Lease und Fencing, einmaliger Migrator mit eigenem Konto. |
| E3 | **Mensch und Maschine sind getrennte Principal-Arten.** Ein Maschinenzugang ist nie ein künstlicher Benutzer und nie eine H-180-Rolle. Maschinen erhalten Scopes (`clients:read`, `holdings:import` …), Menschen H-180-Rollen. |
| E4 | **Menschen melden sich über OIDC an** (Authorization Code mit PKCE). SAML wird im Identitätsbroker des Instituts auf OIDC normalisiert. Kein automatischer Rückfall auf lokale Anmeldung. Bindung an Issuer + Subject, nie an E-Mail. |
| E5 | **Maschinen nutzen OAuth Client Credentials** mit asymmetrischer Clientauthentisierung und sendergebundenen Tokens; keine Refresh-Tokens. Die genaue FAPI-2.0-Variante ist ein Deploymentprofil. |
| E6 | **Eigene, versionierte Integrations-API `/api/v1`** mit eingefrorenem OpenAPI-3.1-Vertrag, Fehlern nach RFC 9457, ETag/If-Match und Idempotency-Key als lokal versioniertem Ares-Vertrag (der IETF-Text ist ein Entwurf). Die interne API wird nicht umbenannt und erhält keine öffentliche Zusage. |
| E7 | **Der Mandant kommt aus der Vertrauensbindung** (registrierter Client oder geprüfte Identitätszuordnung), nie aus einem Request-Parameter. |
| E8 | **Die bestehenden Fachservices bleiben die einzige Schreibautorität.** Integrationsrouten durchlaufen dieselben Gates, Reason-Codes, Audit-, Staleness- und RLS-Pfade wie die Oberfläche. Adapter schreiben nie direkt in Tabellen und enthalten keine Fachregeln. |
| E9 | **Datenhoheit je Feldgruppe**, nicht „Master gewinnt“. Drei Klassen: `ares_exclusive`, `external_claim`, `connector_matrix`. Register: `ares-backend/config/bank_data_authority.json`. |
| E10 | **Fremd-IDs in eigener Zuordnungstabelle** mit Sync-Ledger, eindeutig je (Tenant, Connector, Objekttyp, Fremd-ID), nie mandantenübergreifend auflösbar. |
| E11 | **Import verändert keine versiegelte Vergangenheit.** Signierte, publizierte, archivierte und auditierte Stände bleiben; neue Daten erzeugen neue Versionen oder STALE. Löschungen im Quellsystem öffnen einen Fall, keine physische Löschung. |
| E12 | **Ereignisse:** CloudEvents-Umschlag, Outbox in derselben Transaktion wie die Fachänderung, mindestens-einmal-Zustellung, asymmetrische Signatur bevorzugt, kein Personendatum im Ereignis. |
| E13 | **Schlüssel:** externer KEK-Provider (HSM, KMIP oder genehmigter KMS-Adapter) mit Schlüsselversion, Rotation und Rewrap; kein Klartext-KEK in Ares; Ausfall sperrt. |
| E14 | **Betriebswerte werden nicht erfunden.** Jeder externe Wert steht im Register `ares-backend/config/bank_operating_values.json` mit Entscheidungsträger und Reason-Code; fehlt er, sperrt die abhängige Funktion typisiert, soweit Ares den Wert technisch prüfen kann; das Register weist je Wert aus, ob eine Sperre besteht (`enforcement`) oder ob der Nachweis organisatorisch beim Institut liegt (K-29). |
| E15 | **Branchenspezifische API-Profile sind optionale Adapter.** Sie werden erst nach belegter Version, Abdeckung, Lizenzlage und Pilotmapping aktiviert und sind nie das interne Domänenmodell. |
| E16 | **Zulassungsgates (fail-closed):** echte Kundendaten eines Instituts erst nach abgeschlossenem **B5** (B0–B5: Serverbetrieb, Schlüsselprovider, Menschen- und Maschinenidentität, Integrationskernel mit Fremdzuordnung und Sync-Ledger). Importe aus Fremdsystemen erst nach abgeschlossenem **B6**. Menschen nur über B3, Maschinen nur über B4; kein Ausweichen über den jeweils anderen Pfad. Maschinenlesbar: `admission_gates` in `bank_threat_model.json`. |
| E17 | **Ares ist Resource Server für Maschinen** (B4a). Tokens stellt der Autorisierungsserver des Instituts aus (Client Credentials mit `private_key_jwt`, keine Refresh-Tokens, JWT-Profil RFC 9068). Ares prüft sie gegen die hinterlegten öffentlichen Schlüssel (JWKS ohne Netzabruf, mehrere `kid` für Rotation) und verlangt Senderbindung; im Release enthalten ist DPoP (RFC 9449), mTLS-gebundene Tokens (RFC 8705) folgen in B4b. Der Mandant kommt nur aus der Ares-Registrierung des Clients, nie aus Token oder Anfrage. |
| E18 | **Ares ist Relying Party des Identitätsdienstes** (B3a): OIDC Authorization Code mit PKCE (S256), Client-Authentisierung `private_key_jwt`, ID-Token gegen hinterlegtes JWKS. Konto nur über (Issuer, Subject), Rolle nur aus stabilen Gruppen-IDs der freigegebenen Abbildung, MFA-Nachweis über `acr`. Mit aktivem Unternehmens-Login sind lokale Anmeldewege gesperrt, ausser einem Plattform-Notfallkonto, wenn das Institut es zulässt (`idp.emergency_accounts`). SCIM (B3b) ist ein Maschinenpfad mit Scope `identities:provision`: Anlegen und Deaktivieren, nie Rollen; Massen-Deaktivierungen begrenzt. Rückkanal-Abmeldung folgt. |
| E19 | **RLS-Sitzungsvariablen nur für Ares-Prozesse** (B5d, AC-65): Jede RLS-Policy verlangt zusätzlich `ares_rls_session_trusted()`, eine Funktion des Tabellen-Owners (SECURITY INVOKER, fester Suchpfad, `pg_catalog.pg_has_role` qualifiziert, als InitPlan einmal je Abfrage). Sie prüft die Mitgliedschaft in der Vertrauensrolle `<p>_runtime` (app, worker, owner). Der Migrator bindet sie an `DB_RLS_TRUST_ROLE`; Web und Worker starten nur mit exakter Bindung und eigener Mitgliedschaft. Ausserhalb des Serverprofils bleibt sie ungebunden (`SELECT true`). |

## Konsequenzen

- Reihenfolge laut H-226: B0 → B1 → B2 → B4 → B5 → B6/B7 → B8 → B9; B3
  parallel zu B4 nach B2.
- E13 gilt ohne Ausnahme: Beim Ausfall des Schlüsselproviders bleibt der
  Fachzugriff gesperrt. Der normale Cache entpackter Daten-Schlüssel ist ein
  eigener Betriebswert (`kms.dek_cache_policy`), keine Ausfallfrist.
- Das Bedrohungsmodell (`ares-backend/config/bank_threat_model.json`)
  ordnet jedem Missbrauchsfall eine Gegenmassnahme und ein Paket zu. Ein
  Paket gilt erst als abgeschlossen, wenn seine Fälle einen Negativtest als
  Nachweis tragen.
- Rechtliche Einordnung, Auslagerungsklassifikation, Aufbewahrung,
  Serviceziele und Bankvorgaben bleiben externe Entscheide.
- Die Desktop-Variante bleibt unverändert; der Serverbetrieb ist ein eigenes
  Profil.
- Übersicht für Institute: `docs/bank/README.md`.
