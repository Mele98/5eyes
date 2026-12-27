# Ares – Installationshandbuch

Stand: 2026-12-12 (K-29). Teil A beschreibt die Desktop-Version für den
Einzelplatz, Teil B den Serverbetrieb durch ein Institut.

Verwandte Handbücher: [Administrator](administrator.md),
[Notfall und Wiederherstellung](notfall.md).

## Teil A – Desktop (Einzelplatz)

### 1. Was Sie erhalten

Ares für den Einzelplatz wird nur für Windows (64-Bit, x64) ausgeliefert.

| Datei | Zweck |
|---|---|
| `Ares-Setup-<Version>-x64.exe` | Installationsprogramm |
| `Ares-<Version>-x64.exe` | portable Ausgabe ohne Installation |

Ares wird für das angemeldete Windows-Konto eingerichtet und verlangt dafür
von sich aus keine Administratorrechte. Ob die Datei digital signiert ist,
steht in den Unterlagen zur jeweiligen Version. Eine signierte
Installationsdatei und ein fester Bezugsweg sind noch nicht eingerichtet
(Befund K-09); Windows kann deshalb beim Start warnen.

### 2. Installieren

1. Installationsprogramm starten.
2. Zielordner bestätigen oder ändern.
3. Fertigstellen. Ares legt eine Verknüpfung auf dem Desktop und im
   Startmenü an.

Sie müssen nichts konfigurieren. Es gibt keine `.env`-Datei, keine
Kommandozeile und keinen Datenbankserver. Ares startet seinen Dienst selbst
und nur auf diesem Gerät (`127.0.0.1`); von aussen ist er nicht erreichbar.

### 3. Erster Start

Beim ersten Start legt Ares selbst an:

| Was | Wo |
|---|---|
| Verschlüsselte Datenbank | `%USERPROFILE%\ares\ares.db` |
| Sicherungen | `%USERPROFILE%\ares\backups` |
| Schlüssel der Datenbank und der Kundendaten, Anmeldeschlüssel | `%APPDATA%\Ares` (Dateien `db-key.dpapi`, `tenant-master-kek.dpapi`, `jwt-key.dpapi`) |
| Protokolldateien | `%APPDATA%\Ares\logs` |

Die Schlüssel sind durch Windows an Ihr Benutzerkonto auf diesem Gerät
gebunden. Ares öffnet nie eine unverschlüsselte Datenbank. **Lesen Sie dazu
vor der ersten echten Kundenerfassung den Abschnitt «Sicherung und Schlüssel»
im [Administrator-Handbuch](administrator.md), Abschnitt 6.**

Danach erscheint die Ersteinrichtung. Sie ist nur verfügbar, solange noch
kein Benutzer existiert:

1. Firmenname und Heimat-Jurisdiktion angeben.
2. Vollständigen Namen, Benutzernamen, optional E-Mail und ein Passwort für
   das erste Administratorkonto erfassen.
3. Bestätigen. Sie sind danach angemeldet.

Die weiteren Schritte (Firma, rechtliche Angaben, Datenschutz-Freigabe,
IC-Freigabe, Benutzer, erste Sicherung) stehen im
[Administrator-Handbuch](administrator.md), Abschnitt 3. Ohne freigegebenes
Referenzpaket rechnet Ares keine Empfehlung.

### 4. Update

Automatische Updates sind in dieser Version abgeschaltet. Eine neue Version
kommt als Installationsdatei:

1. In Ares: System-Administration > Wartung & Betrieb > Datenbank >
   «Backup erstellen».
2. Ares beenden.
3. Neue Installationsdatei ausführen (über die bestehende Installation).
4. Ares starten. Die Datenbank wird beim Start selbst angepasst.

Ein `git pull` oder ein Paketmanager gehört nie zum Update der installierten
Version.

### 5. Deinstallieren und Umzug

- Die Deinstallation entfernt das Programm. Datenbank, Sicherungen und
  Schlüssel bleiben auf dem Gerät.
- Ein Umzug auf ein anderes Gerät oder ein anderes Windows-Konto ist in
  dieser Version nicht möglich, weil die Schlüssel an das Windows-Konto
  gebunden sind und sich nicht exportieren lassen. Der Export eines
  Wiederherstellungsschlüssels und die Wiederherstellung im Produkt kommen ab
  der Version mit K-05/K-06 (in Prüfung).

## Teil B – Serverbetrieb durch ein Institut

Massgebend ist `docs/bank/README.md`; dieser Teil fasst den Ablauf zusammen
und nennt die Grenzen. Stand der Freigabe laut diesem Dokument: «Technischer
RC noch nicht vorbereitet – NO-GO für echte Kunden.»

### 1. Bestandteile

| Bestandteil | Quelle |
|---|---|
| Server-Image (ein Image für Web, Worker und Migrator) | `ares-backend/container/Dockerfile` |
| Beispiel-Deployment (Vorlage, keine Freigabe) | `docs/bank/deployment-beispiel.yaml` |
| Rollenmatrix der Datenbank | `ares-backend/scripts/provision_postgres_roles.py` |
| Release-Prüfung | `scripts/container_release.py` |
| Register der Betriebswerte | `ares-backend/config/bank_operating_values.json` |

Eigenschaften des Images: läuft als unprivilegierter Benutzer 10001, ohne
Shell, ohne Build-Werkzeuge, Root-Dateisystem kann nur lesbar eingebunden
werden (beschreibbar nur `/tmp`).

### 2. Voraussetzungen des Instituts

- PostgreSQL; Verbindungen ausserhalb des eigenen Rechners nur mit
  `sslmode=verify-full`.
- Schlüsselprovider: HSM über PKCS#11 (`KEK_PROVIDER=pkcs11`). Der
  Software-Schlüsselbund (`local`) ist in Produktion verboten; `kmip` und
  `kms` sind in diesem Release nicht enthalten.
- Secret-Speicher der Plattform für Datenbank-Zugänge, Schlüssel und PIN.
- Persistentes Volume für das Löschjournal und ein davon getrenntes
  Verzeichnis für den Journal-Kopf.
- TLS am Eingang (Ingress) des Instituts.

Konfiguriert wird ausschliesslich über Umgebung und Secret-Mount. Eine
`.env`-Datei gehört nicht ins Image und nicht ins Deployment.

### 3. Ablauf je Release

1. **Release prüfen:** `scripts/container_release.py verify --stage intake`
   gegen die Freigabedatei des Instituts; vor dem Ausrollen
   `verify --stage rollout --deployment <gerendert>.yaml`. Exit 0 heisst
   geprüft, Exit 2 gesperrt.
2. **Rollen:** `provision_postgres_roles.py --phase roles` (durch die DBA).
3. **Migrator:** `PROCESS_ROLE=migrator python scripts/server_migrate.py` –
   der einzige Weg für Schemaänderungen.
4. **Rechte:** `provision_postgres_roles.py --phase grants`.
5. **Web und Worker ausrollen.** Bereitschaft: `/health/live` und
   `/health/ready`.

Das Image wird immer per Digest des freigegebenen Releases eingesetzt, nie
per Tag.

#### 3.1 Erstinstallation mit HSM

Migrator starten (das Schema entsteht, danach sperrt er mit
`KEK_VERSION_UNREGISTERED`), Schlüsselversion als Vier-Augen-Entscheid
registrieren (`python scripts/kek_versions.py register --request-id <antrag>`),
Migrator erneut starten.

Bekannte Grenze (Befund K-07, in Arbeit): Der Vier-Augen-Antrag setzt einen
laufenden Web-Prozess voraus, der Web-Prozess startet aber erst mit
registrierter Schlüsselversion. Klären Sie den Ablauf vor einer
Erstinstallation mit dem Lieferanten.

#### 3.2 Beispiel-Deployment

`docs/bank/deployment-beispiel.yaml` ist eine Vorlage. Laut Befund K-08 (in
Arbeit) fehlen darin unter anderem `CORS_ORIGINS`,
`STRICT_TENANT_ISOLATION`, `ERASURE_JOURNAL_KEY`, `SERVE_MAIN_FRONTEND` sowie
die Volumes für Löschjournal und HSM-Bibliothek. Übernehmen Sie die Datei
nicht unverändert.

#### 3.3 Wahlfunktionen

Jede Wahlfunktion hat einen eigenen Schalter und startet nur mit ihren
Institutswerten:

| Schalter | Funktion |
|---|---|
| `OIDC_ENABLED` | Anmeldung über den Identitätsdienst; verlangt unter anderem `OIDC_ACCEPTED_ACR`, `OIDC_LOCAL_LOGIN` und ein ausdrücklich gesetztes `SESSION_IDLE_MINUTES` |
| `SCIM_ENABLED` | Anlage und Deaktivierung von Konten durch den Verzeichnisdienst |
| `MACHINE_ACCESS` | Maschinenzugänge der Integrationsclients (`/api/v1`) |
| `EVENTS_ENABLED` | signierte Webhooks an Systeme des Instituts |
| `SIEM_EXPORT_ENABLED` | Export der Auditkette an das SIEM |

#### 3.4 Betriebswerte: was Ares erzwingt und was nicht

Das Register nennt 47 Werte, die das Institut, der Owner oder die
Rechtsberatung entscheiden. Ares setzt dafür keine Vorgaben. Nicht jeder
fehlende Wert führt zu einer technischen Sperre:

- **Start verweigert** (21): der Prozess startet ohne den Wert nicht
  und nennt den Sperrcode. Bei Wahlfunktionen gilt das, sobald ihr Schalter
  gesetzt ist.
- **Funktion lehnt ab** (6): der Prozess läuft, die betroffene
  Funktion antwortet mit dem Sperrcode.
- **Release-Werkzeug bricht ab** (2): die Prüfung liegt im Werkzeug
  ausserhalb des laufenden Produkts.
- **Keine Software-Sperre** (18 von 47): Ares kann den Entscheid nicht
  prüfen. Das Institut weist ihn in seiner Abnahme nach.

| Betriebswert | Sperrart | Sperrcode |
|---|---|---|
| `legal.outsourcing_classification` | keine Software-Sperre | – |
| `legal.data_residency` | keine Software-Sperre | – |
| `ops.vendor_support_access` | keine Software-Sperre | – |
| `governance.responsibility_matrix_approval` | keine Software-Sperre | – |
| `ops.deployment_topology` | Start verweigert | `BANK_TOPOLOGY_UNDECIDED` |
| `db.connection_pool` | Start verweigert | `DB_POOL_POLICY_MISSING` |
| `db.timeouts` | Start verweigert | `DB_TIMEOUT_POLICY_MISSING` |
| `db.ca_bundle_reference` | Start verweigert | `DB_TLS_IDENTITY_REQUIRED` |
| `ops.container_resources` | keine Software-Sperre | – |
| `ops.privileged_read_audit_policy` | keine Software-Sperre | – |
| `ops.network_policy` | keine Software-Sperre | – |
| `kms.provider_type` | Start verweigert | `KEK_PROVIDER_UNDECIDED` |
| `kms.rotation_policy` | keine Software-Sperre | – |
| `kms.dual_control` | Funktion lehnt ab | `KEY_DUAL_CONTROL_UNDEFINED` |
| `kms.outage_behaviour` | keine Software-Sperre | – |
| `kms.dek_cache_policy` | keine Software-Sperre | – |
| `idp.oidc_trust` | Start verweigert | `OIDC_TRUST_UNCONFIGURED` |
| `idp.mfa_assurance` | Start verweigert | `EXTERNAL_MFA_ASSURANCE_INSUFFICIENT` |
| `idp.session_policy` | Start verweigert | `SESSION_POLICY_MISSING` |
| `idp.emergency_accounts` | Start verweigert | `EMERGENCY_ACCOUNT_POLICY_MISSING` |
| `idp.scim_scope` | keine Software-Sperre | – |
| `idp.jwks_cache_policy` | keine Software-Sperre | – |
| `idp.scim_bulk_change_policy` | Start verweigert | `SCIM_BULK_POLICY_MISSING` |
| `machine.token_policy` | Start verweigert | `MACHINE_TOKEN_POLICY_MISSING` |
| `machine.sender_constraint_profile` | Start verweigert | `SENDER_CONSTRAINT_PROFILE_MISSING` |
| `machine.rate_limits` | Start verweigert | `RATE_LIMIT_POLICY_MISSING` |
| `machine.credential_rotation_policy` | keine Software-Sperre | – |
| `api.idempotency_policy` | Funktion lehnt ab | `IDEMPOTENCY_POLICY_MISSING` |
| `governance.dual_control_policy` | Funktion lehnt ab | `DUAL_CONTROL_POLICY_MISSING` |
| `api.lifecycle_policy` | keine Software-Sperre | – |
| `import.connector_field_authority` | Funktion lehnt ab | `CONNECTOR_AUTHORITY_UNAPPROVED` |
| `import.payload_limits` | Funktion lehnt ab | `IMPORT_LIMIT_POLICY_MISSING` |
| `import.retention_and_deletion` | Funktion lehnt ab | `RETENTION_POLICY_MISSING` |
| `events.signature_mode` | Start verweigert | `WEBHOOK_SIGNATURE_MODE_UNAPPROVED` |
| `events.delivery_policy` | Start verweigert | `WEBHOOK_DELIVERY_POLICY_MISSING` |
| `events.target_allowlist` | Start verweigert | `WEBHOOK_TARGET_NOT_ALLOWED` |
| `export.document_link_lifetime` | keine Software-Sperre | – |
| `events.replay_policy` | Start verweigert | `WEBHOOK_REPLAY_POLICY_MISSING` |
| `ops.service_targets` | keine Software-Sperre | – |
| `ops.restore_drill` | keine Software-Sperre | – |
| `dsg.erasure_journal_retention` | Start verweigert | `ERASURE_JOURNAL_KEY_MISSING` |
| `worker.lease_policy` | Start verweigert | `WORKER_LEASE_POLICY_MISSING` |
| `telemetry.siem_target` | Start verweigert | `SIEM_TARGET_UNCONFIGURED` |
| `telemetry.log_retention` | keine Software-Sperre | – |
| `telemetry.export_gate` | Start verweigert | `TELEMETRY_GATE_UNDECIDED` |
| `release.signing_identity` | Release-Werkzeug bricht ab | `RELEASE_SIGNER_UNAVAILABLE` |
| `release.approval_policy` | Release-Werkzeug bricht ab | `RELEASE_POLICY_MISSING` |

Die Begründung je Wert steht im Register im Feld `enforcement_note`. Ein Test
(`ares-backend/tests/test_k29_operating_register_truth.py`) vergleicht jede
Angabe dieser Tabelle und des Registers mit dem Quelltext.

### 4. Sicherung im Serverbetrieb

Sicherung, Wiederherstellung auf einen Zeitpunkt, Replikation und
Ausfallsicherheit betreibt die Plattform des Instituts. Ares liefert dazu:

- die Restore-Probe `scripts/server_restore_probe.py`, die eine
  wiederhergestellte Datenbank prüft, bevor sie produktiv gesetzt wird;
- das Löschjournal, das **nicht** in den Datenbanksicherungen liegen darf,
  damit gelöschte Kundendaten nach einer Wiederherstellung erneut gelöscht
  werden.

Das Vorgehen steht im [Notfallhandbuch](notfall.md), Teil B.
