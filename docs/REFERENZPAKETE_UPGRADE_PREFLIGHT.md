# Referenzpakete: Preflight vor dem Upgrade auf `e5f1a3c7d9b2`

Die Datenbank-Revision `e5f1a3c7d9b2` setzt die Zustandsregel der Referenzpakete
durch (Status und Entscheidungsangaben müssen zusammenpassen).

- **PostgreSQL:** Die Regel ist ein CHECK. Er prüft auch alle bestehenden Zeilen. Eine inkonsistente Altzeile lässt das Upgrade abbrechen. Das ist gewollt (fail-closed): Der Bestand wird nie still verändert.
- **SQLite:** Die Regel wirkt über Trigger auf neue Schreibvorgänge. Bestehende Zeilen werden dabei nicht geprüft, der Preflight zeigt sie trotzdem an.

## 1. Preflight (rein lesend)

Vor jedem Upgrade, aus dem Verzeichnis `ares-backend`:

```
python scripts/preflight_reference_packages.py --sqlite PFAD/zur/ares.db
python scripts/preflight_reference_packages.py --postgres-url URL [--schema NAME]
```

- Das Skript schreibt nie. SQLite öffnet es schreibgeschützt, PostgreSQL in einer `READ ONLY`-Transaktion, die zurückgerollt wird.
- Ausgabe: alle Zeilen, die die Regel verletzen, mit Zeilen-ID (`id`), Paket (`package_id`), Version und Status.
- Exit-Code:
  - `0`: keine Verletzung, Upgrade möglich;
  - `2`: Verletzungen gefunden, Upgrade erst nach freigegebener Bereinigung;
  - `3`: Tabelle fehlt.
- Für PostgreSQL mit der Eigentümer- bzw. Migrationsrolle ausführen (dieselbe Rolle, die das Upgrade fährt).

## 2. Manueller Bereinigungsweg (nur nach Freigabe)

Eine automatische Korrektur gibt es nicht und ist verboten. Der bestehende
Datenbank-Guard schützt die Entscheidungsangaben (Einreichung, Freigabe,
Ablösung, Widerruf, Ablehnung) auch gegenüber dem Betrieb vor Änderungen. Die
gemeldete Zeile lässt sich deshalb nicht „geradebiegen“.

Für jede gemeldete Zeile:

1. **Sichern:** vollständiges Backup der Datenbank (`scripts/backup_now.py` bzw. Betreiberverfahren).
2. **Fachlich klären:** Der Portfolio-Management- bzw. IC-Verantwortliche stellt fest, welcher Zustand richtig ist. Gibt es eine echte Freigabe mit IC-Protokoll? Ohne Beleg gilt die Zeile nicht als freigegeben.
3. **Schriftlich festhalten und von einer zweiten Person freigeben lassen:**
   - Zeilen-ID, Zustand, Befund, vorgesehener Weg, Beleg;
   - Freigabe durch eine zweite Person (Vier-Augen-Prinzip).
4. **Weg je Status:**
   - **Status `DRAFT`** (Entwurf mit zustandsfremden Angaben): Der Entwurf wird entfernt (`DELETE` der einen Zeile; der Guard erlaubt das nur für Entwürfe). Danach wird das Paket über die normale Oberfläche neu importiert und eingereicht.
   - **Alle anderen Status:** Es gibt bewusst keinen Anwendungsweg. Zulässig ist nur:
     - die Wiederherstellung aus einem Backup vor der Abweichung; oder
     - ein einzelner, freigegebener Wartungseingriff mit Eigentümerrechten in einer Transaktion, durch den Betrieb, mit Protokoll.
     Das Paket gilt bis dahin nicht als freigegeben. Die betroffene Policy darf nicht verwendet werden.
5. **Preflight wiederholen:** Erst bei Exit-Code `0` das Upgrade fahren.

Die Bereinigung gehört in das Betriebsprotokoll (Datum, Personen, Zeilen-IDs, Freigabe-Referenz).
