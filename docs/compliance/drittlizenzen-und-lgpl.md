# Drittlizenzen, LGPL-Austauschweg und Nutzungsrecht der Kursquelle (K-16)

Stand: 18.12.2026. Gilt für die Desktop-Auslieferung (Installationsprogramm mit
`ares-api.exe`) und das Server-Image. Keine Rechtsberatung: Abschnitt 5 nennt,
was der Owner rechtlich bestätigen lassen muss.

## 1. Was ausgeliefert wird und wo die Hinweise liegen

| Auslieferung | Hinweisdatei | Lizenztexte |
|---|---|---|
| Desktop | `resources/backend/THIRD_PARTY_NOTICES.md` (lesbar neben der EXE) und dieselbe Datei in `ares-api.exe` | in der Hinweisdatei; Python-Laufzeit und C/C++-Laufzeit von Microsoft: `resources/backend/LICENSE.python.txt`; Laufzeit der Oberfläche: `LICENSE.electron.txt` und `LICENSES.chromium.html` im Installationsordner |
| Server-Image | `/app/ares-backend/THIRD_PARTY_NOTICES.md` | in der Hinweisdatei; Betriebssystem-Pakete: `/usr/share/doc/<Paket>/copyright` und `/usr/share/common-licenses` im Image |

Die Hinweisdatei nennt je Komponente Paket, Version, Lizenz (SPDX), Quelle und
den vollständigen Lizenztext aus dem Artefakt.

## 2. Wie das Inventar entsteht

Quelle der Wahrheit sind die Lockdateien:

- `ares-backend/requirements-release.lock` und `requirements-sqlcipher.txt` (Desktop-EXE),
- `ares-backend/requirements-server.lock` (Server-Image),
- `ares-desktop/package-lock.json` (Desktop-Shell, nur Produktiv-Pakete, dazu die Laufzeit `electron`),
- `ares-desktop/frontend/reporting/package-lock.json` (Reporting-Oberfläche, nur Produktiv-Pakete),
- eingecheckte Fremddateien: `frontend/vendor/chart.min.js`, Schriften unter `ares-backend/assets/fonts`, Länderumrisse.

`scripts/generate_third_party_notices.py` arbeitet in drei Schritten:

1. `collect --cache <Ordner>` (braucht Netz, nur bei geänderten Abhängigkeiten):
   lädt genau die per Hash gebundenen Artefakte (Python-Pakete für Windows x64
   und Linux x86_64, npm-Tarballs), prüft den Hash und liest Lizenzangabe und
   Lizenzdateien aus dem Artefakt. Ergebnis: `scripts/third_party/inventory.json`
   und `license_texts.json`. Es wird nichts geraten: ohne SPDX-Angabe in den
   Paket-Metadaten zählt nur, was der Lizenztext belegt; zusammengesetzte
   Lizenzdateien brauchen eine von Hand gelesene, an die Version gebundene
   Einordnung (`REVIEWED_COMPOSITE`), sonst bleibt die Lizenz `UNKNOWN`.
2. `render` (ohne Netz, deterministisch): erzeugt `ares-backend/THIRD_PARTY_NOTICES.md`.
3. `check` (ohne Netz): Vollständigkeit gegen die Lockdateien, Positivliste,
   Aktualität der Hinweisdatei. Der Desktop-Build (`build-backend.js`) bricht
   ohne bestandenen `check` ab; `tests/test_k16_third_party_notices.py` prüft
   dasselbe in der CI.

Nach jeder Änderung an einer Lockdatei: `collect` und `render` neu ausführen
und das Ergebnis einchecken. Der Test ist sonst rot.

## 2a. Liefernachweis der nativen Bibliotheken

Binärpakete bringen neben ihren eigenen Erweiterungsmodulen fremde Bibliotheken
mit (Ordner `<Paket>.libs`). Die Lizenz des Pakets deckt diese nicht ab. Darum
gibt es je nativer Datei einen Nachweis:

- `scripts/third_party/native_files.json` (erzeugt von `collect` bzw.
  `collect-native`): jede `.pyd`, `.dll`, `.exe` (Windows) und `.so` (Linux) der
  per Hash gebundenen Wheels mit Pfad und Prüfsumme, und zwar aller Wheels, die
  die Lockdatei für die Plattform bindet (welches `pip` im Image wählt, hängt
  vom Zielsystem ab). Stand: 474 Dateien in 49 Wheels.
- `scripts/third_party/native_attribution.json` (von Hand geprüft): ordnet jede
  fremde Bibliothek einer Bezeichnung, einer Lizenz, ihrer Herkunft und dem
  mitgelieferten Lizenztext zu. Eigene Erweiterungsmodule (415 Dateien) fallen
  unter die Lizenz ihres Pakets; alles in einem Ordner `*.libs` und jede lose
  DLL oder EXE braucht eine ausdrückliche Regel (59 Dateien).
- Zulässige Textquellen, sonst keine: (a) eine Lizenzdatei im Paket selbst, mit
  einem Merkmal, das im Text stehen muss; (b) eine Datei aus dem Anhang der
  Hinweisdatei; (c) für die Desktop-Auslieferung das Lizenzdokument der
  Python-Laufzeit des Builds, unverändert kopiert nach `LICENSE.python.txt`;
  (d) für das Server-Image eine Datei des Basis-Images (nur der Volltext der
  LGPL-2.1 für `libquadmath`, deren Hinweis in der Lizenzdatei des Pakets steht).
- **Es wird kein Lizenztext erfunden oder nachgebaut.** Liefert ein Paket für
  eine Bibliothek keinen Text mit, steht sie als offene Beilage im Nachweis
  (Hinweisdatei, Abschnitt 5.3; unten R-3).

Was die Prüfungen rot macht:

| Prüfung | Wo | Rot, wenn |
|---|---|---|
| `check` und `tests/test_k16_native_license_evidence.py` | CI, Desktop-Build | native Datei ohne Zuordnung; Regel ohne Datei; Textverweis ohne Beleg; offene Beilage ausserhalb des Server-Images; Liste der offenen Beilagen ändert sich |
| `scripts/packaging_smoke.py` | gepackte EXE (CI-Job Packaging Smoke) | eine `.pyd`/`.dll` in der EXE oder im Ordner `lgpl` stammt weder mit Pfad und Prüfsumme aus einem gebundenen Wheel noch byte-gleich aus der Python-Laufzeit des Builds (für die C-Laufzeit von Microsoft, `api-ms-win-*` und `ucrtbase`: byte-gleich aus dem Windows-Verzeichnis des Build-Rechners); `LICENSE.python.txt` fehlt, ist verändert oder nennt die C/C++-Laufzeit von Microsoft nicht; offene Beilage in der Desktop-Auslieferung |
| `scripts/container_release.py` (Inventar aus den Schichten) | gebautes Server-Image (CI-Job Container Build), jedes Release | eine `.so` der Laufzeitumgebung steht nicht mit Pfad und Prüfsumme im Nachweis; Hinweisdatei im Image fehlt oder weicht vom Quellstand ab; `/usr/share/common-licenses/LGPL-2.1` fehlt. Sperre: `RELEASE_NATIVE_LICENSE_MISSING` |

Nicht Teil dieses Nachweises: Bibliotheken, die statisch in ein
Erweiterungsmodul eingebaut sind (siehe R-4, R-5), die Laufzeit der Oberfläche
(R-7) und die Betriebssystem-Pakete des Basis-Images (R-7).

## 3. Lizenz-Positivliste

- **Freizügig** (Weitergabe mit Urheber- und Lizenzhinweis): MIT, BSD, ISC,
  Apache-2.0, PSF-2.0, Zlib, 0BSD, Unlicense, CC0, BlueOak, OFL-1.1 und
  gleichartige (vollständige Liste: `PERMISSIVE` im Skript).
- **Dateibezogenes Copyleft**: MPL-2.0 (nur `certifi`, unverändert weitergegeben).
- **LGPL**: nur zulässig, wenn die Bibliothek ersetzbar ausgeliefert wird (Abschnitt 4).
- **GPL und andere starke Copyleft-Lizenzen**: nicht zulässig. Zwei benannte
  Ausnahmen betreffen nur Build-Werkzeuge: `pyinstaller` (Bootloader-Ausnahme
  wörtlich im Lizenztext) und `pyinstaller-hooks-contrib` (GPL-Teil sind
  Build-Skripte, die nicht in die EXE gelangen).
- **Mitgelieferte Laufzeitbibliotheken in Binärpaketen** (`numpy`, `scipy`):
  die GCC-Laufzeitbibliothek steht unter GPL mit GCC-Laufzeitausnahme
  (zulässig). `libquadmath` (LGPL) kommt nur im Linux-Paket vor und liegt dort
  als eigene, ersetzbare Datei; im Windows-Paket wäre sie ein Fehler (Test).
  Das Paket nennt für `libquadmath` nur den Lizenzhinweis; der Volltext der
  LGPL-2.1 liegt im Server-Image unter `/usr/share/common-licenses/LGPL-2.1`
  (am gebauten Image geprüft).

Ein neues Paket mit unbekannter oder nicht freigegebener Lizenz, mit fehlendem
Lizenztext oder mit einem Lizenztext, der (L)GPL ohne geprüfte Einordnung
erwähnt, lässt `check` und den Test scheitern.

## 4. LGPL in der Desktop-Auslieferung

Betroffen: `frozendict`, `psycopg` und `psycopg-binary` (je LGPL-3.0).

Die LGPL verlangt, dass Empfänger die Bibliothek durch eine geänderte,
schnittstellengleiche Fassung ersetzen können. In einer Ein-Datei-EXE
eingebettet wäre das praktisch nicht möglich. Gewählter Weg (LGPL-3.0
Ziffer 4 Buchstabe d Variante 1, «geeigneter Mechanismus für gemeinsam
genutzte Bibliotheken»):

- Der Build bettet die drei Pakete **nicht** in `ares-api.exe` ein
  (`--exclude-module`), sondern kopiert sie unverändert nach
  `resources/backend/lgpl/` (`generate_third_party_notices.py lgpl-export`).
- `ares-backend/packaging_lgpl_rthook.py` lädt genau diese Pakete, und nur
  diese, aus dem Ordner neben der EXE. Es gibt bewusst keinen allgemeinen
  Suchpfad: andere Modulnamen werden aus dem Ordner nie geladen.
- Im Ordner liegen `LIESMICH.txt` (Austauschschritte, Quelltext-Adressen) und
  `LIZENZEN/` (LGPL-3.0 je Paket, GPL-3.0 als Bezugstext).
- Der Import-Selbsttest der gepackten EXE (`--self-test-imports`) scheitert,
  wenn eines der Pakete aus der EXE statt aus dem Ordner geladen wird oder
  fehlt; der Packaging-Smoke prüft zusätzlich, dass keine Dateien dieser Pakete
  in der EXE liegen und dass Ordner und Hinweisdatei im Installationspaket sind.

Austausch durch die Nutzerin oder den Nutzer: Ares beenden, den Paketordner
(und den zugehörigen Ordner `*.dist-info`) unter `resources/backend/lgpl`
durch die eigene Fassung für CPython 3.12 (Windows x64) ersetzen, Ares
starten.

**Server-Image:** Alle Python-Pakete liegen als einzelne Dateien unter
`/opt/venv/lib/python3.12/site-packages`. Ein abgeleitetes Image kann sie
ersetzen; es ist nichts weiter nötig.

## 5. Offene Punkte: rechtliche Bestätigung durch den Owner nötig

| Nr. | Punkt | Stand im Produkt |
|---|---|---|
| R-1 | Genügt der Austauschweg aus Abschnitt 4 den Pflichten der LGPL-3.0 (Ziffer 4 d und e)? Insbesondere: Sind «Installationsinformationen» geschuldet, und genügt der Verweis auf die öffentlichen Quelltext-Adressen oder braucht es ein eigenes schriftliches Quelltext-Angebot? | Technisch umgesetzt; Quelltext-Adressen in `LIESMICH.txt` und der Hinweisdatei. |
| R-2 | Die ausgelagerten Dateien (`.pyd`, `.dll`, `.py`) sind nicht Teil der signierten EXE. Soll der Hersteller sie mit signieren, und wie verträgt sich das mit dem Austauschrecht? | Nicht signiert; der Hash-Nachweis der Auslieferung erfasst sie als Dateien des Pakets. |
| R-3 | **Auflage, Server-Image nicht an Dritte weitergeben, solange offen.** Das Linux-Paket `psycopg-binary` bringt in `psycopg_binary.libs` 14 fremde Bibliotheken mit. Für `libpq` (PostgreSQL-Lizenz) und OpenSSL (`libcrypto`, `libssl`) stehen die Texte im Anhang der Hinweisdatei. Für elf Dateien liefert das Paket keinen Lizenztext: MIT Kerberos (`libgssapi_krb5`, `libkrb5`, `libk5crypto`, `libkrb5support`, `libcom_err` in zwei Fassungen), OpenLDAP (`libldap`, `liblber`), Cyrus SASL (`libsasl2`), `libkeyutils`, `libcrypt`. Ares erfindet diese Texte nicht. Zu entscheiden: (a) die Texte der genauen Fassungen aus den Quelltext-Archiven der Hersteller beilegen (Fassung je Bibliothek belegen; aus den Dateien ablesbar sind nur Kerberos 1.22.2, keyutils 1.5.8 und Cyrus SASL 2.1.26) oder (b) auf einen Treiber ohne diese Beigaben wechseln (reines Python-Paket `psycopg` mit `libpq` aus dem Betriebssystem; verlangt eine Paketinstallation im Laufzeit-Image, die das Image heute bewusst nicht hat). | Jede der elf Dateien steht mit Prüfsumme im Nachweis und in der Hinweisdatei (Abschnitt 5.3); die Liste ist per Test festgeschrieben. Das Release-Inventar weist sie als `native_license_open` aus. Die Desktop-Auslieferung enthält keine dieser Dateien (Windows-Paket: nur `libpq` und OpenSSL). |
| R-4 | `sqlcipher3` enthält SQLCipher und OpenSSL statisch, ohne deren Lizenztexte. Die Hinweisdatei führt beide mit Text; die genaue SQLCipher-Version steht nur im Build-Protokoll. | Text aus dem Quelltext-Repository des Herstellers übernommen. |
| R-5 | `pillow` enthält FreeType (wahlweise FreeType-Lizenz oder GPLv2). Ares stützt sich auf die FreeType-Lizenz; sie verlangt eine Nennung in der Dokumentation. | Nennung in der Hinweisdatei. |
| R-6 | `passlib` nennt für mitgelieferte Wortlisten nur «Creative Commons License» mit Verweis; die genaue Lizenzfassung steht nicht im Paket. | Text unverändert wiedergegeben; Ares nutzt die Wortlisten nicht. |
| R-7 | Laufzeit der Oberfläche und Basis-Image: Ares gibt die vom jeweiligen Hersteller erzeugten Lizenzdateien unverändert weiter und prüft nur, dass sie im Paket liegen. | Packaging-Smoke prüft das Vorhandensein. |
| R-8 | Nutzungsrecht der Kursquelle (Abschnitt 6). | Owner-Entscheid. |
| R-9 | `numpy` und `pandas` legen im Windows-Paket die C++-Laufzeitbibliothek von Microsoft bei (`msvcp140`), die Python-Laufzeit `vcruntime140`; der Paketierer legt zusätzlich die C-Laufzeit aus dem Windows des Build-Rechners bei (`api-ms-win-*`, `ucrtbase`). Microsoft gibt dafür keinen eigenen Lizenztext zum Beilegen heraus; die Bedingungen für die Weitergabe stehen im Lizenzdokument der Python-Laufzeit («Microsoft Distributable Code»). Genügt dieser Hinweis auch für die von `numpy`, `pandas` und dem Paketierer beigelegten Dateien, oder sollen die Dateien der C-Laufzeit aus der EXE genommen werden (ab Windows 10 Teil des Betriebssystems)? | `LICENSE.python.txt` liegt unverändert neben der EXE; der Packaging-Smoke prüft Vorhandensein, Herkunft und den Abschnitt. |
| R-10 | Für OpenSSL in `psycopg-binary` verweist der Nachweis auf den OpenSSL-Text im Lizenzdokument der Python-Laufzeit (Apache-2.0, gleicher Wortlaut); die genaue OpenSSL-Fassung im Paket ist nicht aus dem Paket belegt. | Text im Anhang der Hinweisdatei. |

## 6. Kursquelle ohne Nutzungsrecht für den kommerziellen Einsatz

Die voreingestellte Kursquelle ist eine kostenlose Quelle, deren
Nutzungsbedingungen den kommerziellen Einsatz nicht erlauben (Vermerk im Kopf
von `services/market_data/providers/yfinance_provider.py`). Am Verhalten ändert
K-16 nichts: Ares ruft Kurse erst ab, wenn die Administration die
Datenübermittlung freigegeben hat; bis dahin ist der Abruf pausiert.

Neu ist die Anzeige: Unter Administration > Datenpipeline steht zuoberst ein
Hinweis zum Nutzungsrecht der Kursquelle mit

- dem Zustand (pausiert oder aktiv),
- dem Nutzungsrecht je konfigurierter Quelle,
- den Schritten für die Administration: Nutzungsrecht klären; im Server-Betrieb
  die eigene lizenzierte Quelle und ihren Schlüssel als Betriebswerte setzen
  (`PRICE_REFRESH_PRIMARY_PROVIDER`, `MARKET_DATA_PROVIDERS`, Schlüssel des
  Anbieters); in der Desktop-Installation die Datenübermittlung für Marktdaten
  nur freigeben, wenn das Nutzungsrecht geklärt ist.

**Owner-Entscheid nötig:** Die Desktop-Installation hat keine Eingabe für eine
eigene Kursquelle oder einen eigenen Schlüssel (die installierte Version liest
weder eine `.env`-Datei noch Umgebungsvariablen der Benutzerin oder des
Benutzers). Zu entscheiden ist, ob Ares (a) weiter mit der kostenlosen
Standardquelle ausgeliefert wird, (b) eine Eingabe für eine lizenzierte Quelle
in der Administration bekommt oder (c) der Hersteller selbst eine lizenzierte
Quelle einkauft und einbindet. Bis dahin gilt der sichere Zustand: kein Abruf
ohne Freigabe, deutlicher Hinweis vor der Freigabe.
