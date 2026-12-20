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

### Start im Serverprofil (B1)

Konfiguration ausschliesslich über Umgebung oder Secret-Mount. Gemeinsam für
alle Prozesse: `SERVER_PROFILE=true`, `DATABASE_URL` (PostgreSQL, entfernt nur
mit `sslmode=verify-full`), `DEPLOYMENT_MODE`, `DB_POOL_SIZE`,
`DB_MAX_OVERFLOW`, `DB_CONNECT_TIMEOUT_SECONDS`, `DB_STATEMENT_TIMEOUT_MS`,
`DB_LOCK_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`, `KEK_PROVIDER` (B2). Fehlt einer dieser
Betriebswerte, startet kein Prozess (Sperrcode aus dem Register).

| Prozess | Start | Verhalten |
|---|---|---|
| Migrator | `PROCESS_ROLE=migrator python scripts/server_migrate.py` | einziger DDL-Pfad; Exit 0 mit Revision |
| Web | `PROCESS_ROLE=web uvicorn main:app` | prüft Schema-Revision und RLS ohne DDL; Rolle mit Ownership, Superuser oder BYPASSRLS wird abgewiesen |
| Worker | `PROCESS_ROLE=worker python scripts/server_worker.py` | kein HTTP; höchstens ein aktiver Worker je Schema (`WORKER_LEASE_HELD`) |

In Produktion zusätzlich Pflicht (sonst scheitert schon die
Konfigurationsprüfung beim Start): `CORS_ORIGINS` (JSON-Liste mit genau der
öffentlichen Adresse, z. B. `["https://ares.bank.example"]`; der
Entwicklungsstandard mit `localhost` wird abgewiesen),
`STRICT_TENANT_ISOLATION=true`, `ERASURE_JOURNAL_DIR`,
`ERASURE_JOURNAL_HEAD_DIR` und `ERASURE_JOURNAL_KEY` (Secret, Base64,
mindestens 32 Byte), `DB_RLS_TRUST_ROLE` sowie die Werte des
Schlüsselproviders (B2). `PUBLIC_BASE_URL` nennt dieselbe öffentliche Adresse
(Links in Einladungen nie aus dem Host-Header). `SERVE_MAIN_FRONTEND=true`
lässt Web die Oberfläche ausliefern; ohne den Wert bedient Web nur die API.

Das Wurzeldateisystem der Container ist nur lesbar. Drei Volumes sind deshalb
Pflicht: je ein persistentes, getrenntes Volume für `ERASURE_JOURNAL_DIR` und
`ERASURE_JOURNAL_HEAD_DIR` (ausserhalb der Datenbank und ihrer Sicherungen, der
Kopf WORM-geeignet) und ein nur lesbares Volume mit der PKCS#11-Bibliothek des
HSM-Herstellers (`KEK_PKCS11_LIBRARY` zeigt hinein).

Vorlage: [`deployment-beispiel.yaml`](deployment-beispiel.yaml). Der Test
`ares-backend/tests/test_k08_bank_deployment_example.py` setzt die Platzhalter
ein, bildet je Pod die Umgebung und führt damit die Konfigurationsprüfung des
Servers aus – fehlt in der Vorlage ein Pflichtwert oder ein Volume, ist er rot.

### Erstinstallation Schritt für Schritt

1. **Schlüssel im HSM erzeugen** (Institut, unter eigener Dual Control):
   AES-256, sensitiv, nicht exportierbar, Label `<präfix><version>`.
2. **Secrets und Volumes bereitstellen:** Datenbank-URL je Rolle,
   `TENANT_MASTER_KEK`, `SECRET_KEY`, `KEK_PKCS11_PIN`, `ERASURE_JOURNAL_KEY`;
   Volumes für Löschjournal, Journalkopf und HSM-Bibliothek.
3. **Datenbankrollen anlegen:** `scripts/provision_postgres_roles.py --phase roles`.
4. **Migrator starten** (Job `ares-migrate`). Bei der Erstinstallation legt er
   das Schema an und endet dann mit `KEK_VERSION_UNREGISTERED` – das ist hier
   erwartet: Die Schlüsselversion ist noch nicht registriert.
5. **Rechte vergeben:** `scripts/provision_postgres_roles.py --phase grants`.
6. **Schlüsselzeremonie** (einmalig, zwei Betriebspersonen, zwei getrennte
   Jobs): Vorlage
   [`erstinstallation-schluessel-beispiel.yaml`](erstinstallation-schluessel-beispiel.yaml),
   Regeln im Abschnitt «Schlüsselprovider (B2)» unter *Erstinstallation
   (Schlüsselzeremonie)*. Person A stellt den Antrag (`bootstrap-request`,
   die Ausgabe nennt `request_id`), Person B gibt ihn frei
   (`bootstrap-approve`). Jede Person legt nur ihr eigenes Code-Secret an.
7. **Migrator erneut starten:** Er prüft die registrierte Version am HSM,
   verpackt die Schlüssel und legt das Löschjournal an (Exit 0).
8. **Web und Worker ausrollen.** Web prüft beim Start Schema, RLS und den
   Prüfumschlag der Schlüsselversion.
9. **Aufräumen:** die beiden Jobs der Schlüsselzeremonie, die beiden
   Code-Secrets und `KEK_BOOTSTRAP_POLICY` entfernen. Die Erstregistrierung
   ist ab jetzt dauerhaft gesperrt; jede weitere Schlüsselversion (Rotation)
   braucht den Vier-Augen-Entscheid zweier angemeldeter Personen.

Während eines Rollouts nennt `SCHEMA_COMPATIBLE_REVISIONS` die zusätzlich
freigegebenen Schema-Revisionen der laufenden Version (Expand/Contract);
die Readiness migriert nie selbst.

### Dimensionierung: Web-Prozesse, Verbindungspool und PostgreSQL (E-4)

Grundlage ist die Lastprobe E-4 (Audit H-284, 15.12.2026): PostgreSQL 16 mit
FORCE RLS, ein Web-Prozess, 2 Firmen mit je 20 Mandaten. Gemessen wurde auf
einem Arbeitsplatzrechner. Die Zahlen sind Richtwerte, keine Serverwerte.

**Was die Probe gezeigt hat**

- *Generate ist Rechenzeit in einem Prozess.* Soll-Allokation und Empfehlung
  rechnen unter der Python-Prozesssperre. Ein Web-Prozess schafft rund
  0,12 Generates pro Sekunde, gleich ob 1 oder 4 Anfragen parallel laufen.
  Mehr parallele Anfragen verlängern nur die Antwortzeit (Soll-Allokation
  einzeln rund 8 s, bei 4 parallelen 35–50 s). Mehr Durchsatz gibt es nur
  über mehrere Web-Prozesse.
- *Generate hält seine Datenbank-Transaktion während der ganzen Rechenzeit
  offen.* PostgreSQL führt die Verbindung so lange als «idle in transaction»
  (gemessen bis 62 s). Beendet PostgreSQL solche Verbindungen früher, endet
  die Anfrage mit einem Serverfehler (500). Mit einem Wert von 20 s
  scheiterten 7 von 8 parallelen Generates; einzeln (5 s Rechenzeit) liefen
  sie durch.
- *Die Solver-Schranke zählt je Prozess.* `SOLVER_MAX_CONCURRENT` (Standard 4)
  begrenzt die gleichzeitigen Berechnungen der Soll-Allokation in einem
  Web-Prozess. Darüber antwortet Ares mit 429 und `Retry-After`.
- *Die Empfehlungs-Schranke zählt ebenfalls je Prozess.* `RECOMMENDATION_MAX_CONCURRENT`
  (Standard 4) begrenzt die gleichzeitigen Empfehlungs-Generates (Produktumsetzung)
  in einem Web-Prozess, getrennt von der Solver-Schranke. Darüber antwortet Ares
  ebenfalls mit 429 und `Retry-After`.

**Empfohlene Werte**

| Grösse | Empfehlung | Wo einstellen |
|---|---|---|
| Web-Prozesse | einer je Kern, den die Berechnung nutzen darf; je Prozess 0,5–0,9 GB Arbeitsspeicher | Anzahl Web-Replikate bzw. `uvicorn --workers` |
| Verbindungspool je Web-Prozess | 10 + 10 Überlauf | `DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10` |
| Wartezeit auf eine freie Verbindung | 10 s (Standard 30 s) | `DB_POOL_TIMEOUT_SECONDS=10` |
| `max_connections` in PostgreSQL | mindestens Web-Prozesse × 20 + 10 | `postgresql.conf` |
| Solver-Schranke bei mehreren Web-Prozessen | 1–2 je Web-Prozess | `SOLVER_MAX_CONCURRENT` |
| Empfehlungs-Schranke bei mehreren Web-Prozessen | 1–2 je Web-Prozess | `RECOMMENDATION_MAX_CONCURRENT` |
| `idle_in_transaction_session_timeout` | mindestens 120 s, oder für die App-Rolle abgeschaltet (0) | `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` bzw. Rolle in PostgreSQL |

Erläuterungen:

- **Web-Prozesse:** Gemeint sind die HTTP-Prozesse (`PROCESS_ROLE=web`),
  nicht der Worker für Hintergrundjobs. Davon läuft weiterhin höchstens einer
  je Schema.
- **Pool 10 + 10:** deckt 4 gleichzeitige Generates und daneben
  Empfehlungsläufe und PDFs mit Reserve. Eine Anfrage belegt zeitweise mehr
  als eine Verbindung (gemessen 13–14 Verbindungen bei 8 Clients).
  `DB_POOL_SIZE` und `DB_MAX_OVERFLOW` wirken nur im Serverprofil; ohne
  Serverprofil gilt der feste Standardpool 5 + 10.
- **Wartezeit 10 s:** Ist der Pool erschöpft, wartet eine Anfrage diese Zeit
  und endet dann mit einem Fehler. Mit 10 s kommt die Antwort zeitnah; der
  Client kann erneut anfragen.
- **`max_connections`:** 20 je Web-Prozess ist der volle Pool. Die 10 sind
  Reserve für Anmeldesperre, Migrator und Betrieb. Beispiel: 4 Web-Prozesse
  ergeben 90, gerundet 100.
- **Solver-Schranke:** Bei 4 Web-Prozessen mit dem Standardwert 4 dürften
  16 Berechnungen gleichzeitig laufen. Das sind mehr, als Kerne vorhanden
  sind, und die Antwortzeit steigt wie gemessen. Deshalb je Web-Prozess 1–2.
- **`idle_in_transaction_session_timeout`:**
  - Im Serverprofil setzt Ares den Wert aus
    `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` auf jeder Verbindung:
    `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=120000` oder höher. Der Wert 0 ist im
    Serverprofil nicht zulässig.
  - Ohne Serverprofil gilt die Vorgabe von PostgreSQL (Instanz, Datenbank
    oder Rolle). Für die App-Rolle lässt sie sich anheben oder abschalten:
    `ALTER ROLE <p>_app SET idle_in_transaction_session_timeout = '120s';`
    bzw. `= 0`.
  - `statement_timeout` ist dafür unkritisch: Die Probe hat keine lange
    Einzelabfrage gemessen.

**Einordnung der 120 s: befristete Betriebshilfe, keine Produktionsfreigabe**

Der Wert 120 s für `idle_in_transaction_session_timeout` ist eine befristete
Betriebshilfe. Er ist keine Produktionsfreigabe und keine Zusage einer
Antwortzeit. Er überbrückt, dass Generate seine Transaktion heute während
der ganzen Rechenzeit offen hält. Die Ursache behebt er nicht: Eine
Verbindung, die so lange «idle in transaction» steht, hält ihren Snapshot
und ihre Sperren, und PostgreSQL kann in dieser Zeit weniger aufräumen.

Die Betriebshilfe gilt, bis Generate ohne offene Transaktion rechnet. Vor
dem ersten Bankkunden muss nachgewiesen sein:

- Generate liest einen konsistenten Stand mit Mandant, Berechtigung,
  Fachversionen und Hash und beendet danach die Lesetransaktion.
- Gerechnet wird nur auf unveränderlichen Daten, ohne offene Transaktion.
- Beim Schreiben prüft eine kurze Transaktion Rechte, Version, Aktualität
  und Idempotenz erneut. Hat sich etwas geändert, antwortet Ares mit einem
  typisierten Konflikt und veröffentlicht nichts.
- API, Hintergrundjobs, Administration mit Reserve und Datenbank haben
  getrennte Budgets.
- Belegt sind: mehrere Web-Prozesse, Dauerlast, ein Ausfall zwischen
  Berechnung und Schreiben, die Cache-Invalidierung und die einmalige
  Ausführung der geplanten Jobs.

Ist das umgesetzt, wird der Richtwert neu festgelegt und dieser Abschnitt
ersetzt. Die Lastprobe lief mit einem Web-Prozess auf einem
Arbeitsplatzrechner. Aus ihr folgt keine Zusage für ein Service-Level.

**Warnung beim Start**

Der Web-Prozess liest beim Start den wirksamen Wert von
`idle_in_transaction_session_timeout` auf einer eigenen Verbindung. Ist er
grösser als 0 und kleiner als 120 s, steht eine Warnzeile im Log
(«Betriebswert pruefen: idle_in_transaction_session_timeout ist … ms»). Der
Start läuft weiter; der Wert bleibt ein Betriebswert des Instituts.

**Nicht gemessen**

- Mehrere Web-Prozesse und ein Reverse-Proxy davor. Die Faustregeln je
  Prozess stammen aus der Messung mit einem Prozess.
- Dauerlast über Stunden, echte Marktdaten und Mandate mit mehr als
  20 Positionen.

### Datenbankrollen (B1b)

`scripts/provision_postgres_roles.py` erzeugt das SQL der Rollenmatrix zur
Prüfung durch die DBA (Standard) oder führt es mit `--apply --admin-env NAME`
aus. Phase `roles` vor dem Migrator, Phase `grants` nach jedem Migratorlauf.

| Rolle | Anmeldung | Rechte |
|---|---|---|
| `<p>_owner` | nie | besitzt Schema und alle Objekte |
| `<p>_migrator` | ja | Mitglied von owner, arbeitet über `options=-c role=<p>_owner` |
| `<p>_app` / `<p>_worker` | ja | lesen/schreiben, kein DDL, kein CREATE im Schema |
| `<p>_runtime` | nie | Vertrauensrolle ohne eigene Rechte; Mitglieder: app, worker, owner |

**Vertrauensrolle (B5d, AC-65):**
- Die RLS-Policies werten die Sitzungsvariablen `app.tenant_id` und
  `app.rls_bypass` nur für Mitglieder von `<p>_runtime` aus. Eine andere
  Datenbankrolle, die das Institut später anlegt und berechtigt (zum Beispiel
  für Auswertungen), sieht und schreibt in den Tabellen unter RLS nichts, auch
  wenn sie die Variablen selbst setzt.
- `DB_RLS_TRUST_ROLE` (Pflicht im Serverprofil) nennt die Rolle. Der Migrator
  bindet die Prüffunktion daran und bricht ab, wenn die Rolle fehlt
  (`RLS_TRUST_ROLE_MISSING`) oder er selbst nicht Mitglied ist
  (`RLS_TRUST_ROLE_NOT_GRANTED`).
- Web und Worker starten nur mit exakter Bindung (`SERVER_RLS_TRUST_UNBOUND`)
  und eigener Mitgliedschaft (`SERVER_RLS_TRUST_NOT_GRANTED`).
- `<p>_runtime` nie an weitere Rollen vergeben.
- **Update auf ein Release mit B5d:** zuerst Phase `roles` erneut ausführen.
  Sie legt `<p>_runtime` an und vergibt sie in derselben Transaktion an app,
  worker und owner. Danach `DB_RLS_TRUST_ROLE` setzen und den Migrator starten.
  Fehlt die Rolle, bricht der Migrator vor jeder Änderung ab. Bereits laufende
  Prozesse behalten damit ihren Zugriff, weil ihre Rollen Mitglied sind, bevor
  die neuen Policies gelten.

Bewusst **keine Datenbankrolle für Personen** (Support, Prüfung, Export).
Lesen, Prüfen und Exportieren laufen über die App (Rollen und Audit); das
Betreiberkonto sieht keine Kundeninhalte. Direkte Plattformzugriffe
protokolliert das Institut (`ops.privileged_read_audit_policy`).

**Mandantentrennung aller Kundentabellen (B5f, AC-66, PG-002):**
- Die 30 Tabellen mit Kunden- oder Mandatsbezug, die bisher nur über ihre
  Eltern getrennt waren, tragen jetzt eine eigene `tenant_id` und stehen unter
  FORCE RLS. Dazu gehören zum Beispiel Ziele, Cashflows, Sorgfaltspflichten,
  Verträge, Risikoprofile und Empfehlungsläufe.
- Den Mandanten setzt die Datenbank aus dem Eltern-Datensatz. Ein fremder
  Eltern-Datensatz oder eine abweichend mitgegebene `tenant_id` wird
  abgewiesen (`PG002_TENANT_MISMATCH`).
- Altbestand wird beim Migratorlauf aus den Eltern gefüllt. Zeilen ohne
  Eltern bleiben gesperrt, das heisst unter RLS für niemanden sichtbar, und
  der Migrator meldet sie.
- Systempfade über alle Mandanten (Schlüssel-Umverpackung im Migrator,
  täglicher Kursabgleich der Positionen im Worker) laufen ausdrücklich im
  Operator-Bypass.

Alle Rollen sind NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE,
NOREPLICATION; `PUBLIC` hat keine Rechte. Der Migrator verweigert in
Staging/Produktion eine Superuser-Anmeldung und arbeitet nur, wenn die
wirksame Rolle das Schema besitzt. Passwörter oder Zertifikate verwaltet das
Institut ausserhalb des Skripts.

### Schlüsselprovider (B2)

Im Serverprofil ist ein Schlüsselprovider Pflicht (`KEK_PROVIDER`,
Institutsentscheid `kms.provider_type`). Verpackt werden die Kundenschlüssel
des PII-Tresors und die Mandantenschlüssel (TOTP-Geheimnisse,
Freigabebindung): `akw1.<provider>.<version>.<…>`; die Zusatzdaten binden Zweck,
Kunde bzw. Mandant, Provider und Version. Der Migrator verpackt Altbestand und
rotiert auf die aktuelle Version (Zähler im JSON-Ergebnis, ohne
Schlüsselmaterial). Fällt der Provider aus, sperrt jeder Zugriff typisiert
(HTTP 503, E13); Web und Worker prüfen ihn beim Start.

| `KEK_PROVIDER` | Einsatz |
|---|---|
| `pkcs11` | HSM des Instituts: `KEK_PKCS11_LIBRARY` (Pfad der PKCS#11-Bibliothek, als Volume eingebunden), `KEK_PKCS11_TOKEN_LABEL`, `KEK_PKCS11_PIN` (Secret), `KEK_PKCS11_KEY_LABEL_PREFIX`, `KEK_CURRENT_VERSION`, `KEK_PKCS11_TOKEN_SERIAL`, `KEK_PKCS11_LIBRARY_SHA256` (B2c). Schlüssel je Version heisst `<präfix><version>`, muss AES-256, sensitiv und nicht exportierbar sein (sonst `KEK_KEY_EXPORTABLE`). Ares verschlüsselt und entschlüsselt nur; Erzeugen, Rotieren und Löschen der Schlüssel macht das Institut unter Dual Control. |
| `local` | Software-Schlüsselbund nur für Entwicklung und Test; in Produktion verboten. |
| `kmip`, `kms` | in diesem Release nicht enthalten; Start verweigert. |

Mit Provider ist im Serverprofil keine Master-KEK aus der Umgebung mehr nötig
(nur noch einmalig als Quelle, um Altbestand umzuverpacken).

**Identität des HSM und Register der Schlüsselversionen (B2c, AC-50/AC-51):**

- *Feste Identität:* `KEK_PKCS11_TOKEN_SERIAL` (Seriennummer des Tokens) und
  `KEK_PKCS11_LIBRARY_SHA256` (SHA-256 der Bibliothek, absoluter Pfad) sind
  Pflicht. Eine andere Bibliothek wird nicht geladen, ein anderes Token nicht
  geöffnet (`KEK_PROVIDER_IDENTITY_MISMATCH`).
- *Register mit Vier-Augen:* Jede Schlüsselversion wird vor dem Gebrauch
  registriert. Antrag und Freigabe stellen zwei verschiedene, angemeldete
  Personen als Vier-Augen-Entscheid `kek_version_register` (`{"version": "v1"}`,
  Rollen: `kms.dual_control` / `governance.dual_control_policy`). Der Migrator
  vollzieht den freigegebenen Antrag genau einmal und nur bis zu seinem Ablauf;
  die CLI nimmt keine Personenangaben entgegen:

  ```
  python scripts/kek_versions.py register --request-id <antrag>
  python scripts/kek_versions.py list
  ```

  Dabei verpackt das HSM einen Zufallswert. Gespeichert werden nur der
  Umschlag und der Hash, nie Schlüsselmaterial.
- *Wer registriert:* Unter PostgreSQL darf nur der Schema-Owner registrieren,
  also die Migrator-Verbindung. Web und Worker lesen nur. Die Einträge sind
  unveränderlich und werden nie gelöscht.
- *Prüfung vor dem Gebrauch:* Web, Worker und Migrator verwenden eine Version
  erst, nachdem das HSM ihren Prüfumschlag wieder geöffnet hat. Ein
  untergeschobenes HSM ohne den echten Schlüssel erhält so nie einen
  Klartext-Schlüssel (`KEK_VERSION_UNVERIFIED`).
- *Ohne Registrierung:* Ist die aktuelle Version nicht registriert, sperren
  Start bzw. Migrator mit `KEK_VERSION_UNREGISTERED`.
- *Erstinstallation (Schlüsselzeremonie):* Solange keine einzige
  Schlüsselversion registriert ist, startet Web nicht – es gibt also noch
  keine angemeldeten Personen für den Vier-Augen-Antrag. Für genau diesen
  Zustand gibt es die Erstregistrierung über die Migrator-Verbindung, als zwei
  getrennte Aufrufe zweier Betriebspersonen:

  ```
  KEK_BOOTSTRAP_CODE=<Code A> python scripts/kek_versions.py bootstrap-request --operator <A>
  KEK_BOOTSTRAP_CODE=<Code B> python scripts/kek_versions.py bootstrap-approve --request-id <antrag> --operator <B>
  ```

  - `KEK_BOOTSTRAP_POLICY` ist ein Wert des Instituts (`kms.dual_control`):
    `{"request_ttl_seconds": 3600, "operators": {"<name>": "<sha256 des Codes>", …}}`
    mit mindestens zwei Personen und je eigenem Code. Ares setzt keinen
    Standard; ohne vollständige Regel sperrt die CLI
    (`KEY_DUAL_CONTROL_UNDEFINED`).
  - Jede Person erzeugt ihren Code selbst (zufällig, mindestens 32 Zeichen,
    z. B. `openssl rand -hex 32`), gibt nur den SHA-256 weiter und legt den
    Code in ein eigenes Secret. Der Code kommt ausschliesslich aus der
    Umgebung (`KEK_BOOTSTRAP_CODE`, Secret-Mount), nie aus Argumenten; ein
    Aufruf nimmt genau einen Code entgegen.
  - Registriert wird die konfigurierte `KEK_CURRENT_VERSION` des
    konfigurierten Tokens. Das HSM muss den Schlüssel tatsächlich halten
    (Prüfumschlag); ändern sich Version oder Token zwischen Antrag und
    Freigabe, sperrt die Freigabe (`DUAL_CONTROL_STATE_CHANGED`).
  - Dieselbe Person kann nicht freigeben (`DUAL_CONTROL_SAME_PERSON`), ein
    falscher Code oder unbekannter Name sperrt
    (`DUAL_CONTROL_ACTOR_NOT_ELIGIBLE`), ein abgelaufener Antrag ebenso
    (`DUAL_CONTROL_EXPIRED`).
  - Antrag und Freigabe stehen als Nachweis in `dual_control_requests`
    (Aktion `kek_version_bootstrap`) und im Audit-Protokoll; Codes und deren
    Hashes werden nicht gespeichert.
  - **Einmalig:** Sobald irgendeine Schlüsselversion registriert ist, sperrt
    die Erstregistrierung dauerhaft (`KEK_VERSION_ALREADY_REGISTERED`).
    `KEK_BOOTSTRAP_POLICY` und die beiden Code-Secrets danach entfernen.
    Über die Web-Oberfläche lässt sich diese Aktion weder beantragen noch
    freigeben.

  Ablauf: Migrator laufen lassen (das Schema entsteht, danach sperrt er mit
  `KEK_VERSION_UNREGISTERED`), Erstregistrierung durchführen, Migrator erneut
  starten, dann Web und Worker ausrollen.
- *Rotation:* Zuerst die neue Version registrieren (immer Vier-Augen-Entscheid
  zweier angemeldeter Personen, nie die Erstregistrierung), dann
  `KEK_CURRENT_VERSION` umstellen.

### Browser-Schutz: Content-Security-Policy ohne Inline-Skripte (B3c, AC-37)

- *Keine Inline-Skripte:* Das gesamte JavaScript der Oberfläche liegt in
  eigenen Dateien (`ares-main-01.js` … und die Fachmodule); `ares.html`
  enthält kein `<script>` ohne `src` mehr.
- *Keine Inline-Handler:* Statt `onclick="…"` tragen Bedienelemente
  `x-<ereignis>="…"` (z. B. `x-click="om('m-ne')"`). Für den Browser ist das
  ein gewöhnliches Attribut; der Ereignis-Verteiler `ares-actions.js` liest es
  mit einem strengen Parser ohne `eval` (nur Aufrufe mit Literalen, `this`,
  `event` und Steuer-Aufrufen wie `$stop()`) und ruft nur Funktionen aus einer
  erzeugten Positivliste (`scripts/gen_ares_actions_allowlist.py`). Erzeugtes
  HTML baut den Aufruf-Text mit `xCall()` (Argumente als JSON, HTML-escaped).
- *Policy:* `script-src 'self'` – ohne `'unsafe-inline'` und ohne
  `'unsafe-eval'`. Im Serverprofil gilt eine eigene, strengere Policy ohne die
  Ausnahmen der Desktop-Hülle (`connect-src 'self'`, kein `null`/`app://`).
  Ist die CSP abgeschaltet oder über `CSP_POLICY` abgeschwächt, startet Ares
  im Serverprofil nicht (`SECURITY_HEADERS_WEAKENED`). Dazu kommen
  `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`,
  `Cache-Control: no-store`, `Permissions-Policy`; `HSTS_ENABLED=true` hinter
  dem TLS-Ingress des Instituts.
- *Client-Adresse:* Für Anmeldebremse und Auditprotokoll gilt die Gegenstelle
  der TCP-Verbindung. `X-Forwarded-For` wertet Ares nur aus, wenn diese
  Gegenstelle in `TRUSTED_PROXIES` steht (kommagetrennte Adressen oder Netze
  des eigenen Ingress, z. B. `10.0.0.5,10.0.1.0/24`; leer = nie). Die Kette
  wird von rechts gelesen, der erste Eintrag ausserhalb der Liste ist der
  Client. Der Webprozess läuft mit `--no-proxy-headers`.
- *Tokens:* Sitzungstokens nur im Arbeitsspeicher bzw. im
  `sessionStorage` des Tabs (beim Schliessen weg), nie dauerhaft im Browser.
- *Nachweis:* Browsertest mit echter App unter der Policy – keine einzige
  Verletzung; ein injiziertes Skript, ein Inline-Handler und ein nicht
  erlaubter Name im Verteiler werden blockiert.
  Styles (`style-src 'unsafe-inline'`) bleiben vorerst erlaubt; sie führen
  keinen Code aus.

### Unternehmens-Login (B3a)

Mitarbeitende melden sich über den Identitätsdienst des Instituts an (OIDC
Authorization Code + PKCE, Client-Authentisierung `private_key_jwt`). Ares
legt bei der ersten Anmeldung das Konto an und verknüpft es nur über
(Issuer, Subject), nie über die E-Mail. Die Rolle kommt bei jeder Anmeldung
aus den Gruppen, und zwar nur über stabile Gruppen-IDs. Unbekannte oder
mehrdeutige Gruppen sperren. Jede Anmeldung steht mit Issuer und Subject in
der Auditkette.

| Einstellung | Bedeutung |
|---|---|
| `OIDC_ENABLED` | `true` nur im Serverprofil. |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_AUTHORIZATION_ENDPOINT`, `OIDC_TOKEN_ENDPOINT`, `OIDC_JWKS`, `OIDC_CLOCK_SKEW_SECONDS` | Vertrauen in den Identitätsdienst (`idp.oidc_trust`); https Pflicht; JWKS ohne Netzabruf. |
| `OIDC_CLIENT_PRIVATE_KEY`, `OIDC_CLIENT_KEY_ID` | Schlüssel von Ares für `private_key_jwt` (EC P-256 oder RSA ≥ 2048, Secret-Mount). |
| `OIDC_TENANT_ID` | Mandant, an den dieser Identitätsdienst gebunden ist. |
| `OIDC_GROUP_CLAIM`, `OIDC_GROUP_ROLE_MAP` | Gruppen-Claim und Abbildung `{"<Gruppen-ID>": "<Rolle>"}` (admin, advisor, readonly, portfolio_management, compliance_reviewer). |
| `OIDC_ACCEPTED_ACR` | Authentisierungskontexte mit MFA, die die lokale TOTP-Pflicht ersetzen (`idp.mfa_assurance`). |
| `OIDC_LOCAL_LOGIN` | `disabled` oder `super_admin_only` (`idp.emergency_accounts`); fehlt der Wert, startet Ares nicht. |
| `OIDC_POST_LOGIN_PATH` | Pfad der Oberfläche, auf den nach der Anmeldung zurückgeleitet wird. |
| `SESSION_IDLE_MINUTES` | Leerlauf der Ares-Sitzung in Minuten (`idp.session_policy`); muss mit `OIDC_ENABLED=true` ausdrücklich gesetzt sein, sonst startet Ares nicht (`SESSION_POLICY_MISSING`). |

Weder der Autorisierungscode noch das ID-Token erscheinen in einer Ares-URL.
Die Oberfläche erhält einen einmaligen Login-Code (60 s) im URL-Fragment und
tauscht ihn per `POST /auth/oidc/exchange` gegen die Ares-Sitzung. Der
Token-Endpunkt ist als ausgehender Kanal `operator.identity_provider`
registriert.

### Verzeichnisdienst über SCIM (B3b)

Der Verzeichnisdienst des Instituts legt Mitarbeitende über `/scim/v2/Users`
an und deaktiviert sie (SCIM 2.0, RFC 7643/7644). Er ruft als Machine
Principal mit dem Scope `identities:provision` auf (Registrierung wie in B4a).
Sein Mandant muss gleich `OIDC_TENANT_ID` sein. Veröffentlicht unter
`/scim/v2/ServiceProviderConfig`:

- **Anlegen:** `userName`, `externalId` (= Subject beim Identitätsdienst),
  `displayName`/`name`, `active`. Die Verknüpfung läuft über Issuer und
  `externalId`, also dieselbe wie beim Unternehmens-Login.
- **Ändern:** nur `active` (PATCH). DELETE deaktiviert nur, es wird nichts
  physisch gelöscht.
- **Keine Rollen, Gruppen oder Passwörter über SCIM:** Die Rolle kommt
  ausschliesslich aus der Gruppenabbildung bei der Anmeldung.
- **Deaktivieren sperrt sofort:** Alle Access- und Refresh-Tokens der Person
  werden ungültig, auch wenn sie später wieder aktiviert wird.
- **Schutz vor Massen-Deprovisionierung:** `SCIM_MAX_DEACTIVATIONS_PER_HOUR`
  (`idp.scim_bulk_change_policy`). Darüber antwortet Ares mit 429
  `SCIM_BULK_LIMIT_REACHED` und ändert nichts.
- **Prüfspur:** Jede Änderung steht mit `machine:<client_id>` in der Auditkette.

In der Oberfläche erscheint bei aktivem Unternehmens-Login der Knopf
**„Mit Firmen-Login anmelden“**; die lokale Ersteinrichtung wird dann nicht
angeboten. Nach der Rückkehr tauscht die Oberfläche den Einmal-Code aus dem
URL-Fragment gegen die Sitzung und entfernt ihn sofort aus der Adresszeile.
Fehler werden verständlich angezeigt (z. B. fehlende Freigabe, fehlender
zweiter Faktor).

Offen: Rückkanal-Abmeldung und Sitzungsrichtlinie (`idp.session_policy`).

### Maschinenzugänge (B4a)

Integrationssysteme des Instituts (CRM, Kernsystem) melden sich als **Machine
Principal** an, nie als Benutzer (ADR-016 E3/E17). Ares ist Resource Server:
Der Autorisierungsserver des Instituts stellt per Client Credentials
(`private_key_jwt`, ohne Refresh-Token) kurzlebige Access-Tokens im JWT-Profil
(`typ` `at+jwt`) aus, die per **DPoP** an einen Schlüssel des Clients gebunden
sind (`cnf.jkt`). Ares nimmt nur `Authorization: DPoP <token>` mit genau einem
`DPoP`-Nachweis an; `Bearer` wird abgewiesen.

| Einstellung | Bedeutung |
|---|---|
| `MACHINE_ACCESS` | `true` schaltet `/api/v1` ein; nur im Serverprofil. |
| `MACHINE_TOKEN_ISSUER`, `MACHINE_TOKEN_AUDIENCE` | erwartete `iss`/`aud`. |
| `MACHINE_TOKEN_JWKS` | öffentliche Signaturschlüssel des Autorisierungsservers (`{"keys": […]}`; EC P-256/ES256, RSA ≥ 2048/PS256 oder Ed25519/EdDSA); mehrere `kid` für die Rotation, kein Netzabruf. |
| `MACHINE_TOKEN_MAX_LIFETIME_SECONDS`, `MACHINE_CLOCK_SKEW_SECONDS` | Institutswerte `machine.token_policy`; fehlen sie, startet Ares nicht (`MACHINE_TOKEN_POLICY_MISSING`). |
| `MACHINE_SENDER_CONSTRAINT` | `dpop` (enthalten); `mtls` folgt in B4b; leer → `SENDER_CONSTRAINT_PROFILE_MISSING`. |
| `PUBLIC_BASE_URL` | `https://…`; daraus prüft Ares die URL im DPoP-Nachweis (`htu`), nie aus Host-Headern. |

Jeder Client ist in `machine_clients` registriert (Vier-Augen-Entscheid
`machine_client_register`, siehe unten): `client_id`, **fester Mandant** (einzige Quelle des Mandanten),
Scopes (`clients:read`, `clients:write`, `holdings:import`, `advice:read`,
`documents:read`, `events:manage`; keiner erlaubt Freigaben, Signaturen oder
Vier-Augen-Entscheide), Status und optional zugelassene DPoP-Schlüssel.
Sperren oder Widerrufen macht alle bisher ausgestellten Tokens ungültig;
Widerruf ist endgültig; ein gesperrter Client wird nur per Vier-Augen-Entscheid
`machine_client_reactivate` wieder aktiv. `GET /api/v1/principal` dient als
Einrichtungsprobe.

**Vier-Augen-Entscheide (C-H260-01).** Registrieren und Wieder-Freigeben eines
Integrationsclients sowie Feldhoheit sind nie zwei behauptete Namen in einem
Aufruf, sondern zwei getrennte Anfragen zweier angemeldeter Personen:
`POST /admin/dual-control/requests` (`{"action": …, "params": …}`, Person A)
und `POST /admin/dual-control/requests/{id}/approve` bzw. `/reject` (Person
B; A kann zurückziehen). Kein Feld benennt einen Akteur, es zählt nur das
angemeldete Konto. Beide Konten müssen aktiv, nicht kompromittiert, im selben
Mandanten und mit einer zugelassenen Rolle sein; im Serverprofil braucht jedes
genau eine Unternehmensidentität (Issuer + Subject) – Antrag und Freigabe
müssen verschiedene Konten **und** verschiedene Identitäten sein (Datenbank-
CHECK). Antragsdaten sind unveränderlich, der Status wechselt genau einmal
(Trigger), nichts wird gelöscht; Freigabe prüft Antragsteller, Ablauf und
aktuellen Stand erneut und bewirkt die Änderung in derselben Transaktion.
Zugelassene Rollen und Gültigkeit eines Antrags sind Institutswerte
(`governance.dual_control_policy`, `DUAL_CONTROL_POLICY` als JSON
`{"request_ttl_seconds": …, "roles": {"<aktion>": ["<rolle>", …]}}`); fehlt
eine Aktion, ist sie gesperrt (`DUAL_CONTROL_POLICY_MISSING`). Die Endpunkte
`/admin/dual-control/*` sind dem Firmen-Admin vorbehalten (vorgelagerte
Rollensperre); die Regel darf deshalb nur `admin` nennen, sonst gilt sie als
unvollständig. Ohne Regel bleibt die Liste lesbar, Anträge sind gesperrt. Die CLI
`scripts/machine_clients.py` nimmt keine Personenangaben mehr entgegen (nur
sperren, widerrufen, auflisten).
**Wechselkurse (H285-10): eingebauter Standard für `fx_rate_change`.** Firmenweite
Wechselkurse ändert ein Admin direkt (dem Portfolio Management bleiben
Wechselkurse in jeder Betriebsart gesperrt), solange der neue Kurs höchstens 10 % von der aktuellen Zeile **und** von
jedem belegten Kurs abweicht, der in den letzten 30 Tagen gegolten hat (keine
Umgehung in Schritten von je höchstens 10 %; Ersatzkurse sind kein Massstab).
Jede grössere Änderung ist nur als Vier-Augen-Entscheid `fx_rate_change`
möglich (Administration › Vier-Augen › «Wechselkurs ändern»); ein freigegebener
Entscheid setzt den Massstab auf den neuen Kurs. Als einzige Aktion hat
`fx_rate_change` einen eingebauten Standard: nennt `DUAL_CONTROL_POLICY` die
Aktion nicht (Auslieferungszustand: leere Regel), gilt Rolle `admin` und eine
Antragsgültigkeit von 24 Stunden bzw. die in der Regel gesetzte
`request_ttl_seconds`. Nennt die Regel die Aktion, gilt allein die Regel; eine
unlesbare oder unvollständige Regel sperrt weiterhin. Alle anderen Aktionen
bleiben ohne Regel gesperrt. Die Selbstfreigabe ist immer gesperrt
(`DUAL_CONTROL_SAME_PERSON`): **eine Firma mit nur einem Admin-Konto braucht für
Kurssprünge über 10 % ein zweites Admin-Konto einer zweiten Person**
(Administration › Benutzer & Zugriff › Neuer Benutzer); eine Einzelfreigabe mit
Begründung gibt es hier bewusst nicht. Im Mehrfirmenbetrieb (strikte
Mandantentrennung) ist die Aktion gesperrt, weil der Entscheid mandantengebunden
ist, die Kurse aber für alle Firmen gelten; dort pflegt der Plattformbetrieb
die Kurse innerhalb der 10-%-Grenze.
**Rate-Limit (B4b):** `MACHINE_RATE_LIMIT_CLIENT_ROUTE_PER_MINUTE` und
`MACHINE_RATE_LIMIT_TENANT_PER_MINUTE` sind Institutswerte (`machine.rate_limits`);
fehlen sie, startet der Maschinenzugang nicht (`RATE_LIMIT_POLICY_MISSING`).
Gezählt wird in der Datenbank, also gemeinsam über alle Web-Replikate;
Überschreitung → HTTP 429 `MACHINE_RATE_LIMITED` mit `Retry-After`. Anfragen
ohne gültiges Token begrenzt die vorgelagerte Plattform (Ingress/WAF).

Noch offen: mTLS-Profil (DPoP genügt FAPI 2.0) sowie eine
Verwaltungsoberfläche der Registrierung mit Eintrag in die Auditkette.

### Integrations-API (B5a)

Unter `/api/v1` gilt für alle Antworten:

- **Fehler nach RFC 9457:** Jeder Fehler ist `application/problem+json` mit
  stabiler `type`-URN (`urn:ares:problem:<REASON_CODE>`), `status`, `detail`,
  `instance`, `reason_code` und `correlation_id`. Eingabewerte, Pfade oder
  Schlüssel stehen nie darin.
- **Schreibbefehle:** Sie verlangen `Idempotency-Key`. Gleicher Key mit
  gleichem Inhalt liefert das gespeicherte Ergebnis (`Idempotent-Replayed:
  true`); gleicher Key mit anderem Inhalt liefert 422
  `IDEMPOTENCY_KEY_REUSED`. Aufbewahrung und maximale Key-Länge sind
  Institutswerte (`API_IDEMPOTENCY_RETENTION_SECONDS`,
  `API_IDEMPOTENCY_MAX_KEY_LENGTH`, `api.idempotency_policy`). Ohne sie ist
  Schreiben gesperrt (`IDEMPOTENCY_POLICY_MISSING`), Lesen bleibt möglich.
- **Lesende Ressourcen:** Sie tragen `ETag`; `If-None-Match` liefert 304.
- **Fremdzuordnung** (`POST /api/v1/external-references`,
  `GET /api/v1/external-references/{object_type}/{external_id}`): Ein
  Integrationssystem ordnet seine Fremd-ID einem Ares-Objekt seines Mandanten
  zu. Heute gibt es den Objekttyp `client`. Aufgelöst wird nur für dieselbe
  Quelle und denselben Mandanten. Zuordnungen sind unveränderlich, eine
  abweichende zweite Zuordnung sperrt (`SYNC_MAPPING_CONFLICT`). Jede Zuordnung
  steht in der Auditkette.

- **Kundenstammdaten lesen** (`GET /api/v1/clients/{ares_id}`,
  `GET /api/v1/clients/by-external-id/{external_id}`, Scope `clients:read`):
  feste Mindestauswahl (ID, Kundennummer, Name, Geburtsdatum, Sprache,
  Wohnsitzland, Kundensegment, Änderungszeit) plus die eigenen Fremd-IDs, mit
  `ETag`. Gelöschte Kunden gelten als nicht vorhanden. Bei eingeschränkter
  Bearbeitung (Legal Hold, Sperre) wird nichts herausgegeben
  (`API_EXPORT_RESTRICTED`). Jeder Abruf steht als EXPORT mit
  `machine:<client_id>` in der Auditkette.

- **Kundenstammdaten schreiben** (`PATCH /api/v1/clients/{ares_id}`, Scope
  `clients:write`, B5c):
  - *Feldhoheit:* Ein Integrationssystem schreibt nur Felder, für die ihm das
    Institut die Feldhoheit erteilt hat (Vier-Augen-Entscheid
    `field_authority`; jede Erteilung und jeder Entzug ist unveränderlich an
    den Antrag und beide Benutzer gebunden). Ohne Erteilung: `CONNECTOR_AUTHORITY_UNAPPROVED`.
  - *Obergrenze:* Erteilbar sind nur Anrede, Vorname, Name, Geburtsdatum,
    Sprache, Wohnsitzland und Kanton (Feldgruppen `client.identity` und
    `client.address_and_tax`). Alles andere führt ausschliesslich Ares
    (`AUTHORITY_ARES_EXCLUSIVE`), insbesondere FIDLEG-Klassifizierung, Opting,
    Berater, KYC und alle Freigaben (AC-03).
  - *Idempotenz:* `If-Match` gehört zur Befehlsidentität – gleicher Key mit
    anderem `If-Match` ist `IDEMPOTENCY_KEY_REUSED`. Identische Befehle laufen
    nacheinander (PostgreSQL-Sperre vor der Key-Prüfung): genau eine Wirkung,
    der zweite erhält das Ergebnis des ersten als Replay (C-H260-02/03).
  - *Verlorene Änderungen:* `If-Match` mit dem `ETag` des letzten Lesens ist
    Pflicht (`API_PRECONDITION_REQUIRED`, 428). Hat sich der Stand inzwischen
    geändert, auch durch eine Korrektur in Ares, sperrt der Befehl ohne Wirkung
    (`API_PRECONDITION_FAILED`, 412; AC-11).
  - *Serverseitige Prüfung:* Die Werte werden mit denselben Regeln wie in der
    Oberfläche geprüft (Wertelisten, Geburtsdatum, Kanton; AC-38). Bei eingeschränkter Bearbeitung sperrt der Befehl
    (`API_PROCESSING_RESTRICTED`).
  - *Sync-Ledger* (`GET /api/v1/sync-ledger/{id}`, nur eigene Einträge): Jede
    Fachwirkung (Änderung, Fremdzuordnung) steht unveränderlich mit Quelle,
    Objekt, Feldnamen, Payload-Hash, Idempotency-Key und `ETag` vorher/nachher
    im Ledger, ohne Feldwerte, und mit `machine:<client_id>` in der Auditkette
    (AC-32).

**Betriebssicherheit (B9, Teil 1):**
- *Logs ohne Geheimnisse und Personendaten (AC-25):* Jeder Log-Eintrag aller
  Komponenten, auch der Zugriffslogs, wird beim Erzeugen und beim Formatieren
  bereinigt: Tokens, Schlüssel, Zugangsdaten, sensible Abfrageparameter,
  AHV-Nummern, IBAN und E-Mail-Adressen. Gequotete Werte werden vollständig
  bis zum Abschlusszeichen geschwärzt (auch mit Leerzeichen, Escapes und
  Zeilenumbrüchen). Traceback und Stack werden schon beim Erzeugen bereinigt –
  das schützt auch Handler, die später dazukommen. Der OAuth-Parameter `state`
  wird nur in Anmelde-URLs geschwärzt. Kanarientests belegen jedes Muster.
- *Log-Ausgabe blockiert nie (AC-55):* Logs laufen über eine begrenzte
  Warteschlange. Vorhandene Root-Ausgaben (z. B. aus einer Log-Konfiguration
  des Servers) werden hinter die Warteschlange verlegt; am Root-Logger bleibt
  keine synchrone Ausgabe. Bei Rückstau wird verworfen und gezählt. Betriebslogs
  holt der Log-Collector der Plattform.
- *Kein Herstellerzugang (AC-59):* Menschen kommen nur über den
  Identitätsdienst des Instituts herein. Es gibt keine lokalen Konten und keine
  Datenbankrolle für Personen.
- *Keine Geheimnisse im Image (AC-63):* Der Build-Kontext ist eine Allowlist.
  `scripts/build_context_manifest.py` bestimmt ihn wie Docker aus Dateisystem
  und `.dockerignore` (auch unversionierte Dateien) und prüft jede Datei
  byteweise, ZIP-Formate rekursiv; Platzhalter gelten nur exakt. In der CI
  exportiert Docker den tatsächlichen Kontext; das Manifest wird bytegenau
  daran gebunden und genau dieser Export gescannt.
- *Herkunft und Freigabe des Images (AC-26, AC-61, AC-62, AC-64):* siehe
  „Release prüfen und freigeben“.
- *Sicherheitsereignisse an das SIEM (AC-53, AC-54):* siehe „SIEM-Export“.

**SIEM-Export (B9, Teil 2):** Mit `SIEM_EXPORT_ENABLED=true` schickt der Worker
jeden Eintrag der Auditkette als OTLP/HTTP-Log (JSON) an den Sammelpunkt des
Instituts (`telemetry.siem_target`).

- *Ziel:* `SIEM_OTLP_URL` (nur `https`), `SIEM_CA_FILE`, `SIEM_CLIENT_CERT_FILE`,
  `SIEM_CLIENT_KEY_FILE` und `SIEM_EXPORT_TIMEOUT_SECONDS`. Ares vertraut nur der
  CA-Datei des Instituts und weist sich mit dem Client-Zertifikat aus. Der
  Sammelpunkt muss Client-Zertifikate verlangen, sonst kann ein Dritter ihm
  Ereignisse unterschieben.
- *Inhalt:* Nummer, Hash und Vorgänger-Hash, Zeitpunkt, Aktion, Objektart sowie
  Objekt-, Firmen- und Benutzer-ID. Nie Namen, Feldwerte, IP-Adressen oder freie
  Texte; Kennungen, die keine UUID und kein Hash sind, bleiben leer.
- *Vollständigkeit:* Die Position rückt erst nach bestätigtem Empfang vor.
  Derselbe Eintrag kann mehrfach ankommen; dedupliziert wird über
  `ares.audit.id`. Ein neues Ziel erhält die Kette von Anfang an.
- *Alarm:* `ares.audit.chain_ok=false` (Schweregrad ERROR) heisst, dass vor diesem
  Eintrag etwas fehlt oder verändert wurde.
- *Abgleich:* `scripts/siem_export.py reconcile --file <jsonl>` vergleicht die im
  SIEM angekommenen Einträge mit der Auditkette. Fehlen am Ende der Kette
  Einträge, zeigt das `status` (`exported_through`). Massgeblich bleibt die
  Auditkette.
- *Nach einer Wiederherstellung:* Steht die gespeicherte Position nicht mehr mit
  demselben Hash in der Auditkette, sendet Ares nichts mehr. `status` meldet
  `position_valid: false` und endet mit Exit 2. `scripts/siem_export.py restart`
  schickt die ganze Kette erneut; der Entscheid wird auditiert. Wurde die
  Position mit der Datenbank zurückgesetzt, läuft der Export weiter. Einträge,
  die das SIEM aus der verworfenen Zeit besitzt, meldet `reconcile` als
  abweichend oder unbekannt. Beides gehört in den Ablauf jeder
  Wiederherstellung.
- *Ausfall:* `SIEM_EXPORT_GATE` ist ein Entscheid des Instituts
  (`telemetry.export_gate`). Dieses Release enthält nur `continue`: Das
  Fachgeschäft läuft weiter, der Export holt auf. `block` verweigert den Start.
- *Betriebslogs* (kein Teil der Auditkette) holt weiterhin der Log-Collector der
  Plattform.

**Release prüfen und freigeben (B9, Teil 2):** `scripts/container_release.py`
läuft ausserhalb des Images und ohne Netzwerk. Ein Image bescheinigt seine
eigene Echtheit nie selbst.

- *Umgebung:* `pip install --require-hashes --no-deps -r
  ares-backend/requirements-release-tool.lock` (Python 3.12, ausserhalb des
  Images; `verify` braucht kein HSM).
- *Hersteller:* `inventory` liest die Schichten des gebauten Images aus dem
  OCI-Archiv. Jede Schicht wird am Digest geprüft, Code aus dem Image läuft
  nie. Python-Dateien, die kein Paket aufführt oder die von der Prüfsumme ihres
  Pakets abweichen, sperren. `statements` erzeugt daraus die Stückliste (CycloneDX 1.5) und die
  Build-Provenienz (SLSA v1), gebunden an den Image-Digest. Weicht das Image
  von der hashgebundenen Lock-Datei ab, entsteht nichts. `sign` signiert beide
  im HSM (PKCS#11, ECDSA P-256, Schlüssel nicht exportierbar). Einen Weg mit
  Schlüsseldatei gibt es nicht.
- *Institut, Aufnahme:* `verify --stage intake` prüft das Bündel gegen die
  Freigabedatei des Instituts, bevor jemand entscheidet. Die Stückliste muss dem
  offiziellen Schema CycloneDX 1.5 entsprechen; es liegt mit fester Prüfsumme
  bei (`scripts/schemas/cyclonedx-1.5`).
- *Grenze:* Das Inventar vergleicht Dateien mit den Angaben im Image selbst
  (`RECORD`). Es erkennt fremde und veränderte Inhalte, aber keinen Builder, der
  Paketinhalt und Prüfsumme gemeinsam fälscht, und keinen manipulierten
  Bytecode in `__pycache__`. Dagegen stehen die zugelassene Build-Umgebung
  (`allowed_builders`) und ihr Schutz beim Hersteller.
- *Institut, Rollout:* `verify --stage rollout --deployment <gerendert>.yaml`
  verlangt zusätzlich, dass genau dieser Digest freigegeben ist und jeder
  Container per Digest darauf zeigt. Exit 0 heisst geprüft, Exit 2 gesperrt
  (mit Reason-Code). Der Schritt gehört als Pflichttor in die
  Deployment-Pipeline des Instituts.
- *Freigabedatei (`ares-release-policy/1`):* Alle Felder sind Pflicht,
  unbekannte Felder sperren.

  | Feld | Bedeutung |
  |---|---|
  | `signing_keys` | `key_id`, `public_key_pem`, `status` (`active` oder `revoked`) |
  | `allowed_builders`, `allowed_sources` | zugelassene Build-Umgebung und Quelle |
  | `minimum_release_sequence` | älteste zulässige Release-Nummer (Rollback-Sperre) |
  | `approved_digests`, `blocked_digests` | freigegebene und gesperrte Images |

- *Widerruf:* `status: revoked` sperrt rückwirkend alles, was mit diesem
  Schlüssel signiert wurde. Ein Datum im Statement beweist nach einem
  Schlüsselverlust nichts. Weiter benötigte Releases werden neu signiert.
- *Nach einer Sicherheitslücke:* Mindest-Release erhöhen. Ältere Images
  scheitern dann auch, wenn ihr Digest noch freigegeben ist.
- *Noch zu liefern:* der Signierschlüssel des Herstellers im HSM
  (`release.signing_identity`) und die Freigabedatei des Instituts
  (`release.approval_policy`). Die CI belegt den ganzen Weg mit einem
  Wegwerfschlüssel; das ist kein freigegebenes Release.

**Betrieb: Worker-Koordination und Wiederherstellung (B8):**
- *Worker-Lease (AC-30):* Höchstens ein Worker arbeitet; zusätzlich zur
  PostgreSQL-Sperre gilt eine Lease mit Ablauf und steigendem Fencing-Token.
  - `WORKER_LEASE_SECONDS` und `WORKER_HEARTBEAT_SECONDS` (Heartbeat höchstens
    Lease/2) sind Institutswerte.
  - Verliert ein Worker die Lease, beendet er sich. Jede Systemsitzung bindet
    beim Öffnen ihre Lease (Token, Halter) und prüft sie vor jedem Commit gegen
    die Datenbank; ein erkannter Verlust wird markiert, nie gelöscht – keine
    laufende Sitzung schreibt danach fest (C-H272-01). Webhooks: Prüfung vor
    und nach dem Versand; Empfänger deduplizieren über `webhook-id`.
  - Jede Job-Ausführung steht mit eindeutiger ID, Token und Ergebnis in
    `job_executions`.
  - Geordneter Stopp (C-H276-01): zuerst wird die Lease im Prozess
    unwiderruflich gesperrt, dann enden alle Jobs (begrenzt,
    `SHUTDOWN_JOIN_SECONDS`); erst danach wird die Lease freigegeben. Eine
    verlorene oder geschlossene Lease wird im selben Prozess nie wieder
    gültig. Läuft ein Job noch, endet der Worker mit Exit 3
    (`WORKER_SHUTDOWN_TIMEOUT`) und gibt die Lease nicht frei.
- *Löschjournal (AC-68, C-H272-02):* `ERASURE_JOURNAL_DIR`,
  `ERASURE_JOURNAL_KEY` (Base64, ≥ 32 Byte, aus dem Secret-Speicher) und
  `ERASURE_JOURNAL_HEAD_DIR` (getrennt vom Journal, WORM-geeignet) sind im
  Serverprofil Pflicht. Das Journal liegt auf einem persistenten Volume und
  **nicht** in den Datenbanksicherungen. Jede Zeile trägt Sequenz, Verkettung
  zur Vorzeile und eine HMAC-Signatur; der Kopf (letzte Sequenz) ist eigens
  signiert. Der Migrator legt beide bei der Erstinstallation an. Lesen prüft
  Lückenlosigkeit, Reihenfolge, Verkettung, Signaturen und Kopf: fehlend,
  gekürzt, umsortiert, verändert oder unlesbar sperrt Löschung und Restore
  typisiert (`ERASURE_JOURNAL_*`), nie „keine Löschung“. Kann das Journal nicht
  geschrieben werden, scheitert die Löschung.
  - Jede Fortschreibung (Kunden-Löschung, Privacy-Vorgang, Aufbewahrungsablauf)
    ist serialisiert: Datei-Sperre neben dem Journal und unter PostgreSQL ein
    Advisory-Lock (C-H276-02).
  - Zwei-Phasen-Protokoll (C-H276-03): zuerst die signierte Absicht
    (`pending`, Operation-ID), dieselbe ID in derselben DB-Transaktion
    (`erasure_journal_operations`), nach dem Commit `committed`, nach einem
    Rollback `aborted`. Restore und Probe werten nur abgeschlossene Vorgänge.
    Fehlt ein Abschluss (Absturz), sperren sie mit
    `ERASURE_RECONCILIATION_REQUIRED`; der Migrator und jede weitere Löschung
    gleichen gegen die lebende Datenbank ab. Scheitert der Abschluss nach dem
    Commit, meldet die API `ERASURE_RECONCILIATION_REQUIRED` (503), nie einen
    stillen Erfolg.
  Aufbewahrung, Rotation und
  Sicherung des Journals sind Werte des Instituts
  (`dsg.erasure_journal_retention`); bis dahin wird nichts rotiert.
- *Restore-Probe (AC-31, AC-60):* `scripts/server_restore_probe.py` prüft eine
  wiederhergestellte Datenbank, bevor sie produktiv gesetzt wird:
  - Schema-Revision und RLS;
  - Auditkette und Mandantenzählung;
  - Zugriff auf jeden Mandantenschlüssel;
  - Integrität der Beratungsentscheide;
  - offene Löschungen aus dem Journal.

  Mit `--apply-erasures` werden offene Löschungen erneut angewendet. Exit 2
  bedeutet: nicht produktiv setzen. PITR selbst betreibt die Plattform des
  Instituts.

**Importe aus Fremdsystemen (B6):**
- *Ablauf* (Scope `clients:write`):
  - `POST /api/v1/imports` nimmt einen Auftrag an
    (`{"object_type": "client", "records": [...]}`), nur unkomprimiertes JSON.
    Grössen- und Satzgrenze legt das Institut fest (`IMPORT_MAX_PAYLOAD_BYTES`,
    `IMPORT_MAX_RECORDS`).
  - Der Auftrag wirkt zunächst nicht. Jeder Satz erhält ein geplantes Ergebnis
    (Vorschau, `GET /api/v1/imports/{id}`, ohne Feldwerte).
  - Erst `POST /api/v1/imports/{id}/apply` übernimmt. Dabei wird jeder Satz
    unter Sperre erneut geprüft und über denselben Kernel wie `PATCH` mit
    Feldhoheit, Audit, Ledger und Ereignis geschrieben.
- *Regeln je Satz:*
  - Fremd-ID ohne Zuordnung: Quarantäne. Importe legen nie neue Kunden an.
  - `source_version` nicht neuer als der zuletzt übernommene Stand: abgewiesen.
  - Feld ohne Hoheit oder reines Ares-Feld: Quarantäne. Versiegelte und
    Ares-eigene Stände sind nie Ziel (AC-12).
  - Lokale Korrektur seit dem letzten Abgleich dieser Quelle: Quarantäne.
  - Werte mit Formelzeichen am Anfang: abgewiesen (AC-15).
  - Löschung im Quellsystem: ein Fall in `sync_cases`, nie eine physische
    Löschung (AC-13).
- *Datenminimierung:* Gestagte Inhalte werden nach der Übernahme geleert und
  spätestens nach `IMPORT_STAGING_RETENTION_HOURS` im Worker entfernt.
- Ohne diese Institutswerte nimmt die Schnittstelle nichts an
  (`IMPORT_LIMIT_POLICY_MISSING`, `RETENTION_POLICY_MISSING`).

**Ereignisse an Systeme des Instituts (B7, Webhooks):**
- *Auslöser:* Ereignisse entstehen aus der Fachauditkette, in derselben
  Transaktion wie die Änderung. Freigegeben sind:
  - `client.created`, `client.updated`, `client.deleted`, `client.erased`;
  - `mandate.created`, `mandate.updated`;
  - `external_reference.created`;
  - `risk_profile.created`.
- *Inhalt:* Sie tragen nur Typ, Objekt-ID und Audit-Hash, nie Feldwerte. Das
  Fremdsystem holt Details über die autorisierte API (AC-18).
- *Signatur:* nach Standard Webhooks, asymmetrisch (`v1a`, Ed25519), mit den
  Headern `webhook-id`, `webhook-timestamp` und `webhook-signature`.
  Öffentliche Schlüssel und Toleranzfenster liefert
  `GET /api/v1/events/signing-keys` (Scope `events:manage`). Den
  Replay-Speicher führt der Empfänger (AC-17).
- *Ziele:*
  - nur `https` auf Port 443, Host aus `EVENTS_TARGET_ALLOWLIST`;
  - keine Weiterleitungen;
  - jede aufgelöste Adresse muss öffentlich routbar sein;
  - verbunden wird mit der geprüften Adresse, TLS prüft den Hostnamen (AC-16).
- *Abonnements (C-H270-01):* Anlegen (`webhook_subscribe`) und Wieder-
  Aktivieren nach einer Abschaltung (`webhook_reactivate`) sind Vier-Augen-
  Entscheide zweier angemeldeter Personen über `/admin/dual-control/requests`
  (Rollen: `governance.dual_control_policy`). Abschalten bleibt sofort möglich
  (`scripts/event_subscriptions.py status --set disabled`); die CLI nimmt keine
  Personenangaben entgegen.
- *Deduplizierung beim Empfänger:* `webhook-id` ist die stabile Ereignis-ID.
  Verliert ein Worker seine Lease während des Versands, wird nichts als
  zugestellt festgehalten und ein anderer Worker sendet dasselbe Ereignis mit
  derselben `webhook-id` erneut – Empfänger müssen über diese ID
  deduplizieren (Vertragsbestandteil).
- *Zustellung im Worker* (AC-47, AC-48):
  - Zeitlimit, Wiederholungsplan mit Jitter, danach Dead-Letter;
  - Abschaltung des Ziels nach N Fehlschlägen in Folge;
  - jeder Versuch steht unveränderlich im Zustell-Audit.
- *Institutswerte:* Ohne sie startet Ares mit `EVENTS_ENABLED=true` nicht:
  - `EVENTS_SIGNATURE_MODE=ed25519`, `EVENTS_SIGNING_KEY` (PEM, Secret) und
    `EVENTS_SIGNING_KID`;
  - `EVENTS_TARGET_ALLOWLIST`;
  - `EVENTS_RETRY_SCHEDULE_SECONDS`, `EVENTS_DISABLE_AFTER_FAILURES` und
    `EVENTS_DELIVERY_TIMEOUT_SECONDS`;
  - `EVENTS_REPLAY_TOLERANCE_SECONDS`.

**DSG-Löschung im Serverbetrieb (B5e, AC-67):** Die Anonymisierung eines
Kunden (Tier A) lief bisher nur auf SQLite und brach auf PostgreSQL an der
ersten Katalogabfrage ab. Sie arbeitet jetzt datenbankneutral im Firmenkontext.
Offen ist AC-68 (B8): Nach einer Wiederherstellung einer älteren
PostgreSQL-Sicherung müssen bereits erfolgte Löschungen erneut angewendet
werden. Das Löschjournal im Serverbetrieb ist signiert und verkettet (B8).

Offen in B5: Lebenszyklus der API-Versionen (`api.lifecycle_policy`,
Owner-Entscheid).
Konfliktfälle von Importen (Quarantäne, `source_version`, Tombstones) folgen
mit B6.

## 4. Verantwortungen (Vorschlag, nicht freigegeben)

| Thema | Ares-Lieferant | Institut |
|---|---|---|
| Fachlogik, Gates, Auditkette, RLS-Richtlinien | verantwortlich | prüft |
| Container-Image, SBOM, Provenienz, Sicherheitsupdates | verantwortlich | prüft und rollt aus |
| Infrastruktur, Netz, Cluster, Datenbankplattform | berät | verantwortlich |
| Backup, PITR, Replikation, Failover | liefert Restore-Probe | verantwortlich |
| Identitätsdienst, Gruppen, MFA-Richtlinie | liefert Abbildung | verantwortlich |
| Schlüsselprovider, Schlüsselzeremonie, Dual Control | liefert Schnittstelle | verantwortlich |
| Betriebswerte im Register | stellt Felder und, wo im Register ausgewiesen, Sperren | entscheidet und belegt |
| Rechtliche Einordnung, Aufbewahrung, Auslagerung | – | verantwortlich (mit Rechtsberatung) |
| Zugriff des Lieferanten auf die Installation | nur nach Freigabe | entscheidet |

Die Zuordnung ist eine vorgeschlagene Betriebsaufteilung, keine Zusage. Sie
wird erst mit Evidenz zu `governance.responsibility_matrix_approval`
verbindlich.

## 5. Betriebswerte

Das Register enthält absichtlich keine Werte. Jeder Eintrag nennt, wer
entscheidet (`institute`, `owner`, `legal`, `owner_and_institute`), wofür
der Wert dient und – im Feld `enforcement` – ob und wo Ares einen fehlenden
Wert technisch sperrt:

| `enforcement` | Bedeutung |
|---|---|
| `startup` | Der Prozess startet nicht und nennt `block_reason` (bei Wahlfunktionen, sobald ihr Schalter gesetzt ist). |
| `runtime` | Der Prozess läuft; die betroffene Funktion lehnt mit `block_reason` ab. |
| `release_tool` | `scripts/container_release.py` bricht ab; das laufende Produkt prüft das nicht. |
| `organizational` | Keine Software-Sperre. Ares kann den Entscheid nicht prüfen; das Institut weist ihn in seiner Abnahme nach. `block_reason` ist hier nur ein Kennzeichen für die Abnahmeliste. |

`enforced_in` nennt die Quelldateien der Sperre, `enforcement_note` die
Bedingung und die Grenze. `tests/test_k29_operating_register_truth.py`
vergleicht jede Angabe mit dem Quelltext (in beide Richtungen). Die Übersicht
je Wert steht in `docs/handbuch/installation.md`, Teil B, Abschnitt 3.4.

Ein Institut liefert die Werte in seiner Installation zusammen mit einer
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
