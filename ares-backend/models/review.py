from sqlalchemy import DDL, BigInteger, CheckConstraint, Column, String, Integer, ForeignKey, UniqueConstraint, Index, event, text
from sqlalchemy.orm import relationship
from database import (
    CLIENT_INFORMATION_DELIVERY_SQLITE_TRIGGERS,
    REVIEW_TRIGGER_GENERATION_PG_FUNCTION,
    REVIEW_TRIGGER_GENERATION_PG_TRIGGER,
    REVIEW_TRIGGER_GENERATION_SQLITE_TRIGGERS,
    Base,
)


class ReviewTrigger(Base):
    __tablename__ = "review_triggers"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    trigger_type = Column(String, nullable=False)
    trigger_name = Column(String, nullable=False)
    threshold_bps = Column(Integer)
    frequency = Column(String)
    status = Column(String, nullable=False, default="Aktiv")
    next_due_at = Column(String)
    last_triggered_at = Column(String)
    triggered_value = Column(String)
    triggered_at = Column(String)
    triggered_notes = Column(String)
    calendar_exported = Column(Integer, nullable=False, default=0)
    calendar_exported_at = Column(String)
    is_system = Column(Integer, nullable=False, default=0)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    # REVIEW-STATE-003 (Codex-Audit 2026-08-27): resolve_trigger() verwarf
    # bisher das Pflichtfeld `decision` komplett (nur `triggered_notes` wurde
    # gelesen) und besass keinerlei Evidence-/Versions-Vertrag -- derselbe
    # Endpoint war beliebig oft wiederholbar und verschob bei jedem fruehen
    # Replay die Jahresfrist aus der aktuellen Serverzeit neu, ohne dass je
    # nachvollziehbar war, WER WANN WELCHEN Entscheid getroffen hat oder
    # welcher Faelligkeitsanker vorher galt. Diese vier Spalten sind
    # append-only befuellt (siehe routers/review.py::resolve_trigger) und
    # NULL fuer noch nie aufgeloeste Trigger sowie fuer Alteintraege vor
    # diesem Fix (additive Migration, siehe database.py::
    # ensure_runtime_columns()['review_triggers']).
    resolution_decision = Column(String)
    resolved_by = Column(String, ForeignKey("users.id"))
    resolved_at = Column(String)
    previous_next_due_at = Column(String)
    # R5 sqlock / C-H372-03 (Codex H-372): Generation des Triggers. Jede
    # Aenderung ueber das ORM zaehlt sie in der Datenbank hoch
    # (``_bump_review_trigger_generation``). Die Systempruefung merkt sich die
    # Generation vor der Berechnung und schreibt nur, wenn sie in der kurzen
    # Schreibtransaktion noch gilt -- eine aeltere Pruefung loest so nie einen
    # juengeren Alarm auf, auch bei gleichem Zeitstempel.
    generation = Column(Integer, nullable=False, default=0, server_default="0")

    mandate = relationship("Mandate", back_populates="review_triggers")


@event.listens_for(ReviewTrigger, "before_update")
def _bump_review_trigger_generation(_mapper, _connection, target) -> None:
    """C-H372-03: jede ORM-Aenderung eines Triggers zaehlt die Generation im
    selben UPDATE hoch (``generation + 1``, kein Lesen-Rechnen-Schreiben).
    A1205c N4: die Garantie gibt die Datenbank (``trg_review_triggers_
    generation``, database.py): ein UPDATE, das die Generation nicht erhoeht,
    erhoeht sie dort. Dieser Weg erspart nur den zweiten Schreibschritt.
    Garantie der Datenbank: streng steigend, nicht "genau +1" (A1205e A1: in der
    Produktions-DB loest ``trg_review_triggers_uat`` den Trigger ein zweites Mal
    aus, ein UPDATE ohne Generation und ohne ``updated_at`` zaehlt dort +2).
    Die App-Wege setzen ``updated_at`` mit und zaehlen genau +1."""
    target.generation = ReviewTrigger.__table__.c.generation + 1


for _generation_ddl in REVIEW_TRIGGER_GENERATION_SQLITE_TRIGGERS:
    event.listen(ReviewTrigger.__table__, "after_create", DDL(_generation_ddl).execute_if(dialect="sqlite"))
for _generation_ddl in (REVIEW_TRIGGER_GENERATION_PG_FUNCTION, REVIEW_TRIGGER_GENERATION_PG_TRIGGER):
    event.listen(ReviewTrigger.__table__, "after_create", DDL(_generation_ddl).execute_if(dialect="postgresql"))


class ContractDocument(Base):
    __tablename__ = "contract_documents"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    document_type = Column(String, nullable=False)
    title = Column(String, nullable=False)
    content_json = Column(String)
    pdf_path = Column(String)
    # Dokumenten-Archiv (Kundenfeedback 2026-08-20, FINMA-Nachweis): die
    # tatsaechlichen PDF-Bytes dieser Version, base64-kodiert -- analog zum
    # bestehenden data:-URI-Muster fuer Signaturen/QR-Codes (siehe
    # signature_advisor_image oben). pdf_path/checksum_sha256 existierten
    # zwar schon vorher im Schema, wurden aber nie befuellt (jeder Report-
    # Endpoint in routers/pdf_reports.py rendert bislang nur in-memory Bytes
    # direkt an den Client, ohne DB-Spur). services/document_archive.py
    # befuellt jetzt alle drei Felder bei jeder Generierung.
    pdf_base64 = Column(String)
    checksum_sha256 = Column(String)
    # Dokumenten-Archiv (2026-08-20): SHA-256 ueber die zugrundeliegenden
    # Fachdaten (das *Data-Dataclass aus services/pdf/base.py, VOR dem
    # Rendern), NICHT ueber die PDF-Bytes selbst. Grund: ReportLab betttet
    # pro Rendering einen wechselnden Font-Subset-Tag ein (siehe services/
    # pdf/reportlab_renderer.py) -- zwei Renderings mit IDENTISCHEM Inhalt
    # ergeben trotzdem unterschiedliche PDF-Bytes. checksum_sha256 bleibt
    # die Integritaets-Pruefsumme der tatsaechlich archivierten Bytes;
    # content_hash entscheidet, ob sich der Fachinhalt seit der letzten
    # Version ueberhaupt geaendert hat (services/document_archive.py::
    # archive_generated_pdf dedupliziert darueber).
    content_hash = Column(String)
    pdf_generated_at = Column(String)
    status = Column(String, nullable=False, default="Entwurf")
    signed_by_advisor = Column(Integer, nullable=False, default=0)
    signed_by_client = Column(Integer, nullable=False, default=0)
    signed_at = Column(String)
    # 2026-08-05 (User-Direktive, E-Signing): signed_by_advisor/client waren
    # reine Checkbox-Flags ohne jede tatsaechliche Signatur -- jeder
    # authentifizierte Advisor-User konnte sie fuer jeden setzen, ohne dass
    # je eine Unterschrift erfasst wurde. Jetzt zusaetzlich ein echtes
    # Signatur-Artefakt pro Unterzeichner (Canvas-gezeichnetes PNG als
    # data:-URI, analog zum bestehenden QR-Code-data:-URI-Muster in
    # routers/auth.py::twofa_setup).
    signature_advisor_image = Column(String)
    signature_advisor_signer_name = Column(String)
    signature_advisor_signed_at = Column(String)
    signature_advisor_ip = Column(String)
    signature_client_image = Column(String)
    signature_client_signer_name = Column(String)
    signature_client_signed_at = Column(String)
    signature_client_ip = Column(String)
    # E2a (Dok. 106, Codex-Vertrag E2): Bindung eines archivierten
    # Kundendokuments an die Nachhaltigkeitspraeferenz, die bei der Erzeugung
    # aktuell war (decision_hash bzw. 'keine-erfassung:<mandat>'). Signatur,
    # Vor-Ort-Signatur und Handoff vergleichen sie mit der aktuellen
    # Erfassung; eine neue Erfassung macht alte Dokumente unwirksam.
    # NULL = Altbestand vor E2 (gebunden nur, solange keine Erfassung besteht).
    bound_preference_decision_hash = Column(String)
    # E2b / N-888-09: Bindung eines Empfehlungsdokuments an die Soll-Allokation,
    # deren Inhalt es traegt (ID + SHA-256 des Praeferenz-Snapshots); Signatur
    # und Vor-Ort-Signatur pruefen GENAU diesen Inhalt gegen die Kunden-
    # ausschluesse (Alembic c4e8a2f6b9d1). NULL = Altbestand/ohne Strategie.
    bound_target_allocation_id = Column(String)
    bound_preferences_sha256 = Column(String)
    version = Column(Integer, nullable=False, default=1)
    supersedes_id = Column(String)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    mandate = relationship("Mandate", back_populates="contract_documents")
    creator = relationship("User")


class AdvisoryLog(Base):
    """Beratungsprotokoll-Eintrag (FINMA / FIDLEG Art. 16+17).

    Pro Mandanten-Termin **ein Eintrag** mit allen pflichtgemäßen Angaben:
    Zeitpunkt + Dauer, Kommunikationskanal, Anwesende, besprochene Themen,
    erteilte Risiko-/Kostenhinweise, Eignungsprüfungs-Bezug, Entscheid, Hash.

    Versions-Geschichte: Updates erstellen *neue* Zeile mit höherer `version`
    und `supersedes_id` zeigt auf den Vorgänger. Der jüngste Eintrag einer
    Kette ist `superseded_by_id IS NULL`. Damit keine Daten je verloren gehen
    (FINMA-Pflicht: Aufbewahrung 10 Jahre, Integritäts-Audit).
    """

    __tablename__ = "advisory_log"

    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).

    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    entry_type = Column(String, nullable=False)
    title = Column(String, nullable=False)
    description = Column(String)
    decision = Column(String)
    trigger_id = Column(String)
    recommendation_run_id = Column(String, ForeignKey("recommendation_runs.id"), nullable=True)
    status = Column(String, nullable=False, default="Empfohlen")
    advisor_id = Column(String, ForeignKey("users.id"), nullable=False)
    client_signed = Column(Integer, nullable=False, default=0)
    client_signed_at = Column(String)
    document_id = Column(String)
    entry_date = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    # --- FINMA-Erweiterung (Sprint U-FINMA-2.1, 2026-05-28) ---
    # Zeitpunkt + Dauer (FIDLEG Art. 16)
    entry_datetime = Column(String)  # ISO Y-m-dTH:M:S.fZ — präziser als entry_date
    duration_minutes = Column(Integer)

    # Kommunikationsmedium (entscheidet über Hinweispflichten)
    # Erlaubt: 'persoenlich' | 'video' | 'telefon' | 'schriftlich' | 'hybrid'
    communication_channel = Column(String)

    # Beratungs-Sprache + Ort (für Remote-vs-in-person-Audit)
    language = Column(String)  # 'de' | 'fr' | 'it' | 'en'
    location = Column(String)

    # Anwesende neben Berater (JSON-Array: [{"role": "client", "name": "..."}, ...])
    participants_json = Column(String)

    # Strukturierte Themen-Liste (JSON-Array of strings)
    topics_json = Column(String)

    # Erteilte Risiko-Hinweise (JSON-Array of strings)
    risk_warnings_given_json = Column(String)

    # Wurden Ex-ante Kosten kommuniziert? (FIDLEG Pflicht)
    cost_disclosure_given = Column(Integer, nullable=False, default=0)

    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): cost_disclosure_given war bisher
    # ein reines Selbst-Attest-Flag ohne Nachweis, WELCHE Zahlen dem Kunden
    # tatsaechlich gezeigt wurden (FIDLEG Art. 25/26 Interessenkonflikt-/
    # Kostenoffenlegung). Kompakter JSON-Snapshot der zum Zeitpunkt der
    # Beratung via services.cost_disclosure.build_cost_disclosure()
    # berechneten Kostenzahlen. Bewusst NICHT Teil von
    # services.advisory_log_integrity.compute_integrity_hash() -- der
    # Feld-Order dort ist per Docstring ein fester Hash-Vertrag, der ohne
    # explizite Migrations-Strategie nicht erweitert werden darf (sonst
    # gelten alle historischen Eintraege beim naechsten Read-Verify
    # faelschlich als manipuliert).
    cost_disclosure_snapshot_json = Column(String)

    # Offengelegte Interessenkonflikte (JSON-Array of conflict_of_interest_disclosures.id)
    conflict_disclosure_ids_json = Column(String)

    # Bezug zur Eignungsprüfung zum Zeitpunkt der Beratung
    suitability_check_id = Column(String, ForeignKey("suitability_checks.id"), nullable=True)

    # Integritäts-Hash über Eintragsinhalt (FINMA-Audit-Trail)
    integrity_hash = Column(String(64))

    # Aufbewahrungs-Pflicht (= entry_datetime + 10 Jahre, ISO-Date)
    retain_until = Column(String)

    # Versions-Geschichte
    version = Column(Integer, nullable=False, default=1)
    supersedes_id = Column(String, ForeignKey("advisory_log.id"), nullable=True)
    superseded_by_id = Column(String, ForeignKey("advisory_log.id"), nullable=True)

    # Read-Audit (FINMA verlangt Access-Tracking bei sensiblen Daten)
    last_read_at = Column(String)
    last_read_by = Column(String, ForeignKey("users.id"), nullable=True)

    # RISK-PROFILE-SIGNOFF-001 (2026-10-20): NULL = echter Beratungseintrag.
    # Gesetzt (z.B. 'risk_profile_signoff') = System-Ereignis, das KEIN
    # Beratungsgespraech ist; get_latest_active_entry() ("letzter Termin")
    # schliesst solche Eintraege aus. Bewusst NICHT im integrity_hash
    # (fester Hash-Vertrag, siehe cost_disclosure_snapshot_json).
    system_event = Column(String)

    mandate = relationship("Mandate", back_populates="advisory_log")
    advisor = relationship("User", foreign_keys=[advisor_id])
    recommendation_run = relationship("RecommendationRun")


# L2d / N-938-01: die Massnahme ist eine Kategorie, kein Freitext -- dieselbe
# Liste wie die CHECK-Regel im Desktop-Schema (ares_schema.sql). API (Literal),
# ORM, Postgres (Alembic f3c8a1d6b2e4) und Classic-Maske lesen diese Liste.
CONFLICT_MITIGATION_ACTIONS = (
    "Weitergabe an Kunden",
    "Ablehnung",
    "Offenlegung ohne Mitigation",
    "Strukturelle Massnahme",
)
CONFLICT_MITIGATION_CHECK_SQL = "mitigation_action IS NULL OR mitigation_action IN (" + ", ".join(
    "'" + value + "'" for value in CONFLICT_MITIGATION_ACTIONS
) + ")"


class ConflictOfInterestDisclosure(Base):
    __tablename__ = "conflict_of_interest_disclosures"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)
    __table_args__ = (
        CheckConstraint(CONFLICT_MITIGATION_CHECK_SQL, name="ck_coi_mitigation_action"),
    )

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    conflict_type = Column(String, nullable=False)
    description = Column(String, nullable=False)
    inducement_provider = Column(String)
    inducement_amount_rappen = Column(BigInteger)
    inducement_frequency = Column(String)
    disclosed_to_client = Column(Integer, nullable=False, default=0)
    disclosed_at = Column(String)
    client_acknowledged = Column(Integer, nullable=False, default=0)
    client_acknowledged_at = Column(String)
    mitigation_action = Column(String)
    document_id = Column(String)
    # 2026-07-27 (Retrozessions-Feature): FIDLEG/BGE 132 III 460 verlangt
    # Herausgabe von Retrozessionen an den Kunden, AUSSER er hat vorgaengig,
    # in Kenntnis der ungefaehren Groessenordnung, gueltig darauf verzichtet.
    # reimbursed_to_client=1 -> Retrozession wird tatsaechlich zurueckerstattet
    # (mindert den ausgewiesenen Kostenausweis). =0 -> Verzicht dokumentiert,
    # Berater behaelt sie (bleibt aber offenlegungspflichtig, siehe
    # services/cost_disclosure.py). waiver_document_id referenziert das
    # unterschriebene Verzichts-Dokument fuer Beweiszwecke.
    reimbursed_to_client = Column(Integer, nullable=False, default=0)
    waiver_document_id = Column(String)
    # N-861-1 (Pruefrunde #861, 2026-11-04): optionale Bindung einer
    # Retrozessions-Zeile an ein konkretes Produkt. NULL = Zuordnung wie
    # bisher ueber den Anbieternamen (inducement_provider). Bewusst ohne
    # Fremdschluessel-Constraint (gleiches Muster wie waiver_document_id);
    # der Router prueft, dass das Produkt fuer den Tenant sichtbar ist.
    # Alembic d4f7a9c2e1b6, SQLite-Runtime-Patch database.py.
    product_id = Column(String)
    # L2c (H-192): Siegel ueber die versiegelte Beschreibung (description als
    # pii_vault-Umschlag). mitigation_action ist eine Kategorie
    # (CONFLICT_MITIGATION_ACTIONS), kein Freitext, und bleibt offen (L2d).
    # NULL = Altbestand im Klartext. Alembic e2b7c4d9a1f3, SQLite-Runtime-Patch
    # database.py.
    text_seal = Column(String)
    disclosed_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    mandate = relationship("Mandate", back_populates="conflict_disclosures")
    discloser = relationship("User")


class Product(Base):
    __tablename__ = "products"
    # Owner-Anforderung P1: interne Produkt-ID eindeutig je Tenant (aktive
    # Zeilen). Identisch in Alembic c2e6f8a1b3d5 und im SQLite-Runtime-Patch.
    __table_args__ = (
        Index(
            "ux_products_tenant_internal_id", "tenant_id", "internal_product_id", unique=True,
            sqlite_where=text("internal_product_id IS NOT NULL AND deleted_at IS NULL"),
            postgresql_where=text("internal_product_id IS NOT NULL AND deleted_at IS NULL"),
        ),
        # D1-6 (H-328 P1-6): ISIN eindeutig je Tenant -- Index
        # ux_products_tenant_isin_active NICHT hier, sondern wie der fruehere
        # globale Index ausserhalb von create_all: Alembic f2a6c9e4b8d1 und
        # Runtime-Patch (database.PRODUCT_ISIN_INDEX_DDL, jede SQLite-DB beim
        # Start). Pruefung je Tenant im Code: routers.review._visible_isin_conflict.
    )

    id = Column(String, primary_key=True)
    isin = Column(String)
    symbol = Column(String)
    lookup_mode_override = Column(String)
    lookup_symbol_override = Column(String)
    figi = Column(String)
    composite_figi = Column(String)
    share_class_figi = Column(String)
    exchange_code = Column(String)
    market_sector = Column(String)
    security_type = Column(String)
    security_type2 = Column(String)
    mapping_provider = Column(String)
    mapping_resolved_at = Column(String)
    reference_data_provider = Column(String)
    reference_data_refreshed_at = Column(String)
    product_name = Column(String, nullable=False)
    provider = Column(String)
    product_type = Column(String, nullable=False)
    asset_class = Column(String, nullable=False)
    sub_asset_class = Column(String)
    currency = Column(String, nullable=False, default="CHF")
    ter_bps = Column(Integer)
    sfdr_class = Column(String)
    esg_rating = Column(String)
    # Sprint U-P10 (2026-05-20): Depot-Check / Diversifikations-Tiefe.
    # JSON-Strings mit {ISO-Code/Sektor: bps}. Σ jeder JSON-Map = 10000 bps (100%).
    # Wenn NULL: Engine nutzt Default-Proxy aus sub_asset_class (siehe
    # services/product_exposures.py).
    country_exposure_json = Column(String)   # {"CH": 4500, "US": 3500, "EU": 2000}
    sector_exposure_json = Column(String)    # Sektoren: {"Tech": 2500, "Financial": 1500, ...}
    currency_exposure_json = Column(String)  # {"CHF": 5000, "USD": 3000, "EUR": 2000}
    duration_years_x10 = Column(Integer)     # Bonds: 50 = 5.0 Jahre Duration
    credit_rating = Column(String)           # 'AAA','AA','A','BBB','BB','B','CCC','NR'
    esg_score_x10 = Column(Integer)          # 0-1000 = 0.0-100.0 (numerischer Score)
    liquidity_tier = Column(String)          # 'daily','weekly','monthly','illiquid'
    # ESG-PREMIUM-CRITERIA-001 (2026-10-14): EU-Klima-Benchmark des Produkts
    # ('PAB' = Paris-aligned, 'CTB' = Climate Transition, sonst NULL) --
    # Pflicht-Kriterium der ESG-Policy net_zero (PAB/CTB; SFDR 9 allein
    # reicht nicht, CIO-Entscheid 2026-10-18).
    climate_benchmark = Column(String)
    # ESG-PREMIUM-CRITERIA-001: JSON-Liste von Themen-Keys
    # (fossil/defense/tobacco/alcohol/gaming/nuclear), z.B. '["fossil"]'.
    # Ein Produkt ist Themenprodukt, wenn seine Sub-Anlageklasse "Thema X"
    # ist ODER theme_tags X enthaelt (siehe services/portfolio_engine_payload.
    # py::product_theme_keys). Backfill fuer "Thema X"-Produkte: database.py
    # ensure_runtime_columns() + Alembic d7c3e9a2f5b1.
    theme_tags = Column(String)
    # AUDIT-2026-11 P1 (Entscheid PO-6, Luecke L1): Produkt-Stammdaten.
    # Alle Felder nullable, NULL = "nicht erfasst" -- nichts wird erfunden
    # (der Standardkatalog fuehrt keine echten ISIN/Retrozessionssaetze).
    # Validierung: schemas/review.py (Abschnitt P1); Alembic a8d3c5e7f9b1;
    # SQLite-Runtime-Patch: database.py::ensure_runtime_columns.
    # Die Auswahl-/Scoring-Logik liest diese Felder in P1 NICHT (P13).
    domicile = Column(String)                # ISO 3166-1 alpha-2, z.B. 'IE'
    is_hedged = Column(Integer)              # 1/0, NULL = nicht erfasst
    hedge_currency = Column(String)          # ISO 4217 der Absicherung
    ter_source = Column(String)              # Quelle der TER (z.B. KID/Factsheet)
    ter_as_of = Column(String)               # Stichtag der TER (YYYY-MM-DD)
    # Retrozessionssatz in bps p.a. auf dem investierten Volumen.
    # NULL = UNBEKANNT (nie "retrozessionsfrei"), 0 = ausdruecklich frei.
    retrocession_bps = Column(Integer)
    retrocession_source = Column(String)
    is_house_product = Column(Integer)       # 1/0, NULL = nicht erfasst
    distribution_policy = Column(String)     # 'accumulating' | 'distributing'
    valor = Column(String)                   # Valorennummer (optional)
    # Mindestanlage in Minor Units der Anteilsklassen-Waehrung (optional).
    minimum_investment_minor_units = Column(BigInteger)
    # Owner-Anforderung P1 (eigene Fonds, kotiert/nicht kotiert), Alembic
    # c2e6f8a1b3d5: Kotierung, interne tenant-eindeutige ID (Pflicht bei
    # unlisted ohne ISIN; Unique-Index je Tenant), Bewertungsquelle,
    # NAV-Rhythmus/-Stichtag, Liquiditaetsrhythmus. Alle nullable.
    listing_status = Column(String)          # 'listed' | 'unlisted'
    internal_product_id = Column(String)
    price_source = Column(String)            # 'market' | 'manual_nav' | 'provider'
    nav_frequency = Column(String)           # 'daily' | 'weekly' | 'monthly' | 'quarterly'
    nav_as_of = Column(String)               # YYYY-MM-DD, manuell pflegbar
    redemption_period_days = Column(Integer)
    notice_period_days = Column(Integer)
    has_gating = Column(Integer)             # 1/0, NULL = nicht erfasst
    gating_terms = Column(String)
    # H-314 W4-1 (Alembic b4d8e2f6a1c3): erfasstes Aktien-Beta x100 fuer den
    # Titelstress H5 (NULL = nicht erfasst -> Sektor-/Fondsregel), mit Quelle
    # und Stichtag. Gelesen nur von services/depot_check.py (equity_beta).
    equity_beta_x100 = Column(Integer)
    beta_source = Column(String)
    beta_as_of = Column(String)              # YYYY-MM-DD
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)
    # 2026-08-01 (Laender-Skalierung, Cross-Jurisdiktions-Leck-Fix): Land, fuer
    # das dieses Produkt kuratiert wurde (z.B. "CH", "DE"). NULL = "CH"
    # (Backwards-Compat, gleiches Nullable-Pattern wie Mandate.jurisdiction).
    # ZWECK: _filter_products_by_universe() in services/portfolio_engine.py
    # nutzt dieses Feld als FALLBACK-Filter, wenn fuer ein Mandat KEINE
    # ProductUniverseEntry-Zeilen existieren (der Normalfall) -- ohne dieses
    # Feld wuerde ein CH-Mandat ohne eigene Kuratierung automatisch JEDES
    # in der Installation angelegte Nicht-CH-Produkt sehen (echtes, per
    # Integrationstest gefundenes Datenleck: tests/test_de_onboarding_
    # integration.py::test_ch_mandate_unaffected_by_coexisting_de_fixtures_
    # in_same_db). Aendert NICHTS am CH-Verhalten, solange kein Produkt
    # explizit mit jurisdiction != "CH"/NULL angelegt wird (Golden-Snapshot-
    # Test bleibt gruen, da das Bestandskatalog komplett NULL ist).
    jurisdiction = Column(String)
    # 2026-08-05 (User-Direktive, Fondsuniversum): "jedes Assetmanagement
    # seine eigenen Fonds der Software fuettern". NULL = globaler/geteilter
    # Katalog (Marktdaten-Pipeline-Seed, Default-Produktliste in
    # services/portfolio_engine.py -- UNVERAENDERT, diese Funktion setzt nie
    # tenant_id). Gesetzt = privat fuer genau diesen Tenant, ueber
    # routers/review.py::create_product serverseitig aus current_user
    # abgeleitet (NIE vom Client-Payload uebernommen -- sonst Tenant-Spoofing
    # moeglich). Gleiches additives, rueckwaerts-kompatibles Nullable-Muster
    # wie jurisdiction oben.
    tenant_id = Column(String, ForeignKey("tenants.id"))
    # Codex H-297 C297-01 (zu H-291 3.1): Pruefstatus der Produktdaten AM
    # Produkt und seiner wesentlichen Version, nicht am Bestehen einer exakten
    # Regel. Jede wesentliche Aenderung erhoeht ``product_data_version``; bis
    # eine zweite Person diese Version freigibt
    # (``product_data_approved_version``), ist das Produkt in jedem Kanal
    # gesperrt -- auch wenn es nur ueber eine Selektor-/Gruppenregel zugelassen
    # ist. NULL = nie wesentlich geaendert (= freigegeben, Version 0).
    # ``product_data_changed_at``: Zeitpunkt der letzten wesentlichen Aenderung
    # (vorher berechnete Laeufe sind veraltet); ``product_data_changed_by``:
    # aendernde Person (Vier Augen). Alembic d7a1c4e9b2f6.
    product_data_version = Column(Integer)
    product_data_approved_version = Column(Integer)
    product_data_changed_at = Column(String)
    product_data_changed_by = Column(String)

    suitability = relationship("ProductSuitability", back_populates="product")
    price_history = relationship("PriceHistory", back_populates="product")


class ProductUniverseEntry(Base):
    """2026-07-27 (Laender-Skalierung, Fonds-Kuratierung): kuratierte
    Positivliste "welche Fonds sind fuer Tenant X in Jurisdiktion Y zulaessig"
    -- ersetzt fuer den Optimizer den kompletten globalen Produktkatalog
    durch eine engere Auswahl, SOBALD mindestens ein Eintrag fuer ein
    (tenant_id, jurisdiction)-Paar existiert. Deckt zwei Anwendungsfaelle ab:
    (1) eine Verwaltung will fuer ein bestimmtes Land NUR dort zulaessige/
    vertriebene Fonds als Kandidaten haben, (2) eine Verwaltung hat eigene
    Fonds oder ausgehandelte, tiefere Gebuehren-Konditionen fuer ein Produkt
    (override_ter_bps ersetzt product.ter_bps fuer die Kostenberechnung
    dieses Tenants -- siehe services/cost_disclosure.py).

    Rueckwaerts-kompatibel: existiert fuer ein (tenant_id, jurisdiction)-Paar
    KEIN Eintrag (der Normalfall fuer alle Bestandsmandate/CH), bleibt der
    volle globale Katalog unveraendert nutzbar -- diese Tabelle greift nur,
    wenn ein Admin explizit mindestens einen Eintrag anlegt.
    """
    __tablename__ = "product_universe_entries"
    __table_args__ = (
        Index(
            "ix_product_universe_tenant_jurisdiction",
            "tenant_id", "jurisdiction",
        ),
        # REC-008 (Codex-Audit 2026-08-25): der Create-Endpoint prueft vor dem
        # Insert per SELECT, ob bereits ein aktiver Eintrag existiert -- ohne
        # DB-seitige Absicherung koennten zwei nahezu gleichzeitige Requests
        # fuer dasselbe (tenant_id, jurisdiction, product_id) beide den
        # Precheck bestehen und beide einfuegen (nichtdeterministische TER
        # je nachdem, welche Zeile eine spaetere Abfrage zuerst liefert).
        # Siehe alembic/versions/f2c8a4e9b1d3_*.py fuer den Postgres-Pfad.
        Index(
            "ux_product_universe_active_entry",
            "tenant_id", "jurisdiction", "product_id",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    jurisdiction = Column(String, nullable=False)  # z.B. "CH", "DE"
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    # NULL = nutze product.ter_bps unveraendert. Gesetzt = diese Verwaltung
    # hat fuer dieses Produkt eine eigene, ausgehandelte Gebuehr -- ersetzt
    # product.ter_bps AUSSCHLIESSLICH fuer diesen Tenant in der Kosten-
    # berechnung (services/cost_disclosure.py), das globale Produkt selbst
    # bleibt unveraendert (kein Cross-Tenant-Seiteneffekt).
    override_ter_bps = Column(Integer)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    product = relationship("Product")


class ProductSuitability(Base):
    __tablename__ = "product_suitability"

    id = Column(String, primary_key=True)
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    profile_from = Column(Integer, nullable=False)
    profile_to = Column(Integer, nullable=False)
    advisory_allowed = Column(Integer, nullable=False, default=1)
    discretionary_allowed = Column(Integer, nullable=False, default=1)
    requires_appropriateness = Column(Integer, nullable=False, default=0)
    requires_override = Column(Integer, nullable=False, default=0)
    max_position_bps = Column(Integer)
    notes = Column(String)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    product = relationship("Product", back_populates="suitability")


class PriceHistory(Base):
    __tablename__ = "price_history"
    __table_args__ = (
        UniqueConstraint("product_id", "price_date", "source", name="uq_price_history_product_date_source"),
        Index("ix_price_history_product_date", "product_id", "price_date"),
    )

    id = Column(String, primary_key=True)
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    price_date = Column(String, nullable=False)
    price_rappen = Column(BigInteger, nullable=False)
    currency = Column(String, nullable=False, default="CHF")
    source = Column(String, nullable=False, default="yfinance")
    fetched_at = Column(String, nullable=False)

    product = relationship("Product", back_populates="price_history")


class RecommendationRun(Base):
    __tablename__ = "recommendation_runs"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    client_id = Column(String, nullable=False)
    assessment_id = Column(String)
    target_allocation_id = Column(String)
    policy_id = Column(String, ForeignKey("optimizer_policies.id"), nullable=False)
    capital_market_assumptions_id = Column(String)
    run_type = Column(String, nullable=False)
    objective_summary = Column(String)
    optimizer_version = Column(String)
    weighting_regime = Column(String)
    fee_assumptions_json = Column(String)
    # fee6d: Herkunft von ``fee_assumptions_json`` beim Schreiben des Laufs
    # (core.fee_agreement.run_fee_origin_evidence: Art, Kennung, Fassung,
    # Pruefwert). NULL = Altlauf -> «Herkunft nicht dokumentiert».
    fee_origin_json = Column(String)
    # WP1 (Home-Bias/CMA-Parametrisierung pro Jurisdiktion, 2026-07-30): JSON-
    # Warnhinweis, wenn dieser Lauf provisorische (noch nicht IC-geprueft,
    # siehe CapitalMarketAssumption.status) CMA- oder Home-Bias-Daten
    # verwendet hat. NULL = keine provisorischen Daten beteiligt (Backwards-
    # Compat -- alle Bestandslaeufe sind CH und damit committee_approved).
    # Befuellung ist NICHT Teil dieses Arbeitspakets (spaeteres WP).
    provisional_data_warning = Column(String)
    other_assets_included = Column(Integer, nullable=False, default=0)
    # COST-CONTEXT-001b / COST-EVIDENCE-001 (2026-10-13): der bei der
    # FINALISIERUNG eingefrorene Kostenausweis dieses Laufs, als voller
    # Payload samt Inhalts-Hash. Vorher rechnete `build_cost_disclosure()`
    # bei jedem Aufruf neu und las dabei live `Product.ter_bps` -- eine
    # spaetere TER-Korrektur aenderte damit die Totale eines bereits
    # zertifizierten Laufs rueckwirkend. Ein FIDLEG-Dokument muss
    # reproduzierbar sein; was der Kunde erhalten hat, steht hier.
    #
    # NULL bedeutet "nicht eingefroren" -- fuer Entwuerfe der Normalfall,
    # fuer Altlaeufe aus der Zeit vor dieser Spalte ebenfalls. Der Leser
    # legt das offen statt es zu verschweigen (`evidence_frozen`).
    cost_disclosure_snapshot_json = Column(String)
    # CMA-001: die CMA_POLICY (models/cma_policy.py), an die diese
    # Finalisierung gebunden ist. NULL fuer Entwuerfe und solange das
    # Policy-Modell nicht aktiv geschaltet ist (services/cma_policy.py).
    cma_policy_row_id = Column(String)
    # E2b Nachtrag 1: Belege der Produktauswahl fuer die Kundenausschluesse
    # (decision_hash, Themen, Stichtag, Nachweis-ID je Position). NULL = kein
    # Ausschluss aktiv bzw. Altlauf (Alembic e7b3d9f1a2c4).
    sustainability_evidence_json = Column(String)
    # C-COMP-02: granularer Produktnachweis, der vor dem Speichern eines
    # Kundenlaufs vollständig und freigegeben sein muss. Die Snapshot-Zeile
    # ist unveränderlich; Hash/Status liegen zusätzlich am Lauf, damit jeder
    # Freigabekanal ohne Fallback fail-closed prüfen kann.
    product_evidence_snapshot_id = Column(String, ForeignKey(
        "product_evidence_snapshots.id",
        name="fk_recommendation_runs_product_evidence_snapshot",
        use_alter=True,
    ))
    product_evidence_hash = Column(String)
    product_evidence_status = Column(String)
    result_status = Column(String, nullable=False, default="Draft")
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    mandate = relationship("Mandate", back_populates="recommendation_runs")
    positions = relationship("RecommendationPosition", back_populates="run")


class RecommendationPosition(Base):
    __tablename__ = "recommendation_positions"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    run_id = Column(String, ForeignKey("recommendation_runs.id"), nullable=False)
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    target_weight_bps = Column(Integer, nullable=False)
    target_amount_rappen = Column(BigInteger)
    # Sprint U-P20 (2026-05-24): Echte IST-Holdings des Kunden. NULL =
    # noch nicht gepflegt (Berater hat Empfehlung erstellt, Kunde hat noch
    # nichts gekauft). depot_check.py liest dieses Feld als IST-Amount
    # statt auf target_amount zurueckzufallen (= echter IST/SOLL-Drift).
    current_amount_rappen = Column(BigInteger)
    reference_price_rappen = Column(BigInteger)
    reference_price_date = Column(String)
    reference_price_source = Column(String)
    reference_lookup_mode = Column(String)
    reference_price_fetched_at = Column(String)
    rationale = Column(String)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    run = relationship("RecommendationRun", back_populates="positions")
    product = relationship("Product")


class RecommendationHolding(Base):
    __tablename__ = "recommendation_holdings"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)
    __table_args__ = (
        Index("ix_recommendation_holdings_run_position", "run_id", "recommendation_position_id"),
    )

    id = Column(String, primary_key=True)
    run_id = Column(String, ForeignKey("recommendation_runs.id"), nullable=False)
    recommendation_position_id = Column(String, ForeignKey("recommendation_positions.id"), nullable=False)
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    depot_bank = Column(String)
    custody_account_number = Column(String)
    as_of_date = Column(String)
    units_milli = Column(BigInteger)
    market_value_rappen = Column(BigInteger)
    avg_cost_price_rappen = Column(BigInteger)
    source = Column(String, nullable=False, default="manual")
    notes = Column(String)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    run = relationship("RecommendationRun")
    position = relationship("RecommendationPosition")
    product = relationship("Product")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id = Column(String, primary_key=True)
    user_id = Column(String)
    user_name = Column(String, nullable=False)
    table_name = Column(String, nullable=False)
    record_id = Column(String, nullable=False)
    action = Column(String, nullable=False)
    field_name = Column(String)
    old_value = Column(String)
    new_value = Column(String)
    mandate_id = Column(String)
    client_id = Column(String)
    integrity_hash = Column(String(64))
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit, DSG Art. 32): Quell-IP fuer
    # sensible Aktionen (Login, Passwort-Reset, Export, Loeschung) -- vorher
    # nur im App-Log, nicht im auditierbaren, hash-verketteten Audit-Trail.
    ip_address = Column(String)
    created_at = Column(String, nullable=False)
    # Roadmap #21 (2026-08-08): tenant_id des HANDELNDEN Users zum Zeitpunkt
    # des Eintrags (nicht ueber client_id/mandate_id/user_id transitiv zur
    # Laufzeit hergeleitet) -- siehe services/audit.py::log() (Ableitung
    # beim Schreiben) und routers/system.py::get_audit_log (Scope beim
    # Lesen). NULL bei Altdaten (vor dieser Migration) und bei System-/
    # Operator-Aktionen ohne Tenant-Bezug.
    tenant_id = Column(String)
    # SEC-003 (Codex-Audit 2026-08-26): log() bestimmte den Vorgaenger bisher
    # ueber ORDER BY created_at DESC, id DESC OHNE Lock/Sequenz -- zwei nahezu
    # gleichzeitige Aufrufe konnten beide denselben "letzten" Eintrag lesen und
    # dadurch zwei Zeilen mit identischem previous_hash erzeugen (Gabelung
    # statt linearer Kette). sequence + previous_hash werden jetzt ATOMAR ueber
    # AuditLogSequenceCounter vergeben (siehe services/audit.py). NULL bei
    # Altdaten (vor dieser Migration) -- die audit_log-Unveraenderlichkeits-
    # Trigger verbieten ein rueckwirkendes Backfill dieser Zeilen (bewusst:
    # kein Update auf immutable Zeilen, auch nicht fuer eine Migration). Der
    # neue Sequenz-Vertrag gilt ab dem ersten Eintrag NACH dieser Migration;
    # Altdaten bleiben ueber integrity_hash weiterhin manipulationssicher pro
    # Zeile, beanspruchen aber keine rueckwirkende lineare Ketten-Garantie.
    sequence = Column(Integer)
    previous_hash = Column(String(64))


# SEC-003 (Codex-Audit 2026-08-26): Singleton-Zaehlerzeile fuer die atomare
# Sequenzvergabe in services/audit.py::log(). Eine einzelne Zeile (id=
# 'singleton'), atomar per UPDATE value=value+1 inkrementiert -- der dabei
# gehaltene Schreib-Lock (SQLite: ganze Datei bis Commit; PostgreSQL: Row-
# Lock bis Commit) serialisiert konkurrierende log()-Aufrufe echt, weil die
# Sequenzvergabe in DERSELBEN Transaktion wie der Rest der aufrufenden
# Operation passiert (log() committet nie selbst).
class AuditLogSequenceCounter(Base):
    __tablename__ = "audit_log_sequence_counter"

    id = Column(String, primary_key=True)
    value = Column(Integer, nullable=False, default=0)
    # N-869-4 (Pruefrunde #869): integrity_hash des Eintrags mit sequence =
    # value, atomar mit value fortgeschrieben (services/audit.py::log()).
    # Damit braucht die Verkettung nie eine Lese-Abfrage auf audit_log --
    # unter PostgreSQL-RLS waere der Vorgaenger eines anderen Tenants (oder
    # ohne tenant_id) unsichtbar und previous_hash wurde ''. Diese Tabelle
    # ist system_only (keine tenant_id, keine RLS-Policy).
    last_hash = Column(String(64))


# F6 (Codex-Entscheid Runde 3, 2026-11-07): persistierter Status der
# Audit-Kettenpruefung (Singleton id='singleton'). Ueber der synchronen
# Startgrenze laeuft die Vollpruefung chunked im Hintergrund; bis zum Erfolg
# muss ein sichtbarer Integritaetsstatus vorliegen. Nur Zaehler, Sequenz-
# nummern, Hashes der Kette und Zeitpunkte -- keine Inhalte. system_only
# (keine tenant_id, keine RLS-Policy), wie audit_log_sequence_counter.
class AuditChainVerificationStatus(Base):
    __tablename__ = "audit_chain_verification_status"

    id = Column(String, primary_key=True)
    # pending | running | ok | broken | error
    state = Column(String, nullable=False)
    # sync | background
    mode = Column(String, nullable=False)
    total_rows = Column(Integer)
    threshold = Column(Integer)
    target_sequence = Column(Integer)
    verified_through_sequence = Column(Integer)
    checked = Column(Integer)
    finding_count = Column(Integer)
    # Letzter erfolgreich vollstaendig gepruefter Kettenkopf.
    last_ok_sequence = Column(Integer)
    last_ok_hash = Column(String(64))
    last_ok_at = Column(String)
    started_at = Column(String)
    updated_at = Column(String)
    finished_at = Column(String)
    # Zaehler je Befundart (JSON, ohne Inhalte) bzw. Fehlerklasse bei 'error'.
    detail_json = Column(String)


class MandateReportNotes(Base):
    """Berater-individuelle Texte für den Advisory-Report (Sprint U-P28).

    Eine Zeile pro Mandat (UNIQUE auf mandate_id). Wird durch den Aggregator
    `services.advisory_report` konsumiert; jedes leere Feld fällt auf den
    Auto-Default-Text der jeweiligen Sektion zurück. Das PDF (U-P26) und die
    React-Sub-App lesen denselben Aggregator — Single Source of Truth.

    Auditierbar über `last_edited_by` + `last_edited_at`.
    """

    __tablename__ = "mandate_report_notes"

    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).

    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False, unique=True)

    # Sektion „Asset Allocation": überschreibt den Drift-Auto-Text
    aa_anmerkungen = Column(String)

    # Sektion „Risikowährungen": überschreibt den CHF-Anteil-Auto-Text
    waehrungen_erklaerung = Column(String)

    # Sektion „Branchen": überschreibt die Sektor-Drift-Auto-Analyse
    branchen_analyse = Column(String)

    # Sektion „Weiteres Vorgehen": Berater-Texte + strukturierte Listen
    vorgehen_block_optimierungen = Column(String)
    vorgehen_block_zielstrategie = Column(String)
    vorgehen_offene_fragen_json = Column(String)  # JSON-Array["frage1","frage2"]
    vorgehen_naechster_termin = Column(String)    # ISO-Datum oder freier Text
    vorgehen_todos_json = Column(String)          # JSON-Array["todo1",...]
    vorgehen_dokumente_json = Column(String)      # JSON-Array["Dok 1",...]

    # Audit-Anchor (FINMA-relevant)
    last_edited_by = Column(String, ForeignKey("users.id"), nullable=False)
    last_edited_at = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    # Sprint U-37 (2026-06-03): Append-only Versionierungs-Log.
    # JSON-Array von Snapshots: [{edited_at, edited_by, changes: {field:
    # {old, new}}}, ...]. FINMA-Audit-Anforderung "was stand wann im
    # Bericht". NULL bei Pre-U-37-Notes.
    previous_versions_json = Column(String)

    mandate = relationship("Mandate", back_populates="report_notes")
    editor = relationship("User")


class ClientInformationDelivery(Base):
    """H8 C-2 (Compliance-Audit 2026-11-07, Luecke 2): Abgabenachweis der
    Kundeninformation nach Art. 8/9 FIDLEG.

    Belegt, WELCHE archivierte Fassung (``contract_document_id`` mit Byte-Hash
    ``pdf_sha256``, Vorlagenversion, Revision/Hash der rechtlichen Angaben)
    WANN (``delivered_at``) und WIE (``delivery_channel``) dem Kunden
    uebergeben wurde. Gate: Finalisierung und Vertragsunterzeichnung nur, wenn
    die Uebergabe vor dem Vertragsabschluss liegt
    (services/recommendation_release_gate.py::client_onboarding_findings).

    Append-only (Trigger SQLite/PostgreSQL); kein FK auf mandates/clients
    (Purge-fest wie audit_log), nur der Akteur verweist auf users.
    """

    __tablename__ = "client_information_deliveries"

    id = Column(String, primary_key=True)
    tenant_id = Column(String)
    mandate_id = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    contract_document_id = Column(String, nullable=False)
    template_version = Column(String, nullable=False)
    legal_profile_revision = Column(Integer, nullable=False)
    legal_profile_hash = Column(String, nullable=False)
    pdf_sha256 = Column(String, nullable=False)
    delivered_at = Column(String, nullable=False)
    delivery_channel = Column(String, nullable=False)
    # N-890-02: "vor_vertragsabschluss" (erfasst, bevor ein Vertrag unterzeichnet
    # war) oder "nachtraeglich" (Bestandsvertrag; zaehlt nie als vorvertraglich).
    delivery_timing = Column(String, nullable=False)
    # Pflicht, wenn delivered_at mehr als 24 h vor recorded_at liegt.
    backdating_reason = Column(String)
    recorded_by = Column(String, ForeignKey("users.id"), nullable=False)
    recorded_at = Column(String, nullable=False)
    delivery_hash = Column(String, nullable=False)


for _trigger_ddl in CLIENT_INFORMATION_DELIVERY_SQLITE_TRIGGERS:
    event.listen(
        ClientInformationDelivery.__table__,
        "after_create",
        DDL(_trigger_ddl).execute_if(dialect="sqlite"),
    )


# ---------------------------------------------------------------------------
# H-179 L2/L3: Mandats-Evidenz -- Gruende der Empfehlung (P-1, Art. 15 FIDLEG)
# und W033-Kundenbestaetigung (E-1). tenant_id direkt, Mandant/Kunde aus dem
# Mandat (INSERT-Guard, core/mandate_evidence_tenant_boundary.py), kein FK auf
# mandates/clients (Purge-fest), append-only. Alembic c7e1a9d3f5b2.
# ---------------------------------------------------------------------------


def _h179_append_only_sqlite(table: str) -> tuple[str, str]:
    return (
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_update "
        f"BEFORE UPDATE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END",
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_no_delete "
        f"BEFORE DELETE ON {table} FOR EACH ROW "
        f"BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END",
    )


class AdviceRationale(Base):
    """P-1 (Art. 15 FIDLEG): Kundenbeduerfnisse und Gruende der Empfehlung je
    Empfehlungslauf, vom Berater erfasst (nie von Ares formuliert). Korrektur =
    neue Zeile; massgebend ist die juengste je Lauf."""

    __tablename__ = "advice_rationales"
    __table_args__ = (
        Index("ix_advice_rationales_tenant_id", "tenant_id"),
        Index("ix_advice_rationales_run", "mandate_id", "recommendation_run_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String)
    mandate_id = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    recommendation_run_id = Column(String, nullable=False)
    client_needs = Column(String, nullable=False)
    recommendation_reasons = Column(String, nullable=False)
    recorded_by = Column(String, ForeignKey("users.id"), nullable=False)
    recorded_at = Column(String, nullable=False)
    rationale_hash = Column(String, nullable=False)


class W033ClientDeclaration(Base):
    """E-1 (Dok. 112 Kap. 4.1): Kundenbestaetigung je Risikoprofil-Version,
    gebunden an die gezeigte, freigegebene Owner-Textversion."""

    __tablename__ = "w033_client_declarations"
    __table_args__ = (
        CheckConstraint(
            "declaration_kind IN ('angaben_wahr_meldepflicht','horizont_abraten')",
            name="ck_w033_client_declarations_kind",
        ),
        CheckConstraint(
            "capture_channel IN ('persoenlich_papier','vor_ort','kundenportal')",
            name="ck_w033_client_declarations_channel",
        ),
        Index("ix_w033_client_declarations_tenant_id", "tenant_id"),
        Index("ix_w033_client_declarations_assessment", "mandate_id", "risk_assessment_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String)
    mandate_id = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    risk_assessment_id = Column(String, nullable=False)
    declaration_kind = Column(String, nullable=False)
    content_key = Column(String, nullable=False)
    content_row_id = Column(String, nullable=False)
    content_hash = Column(String, nullable=False)
    horizon_years = Column(Integer)
    min_horizon_years = Column(Integer)
    capture_channel = Column(String, nullable=False)
    confirmed_at = Column(String, nullable=False)
    recorded_by = Column(String, ForeignKey("users.id"), nullable=False)
    recorded_at = Column(String, nullable=False)
    declaration_hash = Column(String, nullable=False)


class MandateReportNoteVersion(Base):
    """L2c (H-192): Berichtsnotizen als append-only Versionen (Versionierung
    statt Ueberschreiben). Freitexte mit dem Kundenschluessel versiegelt
    (``services/pii_vault.py``); ``content_hash`` ueber die Umschlaege bleibt
    nach einer DSG-Loeschung (Crypto-Shred) pruefbar. tenant_id direkt
    (INSERT-Guard aus dem Mandat), kein FK auf mandates/clients. Alembic
    e2b7c4d9a1f3."""

    __tablename__ = "mandate_report_note_versions"
    __table_args__ = (
        UniqueConstraint("mandate_id", "version", name="uq_mandate_report_note_versions_version"),
        CheckConstraint("version > 0", name="ck_mandate_report_note_versions_version"),
        Index("ix_mandate_report_note_versions_tenant_id", "tenant_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String)
    mandate_id = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    version = Column(Integer, nullable=False)
    aa_anmerkungen = Column(String)
    waehrungen_erklaerung = Column(String)
    branchen_analyse = Column(String)
    vorgehen_block_optimierungen = Column(String)
    vorgehen_block_zielstrategie = Column(String)
    vorgehen_offene_fragen_json = Column(String)
    vorgehen_naechster_termin = Column(String)
    vorgehen_todos_json = Column(String)
    vorgehen_dokumente_json = Column(String)
    edited_by = Column(String, ForeignKey("users.id"), nullable=False)
    edited_at = Column(String, nullable=False)
    content_hash = Column(String, nullable=False)


for _model in (AdviceRationale, W033ClientDeclaration, MandateReportNoteVersion):
    for _trigger_ddl in _h179_append_only_sqlite(_model.__tablename__):
        event.listen(_model.__table__, "after_create", DDL(_trigger_ddl).execute_if(dialect="sqlite"))
