"""Groessen-Budget des Monolithen (Electron-Frontend, eine HTML-Datei).

Ratchet, nur sinkend: neue Fachlogik gehoert in Module bzw. die React-App,
nicht in den Monolithen. Die Grenze ist die Zeilenzahl beim Einfuehren
des Budgets, Toleranz 0. Wer den Monolithen verkleinert, senkt
``MONOLITH_MAX_LINES`` im selben PR auf den neuen Stand; anheben ist nicht
vorgesehen (nur per ausdruecklichem Owner-Entscheid).

N-861-5 (Pruefrunde #861): zusaetzlich ein Byte-Budget. Das Zeilen-Budget
allein liess sich umgehen, indem Code an bestehende Zeilen angehaengt wird.
Gemessen mit LF-Zeilenenden (eine CRLF-Arbeitskopie zaehlt gleich). Grenze =
Stand beim Einfuehren, Toleranz 0, ebenfalls nur sinkend.

N-861-9: 1908660 = gemessener gemeinsamer Stand nach dem Merge von #858
(r5/livetest-fixes, enthaelt #853) in #861 (Merge-Reihenfolge #858 -> #861).
Kein Anheben gegenueber einem gemergten Stand: das Budget existierte nur auf
#861 (1902644), #858 brachte seine geprueften Live-Test-Fixes (+6016 Bytes)
ohne Byte-Budget mit; beide Staende werden hier zusammengefuehrt.

H3/I-04 (2026-11-07): Nach der Integrationsprobe lag der Monolith exakt am
Budget (31190 Zeilen / 1908660 Bytes). Drei in sich geschlossene Bloecke
wurden verhaltensneutral ausgelagert (ares.css, intro-sequence.js,
goal-review-runtime.js; siehe tests/monolith_source.py). Budget gesenkt auf
den neuen Stand 27675 / 1695446 (der Ratchet bleibt: nur sinkend). Die
ausgelagerten Dateien bekommen je ein eigenes Budget nach derselben Regel
(Stand beim Einfuehren, Toleranz 0) -- sonst waere die Auslagerung ein
Schlupfloch, ueber das der Monolith unbemerkt weiterwaechst.

H8 Kundeninformation/KYC/Vertretung (2026-11-07): neue Masken im neuen Teil
client-compliance.js (eigenes Budget, Stand bei Einfuehrung); sie haengen sich
selbst in Administration und Stammdaten ein. Im Monolithen nur die Einbindung;
renderAuditLogTable ist mit der Feldbezeichnung (N-873-09) in den Teil
umgezogen. Der Monolith schrumpft dabei (Budget auf den neuen Stand).

C-890-01 (2026-11-11): client-compliance.js +5 Zeilen/+727 Bytes fuer die
Statuszeile der KYC-Wiedervorlage-Policy (Budget auf den neuen Stand).
C-890-01 Nachtrag 1: neuer Teil kyc-review-policy.js (eigenes Budget, Stand bei
Einfuehrung); adminUpdateNewUserRoleHint aus dem Monolithen umgezogen -- der
Monolith schrumpft trotz Einbindung (Budget gesenkt: 27631 Z./1692930 B).
C-890-01 Nachtrag 2: kyc-review-policy.js +63 Z./+4282 B fuer "Offene
KYC-Freigaben" (Entscheid der zweiten Person); Monolith unveraendert.
C-890-01 Nachtrag 3: kyc-review-policy.js 413/24620 (Einladung der externen
Compliance-Person, 2FA-Hinweis, Konto-Herkunft), client-compliance.js 465/29504
(Hinweis "keine Kundennamen", Warnung bei Personendaten).
C-890-01 Nachtrag 4: kyc-review-policy.js 421/25340 (Einladung nur per Mail,
Weitergabe-Hinweis, Herkunftsindiz und Kompromittierungs-Hinweis).
C-890-01 Nachtrag 5: kyc-review-policy.js 427/25832 (Mailfehler-Hinweis,
Kompromittierungs-Satz).
H10 Datenschutz-Governance (2026-11-11): neue Masken im neuen Teil
privacy-governance.js (eigenes Budget, Stand bei Einfuehrung). Im Monolithen
nur die Einbindung; renderAuditLogPagination ist unveraendert in den Teil
umgezogen, der Monolith schrumpft (Budget auf den neuen Stand).
RC-CH-1 Teil 2a (Merge H10 nach C-890-01): beide Pakete lagern je eine
Funktion aus dem Monolithen aus (adminUpdateNewUserRoleHint ->
kyc-review-policy.js, renderAuditLogPagination -> privacy-governance.js);
beide Einbindungen bleiben. Budget bewusst auf den gemessenen Stand des
Integrationsbaums gesenkt: 27617 Z./1691994 B (kleiner als beide Seiten).

H6 (2026-11-07, Asset-Allocation-Grafik): Torte/Legende/SOLL-Quoten-Logik
und die zugehoerigen Stile nach ``aa-chart.js``/``aa-chart.css`` verlegt
(neue Teile mit eigenem Budget, Stand beim Einfuehren). Monolith dadurch
27639 / 1689802, ``ares.css`` 1143 / 90070 -- beide Budgets entsprechend gesenkt
(Stand H6-Feinschliff; die neuen Teile sind noch nicht gemergt, ihr Budget ist
der Stand bei der Einfuehrung durch diesen PR).

G7 (2026-11-11, gemeinsamer Rundungsformatter): Formatter-Logik nach
``presentation-rounding.js`` (eigenstaendiges Modul, STANDALONE_FRONTEND_MODULES)
verlegt; fmtNumber/fmtPct/formatRappen u. a. delegieren nur noch. Monolith dadurch
27619 / 1689693, ``aa-chart.js`` 329 / 20791 -- beide Budgets gesenkt.
H-153 Nachtrag 1: restliche Anzeige-Rundungen und Mandatswaehrung -> 27613 / 1689320,
``aa-chart.js`` 318 / 20791.
H-153 Nachtrag 2 (N-894-01..06): 27598 / 1689133, ``aa-chart.js`` 318 / 20681.
H-153 Nachtrag 3 (N-894-07..11, CHF-Guard): 27582 / 1688745, ``goal-review-runtime.js`` 1588 / 84613.
H-153 Nachtrag 4 (Grundregel Waehrung, N-894-12..17): 27447 / 1682837, ``goal-review-runtime.js`` 1564 / 83881,
``aa-chart.js`` 316 / 20632 (Kommentare gekuerzt, Budgets gesenkt).
RC-CH-1 Teil 2b (Merge G7+H6 nach H8/C-890-01/H10): Auslagerungen beider
Seiten gelten; Budget bewusst auf den gemessenen Stand des Integrationsbaums
gesenkt: 27389 Z./1679385 B (kleiner als beide Seiten).

E2 Nachhaltigkeitspraeferenzen (Dok. 106, 2026-11-07): Kundenmaske im neuen
Teil sustainability-preferences.js mit eigenem Budget. Im Monolithen nur die
Einbindung; Platz dafuer durch eine gemeinsame Themen-Namensliste
(AA_THEME_NAMES statt dreier gleicher Literale), er schrumpft dabei.
RC-CH-1 Teil 2b (Merge E2 nach G7): Budget auf den gemessenen Stand des
Integrationsbaums gesenkt: 27389 Z./1679248 B.

H9 (2026-11-08, Owner-UX): Gate der verbesserten Kurve in der
Vermoegensentwicklung nach ``ist-projection-gate.js`` (neuer Teil, Budget =
Stand bei Einfuehrung); erfundene Demo-/Platzhalterpfade entfernt. Monolith
27613 / 1687921 -- Budget entsprechend gesenkt. Danach Warnbox/Badge der
Risikofaehigkeits-Plausibilitaet aus der Maske entfernt: 27504 / 1681449.
H9 Nachtrag 1 (2026-11-11, Pruefrunde 61d8d69d): IST-Grafik-Aufbau in
``ist-projection-gate.js`` verschoben (IST-Horizont, Server-Pruefung),
Sitzungsgrenze als neuer Teil ``session-boundary.js``, Demo-IST-Pfad in
initCharts entfernt. Monolith 27460 / 1679579 -- gesenkt.
H9 Nachtrag 2 (2026-11-12): IST-Projektion aus EINER Server-Basis
(``ist-projection-basis.js``, neuer Teil), Kennzahlen-Renderer der
Vermoegensentwicklung nach ``ist-projection-gate.js`` verschoben. Monolith
27413 / 1676448 -- gesenkt.
H9 Nachtrag 4 (N-892-05..08): ungesicherte Eingaben als neuer Teil
``unsaved-changes.js``, ``doLogout`` nach ``session-boundary.js`` verschoben.
Monolith 27401 / 1676042 -- gesenkt.
RC-CH-1 Teil 2b (Merge H9 nach G7/E2): H9-Auslagerungen gelten; die G7-
Waehrungslogik der verschobenen Renderer ist in ist-projection-gate.js
nachgezogen (toter KPI-Zweig entfernt), die ESG-Erkennung in
unsaved-changes.js zeigt auf die E2-Karte. Budget auf den gemessenen Stand
gesenkt: 27163 Z./1666083 B; ist-projection-gate.js 288/15951,
unsaved-changes.js 86/4604.
CCX-P3-FX (2026-11-14): Vermoegenszufluesse (Waehrung je Zufluss) samt
cashflowSummaryQuery als neuer Teil ``wealth-inflows.js`` (282/16491)
ausgelagert; Monolith auf den gemessenen Stand gesenkt: 26905 Z./1651192 B.
CCX-P4 (2026-11-14): Publikationsstatus der Soll-Allokation und "Portfolio
umsetzen" (drei Funktionen umgezogen) als neuer Teil
``allocation-publication.js`` (276/13973); Monolith auf den gemessenen Stand
gesenkt: 26746 Z./1644375 B.
CCX-P3 Nachtrag 1 (N-909-07): Finalisierung mit Bestaetigung "Bewertung
aktuell" als Teil ``finalize-attestation.js`` (27/1705); Monolith 26887 Z./
1650341 B.
Merge P3 Nachtrag 1 in CCX-P4 (2026-11-18): beide Teile gelten; die P4-Statusmeldung
nach dem Finalisieren ("Kundenwirksam wird es nach der Publikation" +
refreshAllocationPublication) sitzt jetzt in ``finalize-attestation.js``
(27/1753); Monolith auf den gemessenen Stand gesenkt: 26728 Z./1643476 B.
CCX-P3 Nachtrag 2 (N-909-11): Wechselkurs-Editor als Teil
``fx-rates-editor.js`` (99/5202) ausgelagert; Monolith 26827 Z./1647400 B.
Merge P3 Nachtrag 2 in CCX-P4 (2026-11-18): alle drei Teile gelten
(allocation-publication.js, finalize-attestation.js 27/1753 mit P4-Meldung,
fx-rates-editor.js 99/5202); Monolith auf den gemessenen Stand: 26668 Z./1640535 B.
H11 Hygiene-Welle: Rueckfrage beim Mandatswechsel (unsaved-changes.js),
Anfragezaehler (sustainability-preferences.js), Ladehinweis
(privacy-governance.js), Vorzeichen-Fix -- je Datei ohne Wachstum; Budget auf
den gemessenen Stand gesenkt: 27161 Z./1666013 B; unsaved-changes.js 83/4476,
sustainability-preferences.js 517/26065, privacy-governance.js 500/35256.
Merge H11 in H12 (2026-11-18): alle Teile beider Seiten gelten; Monolith und
Teilbudgets auf den gemessenen Stand nach dem Merge: 26665 Z./1640432 B; privacy-governance.js
500/35256, sustainability-preferences.js 517/26065 (H11-Stand).
K1 Property-Gate (2026-11-19): Wertsteigerungs- und Amortisationsfeld aus der
Vermoegensmaske entfernt (Hinweis "Zins und Amortisation als Ausgaben-Cashflow
erfassen"), "Gemischt" nur noch als Altbestand waehlbar; Monolith 26662 Z./1639661 B.
K1-Nachtrag 1 (N-913-01/-11): Amortisationsfeld zurueck (Zins/Amortisation werden
aus den erfassten Werten gerechnet), tote Altmaske #m-edit-hypo entfernt; Monolith
26632 Z./1637553 B.
Integration H12+K1 (2026-11-19, r5/kern-integration): alle Teile beider Seiten
gelten; Monolith auf den gemessenen Stand nach dem Merge: 26629 Z./1637450 B.
K2 Kernkette CH (Dok. 115, 2026-11-19): Berater-Fuehrung als neuer Teil
``advisor-guidance.js`` (Budget = Stand bei Einfuehrung). Im Monolithen nur
Einbindung und Hooks; vier nie geoeffnete Legacy-Masken (m-edit-depot/-immo/
-hypo/-custom, mit Drittbank-Namen) und statische Platzhalterdaten entfernt --
der Monolith schrumpft (Budget gesenkt). allocation-publication.js schrumpft
(Einzelfreigabe-Ablauf nach advisor-guidance.js), finalize-attestation.js
ebenso; client-compliance.js +4 Z./+474 B fuer E2E-18 (Zeitpunkt der Uebergabe
sekundengenau, lokale Zeit und Kanal-Label).
K2-Nachtrag 1 (Pruefbericht H-166): Monolith 26485 Z./1625431 B (Hooks gegen
nominale Mischsummen, tote m-edit-Verweise entfernt, zwei Kommentare gekuerzt);
unsaved-changes.js 85/4470 (tote Masken-Eintraege). advisor-guidance.js ist im
selben, noch nicht gemergten PR eingefuehrt; sein Einfuehrungsstand umfasst den
Nachtrag (728/43966: Erst-Einrichtungsdialog mit "spaeter", Finalisieren-
Wegweiser, Verzehr-Logik, Grund fuer den gesperrten Ist-Pfad).
Integration H12+K1+K2 (2026-11-19, r5/kern-integration): alle Teile aller
Seiten gelten; Monolith und Teilbudgets auf den gemessenen Stand nach dem Merge:
26479 Z./1624968 B; unsaved-changes.js 82/4342 (H11-Rueckfrage + K2-Bereinigung).
KN-U Kernkette-Nachtrag Classic-UI (Dok. 117, 2026-11-19): neuer Teil
``mandate-view.js`` (Budget = Stand bei Einfuehrung): Reset beim Mandatswechsel,
Banner unter der Kopfzeile, veraltete Soll-Allokation mit Ursache, "Umrechnung
offen" statt "keine Position", Verzehr-Kachel. clearStrategySummaryForDirtyState
ist in den Teil umgezogen; der Monolith schrumpft trotz Umlaut-/Textkorrekturen.
advisor-guidance.js, fx-rates-editor.js, ist-projection-basis.js gesenkt.
Kern-Integration Runde 2 (H-167, KN-B + KN-U): Stammdaten-Maske speichert einen
unberuehrten Horizont-Vorschlag nicht mehr (Save-Autofill ersetzt); Monolith
gemessen 26450 Z./1623866 B.
KN3-U Kernkette Runde 3 (Dok. 118 / H-167 R2, Classic-UI): neuer Teil ``kn3-ui.js``
(Budget = Stand bei Einfuehrung): gemeinsame Bandlogik, Betraege nach Kurs-/
Vermoegensaenderung, KYC-Formular, neues Mandat auffindbar, kein "veraltet" ohne
Strategie. Umgezogen: reviewBandVisualHtml (ares.html), aresTerm und Cashflow-HUD
(mandate-view.js). Alle betroffenen Budgets gesenkt bzw. gehalten (Monolith,
goal-review-runtime.js, client-compliance.js, mandate-view.js).
KN4-U Kernkette Runde 4 (Dok. 119 / H-172-Pruefung, Classic-UI): neuer Teil
``kn4-ui.js`` (Budget = Stand bei Einfuehrung): ein Reset fuer Kundenwechsel und
neues Mandat, eine Rundungsquelle je Zahl, Portfolio bei veralteter Strategie,
fehlendes Ist nicht bewertbar. normalizeCashflowProjectionLabels aus ares.html
umgezogen, reviewBandVisualHtml (ohne Aufrufer) aus kn3-ui.js entfernt. Budgets
gesenkt: Monolith, kn3-ui.js, aa-chart.js. Zusatz Pitch-Selbsttest (DEMO-B1/B2/B4): kn4-ui.js
245/13547 (Stand bei Einfuehrung inkl. Zusatz), finalize-attestation.js gesenkt auf 1741 B.
Kern-Integration R4 (N-917R3-08, H-176): aresSplitIs100 (Depot-/Vorsorge-Aufteilung = Serverregel)
nach kn4-ui.js statt in den Monolithen: kn4-ui.js 246/13742, Monolith gesenkt auf 1623083 B.
KN5 (H-176-Pruefung): neuer Teil ``kn5-ui.js`` (Budget = Stand bei Einfuehrung): Review mit
Reserve ausserhalb der Strategie (N-917R4-02; Label = PDF, +46 B nach N858-5), Hinweis ohne Apportionierung (N-917R4-05);
allocationReserveBreakdown aus ares.html umgezogen -> Monolith gesenkt auf 26418/1622457.
kn4-ui.js 250/14025: Toleranzschranke direkt in aresPortfolioDisplayPositions (N-917R4-05,
Korrektur der bestehenden Apportionierung, keine neue Funktion; Hinweis in kn5-ui.js).
H-179 L2/L3 Vertragsschicht (2026-11-21): neuer Teil ``owner-content.js`` (Budget = Stand
bei Einfuehrung, 298/18904; Fixrunde 1 N-927-01 Freigabe-Ansicht der Pruefperson: 324/20182); im Monolithen nur die Einbindung (+42 B, gleiche Zeile) und
der Vorgabe-Ort «Zürich» der Vertragsmaske entfernt (Ort = Pflichtfeld): 1622472 B.
P5b-CI-Fix (H-185, CTO-Entscheid): refreshStrategyData rechnet bei 409/anderen Ladefehlern
nicht mehr still neu (nur bei 404) -> Monolith gesenkt auf 26417/1622445.
Merge H-179 + P5b (ca5da413): Monolith aus dem Tree gemessen 26417/1622460.
P5c (H-186, CTO-Entscheide N-930-01/-02): neuer Teil ``p5c-ui.js`` (Budget = Stand bei
Einfuehrung, 27/1932): goalStatusView (Zielstatus nur aus M-3) und loadStrategyOnly (keine
stille Neuberechnung). Im Monolithen entfallen goalSuccessAmpel, rvGoalProbBadge,
goalAchievabilityStatusLabel und vier Ampel-70/45-Stellen -> Monolith gesenkt auf
26388/1620963; goal-review-runtime.js gesenkt auf 1561/83782, finalize-attestation.js auf 27/1733.
P5c Fixrunde 1 (H-186-Pruefung, CTO-Entscheide): Schalter Auto-Recompute (scheduleAutoRecompute,
AUTO_RECOMPUTE_ENABLED) aus ares.html entfernt -> Monolith gesenkt auf 26341/1618586;
finalize-attestation.js gesenkt auf 24/1621 (doppelter Kommentar weg). p5c-ui.js 34/2382:
neue Sperre finalizeLocked (N-933-04) im eigenen Teil statt im Monolithen.
Merge r5/kern-integration (dedc2f24, L2/L3) in P5c Fixrunde 1: aus dem Tree gemessen
26341/1618601 (unter beiden Elternstaenden 26417/1622460 bzw. 26341/1618586 + Script-Zeile owner-content.js).
KN9 (N-931-01): Karte der Beratungsprotokoll-Liste (advisoryLogCardHtml, mit
Integritaetswarnung) nach advisory-log-finma.js (eigenes Modul) umgezogen; KN9 /
N-933R-02: nach manuellem Speichern der Soll-Allokation kein dirty (+1 Zeile). Nach
dem Merge von b9574ed5 aus dem Tree gemessen: 26330/1617095. p5c-ui.js 34/2376
(Hinweistext finalizeLocked gekuerzt und korrigiert).
KN9a (N-934-03): dirty kennt die Quelle (Bandbreiten = 'manual'); nach dem Speichern
der manuellen Soll-Allokation faellt nur dieser Anteil weg (afterManualTargetSave in
p5c-ui.js, Hinweis in finalizeLocked je Quelle). Monolith gesenkt auf 26330/1616990;
p5c-ui.js 44/3318 (neue Logik im eigenen Teil statt im Monolithen).
L2b (H-190): neuer Teil ``advice-contract.js`` (Budget = Stand bei Einfuehrung):
Beratungsvertrag in der Classic-Vertragsmaske; saveContractDocumentDraft aus dem
Monolithen umgezogen -- der Monolith schrumpft trotz Script-Zeile auf 26282/1614959.
owner-content.js 336/21153 (beim Erfassen: wo der Text erscheint).
L2d (H-194, N-938-01): Massnahme eines Interessenkonflikts als Auswahlliste im neuen
Teil ``conflict-mitigation.js`` (Budget = Stand bei Einfuehrung, 14/854); im Monolithen
ersetzt ein leeres select das Freitextfeld -> Monolith gesenkt auf 26282/1614900.
UX-L0 (Codex-UX-Audit 25.11.2026): neuer Teil ``ux-step-states.js`` (Budget = Stand bei
Einfuehrung, 43/2177): Schrittanzeige current/visited/complete (UX-CH-02). Im Monolithen
entfallen die Intro-Statusleiste und die positionsbasierte OK-Logik (UX-CH-01) -> Monolith
gesenkt auf 26252/1612569 trotz Script-Einbindung; intro-sequence.js 761/36764 (Ladeschritte
ohne Behauptungen wie "synchronized", "validated", "ready").
RC-Kopf (27.11.2026): L2d und UX-L0 zusammengefuehrt (beide Script-Einbindungen in einer
Zeile) -> Monolith 26252/1612542.
UX-L1a (UX-CH-05, Sie-Ansprache): reine Textaenderung in bestehenden Zeilen, Sie-Formen
sind laenger -> Monolith 26252/1612646 auf dem UX-Strang, im RC-Kopf 26252/1612619 (+77 B, keine neue Logik, keine neue Zeile).
UX-L1b (UX-Vertrag 27.11.2026, WCAG AA): im Dark-Theme zeigt --text-muted auf --n5 (6.4:1 auf
--surface statt 4.23:1); --n4 bleibt fuer Grafik/Linien. ares.css 1143/90094 (+24 B, keine neue Zeile).
UX-L1c (UX-Vertrag 27.11.2026, Typografie): jede Schriftgroesse unter 12 px (Tabellen,
Badges/Tags/Chips, Schrittkreise unter 10 px) auf das Minimum angehoben; nur Zahlwerte in
bestehenden Zeilen ("9px" -> "12px" ist 1 Byte laenger). Monolith 26252/1612882, ares.css
1143/90162, goal-review-runtime.js 83798, client-compliance.js 29971, kyc-review-policy.js 25842,
owner-content.js 21170, privacy-governance.js 35258, fx-rates-editor.js 5093,
mandate-view.js 35397, advisor-guidance.js 43964 (keine neue Zeile, keine neue Logik).
H-206 S3 (Codex-Vertrag 2026-11-28): die sechs Eingabefelder der Gebuehrenvereinbarung
(fee-*-bps) stehen laut Abnahmevertrag im Monolithen; dazu zwei Nav-Eintraege
(Hauspolitik & Freigaben), das leere Panel sec-refpkg und die Einbindung von
admin-house-policy.js. Keine Logik im Monolithen (alles im eigenen Modul):
Monolith 26272/1615721 (+20 Zeilen, +2839 B).

H-226 B3a (Unternehmens-Login): ``updateBootstrapHint`` und
``checkBootstrapStatus`` aus dem Monolithen nach ``session-boundary.js``
verschoben (Anmeldemaske), dort neu der Firmen-Login-Knopf (per DOM erzeugt),
``startEnterpriseLogin`` und ``completeEnterpriseLoginFromFragment``. Im
Monolithen nur noch der einzeilige Aufruf beim Start und die Bedingung fuer die
Ersteinrichtung: Monolith auf den gemessenen Stand gesenkt 26234/1613971;
session-boundary.js 150/7494.

H-226 B5g (Vier-Augen-Entscheide): Logik im eigenen Modul ``dual-control.js``
(haengt sich selbst in die Administration ein); im Monolithen nur die
Einbindung in der bestehenden Skriptzeile. Eine reine Trennlinie (Kommentar)
entfernt: Monolith gesenkt auf 26233/1613828.

H-226 B3c (AC-37): alle Inline-Skripte des Monolithen unveraendert in
``ares-main-01.js`` .. ``ares-main-12.js`` ausgelagert (Dokumentreihenfolge,
gleiche Ausfuehrungsreihenfolge; das wirkungslose Kommentarskript zu Chart.js
entfaellt). Monolith gesenkt auf 3765/348471; jeder neue Teil hat sein Budget (Stand
beim Einfuehren, Toleranz 0).

H-226 B3c v2: Inline-Handler als ``x-<ereignis>``-Attribute (Verteiler
``ares-actions.js``), Intro-Stile als Teil ``intro-screen.css`` (62/6839).
Monolith gesenkt auf 3703/340939; alle geschrumpften Teile auf den neuen Stand gesenkt.

K-10 (Kaeuferpruefung H-282): die Benutzerzahl der Firma liess sich im
Einzelfirmenbetrieb nirgends anheben. Das Eingabefeld samt Speichern steht im
bestehenden Teil advisor-guidance.js (Administration > Firma): 763/46101
(+35 Z./+2190 B., Budget auf den neuen Stand). Im Monolithen nichts; in
ares-main-05.js nur der Hinweistext am Limit ("Operator" -> Administration >
Firma), dabei 7 Bytes kleiner: 95/8239 (gesenkt).

Codex H-287 (C-H283-13-02): ohne gesetzten Lizenzwert zeigt Administration >
Firma statt des Eingabefelds einen Hinweis (typisierter Block
LICENSE_USER_LIMIT_UNCONFIGURED vom Server): advisor-guidance.js 764/46440
(+1 Z./+339 B., Budget auf den neuen Stand). Monolith und ares-main unveraendert.

K-05 (H-282): Wiederherstellungsschluessel als eigenes Modul ``backup-recovery.js``
(haengt sich selbst in Administration > Datenbank ein); im Monolithen nur die
Einbindung in der bestehenden Skriptzeile. Eine reine Trennlinie (Kommentar)
entfernt: Monolith gesenkt auf 3702/340931.

K-44 (UX-03): Passwort-Hilfe als Ansicht in der Anmeldung im neuen Modul
``login-password-help.js`` (geladen ueber desktop-api.js); openResetRequest
delegiert nur noch, doResetRequest entfaellt -> ``ares-main-07.js`` gesenkt auf 78/6001.

K-47 (Pflicht-Passwortwechsel): ``initApp`` startet erst nach dem Wechsel
(Gate in ``ares-main-09.js``, Fortsetzung in ``ares-main-06.js``); eine reine
Trennlinie und zwei Leerzeilen entfernt, ares-main-06 kompakter: ares-main-09.js
4936/288118, ares-main-06.js 14/1138 (beide gesenkt).

H-283 UX-01: Kundenantwort Nachhaltigkeit im neuen, nachgeladenen Modul
esg-answer-summary.js; nur Texte korrigiert: ares-main-09.js 288115 B,
ares-main-12.js 912638 B (gesenkt).

K-45 (UX-04): 2FA-Einrichtung zeigt die Einrichtungsadresse nicht mehr im Klartext,
der Schluessel steht unter "Manuell einrichten" -> ``ares-main-03.js`` gesenkt auf 161/13244;
Ersatzcode-Anmeldung im neuen Modul ``twofa-login-backup.js`` (geladen ueber desktop-api.js).

H-283 UX-02: Strategieaussage im Review im neuen, nachgeladenen Modul
strategy-statement.js; die Kachel liest den Namen aus dem Ergebnis statt aus
dem Risikoprofil: ares-main-12.js 912608 B, mandate-view.js 35383 B (gesenkt).

K-46 (Fondsuniversum): Freigabe-Dialog, Deaktivieren/Aktivieren aus
``ares-main-12.js`` in das eigenstaendige Modul ``fund-universe-admin.js``
verlegt (Rueckfrage beim Deaktivieren, Dialog ueber der Administration); im
Monolithen nur die Einbindung, ein Kommentar entfaellt: Monolith 3702/340897,
``ares-main-12.js`` 16544/908978 (beide gesenkt).

P2-7 (H-284, Ortszeit): Formatter im eigenstaendigen Modul ``local-time.js``; Einbindung in
ares.html durch gekuerzten Kommentar ausgeglichen. Monolith 3699/340656, Teile auf den neuen Stand gesenkt.

H-282 P2-4 (Hausmatrix-Knoepfe im Bild): ``#admin-policy-detail`` erhaelt
``min-width:0`` statt des doppelten Abstands ``margin-top:8px`` (Grid-Abstand
14px bleibt). Monolith gesenkt auf 3703/340936.

P2-8 (H-284): Live-Preis-Meldung nutzt Status/Meldung des Servers; ares-main-12.js 16608/912490.

P2-10 (H-284): Fehlertexte ueber das eigenstaendige Modul ``user-messages.js``; Einbindung durch
entfernten Kommentar ausgeglichen. Monolith 3701/340864, Teile auf den neuen Stand gesenkt.

A-8 (H-283, deterministische Projektion): ``buildCurrentBaselineProjection``
aus ``ares-main-12.js`` nach ``ist-projection-gate.js`` verlegt und dort um die
Zielabfluesse des Servers ergaenzt (IST-Vergleichslinie auf derselben Basis wie
der SOLL-Hauptpfad). ``ares-main-12.js`` gesenkt auf 16590/911310;
``ist-projection-gate.js`` 332/18567 (verlegte Funktion + 21 Zeilen Logik).

A-9 (H-283, Steuerbasis sichtbar): Hinweis ``Steuerbasis: ...`` beim Faecher und
bei der Zielerreichung; Logik in ``ist-projection-gate.js`` (368/20212), im
Monolithen nur zwei Aufrufe -- ``ares-main-12.js`` 16592/911456, weiterhin unter
dem Stand vor A-8 (16612/912640).

H285-04 (Anlagehorizont-Label): die doppelte Anzeige-Tabelle RISK_HORIZON_DISPLAY_LABELS
entfaellt (ein Verweis auf RISK_HORIZON_CANONICAL_LABELS); die Auswertung nennt den
Wortlaut der Antwort. ``ares-main-12.js`` gesenkt auf 16601/912409.

H285-06 (Auswertung Risikoprofil): Finaler Rahmen, Profilname, Beschreibung und
Score-Zeile nach ``risk-score-display.js`` verlegt (eigenstaendiges Modul, berechnet und
uebersteuert getrennt); ``ares-main-12.js`` gesenkt auf 16585/910613, ``ares-main-10.js``
(Dialogfeld «Aktueller Score (berechnet)») auf 197/10308.

K-25a (Sharpe-Ratio, risikofreier Satz aus der CMA): die Sharpe-Rechnung der
Projektion (fester Satz 80 bps) aus ``ares-main-12.js`` nach ``aa-chart.js``
verlegt und dort um Satz, Quelle und Begruendung ergaenzt. ares-main-12.js
gesenkt auf 16606/912189, Monolith auf 340934 Bytes (Festwert aus dem Hinweistext
entfernt); ``aa-chart.js`` 352/22673 (neue Fachlogik im ausgelagerten Teil).

K-16 (Kaeuferpruefung H-282): Hinweis "Nutzungsrecht der Kursquelle" im Bereich
Datenpipeline der Administration (renderSourceLicensing/hookMarketDataLicensing) im
bestehenden Teil privacy-governance.js, der die Freigabe der Datenuebermittlung
bereits fuehrt; Monolith unveraendert. privacy-governance.js 532/37313.

K-25b (Wechselkurse exakt): die Kurs-Eingaben schneiden nicht mehr auf vier
Dezimalen ab (``step="any"``, Anzeige ohne ``toFixed(4)``); beide Teile
schrumpfen: fx-rates-editor.js 97/5082, advisor-guidance.js 728/43903.
H-291 (#1053): Code-Marke im Waehrungsbasis-Banner entfernt (Code bleibt in data-reason-code);
ares-main-09.js auf den gemessenen Stand gesenkt 4907/286963 (auf der Integration).
H-292 (#990, Owner 2026-12-21): SOLL-Quoten klappen nur noch ueber den Listener auf
#at auf (doppeltes x-click entfernt); aa-chart.js auf der Integration gemessen 351/22608.
H-292 (#1107, Owner 2026-12-21): Cashflow-Schritt ohne SOLL-Kurve und SOLL-Kennzahlen
(Kacheln Verbessert/CAGR Zielpfad/Mehrwert und Zeile optimierte Renditen entfernt);
K-22-Beschriftung istSollSeriesLabel entfaellt mangels SOLL-Linie. Auf der Integration
gemessen: Monolith 3685/338812, ist-projection-gate.js 244/13257,
ist-projection-basis.js 95/5190, ares-main-12.js 16334/897460 (alle gesenkt).
H-292 (#1118, Umlaute in den SOLL-Quoten): aa-chart.js und kn3-ui.js zeigen
Unterklassen und Begruendungen ueber aresTerm; auf der Integration gemessen: aa-chart.js 349/22541,
kn3-ui.js 258/14883 (beide gesenkt).
H-292 (#1129): Test-Kennzeichen am Logo statt Streifen #phase0-banner (Stil im neuen
Teil phase0-badge.css). Auf der Integration gemessen: Monolith 3677/338375,
ares-main-02.js 11/434 (beide gesenkt).
H-292 BT-19 (Entscheid D7): neutrale Bezeichnungen statt Indexnamen Dritter in der
Backtest-Benchmark-Auswahl (kuerzer als zuvor): Monolith auf den gemessenen Stand
gesenkt 3703/340907; ares-main-12.js 16612/912608.
H-292 BT-04: die Backtest-Kopfzeile der App zeigt die Benchmark-Bezeichnung aus dem
gemeinsamen Benchmark-Kontext (statt eigener Sub-Asset-Zusammenfassung), kuerzer:
ares-main-12.js auf den gemessenen Stand gesenkt 16607/912589.
H-292 BT-15 (Entscheid D6): Stress-Tabelle der App nennt die Spalte
«Erholungsdauer des Referenzereignisses (Markt)»; Fusszeile ohne Jargon
gekuerzt, netto kleiner: ares-main-12.js auf den gemessenen Stand gesenkt 16612/912630.
H-292 BT-07: die App zeigt die Pflichthinweise des Servers statt eigener
«Netto p.a.»-Notiz, kuerzer: ares-main-12.js gesenkt auf 16599/912322.
H-294 (nicht messbar, Jahresend-Drawdown): ares-main-12.js gemessen gesenkt auf
16592/912212.
H-292 D8: «A/B-Backtest» heisst «Szenariovergleich (Erwartungswerte)» (Knopf,
Dialogtitel, Statustext); Tooltip und Kommentare gekuerzt, netto kleiner:
Monolith auf den gemessenen Stand gesenkt 3703/340918; ares-main-12.js 16612/912625.
H-294 (D8, Szenariovergleich: Basis/aria): gemessen gesenkt auf 3702/340918;
ares-main-12.js 16610/912521.
H-299 (IST-Vorsorge nicht doppelt): Kommentare in ``ares-main-09.js``/``ares-main-12.js``
gekuerzt, Fix passt ins Budget; beide auf den gemessenen Stand gesenkt (4933/287852,
16612/912600).
H300-02 (Police bis Ablaufwert wie Ledger): Kommentare in ``ares-main-09.js`` gekuerzt,
auf den gemessenen Stand gesenkt (4926/287707).
Integration tester/2026-12-22b (H-303): auf der Integration gemessen, alle gesenkt:
Monolith 3676/338322, ares-main-09.js 4895/286321, ares-main-12.js 16258/895045,
ist-projection-gate.js 240/13137.
Nach #1144/#1142 erneut gemessen und gesenkt: Monolith 3676/338300, ares-main-09.js
4885/285872, ares-main-10.js 195/10081, ares-main-12.js 16255/894888.
H301-01 (Kapitalbezugssteuer nur als Kundeneingabe): Default-Spiegel
``pensionLumpsumTaxDefaultBps`` entfernt, Kommentar in ``ares-main-12.js`` gekuerzt;
Monolith und Teile 09/10/12 auf den gemessenen Stand gesenkt (3703/340917,
4920/287397, 195/10127, 16609/912443).
H301-02 (Ziel nach Pfadende nicht bewertet): Anzeige in ``ares-main-09.js`` kompakt,
Kommentare gekuerzt; Teil auf den gemessenen Stand gesenkt (4932/287752).
H-306 AUD-BT-08 (Backtest-Indexbasis ohne Geldbetrag): neue Darstellungshelfer im
eigenstaendigen Modul ``backtest-view.js``; Schnellwahl «Seit 1988» entfernt (Daten
liegen erst spaeter vor). Gemessen gesenkt: Monolith 3675/338175, ares-main-12.js
16254/894822.
H-306 AUD-BT-11 (Waehrung der Stress-Szenarien): Fusszeile der Stress-Tabelle ruft
btStressCcy (backtest-view.js), Kommentar gekuerzt; ares-main-12.js gemessen
gesenkt auf 16252/894754.
H-306 Hinweis (deutsche Backtest-Beschriftungen): Kommentare gekuerzt, Monolith
3672/338035, ares-main-12.js 16247/894543 (gemessen gesenkt).
H-306 (Rechenkern-Gruende, A/B «nicht messbar»): Helfer in backtest-view.js,
ares-main-12.js gemessen gesenkt auf 16245/894456.
H-306 (Depot-Check-Darstellung): App blendet abgeleitetes IST aus, TER mit Abdeckung,
eine HHI-Stufung, «Depotwert IST», ohne Fremdmarke; Tabellenkoepfe kompakter erzeugt.
Auf den gemessenen Stand gesenkt: Monolith 3676/338281, ares-main-12.js 16255/894707.
Integration 3c (#1147/#1150/#1148 auf 3b): auf den gemessenen Stand gesenkt, Monolith
3672/337999, ares-main-12.js 16231/894018.
[INT] 3c #1148 x #1149 (dcNoIst: AUD-DC-09 ohne fiktives IST in der App): Kommentar
gekuerzt, ares-main-12.js gemessen gesenkt auf 16230/894017.
[INT] 3c CIO-Ueberleitung (dc-wealth-basis): Kommentar FUND-EDIT-DELETE gekuerzt,
ares-main-12.js gemessen gesenkt auf 16226/893864.
Merge #1153 (H-306 rest2) in 3c: Monolith 3672/337999 (Stand 3c, unter #1153 338011),
ares-main-12.js gemessen gesenkt auf 16224/893789.
Merge #1152 (R-00c) in 3c: ares-main-12.js gemessen gesenkt auf 16221/893730.
H139 (Codex H-305, #1139: IST und SOLL im gleichen Intervall): toter Mischpfad
buildImprovedTotalProjectionFromStrategy entfernt, Kommentare gekuerzt; gemessen
gesenkt: Monolith 3672/337994, ares-main-09.js 4878/285439, ares-main-12.js
16192/892051, ist-projection-gate.js 234/13009.
Merge #1155 (H139) in 3d: gemessen ares-main-09.js 4874/285326, ares-main-12.js
16189/891992 (unter beiden Seiten).
Codex-Auflage #1135 (Paar = letzter Ueberlebender, auf 3c @05b2874d): Label/Tooltip
vom Server, Kommentare gekuerzt; ares-main-12.js gemessen gesenkt auf 16221/893724.
Merge #1157 (#1135) in 3d: ares-main-12.js gemessen 16189/891986 (unter beiden Seiten).
H-310b (Vermoegensbasis je Position, Kommentar gekuerzt): ares-main-12.js gemessen
gesenkt auf 16221/893631.
H-310b Punkt 7 (Live-Rebalancing nennt «Basis Depotwert»): ares-main-09.js gemessen
gesenkt auf 4874/285470.
Merge #1160 (H-310b) in 3d: gemessen ares-main-09.js 4874/285324, ares-main-12.js
16189/891887 (unter beiden Seiten).
Merge #1162 (H-311) in 3d: Monolith gemessen gesenkt auf 3672/337992.
H-310 «bfs» (BFS-Sterbetafel 2025): Mortalitaets-Hinweis ohne alte Periode, Monolith
gemessen gesenkt auf 3672/337992. Depot-Check-Hinweis liest den typisierten
Veraltet-Grund (Sterbetafel), Kommentar entfernt; ares-main-12.js gemessen
gesenkt auf 16220/893689.
Merge #1163 (H-310 bfs) in 3d: gemessen Monolith 3672/337985, ares-main-12.js
16188/891852 (unter beiden Seiten).
H-318a (Backtest: Zeitraum mit Kurstagen, Begriffe «Jährliche Rückführung auf die
Strategie» / «Kaufen und Halten (ohne Rückführung)», Nachkommastellen wie PDF):
Helfer in backtest-view.js, Aufrufe kuerzer, Dark-Mode-Kommentar gekuerzt; gemessen
gesenkt: Monolith 3672/337961, ares-main-12.js 16188/891698.
H-316 (VV-Gebuehr je Vergleichsseite): Logik im eigenstaendigen Modul ``side-fees.js``,
TER-Feld aus der Strategie-Gebuehr entfernt (N4), Mehrwert-Saetze ersetzt; gemessen
gesenkt (Stand inkl. Merge #1163): Monolith 3661/337124, ares-main-08.js 165/10155,
ares-main-12.js 16188/891757.
Merge #1165 in 3e (nach #1168/#1164): gemessen Monolith 3661/337100, ares-main-12.js
16188/891603 (unter beiden Seiten).
H-321 (Pruefer W4-4, P1-1): Jahresachse der Projektionsgrafiken nach
``goal-analysis-integrity.js``; gemessen gesenkt: ares-main-09.js 4866/284809,
``goal-review-runtime.js`` 1548/83595 (Laufzeit «> Ende JJJJ», Kommentar gekuerzt).
H-325 (Pruefer W4-4 Runde 2, N3): eine Schreibweise «aufgebraucht bis Ende JJJJ»
im Achsenjahr; Kommentare gekuerzt, gemessen gesenkt: ``advisor-guidance.js``
758/46211, ``mandate-view.js`` 604/35128, ``ares-main-12.js`` 16173/890584,
``goal-review-runtime.js`` 1548/83593.
H-337 (Pruefer A1177, Hinweise fuer die Beratung): btRenderWarnings ins Modul
``backtest-view.js`` (btWarningsHtml) verschoben, Einfuegestelle bleibt in ares-main-12.js;
gemessen gesenkt auf 16180/891088 (DOM-Senken 224 -> 223).
Integration 4b (#1177 auf W4-4/W4-1): ares-main-12.js gemessen gesenkt auf 16145/890429.
Integration 4c (#1175 + #1185 Kalender: +345 Bytes ueber dem 4b-Budget): vier Trennlinien-
Kommentare gekuerzt; ares-main-12.js gemessen gesenkt auf 16144/890191 (nach #1173).
PK-12 (H-323 F4, VaR/CVaR 99 %): Zeilen, Tooltips und Anzeige im eigenen Modul
``risk-metrics-99.js``; im Monolithen nur die Einbindung, der falsche VaR-Tooltip
«max. erwarteter Verlust» entfaellt dort (gemessen gesenkt auf 336995 Bytes). Je ein
Aufruf in ares-main-09.js (Zuruecksetzen) und ares-main-12.js (Anzeige), dort ein
Kommentar gekuerzt: ares-main-12.js gemessen gesenkt auf 16144/890190.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MONOLITH = REPO_ROOT / "ares-desktop" / "frontend" / "ares.html"

MONOLITH_MAX_LINES = 3661
TOLERANCE_LINES = 0
MONOLITH_MAX_BYTES = 336995
TOLERANCE_BYTES = 0

# Ausgelagerte Teile: Dateiname -> (max. Zeilen, max. Bytes LF-normalisiert).
EXTRACTED_PART_BUDGETS = {
    "ares.css": (1143, 90162),
    "aa-chart.css": (66, 5970),
    "ares-main-01.js": (23, 1153),
    "ares-main-02.js": (11, 434),
    "ares-main-03.js": (161, 13241),
    "ares-main-04.js": (115, 10597),
    "ares-main-05.js": (95, 8239),
    "ares-main-06.js": (14, 1138),
    "ares-main-07.js": (78, 6001),
    "ares-main-08.js": (165, 10155),
    "ares-main-09.js": (4866, 284809),  # K-24: Anteilstext nach ist-projection-basis.js; H-287: Snapshot signiert; R-00d: Kopfkachel nach goal-analysis-integrity.js; H-321: Jahresachse ebendort (gesenkt)
    "ares-main-10.js": (195, 10081),
    "ares-main-11.js": (29, 1531),
    "ares-main-12.js": (16144, 890190),  # K-40/K-48: Inflationsplaner, Jahresrenditen -> fx-rates-editor.js; W4-4: Horizont-Anzeige -> goal-analysis-integrity.js; H-337 btWarningsHtml -> backtest-view.js (int4b/int4c gemessen gesenkt)
    "intro-screen.css": (62, 6839),
    "intro-sequence.js": (761, 36764),
    "aa-chart.js": (349, 22541),
    "ist-projection-gate.js": (234, 13009),  # H-292: IST-only (SOLL-Kurve und K-22-Beschriftung entfallen)
    "session-boundary.js": (150, 7494),
    "ist-projection-basis.js": (95, 5190),  # K-24: aresWealthShareText (aus main-09/12)
    "unsaved-changes.js": (82, 4342),
    "goal-review-runtime.js": (1548, 83593),  # H-325: gesenkt
    "client-compliance.js": (467, 29887),  # H-287: data-internal-block (+132 B, #1046 x #1051)
    "kyc-review-policy.js": (428, 25905),  # H-282 §8: Land ohne 2-Zeichen-Kuerzung (aresCountryCode)
    "owner-content.js": (336, 21165),
    "advice-contract.js": (361, 18904),
    "privacy-governance.js": (532, 37312),
    "sustainability-preferences.js": (517, 26053),
    "wealth-inflows.js": (282, 16488),
    "allocation-publication.js": (274, 14302),  # H-287: kein Sperrgrund im Kundengespraech (+6 Z./+527 B)
    "finalize-attestation.js": (24, 1621),
    "fx-rates-editor.js": (252, 13705),  # K-40: +Inflationsplaner aus ares-main-12.js, per createElement statt innerHTML (H-217)
    "mandate-view.js": (604, 35093),  # K-24/H-287: netOf signiert; Budget gehalten (Kommentare gekuerzt), Bytes gesenkt; H-325 gesenkt; A1200b gesenkt
    "kn3-ui.js": (258, 14883),
    "kn4-ui.js": (250, 14025),
    "kn5-ui.js": (105, 6960),
    "p5c-ui.js": (44, 3318),
    "conflict-mitigation.js": (14, 854),
    "ux-step-states.js": (43, 2177),
    "advisor-guidance.js": (758, 46204),  # H-325: gesenkt; A1200b F1 (Textquelle, Trennlinien gekuerzt) gesenkt
}


def _line_count(path: Path) -> int:
    return len(path.read_bytes().splitlines())


def test_monolith_does_not_grow_beyond_budget():
    actual = _line_count(MONOLITH)
    assert actual <= MONOLITH_MAX_LINES + TOLERANCE_LINES, (
        f"Monolith hat {actual} Zeilen, Budget {MONOLITH_MAX_LINES} (Toleranz "
        f"{TOLERANCE_LINES}). Logik auslagern statt den Monolithen zu vergroessern."
    )


def _byte_count(path: Path) -> int:
    return len(path.read_bytes().replace(b"\r\n", b"\n"))


def test_monolith_does_not_grow_beyond_byte_budget():
    actual = _byte_count(MONOLITH)
    assert actual <= MONOLITH_MAX_BYTES + TOLERANCE_BYTES, (
        f"Monolith hat {actual} Bytes, Budget {MONOLITH_MAX_BYTES} (Toleranz "
        f"{TOLERANCE_BYTES}). Logik auslagern statt an bestehende Zeilen anzuhaengen."
    )


def test_byte_budget_counts_appended_code_on_existing_lines(tmp_path):
    """Gegenprobe im Kleinen: gleiche Zeilenzahl, mehr Bytes -> erkannt."""
    base = tmp_path / "m.html"
    base.write_bytes(b"a\nb\n")
    grown = tmp_path / "g.html"
    grown.write_bytes(b"a; extra()\nb\n")
    assert _line_count(base) == _line_count(grown)
    assert _byte_count(grown) > _byte_count(base)
    crlf = tmp_path / "c.html"
    crlf.write_bytes(b"a\r\nb\r\n")
    assert _byte_count(crlf) == _byte_count(base)


def test_budget_has_no_tolerance():
    assert TOLERANCE_LINES == 0
    assert TOLERANCE_BYTES == 0


def test_extracted_parts_do_not_grow_beyond_budget():
    from tests.monolith_source import EXTRACTED_PARTS

    assert {name for name, _kind in EXTRACTED_PARTS} == set(EXTRACTED_PART_BUDGETS)
    for name, (max_lines, max_bytes) in EXTRACTED_PART_BUDGETS.items():
        path = MONOLITH.parent / name
        lines, size = _line_count(path), _byte_count(path)
        assert lines <= max_lines + TOLERANCE_LINES, (
            f"{name} hat {lines} Zeilen, Budget {max_lines}. Neue Logik in eigene Module."
        )
        assert size <= max_bytes + TOLERANCE_BYTES, (
            f"{name} hat {size} Bytes, Budget {max_bytes}. Neue Logik in eigene Module."
        )
