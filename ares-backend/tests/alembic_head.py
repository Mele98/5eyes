"""Alembic-Kopf der eingecheckten Migrationskette -- EINE Stelle fuer alle
Kopf-Pins der Tests (A1205b B5). Ein neues Delta setzt den Kopf nur hier neu;
vorher stand derselbe Wert in 17 Testdateien und erzeugte bei jeder
Integration 17 Textkonflikte.

Der Pin ist bewusst ein Literal (kein ``get_current_head()``): die Tests
sollen rot werden, wenn eine Migration einen zweiten Kopf oder einen
unerwarteten Kopf erzeugt.

Kette (neueste zuerst): H-394 Symbolnachtrag der Tagesreihen (c7e2a9f4d1b6) hinter h357a Nachmessung (a9d4c7e2f5b8) hinter R5 sqlock Trigger-Generation hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b Beobachtungsstatus hinter D1-12 Handelskalender je Jahresrendite hinter H-328 Tageskurs-Herkunft hinter H-314 W4-1 Produkt-Beta hinter W4-4 Planungsstandard Lebensdauer hinter H-316 Seitengebuehren hinter R-00d Fehlbetrags-Snapshot hinter H-297 Produktdaten-Pruefstatus hinter H-292 BT-18 Zinsreihen-Quarantaene hinter H-292 BT-11 Renditeschluessel hinter H-292 BT-12 Renditeprovenienz hinter K-26 CMA-Index je Firma hinter K-25c MWST-Status der Firma hinter K-25b exakter Wechselkurs hinter E-Mail je Firma eindeutig (H-287) hinter H-226 B5a Integrationskernel hinter H-226 B3a OIDC hinter H-226 B4b Rate-Limit hinter H-226 B4a Machine Principals hinter H-226 B2 KEK-Umschlag hinter C-H225-03 Leerlauf hinter H-222 Seed-BIGINT hinter H-208-Haertung hinter H-206 Referenzpakete hinter C-COMP-02 V2 (6.1/6.3/6.4) hinter C-COMP-02 hinter K3

Zielkette nach der Integration von #1209/#1200/#1197 (A1205b B5, Einreihung
durch die Integration): f2a6c9e4b8d1 -> a9d4 -> c7e2 (#1209) -> f2c6 (#1200) -> b4e7 ->
c3a7 (#1197) -> d9e4b7a2c6f1 (#1205, zuletzt).
"""

ALEMBIC_HEAD = "c7e2a9f4d1b6"
