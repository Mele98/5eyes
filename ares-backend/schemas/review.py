import re
import json
import re
from datetime import date, datetime
from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, field_validator, model_validator
from typing import Any, Optional, Literal
from schemas.common import BaseResponse, PERSISTABLE_INT_MAX
from schemas.allocation import AllocationPreferencesPayload, LiveRebalancingResponse
from core.customer_terms import equity_beta_error_text
from core.product_beta import EQUITY_BETA_MAX_X100, EquityBetaFormatError, parse_equity_beta


# ---------------------------------------------------------------------------
# REVIEW-STATE-002 (Codex-Audit 2026-08-27): gemeinsame, strikte Taxonomie fuer
# Review-Trigger-Frequenzen. Vorher akzeptierte `ReviewTriggerCreate.frequency`
# jeden freien String; `routers/review.py::_normalize_trigger_frequency()`
# mappte jeden NICHT erkannten Wert eines Zeit-Triggers (z.B. ein Tippfehler
# wie "weekly") kommentarlos auf "jährlich" statt ihn abzulehnen. Diese
# Funktionen sind jetzt die EINZIGE Stelle, die Alias-Normalisierung und
# Monats-Arithmetik kennt -- Schema-Validierung (Create), Resolve
# (routers/review.py) und ggf. Exporte muessen sie importieren statt eigene
# Kopien zu pflegen (das war der Kern des Bugs: zwei leicht unterschiedliche
# Implementierungen mit unterschiedlichem Fallback-Verhalten).
# ---------------------------------------------------------------------------
TriggerFrequency = Literal[
    "monatlich", "quartalsweise", "halbjährlich", "jährlich", "einmalig"
]

_TRIGGER_FREQUENCY_MONTHS: dict[str, Optional[int]] = {
    "monatlich": 1,
    "quartalsweise": 3,
    "halbjährlich": 6,
    "jährlich": 12,
    "einmalig": None,  # keine Wiederholung -- Trigger bleibt nach Resolve "Erledigt".
}


def normalize_trigger_frequency(raw: str | None) -> str | None:
    """Alias-Normalisierung fuer Zeit-Trigger-Frequenzen.

    Bildet bekannte deutsche/englische Aliase (inkl. Mojibake-tolerante
    ASCII-Schreibweisen der Umlaute) auf die kanonische Taxonomie ab. Gibt
    `None` zurueck, wenn der Wert auf KEINEN bekannten Alias abbildet -- ein
    unbekannter Wert wird NIE mehr automatisch auf einen Default (z.B.
    "jährlich") umgedeutet. Der Aufrufer muss `None` als Ablehnung behandeln,
    nicht als "kein Wert angegeben, also Default".
    """
    value = str(raw or "").strip().lower()
    if not value:
        return None
    if value in _TRIGGER_FREQUENCY_MONTHS:
        return value
    ascii_value = (
        value.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
        .replace("Ã¤", "ae").replace("Ã¶", "oe").replace("Ã¼", "ue")
    )
    ascii_canonical = {
        "monatlich": "monatlich",
        "quartalsweise": "quartalsweise",
        "halbjaehrlich": "halbjährlich",
        "jaehrlich": "jährlich",
        "einmalig": "einmalig",
    }
    if ascii_value in ascii_canonical:
        return ascii_canonical[ascii_value]
    if "quart" in ascii_value or ascii_value.startswith("3 ") or ascii_value == "quarterly":
        return "quartalsweise"
    if "halbjaehr" in ascii_value or ascii_value.startswith("6 ") or ascii_value in ("semiannual", "biannual"):
        return "halbjährlich"
    if "jaehr" in ascii_value or ascii_value.startswith("12 ") or ascii_value in ("yearly", "annual", "annually"):
        return "jährlich"
    if "monat" in ascii_value or ascii_value.startswith("1 ") or ascii_value == "monthly":
        return "monatlich"
    if "einmal" in ascii_value or ascii_value in ("once", "one-time", "onetime"):
        return "einmalig"
    return None


def trigger_frequency_months(frequency: str | None) -> int | None:
    """Anzahl Monate bis zur naechsten Faelligkeit fuer eine bereits
    kanonische oder alias-normalisierbare Frequenz.

    Returns
    -------
    int
        Anzahl Monate bis zur naechsten Wiederholung.
    None
        Entweder eine explizit nicht-wiederkehrende Frequenz ("einmalig")
        ODER eine unbekannte/beschaedigte Frequenz. Der Aufrufer MUSS
        `normalize_trigger_frequency()` selbst pruefen, um diese beiden
        Faelle zu unterscheiden -- diese Funktion allein reicht nicht, um
        "einmalig" von "kaputt" zu trennen (REVIEW-STATE-003).
    """
    canonical = normalize_trigger_frequency(frequency)
    if canonical is None:
        return None
    return _TRIGGER_FREQUENCY_MONTHS[canonical]


def _parse_signature_timestamp(value: str) -> None:
    """Validiert, dass `value` ein echter ISO-Datums-/Zeitstempel ist.

    FIDLEG-STATE-002 (Codex-Audit 2026-08-27): `client_signed_at` akzeptierte
    bisher JEDEN nichtleeren String (z.B. "not-a-date") als "Kundensignatur-
    Zeitpunkt". Wirft `ValueError` bei allem, was weder ein ISO-Datum noch ein
    ISO-Zeitstempel ist.
    """
    raw = str(value).strip()
    if not raw:
        raise ValueError("client_signed_at darf nicht leer sein")
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        datetime.fromisoformat(normalized)
        return
    except ValueError:
        pass
    try:
        date.fromisoformat(raw[:10])
        return
    except ValueError:
        raise ValueError(
            f"client_signed_at ist kein gueltiges ISO-Datum/-Zeitstempel: {value!r}"
        )


class ReviewTriggerCreate(BaseModel):
    trigger_type: Literal["Zeit", "Markt", "Ereignis"]
    trigger_name: str = Field(min_length=1, max_length=200)
    # REVIEW-STATE-002: threshold_bps war ein unbegrenzter optionaler Integer
    # -- ein stark negativer oder absurd grosser Wert (z.B. -999999) wurde
    # klaglos gespeichert. 0-100'000 bps (0-1000%) deckt jede fachlich
    # sinnvolle Bandbreitenverletzungs-Schwelle grosszuegig ab.
    threshold_bps: Optional[int] = Field(default=None, ge=0, le=100_000)
    frequency: Optional[str] = None
    next_due_at: Optional[str] = None

    @field_validator("threshold_bps", mode="before")
    @classmethod
    def reject_bool_threshold(cls, value):
        # Pydantic behandelt bool als int-Subtyp -- ohne diesen expliziten
        # Guard wuerde threshold_bps=True klaglos als 1 durchgehen.
        if isinstance(value, bool):
            raise ValueError("threshold_bps darf kein Bool-Wert sein")
        return value

    @model_validator(mode="after")
    def validate_type_specific_fields(self):
        """REVIEW-STATE-002: strikte Feldisolierung pro Triggerart.

        Frequenz ist ausschliesslich fuer Zeit-Trigger zulaessig (und dort
        Pflicht, strikt validiert -- ein unbekannter Wert wird abgelehnt,
        NIE mehr stillschweigend zu 'jährlich' umgedeutet). threshold_bps ist
        ausschliesslich fuer Markt-Trigger zulaessig (und dort Pflicht).
        Ereignis-Trigger haben weder Frequenz noch Schwelle.
        """
        if self.trigger_type == "Zeit":
            if self.threshold_bps is not None:
                raise ValueError("threshold_bps ist nur fuer Markt-Trigger zulaessig")
            canonical = normalize_trigger_frequency(self.frequency)
            if canonical is None:
                raise ValueError(
                    f"Unbekannte oder fehlende Trigger-Frequenz {self.frequency!r} -- "
                    "erlaubt: monatlich, quartalsweise, halbjährlich, jährlich, einmalig."
                )
            self.frequency = canonical
        elif self.trigger_type == "Markt":
            if self.frequency is not None:
                raise ValueError("frequency ist nur fuer Zeit-Trigger zulaessig")
            if self.threshold_bps is None:
                raise ValueError("threshold_bps ist Pflicht fuer Markt-Trigger")
        elif self.trigger_type == "Ereignis":
            if self.frequency is not None:
                raise ValueError("frequency ist nur fuer Zeit-Trigger zulaessig")
            if self.threshold_bps is not None:
                raise ValueError("threshold_bps ist nur fuer Markt-Trigger zulaessig")
        if self.next_due_at is not None:
            raw = self.next_due_at.strip()
            try:
                date.fromisoformat(raw[:10])
            except ValueError:
                raise ValueError(
                    "next_due_at muss ein gueltiges ISO-Datum (YYYY-MM-DD) sein"
                )
            self.next_due_at = raw[:10]
        return self


# REVIEW-STATE-003 (Codex-Audit 2026-08-27): `decision` war zwar Pflichtfeld
# im Request-Schema, wurde von der Route aber nie gelesen (nur
# `triggered_notes`). Jetzt ein striktes Enum statt eines freien Strings --
# der Wert wird tatsaechlich gelesen UND persistiert (siehe
# routers/review.py::resolve_trigger + models/review.py::ReviewTrigger.
# resolution_decision).
ReviewTriggerDecision = Literal[
    "Erledigt",              # Review/Pruefung durchgefuehrt, Trigger abgeschlossen
    "Massnahme eingeleitet", # Markt-/Ereignis-Trigger: Aktion wurde eingeleitet
    "Kein Handlungsbedarf",  # Geprueft, keine Aktion noetig
    "Vertagt",               # bewusst und dokumentiert vertagt
]


class ReviewTriggerResolve(BaseModel):
    decision: ReviewTriggerDecision
    triggered_notes: Optional[str] = Field(default=None, max_length=10_000)


class ReviewTriggerFrequencyUpdate(BaseModel):
    """REVIEW-STATE-004 (Kontrollrunde 2026-09-24): erlaubt dem Berater, das
    Wiederholungsintervall eines Zeit-Triggers explizit zu setzen (z.B.
    "halbjährlich" statt des Default-"jährlich" bei erhöhtem Risiko), ohne
    dass der naechste System-Trigger-Refresh es kommentarlos auf "jährlich"
    zuruecksetzt."""
    frequency: TriggerFrequency

    @field_validator("frequency", mode="before")
    @classmethod
    def normalize_frequency(cls, value):
        canonical = normalize_trigger_frequency(value)
        if canonical is None:
            raise ValueError(f"Unbekannte oder ungültige Trigger-Frequenz: {value!r}")
        return canonical


class CalendarFeedTokenResponse(BaseModel):
    """REVIEW-CALENDAR-001: Klartext-Token wird NUR in dieser Antwort
    zurueckgegeben (analog Passwort-Reset-Token) -- danach ist nur noch der
    Hash gespeichert."""
    feed_path: str
    token: str


class ReviewTriggerResponse(BaseResponse):
    id: str
    mandate_id: str
    trigger_type: str
    trigger_name: str
    threshold_bps: Optional[int]
    frequency: Optional[str]
    status: str
    next_due_at: Optional[str]
    last_triggered_at: Optional[str]
    triggered_value: Optional[str]
    triggered_at: Optional[str]
    triggered_notes: Optional[str]
    calendar_exported: int
    is_system: int
    created_at: str
    updated_at: str
    # REVIEW-STATE-003: append-only Evidence-Trail des letzten Resolve --
    # NULL fuer noch nie aufgeloeste Trigger und fuer Alteintraege vor
    # diesem Fix.
    resolution_decision: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[str] = None
    previous_next_due_at: Optional[str] = None


CommunicationChannel = Literal[
    "persoenlich", "video", "telefon", "schriftlich", "hybrid"
]
AdvisoryLanguage = Literal["de", "fr", "it", "en"]
AdvisoryStatus = Literal[
    "Empfohlen", "Beschlossen", "Umgesetzt", "Abgelehnt", "Überarbeitung nötig"
]
AdvisoryEntryType = Literal[
    "Jahresreview", "Quartalscheck", "Strategie-Anpassung",
    "Override-Entscheid", "Ereignis-Reaktion", "Drift-Entscheid",
    "Zieländerung", "Restriktionsänderung",
    "Initialer Beratungsabschluss", "Eignungsprüfung", "Sonstiges"
]

# REVIEW-STATE-001 (Codex-Audit 2026-08-27): gemeinsame Taxonomie, welche
# AdvisoryEntryType-Werte einen Review fachlich abschliessen und damit den
# naechsten Jahresreview-Termin ankern duerfen (siehe die System-Trigger-
# Refresh-Funktion in services/review_engine.py). Vorher suchte die Engine
# nach den rein internen Legacy-Strings "Beratungsprotokoll"/"Anlageberatung", die im
# oeffentlichen AdvisoryEntryType NIE vorkommen -- ein über die API erfasster
# echter "Jahresreview" konnte den Termin dadurch nie ankern. "Quartalscheck"
# und informelle Eintraege ankern bewusst NICHT (Testmatrix des Audits) --
# nur ein tatsaechlicher Jahresreview oder der initiale Beratungsabschluss
# gelten als vollstaendiger Review-Abschluss.
ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES: frozenset[str] = frozenset({
    "Jahresreview",
    "Initialer Beratungsabschluss",
})

AdvisoryDecision = Literal[
    "Keine Transaktion",
    "Transaktion empfohlen",
    "Strategie angepasst",
    "Profil angepasst",
    "Override bestätigt",
    "Kein Handlungsbedarf",
]


class AdvisoryParticipant(BaseModel):
    """Ein Anwesender neben dem Berater. FINMA-Tracking für Datenschutz +
    Auskunftspflicht."""
    role: Literal["client", "co_advisor", "partner", "guardian", "third_party"]
    name: str = Field(min_length=2, max_length=200)
    note: Optional[str] = None


class AdvisoryLogCreate(BaseModel):
    """Pflicht-Felder für FINMA-konformes Beratungsprotokoll (Sprint U-FINMA-2.1).

    Mindestlängen: `description` ≥ 30, `decision` ≥ 10 (außer bei reinem
    Diskussions-Eintrag), `topics` ≥ 1.
    """
    # ADVISORY-LOG-COST-RUN-BINDING (AUDIT-FIX 2026-10-31): unbekannte Felder
    # werden abgelehnt (422) statt still verworfen. Vorher schickten Reporting-
    # Editor (`cost_disclosure_snapshot_id`/`_currency`) und Monolith
    # (`cost_disclosure_artifact_byte_sha256`) vermeintliche Nachweis-Felder,
    # die Pydantic wortlos wegwarf -- das Protokoll behauptete eine Bindung,
    # die nie gespeichert wurde. Die Lauf-Bindung laeuft ausschliesslich ueber
    # `recommendation_run_id`; die Waehrung leitet der Server aus dem
    # Kostennachweis ab.
    model_config = ConfigDict(extra="forbid")

    entry_type: AdvisoryEntryType
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(
        min_length=30, max_length=20_000,
        description=(
            "Inhalt des Gesprächs: besprochene Themen, Argumente, "
            "Kundenposition. Min 30 Zeichen für FINMA-Nachvollziehbarkeit."
        ),
    )
    decision: Optional[AdvisoryDecision] = None
    trigger_id: Optional[str] = None
    recommendation_run_id: Optional[str] = None
    status: Optional[AdvisoryStatus] = None
    client_signed: bool = False
    client_signed_at: Optional[str] = None
    document_id: Optional[str] = None
    entry_date: Optional[str] = None  # Legacy, akzeptiert für Backwards-Compat

    # --- FINMA-Erweiterung (Pflichtfelder ab U-FINMA-2.1) ---
    entry_datetime: str = Field(
        description="ISO-Zeitpunkt des Gesprächs (Y-m-dTH:M:S.fZ).",
    )
    duration_minutes: int = Field(
        ge=1, le=600,
        description="Dauer 1-600 Minuten. Sehr kurze oder lange Termine "
        "sollten manuell begründet sein.",
    )
    communication_channel: CommunicationChannel = Field(
        description="Medium des Gesprächs. Entscheidet über Hinweispflichten.",
    )
    language: AdvisoryLanguage = "de"
    location: Optional[str] = Field(default=None, max_length=200)
    participants: list[AdvisoryParticipant] = Field(
        default_factory=list,
        description="Anwesende neben dem Berater.",
    )
    topics: list[str] = Field(
        min_length=1, max_length=20,
        description="Strukturierte Themen-Liste (min 1 Eintrag).",
    )
    risk_warnings_given: list[str] = Field(
        default_factory=list,
        description="Konkret erteilte Risiko-Hinweise (FIDLEG-Pflicht).",
    )
    cost_disclosure_given: bool = Field(
        description="Ex-ante Kosten kommuniziert? FIDLEG-Pflicht.",
    )
    conflict_disclosure_ids: list[str] = Field(
        default_factory=list,
        description="IDs der offengelegten ConflictOfInterestDisclosures.",
    )
    suitability_check_id: Optional[str] = None
    # 2026-07-25 (Generalaudit): Phase-0-Gate fehlte fuer Beratungsprotokoll --
    # enthaelt Freitext-Gespraechsinhalt, sensibelste Kategorie neben Risk-Profiling.
    data_classification: Literal["synthetic", "real"] = "synthetic"

    @field_validator("entry_datetime")
    @classmethod
    def validate_entry_datetime(cls, value: str) -> str:
        # ADV-WORKFLOW-003 (Codex-Audit): entry_datetime hatte bislang KEINE
        # Format-/Gueltigkeits-Pruefung -- jeder String (auch syntaktisch
        # unmoegliche Werte wie "9999-99-99") wurde klaglos akzeptiert.
        # Zwei nachgelagerte Stellen vertrauen blind auf ein gueltiges
        # ISO-Format: services/advisory_log_integrity.py::
        # compute_retain_until() (Aufbewahrungsfrist-Berechnung) und
        # services/advisory_log_service.py::get_latest_active_entry()
        # (Sortierung "letzter Termin" -- ein String, der lexikografisch
        # nach allen echten ISO-Daten sortiert, wuerde dort faelschlich als
        # neuester Eintrag gelten). Wiederverwendet denselben Validator wie
        # client_signed_at (FIDLEG-STATE-002) -- beide Felder haben denselben
        # ISO-Datums-/Zeitstempel-Vertrag.
        _parse_signature_timestamp(value)
        return value

    @model_validator(mode="after")
    def validate_signature(self):
        # FIDLEG-STATE-002 (Codex-Audit 2026-08-27): vorher genuegte JEDER
        # nichtleere String (z.B. "not-a-date") als "Kundensignatur-
        # Zeitpunkt". client_signed_at muss jetzt ein echter ISO-Datums-/
        # Zeitstempel sein -- eine kryptografische Signatur wird das dadurch
        # NICHT (siehe routers/review.py::create_advisory_log_entry fuer die
        # staerkere Ableitung aus einem tatsaechlich signierten
        # ContractDocument, wenn document_id gesetzt ist).
        if self.client_signed and not self.client_signed_at:
            raise ValueError("client_signed_at ist Pflicht wenn client_signed=True")
        if self.client_signed_at:
            _parse_signature_timestamp(self.client_signed_at)
        return self

    @model_validator(mode="after")
    def validate_decision_required_when_status(self):
        """Wenn Status angegeben und nicht 'Empfohlen' → Entscheid muss da sein."""
        if self.status and self.status != "Empfohlen" and not self.decision:
            raise ValueError(
                "decision ist Pflicht wenn status != 'Empfohlen' "
                "(FIDLEG: Entscheid muss dokumentiert sein)"
            )
        return self

    @model_validator(mode="after")
    def validate_topics_non_empty(self):
        cleaned = [t.strip() for t in self.topics if t and t.strip()]
        if not cleaned:
            raise ValueError("Mindestens ein Thema muss angegeben werden")
        if any(len(t) < 3 for t in cleaned):
            raise ValueError("Themen müssen mindestens 3 Zeichen lang sein")
        return self


class AdvisoryLogUpdate(BaseModel):
    """Update erzeugt eine *neue* Version, der alte Eintrag wird marked-as-
    superseded (kein In-Place-Update — FINMA-Audit-Trail-Pflicht)."""
    status: Optional[AdvisoryStatus] = None
    recommendation_run_id: Optional[str] = None
    description: Optional[str] = None
    decision: Optional[AdvisoryDecision] = None
    client_signed: Optional[bool] = None
    client_signed_at: Optional[str] = None
    risk_warnings_given: Optional[list[str]] = None
    topics: Optional[list[str]] = None

    @model_validator(mode="after")
    def at_least_one_field(self):
        for field in (
            "status", "recommendation_run_id", "description", "decision",
            "client_signed", "risk_warnings_given", "topics",
        ):
            if getattr(self, field) is not None:
                return self
        raise ValueError("Mindestens ein Feld muss angegeben werden")

    @model_validator(mode="after")
    def validate_description_min_length(self):
        if self.description is not None and len(self.description) < 30:
            raise ValueError(
                "description muss mindestens 30 Zeichen lang sein "
                "(FINMA-Nachvollziehbarkeit)"
            )
        return self

    @model_validator(mode="after")
    def validate_signature(self):
        # FIDLEG-STATE-002 (Codex-Audit 2026-08-27): AdvisoryLogUpdate hatte
        # -- anders als AdvisoryLogCreate -- ueberhaupt KEINEN
        # Signatur-Validator. `client_signed=true` ohne `client_signed_at`
        # wurde klaglos in eine neue Version uebernommen (reproduziert:
        # versioned_client_signed=1, versioned_client_signed_at=None).
        # Dieselbe Regel wie beim Create: signed=True verlangt einen echten
        # ISO-Zeitstempel, kein leerer/erfundener String.
        if self.client_signed and not self.client_signed_at:
            raise ValueError("client_signed_at ist Pflicht wenn client_signed=True")
        if self.client_signed_at:
            _parse_signature_timestamp(self.client_signed_at)
        return self


class AdvisoryLogResponse(BaseResponse):
    id: str
    mandate_id: str
    entry_type: str
    title: str
    description: Optional[str]
    decision: Optional[str]
    trigger_id: Optional[str]
    recommendation_run_id: Optional[str]
    status: str
    advisor_id: str
    client_signed: int
    client_signed_at: Optional[str]
    document_id: Optional[str]
    entry_date: str
    created_at: str
    updated_at: str

    # FINMA-Erweiterung
    entry_datetime: Optional[str] = None
    duration_minutes: Optional[int] = None
    communication_channel: Optional[str] = None
    language: Optional[str] = None
    location: Optional[str] = None
    participants: list[dict] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    risk_warnings_given: list[str] = Field(default_factory=list)
    cost_disclosure_given: int = 0
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Snapshot der tatsaechlich
    # gezeigten Kostenzahlen (siehe models/review.py::AdvisoryLog).
    cost_disclosure_snapshot: Optional[dict] = None
    conflict_disclosure_ids: list[str] = Field(default_factory=list)
    suitability_check_id: Optional[str] = None
    integrity_hash: Optional[str] = None
    integrity_verified: Optional[bool] = None
    retain_until: Optional[str] = None
    version: int = 1
    supersedes_id: Optional[str] = None
    superseded_by_id: Optional[str] = None
    last_read_at: Optional[str] = None
    last_read_by: Optional[str] = None


class ContractDocumentCreate(BaseModel):
    document_type: Literal[
        "Beratungsvertrag", "Anlagestrategie", "Anlagerezept",
        "Beratungsprotokoll", "Risikoprofilierung",
        "Override-Zustimmung", "Eignungsprüfung", "Sonstiges",
        # CERT-COST-PUBLICATION-001 (COST-ARTIFACT-EVIDENCE-001, 2026-10-09):
        # der Standalone-Kostenausweis wird jetzt wie jedes andere PDF ueber
        # services.document_archive.archive_generated_pdf() archiviert
        # (render-once/archive-once + Byte-Hash) -- dafuer muss der
        # document_type hier UND im CHECK-Constraint der Schema-SQL
        # (ares_schema.sql) stehen, sonst crasht die Archivierung
        # bzw. wird das Dokument clientseitig falsch validiert.
        "Kostenausweis",
    ]
    title: str = Field(min_length=1, max_length=200)
    # RESOURCE-002 (Codex-Audit 2026-08-27): content_json hatte keine
    # Groessenschranke -- ein 4-MiB-String wurde klaglos akzeptiert und
    # persistiert. 500_000 Zeichen (~500 KB) ist ein grosszuegiges Budget
    # fuer strukturierten Vertragsinhalt; die weitergehende Forderung des
    # Audits (striktes typisiertes Schema statt beliebiger JSON-String,
    # normalisierte Notes-Tabelle, Pagination, Retention/Legal-Hold-Policy,
    # Tenant-Speicherquota) ist ein groesseres, separates Vorhaben und
    # bewusst NICHT Teil dieses Fixes.
    content_json: Optional[str] = Field(default=None, max_length=500_000)
    # 2026-07-25 (Generalaudit): Phase-0-Gate fehlte fuer Vertragsdokumente.
    data_classification: Literal["synthetic", "real"] = "synthetic"


class ContractDocumentSign(BaseModel):
    """2026-08-05 (User-Direktive, E-Signing): signed_by_advisor/client waren
    reine Checkbox-Flags ohne echte Signatur. signature_image + signer_name
    sind jetzt Pflicht -- ein Aufruf signiert GENAU EINEN Unterzeichner
    (Berater ODER Kunde), weil jeder sein eigenes Signatur-Bild hat; beide in
    einem Aufruf waere nicht eindeutig zuordenbar."""
    signed_by_advisor: bool = False
    signed_by_client: bool = False
    signature_image: str
    signer_name: str

    @model_validator(mode="after")
    def exactly_one_signer_with_real_signature(self):
        if self.signed_by_advisor == self.signed_by_client:
            raise ValueError(
                "Genau ein Unterzeichner (Berater ODER Kunde) muss pro Aufruf "
                "gesetzt sein -- Berater und Kunde haben je ein eigenes "
                "Signatur-Bild und signieren daher getrennt."
            )
        if not self.signature_image.strip().startswith("data:image/"):
            raise ValueError("signature_image muss eine data:image/...-URI sein")
        if len(self.signature_image) > 500_000:
            raise ValueError("Signatur-Bild zu gross (max. ca. 500 KB)")
        if not self.signer_name.strip():
            raise ValueError("Der Name des Unterzeichners ist erforderlich")
        return self


class ContractDocumentResponse(BaseResponse):
    id: str
    mandate_id: str
    document_type: str
    title: str
    status: str
    signed_by_advisor: int
    signed_by_client: int
    signed_at: Optional[str]
    signature_advisor_image: Optional[str] = None
    signature_advisor_signer_name: Optional[str] = None
    signature_advisor_signed_at: Optional[str] = None
    signature_client_image: Optional[str] = None
    signature_client_signer_name: Optional[str] = None
    signature_client_signed_at: Optional[str] = None
    version: int
    supersedes_id: Optional[str]
    pdf_path: Optional[str]
    checksum_sha256: Optional[str]
    # E2a (Codex-Vertrag E2, Negativfall 10): Bindung an die bei der Erzeugung
    # aktuelle Nachhaltigkeitspraeferenz (decision_hash bzw. 'keine-erfassung:').
    bound_preference_decision_hash: Optional[str] = None
    # E2b / N-888-09: gebundene Soll-Allokation (NULL = ohne Strategie/Altbestand).
    bound_target_allocation_id: Optional[str] = None
    # Dokumenten-Archiv (2026-08-20): NICHT pdf_base64 hier -- die Liste
    # bleibt bewusst leicht (kann pro Mandat viele Versionen enthalten),
    # die eigentlichen Bytes gibt es nur einzeln ueber
    # GET /mandates/{id}/documents/{doc_id}/pdf. has_pdf zeigt der Liste,
    # ob fuer diesen Eintrag ueberhaupt ein Download existiert (Alteintraege
    # aus create_document ohne PDF haben keinen).
    has_pdf: bool = False
    # L2c (N-936-02): beim archivierten Beratungsvertrag der Entwurf, aus dem
    # er erzeugt wurde (content_json.source_document_id); sonst None.
    source_document_id: Optional[str] = None
    created_by: str
    created_by_name: Optional[str] = None
    created_at: str
    updated_at: str


# TEN-COMP-003 Teil 2 (Codex-Audit 2026-08-27, Folgeaudit): Teil 1 (ge=0) blockierte
# nur einen direkt negativen Betrag. Der reproduzierte Angriff nutzt stattdessen einen
# absurd GROSSEN positiven Betrag (z.B. 999'999'999'999 Rappen) kombiniert mit
# reimbursed_to_client=True + jaehrlicher Frequenz -- services/cost_disclosure.py
# zieht eine als "zurueckerstattet" markierte Position unbegrenzt vom Total ab, ohne
# jeden Zahlungsnachweis. Eine harte obere Schranke je Retrozessions-Position ist ein
# konservativer, additiver Plausibilitaets-Deckel (kein Ersatz fuer den bewusst
# zurueckgestellten Zahlungsnachweis-/Belegdatenmodell-Entscheid). CHF 10 Mio. je
# einzelner Position ist fuer eine reale Schweizer Vermoegensverwaltungs-Retrozession
# um Groessenordnungen zu hoch angesetzt -- legitime Werte werden nie abgelehnt, aber
# ein einzelner absurder Tippfehler/Angriffswert (Milliarden) wird es.
INDUCEMENT_AMOUNT_RAPPEN_CEILING = 1_000_000_000  # CHF 10'000'000.00


# L2d / N-938-01: Massnahme als Kategorie. Dieselbe Liste wie die CHECK-Regel in
# ares_schema.sql und models.review.CONFLICT_MITIGATION_ACTIONS (Gleichheit
# prueft tests/test_l2d_conflict_mitigation_category.py).
ConflictMitigationAction = Literal[
    "Weitergabe an Kunden",
    "Ablehnung",
    "Offenlegung ohne Mitigation",
    "Strukturelle Massnahme",
]


class ConflictDisclosureCreate(BaseModel):
    conflict_type: Literal[
        "Retrozession / Inducement", "Eigenhandel / Eigenbestand",
        "Konzernverbindung", "Persönliches Interesse Berater",
        "Sonstiger Interessenkonflikt"
    ]
    description: str
    inducement_provider: Optional[str] = None
    inducement_amount_rappen: Optional[int] = Field(
        default=None, ge=0, le=INDUCEMENT_AMOUNT_RAPPEN_CEILING
    )
    inducement_frequency: Optional[str] = None
    mitigation_action: Optional[ConflictMitigationAction] = None
    document_id: Optional[str] = None
    # 2026-07-27 (Retrozessions-Feature): explizit None = "nicht angegeben",
    # Router fuellt aus Tenant.default_retrocession_reimbursement auf --
    # unterscheidet sich damit bewusst von einem expliziten False.
    reimbursed_to_client: Optional[bool] = None
    waiver_document_id: Optional[str] = None
    # N-861-1: optionale Bindung an ein Produkt (sonst Zuordnung ueber den
    # Anbieternamen). Muss ein fuer den Tenant sichtbares Produkt sein.
    product_id: Optional[str] = None
    # 2026-07-25 (Generalaudit): Phase-0-Gate fehlte fuer Interessenkonflikte.
    data_classification: Literal["synthetic", "real"] = "synthetic"


# CONFLICT-RESOLUTION-001 (2026-10-13): Eingaben der drei
# Aufloesungs-Endpunkte. Vorher gab es nur GET und CREATE, und CREATE
# erzwang `disclosed_to_client=0, client_acknowledged=0` -- der Zustand war
# damit produktiv UEBERHAUPT NICHT aufloesbar (Codex-Review zu PR #585).


class ConflictDiscloseRequest(BaseModel):
    """Die Offenlegung an den Kunden protokollieren."""
    document_id: Optional[str] = Field(
        default=None,
        description=(
            "Das abgelegte Offenlegungsdokument. Optional, weil es beim "
            "Protokollieren noch fehlen kann -- der Konflikt bleibt dann "
            "`evidence_incomplete` statt `resolved`, statt die Offenlegung "
            "ganz zu verweigern."
        ),
    )
    disclosed_at: Optional[str] = Field(
        default=None,
        description=(
            "Zeitpunkt der tatsaechlichen Offenlegung (ISO). Ohne Angabe die "
            "Serverzeit. Darf nicht in der Zukunft liegen und nicht vor der "
            "Erfassung des Konflikts -- ein Gespraech von gestern nachzutragen "
            "ist legitim, ein Datum zu erfinden nicht."
        ),
    )


class ConflictAcknowledgeRequest(BaseModel):
    """Die Kenntnisnahme des Kunden protokollieren."""
    acknowledged_at: Optional[str] = Field(
        default=None,
        description="Zeitpunkt der Kenntnisnahme (ISO). Ohne Angabe die Serverzeit.",
    )


class ConflictAttachDocumentRequest(BaseModel):
    """Das Offenlegungsdokument nachtraeglich ablegen."""
    document_id: str = Field(
        ..., min_length=1,
        description=(
            "Referenz auf das abgelegte Offenlegungsdokument. Ein bereits "
            "abgelegtes wird nicht ersetzt -- die Referenz ist Teil des "
            "Nachweises."
        ),
    )


class ConflictMitigateRequest(BaseModel):
    """Die getroffene Massnahme protokollieren (FIDLEG Art. 25/26)."""
    mitigation_action: ConflictMitigationAction = Field(
        ...,
        description=(
            "Kategorie der getroffenen Massnahme (Liste wie die CHECK-Regel "
            "des Schemas). Kein Freitext: Details gehoeren in die versiegelte "
            "Beschreibung."
        ),
    )


class ConflictDisclosureResponse(BaseResponse):
    id: str
    mandate_id: str
    conflict_type: str
    description: str
    inducement_provider: Optional[str]
    inducement_amount_rappen: Optional[int]
    # 2026-10-13: vorhandene Modellfelder, die die Response bisher verschwieg.
    # Ohne sie konnte ein Client den Nachweiszustand nicht beurteilen.
    inducement_frequency: Optional[str] = None
    disclosed_to_client: int
    disclosed_at: Optional[str]
    client_acknowledged: int
    client_acknowledged_at: Optional[str] = None
    mitigation_action: Optional[str]
    document_id: Optional[str] = None
    reimbursed_to_client: int = 0
    waiver_document_id: Optional[str] = None
    product_id: Optional[str] = None
    disclosed_by: str
    created_at: str
    updated_at: str
    # CONFLICT-STATE-001: derselbe Resolver wie im Advisory-Report, damit der
    # Berater nach jedem Aufruf SIEHT, was noch fehlt, statt es zu raten.
    resolution_state: Optional[str] = None
    missing_evidence: list[str] = Field(default_factory=list)


# 2026-09-05 (Codex-Audit PROD-DOMAIN-001): Diversifikations-Tiefe-Felder
# (Sprint U-P10) hatten null JSON-Shape-/Non-Negativitaets-/Summen-Validierung
# -- syntaktisch gueltiges, aber fachlich unmoegliches JSON (z.B. negative
# oder >100%-Sektorgewichte) lief unveraendert bis in services/depot_check.py
# und services/advisory_report.py durch und konnte in echten Kundenreports
# landen. services/product_exposures.py::_parse_or_proxy fing nur *kaputtes*
# JSON ab (und ersetzte es klammheimlich durch den Proxy) -- fachlich falsches,
# aber parsebares JSON eben NICHT. Fix hier an der Wurzel: Schema lehnt
# ungueltige Werte ab, bevor sie je die DB erreichen.
#
# Toleranz (±50 bps) uebernimmt dieselbe Konvention wie
# schemas/snapshots.py::StrategySnapshotCreate.check_bps_sum ("Rundungsfehler
# erlaubt") -- passender Praezedenzfall als der straffere ±5bps-Toleranzwert
# in schemas/allocation.py::HouseMatrixRowCreate, weil Exposure-JSONs wie die
# Snapshot-Buckets aus vielen einzeln gerundeten Teilbetraegen bestehen
# koennen (z.B. 8-10 Laendergewichte statt nur 5 Buckets).
_EXPOSURE_SUM_TOLERANCE_BPS = 50
_EXPOSURE_KEY_MAX_LEN = 40

# Kein kodifizierter kanonischer Schluessel-Katalog fuer Country-/Sektor-/
# Waehrungscodes existiert in dieser Codebase als Enforcement-Enum -- die
# Proxy-Tabellen in services/product_exposures.py (_COUNTRY_PROXIES_BY_SUB_CLASS
# etc.) sind bewusst nur eine unvollstaendige Beispielsammlung (u.a. mit
# Sammel-Buckets wie "RoW"/"EU"/"Global"), keine erschoepfende Enum -- ein
# Berater muss z.B. auch ein Land taggen koennen, das dort nicht vorkommt.
# Deshalb hier bewusst NUR Form-Validierung (dict[str, number], Schluessel
# ein plausibler kurzer Code) statt einer harten Enum-Pruefung, um keine
# legitimen Werte zu blockieren.
_LIQUIDITY_TIERS = ("daily", "weekly", "monthly", "illiquid")
_CREDIT_RATINGS = ("AAA", "AA", "A", "BBB", "BB", "B", "CCC", "NR")


def _validate_exposure_json_field(value: Optional[str], field_name: str) -> Optional[str]:
    """Validiert country_exposure_json/sector_exposure_json/currency_exposure_json.

    None/"" bleibt erlaubt (= "nicht gepflegt", Engine nutzt Proxy aus
    sub_asset_class). Ein explizit gesetzter, aber kaputter oder fachlich
    unmoeglicher Wert (kein JSON-Objekt, negative Werte, Summe weit weg von
    10000bps) wird jetzt HIER abgelehnt, statt spaeter von
    services/product_exposures.py::_parse_or_proxy klammheimlich durch einen
    Proxy ersetzt zu werden."""
    if value is None or value == "":
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"{field_name} ist kein gueltiges JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(
            f"{field_name} muss ein JSON-Objekt sein (z.B. {{\"CH\": 10000}}), "
            f"nicht {type(parsed).__name__}"
        )
    if not parsed:
        # Explizit leeres Objekt = bewusst "keine Exposure-Daten" (Depot-Check
        # zeigt dafuer 'unbekannt' an) -- unterscheidet sich von kaputtem JSON.
        return value
    total = 0.0
    for key, raw_val in parsed.items():
        if not isinstance(key, str) or not key.strip() or len(key) > _EXPOSURE_KEY_MAX_LEN:
            raise ValueError(
                f"{field_name}: Schluessel {key!r} ist kein gueltiger Code "
                f"(nichtleerer String, max. {_EXPOSURE_KEY_MAX_LEN} Zeichen)"
            )
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"{field_name}: Wert fuer {key!r} muss eine Zahl sein, ist {raw_val!r}")
        if raw_val < 0:
            raise ValueError(f"{field_name}: Wert fuer {key!r} ({raw_val}) darf nicht negativ sein")
        total += raw_val
    if abs(total - 10000) > _EXPOSURE_SUM_TOLERANCE_BPS:
        raise ValueError(
            f"{field_name}: Summe der Werte ({total:g}) weicht mehr als "
            f"{_EXPOSURE_SUM_TOLERANCE_BPS} bps von 10000 (100%) ab"
        )
    return value


def _validate_liquidity_tier(value: Optional[str]) -> Optional[str]:
    if value is not None and value not in _LIQUIDITY_TIERS:
        raise ValueError(f"liquidity_tier muss einer von {_LIQUIDITY_TIERS} sein, ist {value!r}")
    return value


def _validate_credit_rating(value: Optional[str]) -> Optional[str]:
    if value is not None and value not in _CREDIT_RATINGS:
        raise ValueError(f"credit_rating muss einer von {_CREDIT_RATINGS} sein, ist {value!r}")
    return value


# ESG-PREMIUM-CRITERIA-001 (2026-10-14): Katalogfelder fuer die
# datengetriebenen ESG-Kriterien. Vokabular bewusst hier dupliziert (schemas/
# bleibt Leaf-Schicht), synchron mit services/portfolio_engine_payload.py
# (THEME_SUB_ASSET_CLASSES, CLIMATE_BENCHMARKS) -- per Test gepinnt.
_THEME_TAG_KEYS = ("fossil", "defense", "tobacco", "alcohol", "gaming", "nuclear")
_CLIMATE_BENCHMARKS = ("PAB", "CTB")


def _normalize_theme_tags(value: Any) -> Optional[str]:
    """Akzeptiert eine Liste, einen JSON-Listen-String oder (CSV) einen
    Semikolon-/Komma-getrennten String; speichert kanonisch als sortierte,
    deduplizierte JSON-Liste. Unbekannte Keys -> Fehler (ein Tippfehler darf
    keinen Ausschluss stillschweigend wirkungslos machen)."""
    if value is None:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if raw.startswith("["):
            try:
                value = json.loads(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"theme_tags ist kein gueltiges JSON: {exc}") from exc
        else:
            value = [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]
    if not isinstance(value, (list, tuple)):
        raise ValueError("theme_tags muss eine Liste von Themen-Keys sein")
    tags = []
    for item in value:
        if not isinstance(item, str) or item.strip() not in _THEME_TAG_KEYS:
            raise ValueError(
                f"theme_tags: unbekannter Themen-Key {item!r} (erlaubt: {list(_THEME_TAG_KEYS)})"
            )
        tags.append(item.strip())
    return json.dumps(sorted(set(tags)))


def _normalize_climate_benchmark(value: Optional[str]) -> Optional[str]:
    if value is None or str(value).strip() == "":
        return None
    normalized = str(value).strip().upper()
    if normalized not in _CLIMATE_BENCHMARKS:
        raise ValueError(
            f"climate_benchmark muss einer von {_CLIMATE_BENCHMARKS} sein "
            f"(EU Paris-aligned / Climate Transition Benchmark), ist {value!r}"
        )
    return normalized


# ---------------------------------------------------------------------------
# AUDIT-2026-11 P1 (Entscheid PO-6, Luecke L1): Produkt-Stammdaten.
# Validierung/Normalisierung der Stammdatenfelder im Fondsuniversum. Bewusst
# hier und nicht in einem eigenen Modul (Architektur-Ratsche: kein neuer
# Fan-out fuer schemas.review / routers.review). NULL = nicht erfasst; ein
# Produkt ohne Retrozessionssatz gilt NIE als retrozessionsfrei. Die
# Auswahl-/Scoring-Logik liest diese Felder in P1 nicht (P13).
# ---------------------------------------------------------------------------

# ── ISIN (ISO 6166) ───────────────────────────────────────────────────────────
# Aufbau: 2 Buchstaben Laenderpraefix, 9 alphanumerische Zeichen (NSIN),
# 1 Pruefziffer. Pruefziffer: Buchstaben werden zu Zahlen (A=10 ... Z=35)
# expandiert, auf die entstehende Ziffernfolge wird Luhn (Modulus 10)
# angewendet.
_ISIN_SHAPE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


def _luhn_valid(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = ord(char) - 48
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def isin_is_valid(value: Any) -> bool:
    """True, wenn ``value`` eine formal gueltige ISIN mit korrekter
    Pruefziffer ist. Erwartet die normalisierte Form (Grossbuchstaben, ohne
    Leerzeichen)."""
    if not isinstance(value, str) or not _ISIN_SHAPE.match(value):
        return False
    expanded = "".join(
        str(ord(char) - 55) if char.isalpha() else char for char in value
    )
    return _luhn_valid(expanded)


def normalize_isin(value: Any) -> Optional[str]:
    """trim + Grossschreibung + Pruefziffer. Leer -> None (keine ISIN,
    z.B. nicht kotierter Fonds). Ungueltig -> ValueError (422)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("isin muss eine Zeichenkette sein")
    normalized = value.strip().upper().replace(" ", "")
    if not normalized:
        return None
    if not _ISIN_SHAPE.match(normalized):
        raise ValueError(
            f"isin {value!r} hat nicht das ISIN-Format nach ISO 6166 "
            "(2 Buchstaben Land, 9 Zeichen, 1 Pruefziffer; 12 Zeichen)"
        )
    if not isin_is_valid(normalized):
        raise ValueError(f"isin {value!r}: Pruefziffer ungueltig (ISO 6166, Luhn)")
    return normalized


def isin_status(value: Any) -> str:
    """'missing' | 'invalid' | 'valid' -- fuer die Kennzeichnung von
    Altbestand. Altbestand ohne oder mit formal ungueltiger ISIN wird nicht
    blockiert, aber sichtbar gekennzeichnet."""
    text = str(value or "").strip().upper()
    if not text:
        return "missing"
    return "valid" if isin_is_valid(text) else "invalid"


# ── Domizil, Waehrung, Valor, Ausschuettungsart, Stichtag ────────────────────

def normalize_country_code(value: Any, *, field_name: str, valid_codes) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} muss ein Laendercode (ISO 3166-1 alpha-2) sein")
    normalized = value.strip().upper()
    if not normalized:
        return None
    if normalized not in valid_codes:
        raise ValueError(
            f"{field_name} {value!r} ist kein gueltiger Laendercode (ISO 3166-1 alpha-2)"
        )
    return normalized


_CURRENCY_SHAPE = re.compile(r"^[A-Z]{3}$")


def normalize_currency_code(value: Any, *, field_name: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} muss ein Waehrungscode (ISO 4217) sein")
    normalized = value.strip().upper()
    if not normalized:
        return None
    if not _CURRENCY_SHAPE.match(normalized):
        raise ValueError(f"{field_name} {value!r} ist kein Waehrungscode (ISO 4217, 3 Buchstaben)")
    return normalized


# H285-09: aktive Codes nach ISO 4217 (Waehrungen, ohne Edelmetall-/Testcodes).
# Die reine Formpruefung (3 Buchstaben) liess "XYZ" durch; ein unbekannter Code
# scheiterte erst an der Datenbank und brach den ganzen Import ab.
ISO_4217_CODES: frozenset[str] = frozenset((
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD "
    "CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD "
    "GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT "
    "LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR "
    "NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP "
    "STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VED VES VND VUV WST XAF XCD "
    "XCG XOF XPF YER ZAR ZMW ZWG"
).split())


def normalize_iso_currency(value: Any, *, field_name: str) -> Any:
    """Waehrung eines Produkts: getrimmt, gross geschrieben, bekannter ISO-4217-Code.
    ``None``/kein Text bleibt unveraendert (die Typpruefung des Felds meldet es)."""
    if not isinstance(value, str):
        return value
    normalized = value.strip().upper()
    if normalized not in ISO_4217_CODES:
        raise ValueError(
            f"«{value.strip()}» ist kein gültiger Währungscode. Erwartet wird ein Code nach ISO 4217 "
            "mit drei Buchstaben, zum Beispiel CHF, EUR oder USD."
        )
    return normalized


_VALIDATION_MESSAGES_DE: dict[str, str] = {
    "missing": "Pflichtfeld fehlt",
    "int_parsing": "muss eine ganze Zahl sein",
    "int_type": "muss eine ganze Zahl sein",
    "int_from_float": "muss eine ganze Zahl sein",
    "float_parsing": "muss eine Zahl sein",
    "bool_parsing": "muss ja oder nein sein",
    "bool_type": "muss ja oder nein sein",
    "string_type": "muss ein Text sein",
    "list_type": "muss eine Liste sein",
    "greater_than_equal": "muss mindestens {ge} sein",
    "greater_than": "muss grösser als {gt} sein",
    "less_than_equal": "darf höchstens {le} sein",
    "less_than": "muss kleiner als {lt} sein",
    "string_too_long": "darf höchstens {max_length} Zeichen lang sein",
    "string_too_short": "muss mindestens {min_length} Zeichen lang sein",
}


def format_validation_error_de(exc: ValidationError) -> str:
    """H285-12: Feldfehler eines Schemas als deutsche Meldung ``Feld: Grund``
    (eigene Pruefmeldungen unveraendert, Standardmeldungen uebersetzt)."""
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        kind, ctx = str(err.get("type") or ""), dict(err.get("ctx") or {})
        if kind == "value_error":
            msg = str(ctx.get("error") or err.get("msg") or "ungültiger Wert")
            msg = msg[len("Value error, "):] if msg.startswith("Value error, ") else msg
        elif err.get("input") is None and kind != "missing":
            msg = "Wert fehlt"
        elif kind == "literal_error":
            msg = "ungültiger Wert; erlaubt: " + str(ctx.get("expected", "")).replace(" or ", " oder ")
        elif kind in _VALIDATION_MESSAGES_DE:
            try:
                msg = _VALIDATION_MESSAGES_DE[kind].format(**ctx)
            except (KeyError, IndexError):
                msg = "ungültiger Wert"
        else:
            msg = "ungültiger Wert"
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Validierungsfehler"


_CSV_SWISS_DATE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_CSV_PERCENT = re.compile(r"^(\d+(?:[.,]\d+)?)\s*%$")
_CSV_INTEGER = re.compile(r"^[+-]?\d+$")
CSV_IMPORT_DATE_FIELDS = ("ter_as_of", "nav_as_of", "beta_as_of")
CSV_IMPORT_BPS_FIELDS = ("ter_bps", "retrocession_bps", "suitability_max_position_bps")


def normalize_csv_import_formats(row: dict) -> list[str]:
    """H285-12: Schweizer Schreibweisen einer CSV-Zeile vereinheitlichen (in place).

    - Datum ``31.10.2026`` -> ``2026-10-31`` (ISO bleibt gueltig);
    - Basispunkt-Felder: ``0.20%`` bzw. ``0,20 %`` -> 20. Eine Zahl ohne
      Prozentzeichen ist bereits in Basispunkten und muss ganzzahlig sein.
    Liefert deutsche Fehlermeldungen; ein fehlerhafter Wert wird entfernt."""
    errors: list[str] = []
    for field in CSV_IMPORT_DATE_FIELDS:
        value = row.get(field)
        match = _CSV_SWISS_DATE.match(value) if isinstance(value, str) else None
        if match:
            day, month, year = (int(part) for part in match.groups())
            try:
                row[field] = date(year, month, day).isoformat()
            except ValueError:
                errors.append(f"{field}: «{value}» ist kein gültiges Datum (TT.MM.JJJJ oder JJJJ-MM-TT)")
                row.pop(field)
    for field in CSV_IMPORT_BPS_FIELDS:
        value = row.get(field)
        if not isinstance(value, str) or _CSV_INTEGER.match(value):
            continue
        match = _CSV_PERCENT.match(value)
        bps = round(float(match.group(1).replace(",", ".")) * 100, 6) if match else None
        if bps is not None and bps == int(bps):
            row[field] = int(bps)
            continue
        errors.append(
            f"{field}: «{value}» ist nicht lesbar. Erwartet werden ganze Basispunkte (20 = 0.20 %) "
            "oder ein Prozentwert mit Prozentzeichen (0.20%), höchstens zwei Nachkommastellen."
        )
        row.pop(field)
    # H-332: Spalte ``equity_beta`` nur dezimal (1.30, 1,30; 1 = 1.00), derselbe
    # Parser wie das Formular (core.product_beta) -> equity_beta_x100.
    if "equity_beta" in row:
        value = row.pop("equity_beta")
        try:
            row["equity_beta_x100"] = parse_equity_beta(value)
        except EquityBetaFormatError as exc:
            errors.append(f"equity_beta: {equity_beta_error_text(exc.kind, exc.value)}")
    return errors


_VALOR_SHAPE = re.compile(r"^[0-9]{1,12}$")


def normalize_valor(value: Any) -> Optional[str]:
    """Valorennummer: nur Ziffern. Tausendertrenner (Apostroph, Punkt,
    Leerzeichen) werden entfernt, fuehrende Nullen bleiben erhalten."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    compact = re.sub(r"[\s'’.]", "", text)
    if not _VALOR_SHAPE.match(compact):
        raise ValueError(f"valor {value!r} ist keine Valorennummer (nur Ziffern, max. 12)")
    return compact


DISTRIBUTION_POLICIES = ("accumulating", "distributing")
_DISTRIBUTION_ALIASES = {
    "accumulating": "accumulating",
    "thesaurierend": "accumulating",
    "acc": "accumulating",
    "distributing": "distributing",
    "ausschuettend": "distributing",
    "ausschüttend": "distributing",
    "dist": "distributing",
}


def normalize_distribution_policy(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in _DISTRIBUTION_ALIASES:
        raise ValueError(
            f"distribution_policy {value!r} unbekannt (erlaubt: accumulating/thesaurierend, "
            "distributing/ausschuettend)"
        )
    return _DISTRIBUTION_ALIASES[text]


def normalize_as_of_date(value: Any, *, field_name: str) -> Optional[str]:
    """Stichtag als ISO-Datum (YYYY-MM-DD), nicht in der Zukunft."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = date.fromisoformat(text[:10]) if len(text) >= 10 else None
    except ValueError:
        parsed = None
    if parsed is None or (len(text) > 10 and text[10] not in "T "):
        raise ValueError(f"{field_name} {value!r} ist kein Datum (YYYY-MM-DD)")
    if parsed > date.today():
        raise ValueError(f"{field_name} {value!r} liegt in der Zukunft")
    return parsed.isoformat()


_SOURCE_MAX_LEN = 200


def normalize_source(value: Any, *, field_name: str) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > _SOURCE_MAX_LEN:
        raise ValueError(f"{field_name} ist zu lang (max. {_SOURCE_MAX_LEN} Zeichen)")
    return text


def normalize_optional_bool(value: Any, *, field_name: str) -> Optional[bool]:
    """CSV-tauglich: ja/nein, true/false, 1/0. Leer -> None (nicht erfasst)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if not text:
        return None
    if text in ("1", "true", "ja", "yes", "j", "y", "wahr"):
        return True
    if text in ("0", "false", "nein", "no", "n", "falsch"):
        return False
    raise ValueError(f"{field_name} {value!r} ist kein Ja/Nein-Wert")


LISTING_STATUSES = ("listed", "unlisted")
PRICE_SOURCES = ("market", "manual_nav", "provider")
NAV_FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
_NAV_FREQUENCY_ALIASES = {
    "daily": "daily", "taeglich": "daily", "täglich": "daily",
    "weekly": "weekly", "woechentlich": "weekly", "wöchentlich": "weekly",
    "monthly": "monthly", "monatlich": "monthly",
    "quarterly": "quarterly", "quartalsweise": "quarterly", "vierteljaehrlich": "quarterly",
    "vierteljährlich": "quarterly",
}
_INTERNAL_ID_SHAPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")


def normalize_choice(value: Any, *, field_name: str, choices: tuple[str, ...]) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in choices:
        raise ValueError(f"{field_name} {value!r} unbekannt (erlaubt: {', '.join(choices)})")
    return text


def normalize_nav_frequency(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in _NAV_FREQUENCY_ALIASES:
        raise ValueError(
            f"nav_frequency {value!r} unbekannt (erlaubt: taeglich, woechentlich, monatlich, "
            "quartalsweise bzw. daily, weekly, monthly, quarterly)"
        )
    return _NAV_FREQUENCY_ALIASES[text]


def normalize_internal_product_id(value: Any) -> Optional[str]:
    """Interne Produkt-ID des Tenants (z.B. eigener nicht kotierter Fonds):
    1-64 Zeichen, Buchstaben/Ziffern und . _ / -; Gross-/Kleinschreibung
    bleibt erhalten, Eindeutigkeit je Tenant prueft der Router (409)."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _INTERNAL_ID_SHAPE.match(text):
        raise ValueError(
            f"internal_product_id {value!r} ungueltig (1-64 Zeichen: Buchstaben, Ziffern, . _ / -)"
        )
    return text


def master_data_consistency_errors(fields: dict) -> list[str]:
    """Querpruefungen ueber mehrere Felder (Erfassen und gemergter Stand
    beim Bearbeiten)."""
    errors: list[str] = []
    # Owner-Anforderung P1 (eigene Fonds, kotiert oder nicht kotiert): ein
    # kotierter Fonds braucht eine ISIN; ein nicht kotierter Fonds braucht
    # ohne ISIN eine interne, tenant-eindeutige Produkt-ID. Eine angegebene
    # ISIN wird immer validiert (Feldvalidator).
    listing = fields.get("listing_status")
    if listing == "listed" and not fields.get("isin"):
        errors.append("listing_status=listed verlangt eine ISIN")
    if listing == "unlisted" and not fields.get("isin") and not fields.get("internal_product_id"):
        errors.append(
            "listing_status=unlisted ohne ISIN verlangt eine interne Produkt-ID (internal_product_id)"
        )
    if listing == "unlisted" and fields.get("price_source") == "market":
        errors.append("price_source=market ist fuer nicht kotierte Fonds nicht moeglich (manual_nav oder provider)")
    if fields.get("gating_terms") and fields.get("has_gating") is False:
        errors.append("gating_terms nur zusammen mit has_gating=true")
    if fields.get("retrocession_bps") is not None and not fields.get("retrocession_source"):
        errors.append(
            "retrocession_source ist Pflicht, sobald ein Retrozessionssatz erfasst ist "
            "(auch fuer 0 = retrozessionsfrei)"
        )
    if fields.get("hedge_currency") and fields.get("is_hedged") is False:
        errors.append("hedge_currency ist nur bei abgesicherten Anteilsklassen (is_hedged=true) zulaessig")
    if fields.get("ter_as_of") and fields.get("ter_bps") is None:
        errors.append("ter_as_of ohne ter_bps: Stichtag nur zusammen mit einer TER erfassen")
    # H-314 W4-1: ein erfasstes Beta braucht seine Quelle; Quelle/Stichtag nie ohne Beta.
    if fields.get("equity_beta_x100") is not None and not fields.get("beta_source"):
        errors.append("beta_source ist Pflicht, sobald ein Beta (equity_beta_x100) erfasst ist")
    if (fields.get("beta_source") or fields.get("beta_as_of")) and fields.get("equity_beta_x100") is None:
        errors.append("beta_source/beta_as_of nur zusammen mit einem Beta (equity_beta_x100) erfassen")
    return errors


# ── Kennzeichnung im Katalog ──────────────────────────────────────────────────

# Felder, die PO-6 fuer empfehlbare Produkte verlangt. In P1 werden Luecken
# nur gekennzeichnet (keine Sperre der Auswahl; die folgt mit P13).
REQUIRED_MASTER_DATA_FIELDS = (
    "listing_status",
    "isin",
    "domicile",
    "is_hedged",
    "ter_bps",
    "ter_source",
    "ter_as_of",
    "retrocession_bps",
    "is_house_product",
)


def retrocession_status(rate_bps: Any) -> str:
    """'unknown' (NULL) | 'none' (0, ausdruecklich retrozessionsfrei) |
    'present' (> 0)."""
    if rate_bps is None or isinstance(rate_bps, bool):
        return "unknown"
    try:
        rate = int(rate_bps)
    except (TypeError, ValueError):
        return "unknown"
    return "present" if rate > 0 else "none"


def master_data_gaps(product: Any) -> list[str]:
    """Fehlende oder ungueltige Pflicht-Stammdaten (PO-6), stabil sortiert."""
    gaps: list[str] = []
    for field in REQUIRED_MASTER_DATA_FIELDS:
        value = getattr(product, field, None)
        if field == "isin":
            # Nicht kotiert: ISIN keine Pflicht, dafuer die interne ID; eine
            # angegebene, aber ungueltige ISIN bleibt eine Luecke.
            status = isin_status(value)
            if getattr(product, "listing_status", None) == "unlisted":
                if status == "invalid":
                    gaps.append("isin")
                elif status == "missing" and not getattr(product, "internal_product_id", None):
                    gaps.append("internal_product_id")
            elif status != "valid":
                gaps.append("isin")
            continue
        if value is None or (isinstance(value, str) and not value.strip()):
            gaps.append(field)
    return gaps


def declared_hedge_currency(product: Any) -> Optional[str]:
    """Erfasste Absicherungswaehrung aus den Stammdaten, sonst None.

    Anbindungspunkt fuer die Waehrungs-Exposure-Rangfolge
    (``currency_exposure_with_source``, PR #856): dort soll nach dem
    gepflegten Exposure-JSON zuerst dieses Stammdatum gelten und erst danach
    die Namensheuristik. Rueckgabe:
      * ISO-4217-Code, wenn ``is_hedged`` wahr ist (``hedge_currency``, sonst
        die Anteilsklassen-Waehrung ``currency``);
      * None, wenn ``is_hedged`` falsch ist ODER nicht erfasst -- der Aufrufer
        unterscheidet beides ueber ``getattr(product, "is_hedged", None)``.
    """
    flag = getattr(product, "is_hedged", None)
    if flag is None or not bool(flag):
        return None
    code = str(getattr(product, "hedge_currency", None) or getattr(product, "currency", None) or "").strip().upper()
    return code or None


class _ProductMasterDataFields(BaseModel):
    """AUDIT-2026-11 P1 (Entscheid PO-6, Luecke L1): Produkt-Stammdaten.

    Gemeinsam fuer Erfassen, Import und Bearbeiten. Alle Felder optional;
    None = nicht erfasst. Validierung: Abschnitt "AUDIT-2026-11 P1" oben.
    Die Auswahl-/Scoring-Logik liest diese Felder in P1 nicht (P13).
    """

    @model_validator(mode="before")
    @classmethod
    def _equity_beta_decimal(cls, data):
        """H-332: Formular (und CSV) liefern das Beta als Dezimaltext
        ``equity_beta`` (1.30, 1,30; 1 = 1.00) -- derselbe Parser wie der
        CSV-Import (core.product_beta). Die API kann weiter ganzzahlig
        ``equity_beta_x100`` senden, aber nie beides."""
        if not isinstance(data, dict) or "equity_beta" not in data:
            return data
        data = dict(data)
        raw = data.pop("equity_beta")
        if data.get("equity_beta_x100") is not None:
            raise ValueError("equity_beta und equity_beta_x100 nicht gleichzeitig senden")
        try:
            data["equity_beta_x100"] = parse_equity_beta(raw)
        except EquityBetaFormatError as exc:
            raise ValueError(equity_beta_error_text(exc.kind, exc.value)) from None
        return data
    domicile: Optional[str] = Field(
        default=None, description="Fondsdomizil, ISO 3166-1 alpha-2 (z.B. 'IE', 'LU')."
    )
    is_hedged: Optional[bool] = Field(
        default=None, description="Anteilsklasse waehrungsgesichert; None = nicht erfasst."
    )
    hedge_currency: Optional[str] = Field(
        default=None, description="Waehrung der Absicherung (ISO 4217), nur bei is_hedged=true."
    )
    ter_source: Optional[str] = Field(
        default=None, description="Quelle der TER (z.B. Basisinformationsblatt, Factsheet)."
    )
    ter_as_of: Optional[str] = Field(default=None, description="Stichtag der TER (YYYY-MM-DD).")
    retrocession_bps: Optional[int] = Field(
        default=None, ge=0, le=1000,
        description=(
            "Retrozessionssatz in bps p.a. auf dem investierten Volumen. None = UNBEKANNT "
            "(gilt nie als retrozessionsfrei), 0 = ausdruecklich retrozessionsfrei."
        ),
    )
    retrocession_source: Optional[str] = Field(
        default=None, description="Quelle des Retrozessionssatzes (Pflicht, sobald ein Satz erfasst ist)."
    )
    is_house_product: Optional[bool] = Field(
        default=None, description="Haus-/Eigenprodukt der Verwaltung; None = nicht erfasst."
    )
    distribution_policy: Optional[Literal["accumulating", "distributing"]] = Field(
        default=None, description="Ausschuettungsart: thesaurierend (accumulating) oder ausschuettend."
    )
    valor: Optional[str] = Field(default=None, description="Valorennummer (optional, nur Ziffern).")
    minimum_investment_minor_units: Optional[int] = Field(
        default=None, ge=0, le=PERSISTABLE_INT_MAX,
        description="Mindestanlage in Minor Units der Anteilsklassen-Waehrung (optional).",
    )
    # Owner-Anforderung P1: eigene Fonds (kotiert/nicht kotiert), Bewertung
    # und Liquiditaetsrhythmus. Grundlage fuer Universe-Modus "nur eigene"
    # (P3/P4) sowie Liquiditaets-/Illiquiditaetslimits und Kostentransparenz.
    listing_status: Optional[Literal["listed", "unlisted"]] = Field(
        default=None,
        description="Kotiert (listed, ISIN Pflicht) oder nicht kotiert (unlisted, ohne ISIN interne ID Pflicht).",
    )
    internal_product_id: Optional[str] = Field(
        default=None, description="Interne, tenant-eindeutige Produkt-ID (Pflicht bei unlisted ohne ISIN)."
    )
    price_source: Optional[Literal["market", "manual_nav", "provider"]] = Field(
        default=None, description="Bewertungsquelle: Boersenkurs, manuell gepflegter NAV oder Anbieter-NAV."
    )
    nav_frequency: Optional[Literal["daily", "weekly", "monthly", "quarterly"]] = Field(
        default=None, description="NAV-Rhythmus (taeglich/woechentlich/monatlich/quartalsweise)."
    )
    nav_as_of: Optional[str] = Field(default=None, description="Stichtag des zuletzt gepflegten NAV (YYYY-MM-DD).")
    redemption_period_days: Optional[int] = Field(
        default=None, ge=0, le=3650, description="Ruecknahmefrist in Kalendertagen (Auszahlung nach Ruecknahme)."
    )
    notice_period_days: Optional[int] = Field(
        default=None, ge=0, le=3650, description="Kuendigungsfrist in Kalendertagen."
    )
    has_gating: Optional[bool] = Field(default=None, description="Gating/Ruecknahmebeschraenkung moeglich.")
    gating_terms: Optional[str] = Field(default=None, description="Gating-Bedingungen (Freitext, optional).")
    # H-314 W4-1: erfasstes Aktien-Beta fuer den Titelstress (None = nicht erfasst).
    equity_beta_x100: Optional[int] = Field(
        default=None, ge=0, le=EQUITY_BETA_MAX_X100,
        description="Aktien-Beta x100 (z.B. 115 = 1.15); None = nicht erfasst (Sektor-/Fondsregel).",
    )
    beta_source: Optional[str] = Field(default=None, description="Quelle des Betas (Pflicht mit Beta).")
    beta_as_of: Optional[str] = Field(default=None, description="Stichtag des Betas (YYYY-MM-DD).")

    @field_validator("domicile", mode="before")
    @classmethod
    def _validate_domicile(cls, v):
        return normalize_country_code(v, field_name="domicile", valid_codes=ISO_3166_ALPHA2_CODES)

    @field_validator("hedge_currency", mode="before")
    @classmethod
    def _validate_hedge_currency(cls, v):
        return normalize_currency_code(v, field_name="hedge_currency")

    @field_validator("listing_status", "price_source", mode="before")
    @classmethod
    def _validate_owner_choices(cls, v, info):
        choices = LISTING_STATUSES if info.field_name == "listing_status" else PRICE_SOURCES
        return normalize_choice(v, field_name=info.field_name, choices=choices)

    @field_validator("nav_frequency", mode="before")
    @classmethod
    def _validate_nav_frequency(cls, v):
        return normalize_nav_frequency(v)

    @field_validator("internal_product_id", mode="before")
    @classmethod
    def _validate_internal_product_id(cls, v):
        return normalize_internal_product_id(v)

    @field_validator("nav_as_of", mode="before")
    @classmethod
    def _validate_nav_as_of(cls, v):
        return normalize_as_of_date(v, field_name="nav_as_of")

    @field_validator("gating_terms", mode="before")
    @classmethod
    def _validate_gating_terms(cls, v):
        return normalize_source(v, field_name="gating_terms")

    @field_validator("is_hedged", "is_house_product", "has_gating", mode="before")
    @classmethod
    def _validate_optional_flags(cls, v, info):
        return normalize_optional_bool(v, field_name=info.field_name)

    @field_validator("ter_as_of", mode="before")
    @classmethod
    def _validate_ter_as_of(cls, v):
        return normalize_as_of_date(v, field_name="ter_as_of")

    @field_validator("beta_as_of", mode="before")
    @classmethod
    def _validate_beta_as_of(cls, v):
        return normalize_as_of_date(v, field_name="beta_as_of")

    @field_validator("ter_source", "retrocession_source", "beta_source", mode="before")
    @classmethod
    def _validate_sources(cls, v, info):
        return normalize_source(v, field_name=info.field_name)

    @field_validator("distribution_policy", mode="before")
    @classmethod
    def _validate_distribution_policy(cls, v):
        return normalize_distribution_policy(v)

    @field_validator("valor", mode="before")
    @classmethod
    def _validate_valor(cls, v):
        return normalize_valor(v)


class ProductCreate(_ProductMasterDataFields):
    isin: Optional[str] = None
    symbol: Optional[str] = None
    product_name: str
    provider: Optional[str] = None
    product_type: str
    asset_class: Literal["Aktien", "Obligationen", "Immobilien", "Alternative", "Liquidität"]
    sub_asset_class: Optional[str] = None
    currency: str = "CHF"
    # 2026-07-25 (Generalaudit): kein Bounds-Check -- ter_bps fliesst in den
    # FIDLEG-Kostenausweis JEDES Kunden ein, der das Produkt haelt. Ein
    # Tippfehler (negativ/zusaetzliche Nullen) korrumpiert den Kostenausweis
    # systemweit (analog zum bereits gefixten return_bps-Fund). Bounds
    # grosszuegig (0-10%), um legitime teure Alternative-Produkte nicht
    # zu blockieren.
    ter_bps: Optional[int] = Field(default=None, ge=0, le=1000)
    sfdr_class: Optional[Literal["6", "8", "9"]] = None
    esg_rating: Optional[str] = None
    # Sprint U-P10: Diversifikations-Tiefe (alle optional, Default via Proxy)
    country_exposure_json: Optional[str] = None
    sector_exposure_json: Optional[str] = None
    currency_exposure_json: Optional[str] = None
    # 2026-09-05 (PROD-DOMAIN-001): siehe models/review.py::Product Kommentare
    # fuer die Domaenen (50 = 5.0 Jahre Duration; 0-1000 = 0.0-100.0 ESG-Score).
    # Obergrenze bei Duration grosszuegig (100 Jahre) -- selbst Ultra-Long-
    # Bonds/Perpetuals liegen deutlich darunter, blockiert aber Tippfehler
    # (z.B. zusaetzliche Nullen) analog zum ter_bps-Fund.
    duration_years_x10: Optional[int] = Field(default=None, ge=0, le=1000)
    credit_rating: Optional[str] = None
    esg_score_x10: Optional[int] = Field(default=None, ge=0, le=1000)
    liquidity_tier: Optional[str] = None
    # ESG-PREMIUM-CRITERIA-001: 'PAB'/'CTB' (net_zero-Kriterium) und
    # Themen-Tags (Liste von Keys; gespeichert als JSON-Liste).
    climate_benchmark: Optional[str] = None
    theme_tags: Optional[str] = None
    # CERT-PRODUCT-ELIGIBILITY-001 (2026-10-09): ein Custom-Produkt ohne
    # jede Risikoband-Einstufung wird von generate_recommendation_run()
    # fail-closed als `indeterminate` behandelt und nie ausgewaehlt (siehe
    # services/product_eligibility.py, author_tenant_product_rule()) --
    # das Fondsuniversum-Erfassung-Formular muss also ab sofort eine echte
    # fachliche Einstufung einholen, bevor das Produkt in Generate landen
    # kann. KEIN Default auf "passt fuer alle" -- genau das war die
    # urspruengliche Luecke, die dieses Zertifizierungspaket schliesst.
    suitability_profile_from: int = Field(ge=1, le=10)
    suitability_profile_to: int = Field(ge=1, le=10)
    suitability_service_modes: list[Literal[
        "investment_advice", "portfolio_management", "financial_planning", "reporting_only",
    ]] = Field(default_factory=lambda: ["investment_advice", "portfolio_management"])
    suitability_prohibited: bool = False
    suitability_requires_appropriateness: bool = False
    suitability_requires_override: bool = False
    suitability_max_position_bps: Optional[int] = Field(default=None, ge=0, le=10000)

    @field_validator("country_exposure_json", "sector_exposure_json", "currency_exposure_json")
    @classmethod
    def _validate_exposure_fields(cls, v, info):
        return _validate_exposure_json_field(v, info.field_name)

    @field_validator("liquidity_tier")
    @classmethod
    def _validate_liquidity_tier_field(cls, v):
        return _validate_liquidity_tier(v)

    @field_validator("credit_rating")
    @classmethod
    def _validate_credit_rating_field(cls, v):
        return _validate_credit_rating(v)

    @field_validator("climate_benchmark", mode="before")
    @classmethod
    def _validate_climate_benchmark_field(cls, v):
        return _normalize_climate_benchmark(v)

    @field_validator("theme_tags", mode="before")
    @classmethod
    def _validate_theme_tags_field(cls, v):
        return _normalize_theme_tags(v)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency_field(cls, v):
        return normalize_iso_currency(v, field_name="currency")

    @field_validator("isin", mode="before")
    @classmethod
    def _validate_isin_field(cls, v):
        """AUDIT-2026-11 P1 (PO-6, 04/M5): ISIN mit Pruefziffer (ISO 6166,
        Luhn). Leer = keine ISIN (nicht kotierter Fonds, Altbestand: kein
        Zwang, aber Kennzeichnung ``isin_status``). Ungueltig -> 422."""
        return normalize_isin(v)

    @model_validator(mode="after")
    def _validate_master_data_consistency(self):
        errors = master_data_consistency_errors(self.model_dump())
        if errors:
            raise ValueError("; ".join(errors))
        return self

    @model_validator(mode="after")
    def _validate_suitability_band(self):
        if self.suitability_profile_to < self.suitability_profile_from:
            raise ValueError(
                "suitability_profile_to darf nicht kleiner als "
                "suitability_profile_from sein."
            )
        if not self.suitability_prohibited and not self.suitability_service_modes:
            raise ValueError(
                "suitability_service_modes darf nur leer sein, wenn "
                "suitability_prohibited=true gesetzt ist."
            )
        return self


class ProductUpdate(_ProductMasterDataFields):
    """Sprint U-P10: Berater editiert Produkt-Metadaten (Admin-RBAC).
    Alle Felder optional — nur gesetzte werden geupdated."""
    # AUDIT-FIX Fondsuniversum R6/F6 (2026-11): isin/symbol/product_type
    # sind NICHT editierbar. Bisher kannte das Schema sie nicht, Pydantic
    # verwarf sie still und der Endpoint antwortete 200 mit den alten Werten.
    # Jetzt explizit angenommen: derselbe Wert ist erlaubt (das Formular
    # sendet ihn immer mit), ein abweichender Wert wird im Router mit 422
    # abgelehnt (routers/review.py::update_product).
    isin: Optional[str] = None
    symbol: Optional[str] = None
    product_type: Optional[str] = None
    product_name: Optional[str] = None
    provider: Optional[str] = None
    asset_class: Optional[Literal["Aktien", "Obligationen", "Immobilien", "Alternative", "Liquidität"]] = None
    sub_asset_class: Optional[str] = None
    currency: Optional[str] = None
    # 2026-07-25 (Generalaudit): siehe ProductCreate.
    ter_bps: Optional[int] = Field(default=None, ge=0, le=1000)
    sfdr_class: Optional[Literal["6", "8", "9"]] = None
    esg_rating: Optional[str] = None
    country_exposure_json: Optional[str] = None
    sector_exposure_json: Optional[str] = None
    currency_exposure_json: Optional[str] = None
    # 2026-09-05 (PROD-DOMAIN-001): siehe ProductCreate.
    duration_years_x10: Optional[int] = Field(default=None, ge=0, le=1000)
    credit_rating: Optional[str] = None
    esg_score_x10: Optional[int] = Field(default=None, ge=0, le=1000)
    liquidity_tier: Optional[str] = None
    # ESG-PREMIUM-CRITERIA-001: siehe ProductCreate. theme_tags=[] leert die
    # Tags explizit (exclude_none im Router laesst None unveraendert).
    climate_benchmark: Optional[str] = None
    theme_tags: Optional[str] = None
    # 2026-09-05 (PROD-DOMAIN-001): war Optional[int] ohne jede Schranke --
    # is_active ist auf Product ein 0/1-Flag (models/review.py Column,
    # nullable=False, default=1), kein beliebiger Integer.
    is_active: Optional[int] = Field(default=None, ge=0, le=1)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency_field(cls, v):
        return normalize_iso_currency(v, field_name="currency")

    @field_validator("country_exposure_json", "sector_exposure_json", "currency_exposure_json")
    @classmethod
    def _validate_exposure_fields(cls, v, info):
        return _validate_exposure_json_field(v, info.field_name)

    @field_validator("liquidity_tier")
    @classmethod
    def _validate_liquidity_tier_field(cls, v):
        return _validate_liquidity_tier(v)

    @field_validator("credit_rating")
    @classmethod
    def _validate_credit_rating_field(cls, v):
        return _validate_credit_rating(v)

    @field_validator("climate_benchmark", mode="before")
    @classmethod
    def _validate_climate_benchmark_field(cls, v):
        return _normalize_climate_benchmark(v)

    @field_validator("theme_tags", mode="before")
    @classmethod
    def _validate_theme_tags_field(cls, v):
        return _normalize_theme_tags(v)


class ProductResponse(BaseResponse):
    id: str
    isin: Optional[str]
    symbol: Optional[str]
    lookup_mode_override: Optional[str] = None
    lookup_symbol_override: Optional[str] = None
    figi: Optional[str] = None
    composite_figi: Optional[str] = None
    share_class_figi: Optional[str] = None
    exchange_code: Optional[str] = None
    market_sector: Optional[str] = None
    security_type: Optional[str] = None
    security_type2: Optional[str] = None
    mapping_provider: Optional[str] = None
    mapping_resolved_at: Optional[str] = None
    reference_data_provider: Optional[str] = None
    reference_data_refreshed_at: Optional[str] = None
    product_name: str
    provider: Optional[str]
    product_type: str
    asset_class: str
    sub_asset_class: Optional[str]
    currency: str
    ter_bps: Optional[int]
    sfdr_class: Optional[str]
    esg_rating: Optional[str]
    # Sprint U-P10: Diversifikations-Tiefe
    country_exposure_json: Optional[str] = None
    sector_exposure_json: Optional[str] = None
    currency_exposure_json: Optional[str] = None
    duration_years_x10: Optional[int] = None
    credit_rating: Optional[str] = None
    esg_score_x10: Optional[int] = None
    liquidity_tier: Optional[str] = None
    climate_benchmark: Optional[str] = None
    theme_tags: Optional[list[str]] = None
    # AUDIT-2026-11 P1 (PO-6, L1): Produkt-Stammdaten, None = nicht erfasst.
    domicile: Optional[str] = None
    is_hedged: Optional[bool] = None
    hedge_currency: Optional[str] = None
    ter_source: Optional[str] = None
    ter_as_of: Optional[str] = None
    retrocession_bps: Optional[int] = None
    retrocession_source: Optional[str] = None
    is_house_product: Optional[bool] = None
    distribution_policy: Optional[str] = None
    valor: Optional[str] = None
    minimum_investment_minor_units: Optional[int] = None
    listing_status: Optional[str] = None
    internal_product_id: Optional[str] = None
    price_source: Optional[str] = None
    nav_frequency: Optional[str] = None
    nav_as_of: Optional[str] = None
    redemption_period_days: Optional[int] = None
    notice_period_days: Optional[int] = None
    has_gating: Optional[bool] = None
    gating_terms: Optional[str] = None
    # H-314 W4-1: Aktien-Beta (None = nicht erfasst).
    equity_beta_x100: Optional[int] = None
    beta_source: Optional[str] = None
    beta_as_of: Optional[str] = None
    is_active: int
    # 2026-08-05 (Fondsuniversum): NULL = globaler/geteilter Katalog,
    # gesetzt = privater Fonds dieses Tenants (server-derived, siehe
    # models/review.py::Product.tenant_id).
    tenant_id: Optional[str] = None
    created_at: str
    updated_at: str

    # ESG-SEED-PROVENANCE-001: abgeleiteter Provenienz-Status der ESG-Angaben
    # (seed_unverified / maintained_no_source / not_maintained), ohne
    # Schemaaenderung aus bestehenden Feldern, siehe services/esg_data_provenance.py.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def esg_data_status(self) -> str:
        from services.esg_data_provenance import product_esg_data_status

        return product_esg_data_status(self)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def esg_data_seed_fields(self) -> list[str]:
        from services.esg_data_provenance import seed_unverified_esg_fields

        return list(seed_unverified_esg_fields(self))

    # AUDIT-2026-11 P1: Kennzeichnung statt Zwang fuer den Altbestand.
    @computed_field  # type: ignore[prop-decorator]
    @property
    def isin_status(self) -> Literal["valid", "invalid", "missing"]:
        """'missing' (keine ISIN), 'invalid' (Altbestand mit formal
        ungueltiger ISIN/Pruefziffer) oder 'valid'."""
        return isin_status(self.isin)  # type: ignore[return-value]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def retrocession_status(self) -> Literal["unknown", "none", "present"]:
        """'unknown' = kein Satz erfasst (gilt NIE als retrozessionsfrei),
        'none' = ausdruecklich 0 bps, 'present' = Satz > 0."""
        return retrocession_status(self.retrocession_bps)  # type: ignore[return-value]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def master_data_gaps(self) -> list[str]:
        """Fehlende/ungueltige Pflicht-Stammdaten nach PO-6 (nur Anzeige,
        in P1 keine Sperre)."""
        return master_data_gaps(self)

    @field_validator("theme_tags", mode="before")
    @classmethod
    def _parse_theme_tags(cls, v):
        """DB speichert eine JSON-Liste; die API liefert eine echte Liste.
        Kaputte Legacy-Werte werden nicht erfunden, sondern als None
        ausgegeben (die Engine klassifiziert sie ebenfalls nicht)."""
        if v is None or isinstance(v, list):
            return v
        try:
            parsed = json.loads(str(v))
        except (TypeError, ValueError):
            return None
        return [str(item) for item in parsed] if isinstance(parsed, list) else None


class ProductBulkImportRequest(BaseModel):
    """Fondsuniversum Bulk-API-Import (2026-08-05): programmatische
    Schnittstelle fuer externe Asset-Manager-Systeme -- Feldmenge ist
    identisch zu ProductCreate (auch hier gibt es bewusst kein
    tenant_id-Feld, siehe ProductCreate/create_product)."""
    products: list[ProductCreate]

    @model_validator(mode="after")
    def validate_batch_size(self):
        if not self.products:
            raise ValueError("products darf nicht leer sein")
        if len(self.products) > 1000:
            raise ValueError("Maximal 1000 Fonds pro Import-Aufruf")
        return self


class ProductImportResultItem(BaseModel):
    row: int
    status: Literal["created", "updated", "failed"]
    product_id: Optional[str] = None
    product_name: Optional[str] = None
    error: Optional[str] = None
    # AUDIT-FIX Fondsuniversum R7/F3 (2026-11): Hinweis, wenn ein Re-Import
    # die Eignung geaendert hat (neuer Regel-Entwurf, Freigabe ausstehend).
    eligibility_note: Optional[str] = None


class ProductImportResponse(BaseModel):
    processed: int
    created: int
    updated: int
    failed: int
    items: list[ProductImportResultItem] = Field(default_factory=list)
    # H285-09/12: Probelauf (nichts gespeichert) bzw. "alles oder nichts".
    # ``written`` sagt, ob dieser Aufruf Produkte gespeichert hat; bei
    # ``false`` sind created/updated die Zahlen, die ein Import ergaebe.
    dry_run: bool = False
    all_or_nothing: bool = False
    written: bool = True


# AUDIT-FIX Fondsuniversum R5/F5 (2026-11): offiziell zugewiesene Codes nach
# ISO 3166-1 alpha-2 (249). Die Positivliste vergleicht die Jurisdiktion
# exakt mit der des Mandats; ein Freitext wie "ch " matchte nie "CH" und
# schaltete still den vollen Katalog frei. N-855-1: die Zeilen werden per
# " ".join verbunden; ohne Trenner verkettete Python die Literale zu
# Kunstcodes wie "BEBF", und BE/HU/ID/SI/ME/VN u.a. fehlten.
ISO_3166_ALPHA2_CODES: frozenset[str] = frozenset(" ".join((
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE",
    "BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD",
    "CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM",
    "DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF",
    "GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU",
    "ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN",
    "KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME",
    "MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA",
    "NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM",
    "PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI",
    "SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK",
    "TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI",
    "VN VU WF WS YE YT ZA ZM ZW",
)).split())


def _normalize_universe_jurisdiction(value):
    """trim + Grossschreibung + ISO-3166-1-alpha-2-Pruefung (422 sonst)."""
    if not isinstance(value, str):
        raise ValueError("jurisdiction muss ein Laendercode (ISO 3166-1 alpha-2) sein")
    normalized = value.strip().upper()
    if normalized not in ISO_3166_ALPHA2_CODES:
        raise ValueError(
            f"jurisdiction {value!r} ist kein gueltiger Laendercode (ISO 3166-1 alpha-2, z.B. 'CH')"
        )
    return normalized


class ProductUniverseEntryCreate(BaseModel):
    jurisdiction: str
    product_id: str
    # Kontrollrunde 2026-09-23: analog zum ter_bps-Fund (siehe oben) --
    # override_ter_bps fliesst ebenso in den FIDLEG-Kostenausweis
    # (services/cost_disclosure.py). Ohne Bounds wurde ein negativer Wert
    # von _optional_non_negative_int() auf 0 geklemmt statt als "unbekannt"
    # behandelt -- ein Produkt erschien dann faelschlich als vollstaendig
    # bekannt UND kostenlos, ohne Warnung.
    override_ter_bps: Optional[int] = Field(default=None, ge=0, le=1000)

    @field_validator("jurisdiction", mode="before")
    @classmethod
    def _validate_jurisdiction(cls, v):
        return _normalize_universe_jurisdiction(v)


class ProductUniverseEntryUpdate(BaseModel):
    override_ter_bps: Optional[int] = Field(default=None, ge=0, le=1000)


class ProductUniverseEntryResponse(BaseResponse):
    id: str
    tenant_id: str
    jurisdiction: str
    product_id: str
    override_ter_bps: Optional[int]
    created_by: str
    created_at: str
    updated_at: str


class ProductIdMappingPreviewRequest(BaseModel):
    product_id: Optional[str] = None
    isin: Optional[str] = None
    symbol: Optional[str] = None
    exchange_code: Optional[str] = None
    mic_code: Optional[str] = None
    currency: Optional[str] = None

    @model_validator(mode="after")
    def validate_basis(self):
        if not self.product_id and not self.isin and not self.symbol:
            raise ValueError("product_id oder ISIN/Symbol ist Pflicht")
        if self.exchange_code and self.mic_code:
            raise ValueError("exchange_code und mic_code koennen nicht gleichzeitig gesetzt werden")
        return self


class ProductMarketOverrideRequest(BaseModel):
    lookup_mode_override: Optional[Literal["direct", "proxy", "synthetic_par"]] = None
    lookup_symbol_override: Optional[str] = None


class ProductMarketOverrideResponse(BaseModel):
    id: str
    product_name: str
    lookup_mode_override: Optional[str] = None
    lookup_symbol_override: Optional[str] = None
    resolved_market_profile: dict[str, Any]


class ProductIdMappingCandidate(BaseModel):
    figi: Optional[str] = None
    ticker: Optional[str] = None
    name: Optional[str] = None
    exch_code: Optional[str] = None
    # OF-1 / Audit O5: interner Boersencode aus der expliziten Tabelle
    # (Basis der Provider-Symbolik) und Zuordnungsstatus
    # mapped | unknown | missing. "unknown" wird nie uebernommen.
    exchange_code: Optional[str] = None
    exchange_code_status: Optional[str] = None
    composite_figi: Optional[str] = None
    share_class_figi: Optional[str] = None
    security_type: Optional[str] = None
    security_type2: Optional[str] = None
    market_sector: Optional[str] = None
    security_description: Optional[str] = None


class ProductIdMappingPreviewResponse(BaseModel):
    source: str
    api_key_used: bool
    request_job: dict
    resolved_from: dict
    warning: Optional[str] = None
    error: Optional[str] = None
    candidates: list[ProductIdMappingCandidate] = Field(default_factory=list)


class ProductIdMappingApplyRequest(BaseModel):
    product_id: str
    isin: Optional[str] = None
    symbol: Optional[str] = None
    exchange_code: Optional[str] = None
    mic_code: Optional[str] = None
    currency: Optional[str] = None
    candidate_index: int = 0
    preferred_figi: Optional[str] = None
    overwrite_symbol: bool = False

    @model_validator(mode="after")
    def validate_basis(self):
        if self.candidate_index < 0:
            raise ValueError("candidate_index darf nicht negativ sein")
        if self.exchange_code and self.mic_code:
            raise ValueError("exchange_code und mic_code koennen nicht gleichzeitig gesetzt werden")
        return self


class ProductIdMappingApplyResponse(BaseModel):
    product: ProductResponse
    applied: ProductIdMappingCandidate
    preview_warning: Optional[str] = None


class ProductIdMappingBatchApplyRequest(BaseModel):
    limit: int = 20
    overwrite_symbol: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def validate_limit(self):
        if self.limit <= 0 or self.limit > 100:
            raise ValueError("limit muss zwischen 1 und 100 liegen")
        return self


class ProductIdMappingBatchItem(BaseModel):
    product_id: str
    product_name: str
    isin: Optional[str] = None
    status: str
    detail: Optional[str] = None
    applied_candidate: Optional[ProductIdMappingCandidate] = None
    # OF-1 / Audit OF-a: bei status="ambiguous" die Listings zur Auswahl
    # (Uebernahme dann ueber /products/openfigi/apply mit preferred_figi).
    candidates: list[ProductIdMappingCandidate] = Field(default_factory=list)


class ProductIdMappingBatchApplyResponse(BaseModel):
    processed: int
    applied: int
    skipped: int
    failed: int
    dry_run: bool
    items: list[ProductIdMappingBatchItem] = Field(default_factory=list)


class ProductReferencePreviewRequest(BaseModel):
    product_id: Optional[str] = None
    isin: Optional[str] = None
    symbol: Optional[str] = None
    product_name: Optional[str] = None
    exchange_code: Optional[str] = None
    currency: Optional[str] = None

    @model_validator(mode="after")
    def validate_basis(self):
        if not self.product_id and not self.isin and not self.symbol and not self.product_name:
            raise ValueError("product_id oder ISIN/Symbol/Produktname ist Pflicht")
        return self


class ProductReferenceCandidate(BaseModel):
    symbol: Optional[str] = None
    exchange_code: Optional[str] = None
    name: Optional[str] = None
    instrument_type: Optional[str] = None
    country: Optional[str] = None
    currency: Optional[str] = None
    isin: Optional[str] = None
    match_score: int = 0


class ProductReferencePreviewResponse(BaseModel):
    source: str
    api_key_used: bool
    query_used: dict
    resolved_from: dict
    warning: Optional[str] = None
    candidates: list[ProductReferenceCandidate] = Field(default_factory=list)


class ProductReferenceApplyRequest(BaseModel):
    product_id: str
    isin: Optional[str] = None
    symbol: Optional[str] = None
    product_name: Optional[str] = None
    exchange_code: Optional[str] = None
    currency: Optional[str] = None
    candidate_index: int = 0
    overwrite_symbol: bool = False
    overwrite_name: bool = False
    overwrite_currency: bool = False

    @model_validator(mode="after")
    def validate_candidate_index(self):
        if self.candidate_index < 0:
            raise ValueError("candidate_index darf nicht negativ sein")
        return self


class ProductReferenceApplyResponse(BaseModel):
    product: ProductResponse
    applied: ProductReferenceCandidate
    preview_warning: Optional[str] = None


class ProductReferenceBatchApplyRequest(BaseModel):
    limit: int = 20
    overwrite_symbol: bool = False
    overwrite_name: bool = False
    overwrite_currency: bool = False
    dry_run: bool = False

    @model_validator(mode="after")
    def validate_limit(self):
        if self.limit <= 0 or self.limit > 100:
            raise ValueError("limit muss zwischen 1 und 100 liegen")
        return self


class ProductReferenceBatchItem(BaseModel):
    product_id: str
    product_name: str
    isin: Optional[str] = None
    symbol: Optional[str] = None
    status: str
    detail: Optional[str] = None
    applied_candidate: Optional[ProductReferenceCandidate] = None


class ProductReferenceBatchApplyResponse(BaseModel):
    processed: int
    applied: int
    skipped: int
    failed: int
    dry_run: bool
    items: list[ProductReferenceBatchItem] = Field(default_factory=list)


class RecommendationRunCreate(BaseModel):
    run_type: Literal["Initial", "Review", "WhatIf", "Optimizer"]
    assessment_id: Optional[str] = None
    target_allocation_id: Optional[str] = None
    policy_id: str
    capital_market_assumptions_id: Optional[str] = None
    objective_summary: Optional[str] = None
    weighting_regime: Optional[Literal["Equal-Weight", "Ranked-Weight", "Custom"]] = None
    fee_assumptions_json: Optional[str] = None
    other_assets_included: bool = False


class RecommendationRunResponse(BaseResponse):
    id: str
    mandate_id: str
    client_id: str
    run_type: str
    assessment_id: Optional[str]
    target_allocation_id: Optional[str]
    policy_id: str
    result_status: str
    weighting_regime: Optional[str]
    other_assets_included: int
    objective_summary: Optional[str]
    created_by: str
    created_at: str
    updated_at: str


_FINALIZE_WARNING_CODE_RE = re.compile(r"\[([A-Z][A-Z0-9_]+)\]")


def finalize_warning_codes(warnings: list[str]) -> list[str]:
    """N-856-7: strukturierte Codes aus den ``[CODE]``-Suffixen der
    Finalize-Warnungen, dedupliziert in Reihenfolge des Auftretens."""
    codes: list[str] = []
    for text in warnings or []:
        for code in _FINALIZE_WARNING_CODE_RE.findall(str(text)):
            if code not in codes:
                codes.append(code)
    return codes


class RecommendationFinalizeResponse(RecommendationRunResponse):
    """N-856-7 (Pruefrunde #856): Finalize-Antwort = Lauf + Warnungen.

    ``warnings`` ist identisch zum Audit-Log-Eintrag ("Final; Warnungen:
    ..."), ``warning_codes`` die daraus gelesenen Codes (z. B.
    SAA_BUCKET_DEVIATION, POSITION_LIMIT_EXCEEDED)."""
    warnings: list[str] = Field(default_factory=list)
    warning_codes: list[str] = Field(default_factory=list)
    # CCX-P1: der bei der Finalisierung versiegelte Beratungsentscheid.
    advisory_envelope_id: Optional[str] = None
    advisory_envelope_hash: Optional[str] = None


class AdvisoryEnvelopeBindingResponse(BaseModel):
    """CCX-P1: eine Kind-Bindung des versiegelten Beratungsentscheids."""
    binding_kind: str
    ordinal: int
    object_type: str
    object_id: str
    object_version: Optional[int] = None
    child_hash: str


class AdvisoryEnvelopeResponse(BaseModel):
    """CCX-P1: aktueller, integritaetsgepruefter Beratungsentscheid
    (``ares/advisory-envelope/2``; V1 nur historisch). Rohwerte und Hashes,
    keine Darstellung."""
    envelope_id: str
    schema_version: str
    # C-COMP-02 (6.1): versiegelter Satz-Hash der Produktevidenz (V2).
    product_evidence_set_hash: Optional[str] = None
    status: str
    mandate_id: str
    envelope_hash: str
    predecessor_id: Optional[str] = None
    predecessor_envelope_hash: Optional[str] = None
    effective_input_manifest_hash: str
    rounding_policy_version: str
    locale: str
    base_currency: str
    sealed_at: str
    sealed_by: str
    optimistic_version: int
    # CCX-P2: ausgeliefert wird nur ein FRESH-Entscheid.
    freshness_status: str
    stale_at: Optional[str] = None
    stale_reason_code: Optional[str] = None
    bindings: list[AdvisoryEnvelopeBindingResponse]


class AdvisoryEnvelopeFreshnessCause(BaseModel):
    """KN-B / E2E2-05: Ursache einer Invalidierung (z. B. "Ziele geändert")."""
    kind: str
    text: str
    currencies: list[str] = Field(default_factory=list)


class AdvisoryEnvelopeFreshnessResponse(BaseModel):
    """CCX-P2: Serverstatus der Frische des aktuellen versiegelten Entscheids
    (Anzeige; keine Neuberechnung im Client)."""
    envelope_id: str
    envelope_hash: str
    freshness_status: str
    stale_at: Optional[str] = None
    stale_reason_code: Optional[str] = None
    optimistic_version: int
    invalidation_count: int
    last_invalidation_sequence: Optional[int] = None
    # KN-B / E2E2-05: Ursachen der Veraltung je Abhaengigkeitsart.
    causes: list[AdvisoryEnvelopeFreshnessCause] = Field(default_factory=list)


class RecommendationPositionCreate(BaseModel):
    product_id: str
    # REC-002 (Codex-Audit 2026-08-25): _validate_recommendation_for_
    # finalization() prueft nur die SUMME aller Positionsgewichte
    # (9900-10100 bps) -- eine einzelne negative oder absurd grosse
    # Position blieb unbemerkt, solange andere Positionen sie rechnerisch
    # kompensierten. Bounds hier am API-Rand (0-10000bps = 0-100% einer
    # Einzelposition) schliessen die Luecke unabhaengig vom Summen-Check.
    target_weight_bps: int = Field(ge=0, le=10000)
    target_amount_rappen: Optional[int] = Field(default=None, ge=0, le=PERSISTABLE_INT_MAX)
    rationale: Optional[str] = None


class RecommendationPositionResponse(BaseResponse):
    id: str
    run_id: str
    product_id: str
    target_weight_bps: int
    target_amount_rappen: Optional[int]
    reference_price_rappen: Optional[int] = None
    reference_price_date: Optional[str] = None
    reference_price_source: Optional[str] = None
    reference_lookup_mode: Optional[str] = None
    reference_price_fetched_at: Optional[str] = None
    rationale: Optional[str]
    # ESG-P0-3: Hinweise beim manuellen Hinzufuegen (z.B.
    # PREFERENCE_SNAPSHOT_LEGACY); Listenaufrufe liefern [].
    warnings: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class RecommendationHoldingUpsert(BaseModel):
    depot_bank: Optional[str] = None
    custody_account_number: Optional[str] = None
    as_of_date: Optional[str] = None
    units_milli: Optional[int] = Field(default=None, le=PERSISTABLE_INT_MAX)
    market_value_rappen: Optional[int] = Field(default=None, le=PERSISTABLE_INT_MAX)
    avg_cost_price_rappen: Optional[int] = Field(default=None, le=PERSISTABLE_INT_MAX)
    source: Literal["manual", "custody_import"] = "manual"
    notes: Optional[str] = None

    @model_validator(mode="after")
    def validate_basis(self):
        has_units = self.units_milli is not None and int(self.units_milli) > 0
        has_value = self.market_value_rappen is not None and int(self.market_value_rappen) > 0
        if not has_units and not has_value:
            raise ValueError("Holding benoetigt units_milli oder market_value_rappen")
        if self.units_milli is not None and int(self.units_milli) < 0:
            raise ValueError("units_milli darf nicht negativ sein")
        if self.market_value_rappen is not None and int(self.market_value_rappen) < 0:
            raise ValueError("market_value_rappen darf nicht negativ sein")
        if self.avg_cost_price_rappen is not None and int(self.avg_cost_price_rappen) < 0:
            raise ValueError("avg_cost_price_rappen darf nicht negativ sein")
        return self


class RecommendationHoldingResponse(BaseResponse):
    id: str
    run_id: str
    recommendation_position_id: str
    product_id: str
    depot_bank: Optional[str]
    custody_account_number: Optional[str]
    as_of_date: Optional[str]
    units_milli: Optional[int]
    market_value_rappen: Optional[int]
    avg_cost_price_rappen: Optional[int]
    source: str
    notes: Optional[str]
    created_at: str
    updated_at: str


class RecommendationGenerateRequest(BaseModel):
    run_type: Literal["Initial", "Review", "WhatIf", "Optimizer"] = "Optimizer"
    target_allocation_id: Optional[str] = None
    depot_bank: Optional[str] = None
    preferences: Optional[AllocationPreferencesPayload] = None


class RecommendationPositionDetailResponse(BaseModel):
    id: str
    run_id: str
    product_id: str
    product_name: str
    provider: Optional[str]
    isin: Optional[str]
    symbol: Optional[str]
    figi: Optional[str] = None
    exchange_code: Optional[str] = None
    mapping_provider: Optional[str] = None
    mapping_resolved_at: Optional[str] = None
    reference_data_provider: Optional[str] = None
    reference_data_refreshed_at: Optional[str] = None
    lookup_symbol: Optional[str] = None
    lookup_mode: Optional[str] = None
    pricing_note: Optional[str] = None
    product_type: str
    asset_class: str
    sub_asset_class: Optional[str]
    currency: str
    ter_bps: Optional[int]
    # K1 / PE-S: "known" | "missing" (TER fehlt, nachrangig gewaehlt) |
    # "not_applicable" (product_type Cash).
    ter_status: Optional[str] = None
    target_weight_bps: int
    target_amount_rappen: Optional[int]
    rationale: Optional[str]
    source_sub_asset_classes: list[str] = []
    reference_price_date: Optional[str] = None
    reference_price_rappen: Optional[int] = None
    reference_price_source: Optional[str] = None
    reference_lookup_mode: Optional[str] = None
    reference_price_fetched_at: Optional[str] = None
    reference_recalibrated: Optional[bool] = None
    latest_price_date: Optional[str] = None
    latest_price_rappen: Optional[int] = None
    price_source: Optional[str] = None
    price_age_days: Optional[int] = None
    price_is_fresh: Optional[bool] = None
    holding_present: bool = False
    holding_source: Optional[str] = None
    holding_as_of_date: Optional[str] = None
    holding_units_milli: Optional[int] = None
    current_units_milli: Optional[int] = None
    holding_market_value_rappen: Optional[int] = None
    holding_avg_cost_price_rappen: Optional[int] = None
    holding_depot_bank: Optional[str] = None
    holding_custody_account_number: Optional[str] = None
    holding_notes: Optional[str] = None
    valuation_basis: Optional[str] = None
    implied_units_milli: Optional[int] = None
    current_market_value_rappen: Optional[int] = None
    current_weight_bps: Optional[int] = None
    delta_weight_bps: Optional[int] = None
    rebalance_amount_rappen: Optional[int] = None
    price_change_bps: Optional[int] = None
    rebalance_action: Optional[str] = None
    rebalance_action_code: Optional[str] = None
    rebalance_action_label: Optional[str] = None


class RecommendationGenerateResponse(BaseModel):
    run: RecommendationRunResponse
    positions: list[RecommendationPositionDetailResponse]
    warnings: list[str]
    implementation_steps: list[str]
    advisory_wealth_rappen: int
    investable_advisory_wealth_rappen: Optional[int] = None
    # PO-04 (Audit 2026-11): expected_* beschreiben das UMGESETZTE Portfolio
    # (Sub-Klassen der gewaehlten Produkte); saa_expected_* die SAA.
    expected_return_bps: int
    expected_volatility_bps: int
    saa_expected_return_bps: Optional[int] = None
    saa_expected_volatility_bps: Optional[int] = None
    implementation_metrics: dict = Field(default_factory=dict)
    average_ter_bps: int
    average_ter_coverage_bps: int = 0
    missing_ter_positions_count: int = 0
    target_allocation_id: str
    context_status: str = "current"
    market_data_quality: dict = Field(default_factory=dict)
    live_rebalancing: Optional[LiveRebalancingResponse] = None


class AuditLogEntry(BaseModel):
    id: str
    user_id: Optional[str] = None
    user_name: str
    table_name: str
    record_id: str
    action: str
    field_name: Optional[str] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    mandate_id: Optional[str] = None
    client_id: Optional[str] = None
    integrity_hash: Optional[str] = None
    created_at: str

    model_config = {"from_attributes": True}


class AuditLogPage(BaseModel):
    total: int
    limit: int
    offset: int
    entries: list[AuditLogEntry]


# H-865-2 (Pruefrunde #865): Ergebnis der Audit-Log-Kettenpruefung
# (GET /admin/system/audit-log/verify). Bewusst nur Zaehler, Sequenznummern
# und Zeilen-IDs -- keine Inhalte (Namen, Werte, IPs) der Eintraege.
class AuditChainGap(BaseModel):
    from_sequence: int
    to_sequence: int


class AuditChainSection(BaseModel):
    ok: bool
    checked: int
    last_sequence: int
    counter_value: Optional[int] = None
    break_count: int
    breaks: list[int]
    gap_count: int
    gaps: list[AuditChainGap]
    duplicate_count: int
    duplicates: list[int]
    hash_mismatch_count: int
    hash_mismatches: list[int]
    # N-869-6: '|'-Zeilen mit '|' im Feldwert ohne Hinweis auf Verschiebung
    # (Hinweis, kein Fehler).
    ambiguous_count: int
    ambiguous: list[int]


class AuditLegacySection(BaseModel):
    ok: bool
    total: int
    hashed: int
    unhashed: int
    verified: int
    link_unconfirmed: int
    link_unconfirmed_ids: list[str]
    mismatches: int
    mismatch_ids: list[str]
    # N-869-2/N-869-6: ambiguous = '|' im Feldwert, Feldgrenzen nicht
    # beweisbar, aber keine Verschiebung erkennbar (Hinweis); unexpected_
    # unhashed = Zeile ohne Hash nach der ersten
    # gehashten Zeile, die keinem bekannten Alt-Schreiber entspricht.
    ambiguous: int
    ambiguous_ids: list[str]
    # N-869-6: Gegenprobe ueber die Feldgrenzen fand eine saubere Lesart mit
    # anderen Feldwerten (Befund).
    field_shift: int
    field_shift_ids: list[str]
    unexpected_unhashed: int
    unexpected_unhashed_ids: list[str]
    # Bestandssiegel (#869): verketteter Eintrag ueber den Altbestand; seal_ok
    # None = kein Siegel vorhanden, False = Altbestand weicht ab (Befund).
    seal_present: bool
    seal_ok: Optional[bool] = None
    seal_sequence: Optional[int] = None
    seal_count: Optional[int] = None
    # N-869-8: Altzeilen vorhanden, aber (noch) kein Siegel -- Hinweis.
    seal_missing: bool = False


class AuditChainVerification(BaseModel):
    ok: bool
    checked_at: str
    chain: AuditChainSection
    legacy: AuditLegacySection


class AuditVerificationFindings(BaseModel):
    break_count: int
    gap_count: int
    duplicate_count: int
    hash_mismatch_count: int
    legacy_mismatches: int
    legacy_field_shift: int
    legacy_unexpected_unhashed: int
    legacy_seal_ok: Optional[bool] = None


class AuditChainVerificationStatusOut(BaseModel):
    """F6: persistierter Status der Audit-Kettenpruefung. integrity_confirmed
    nur bei state='ok'; pending/running/error/unknown = nicht bestaetigt.
    Keine Inhalte, nur Zaehler/Sequenznummern/Ketten-Hash/Zeitpunkte."""

    state: Literal["pending", "running", "ok", "broken", "error", "unknown"]
    mode: Optional[Literal["sync", "background"]] = None
    integrity_confirmed: bool
    total_rows: Optional[int] = None
    threshold: Optional[int] = None
    target_sequence: Optional[int] = None
    verified_through_sequence: Optional[int] = None
    checked: Optional[int] = None
    finding_count: Optional[int] = None
    findings: Optional[AuditVerificationFindings] = None
    last_ok_sequence: Optional[int] = None
    last_ok_hash: Optional[str] = None
    last_ok_at: Optional[str] = None
    started_at: Optional[str] = None
    updated_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None


class AuditAnchor(BaseModel):
    """F4: Anker der Audit-Kette (Kettenkopf + Bestandssiegel), ohne
    Kundendaten. Feldbedeutung siehe services/audit_anchor.py."""

    scheme: str
    product: str
    created_at: str
    source: str
    verified: str
    chain_sequence: int
    chain_head_hash: str
    legacy_seal_sequence: int | str
    legacy_seal_entry_hash: str
    legacy_seal_digest: str
    legacy_seal_count: int | str
    fingerprint: str
    signature: str


class AuditAnchorExport(BaseModel):
    anchor: AuditAnchor
    # Quittung zum Ausdrucken/Ablegen (LF, ASCII).
    text: str


class AuditAnchorVerifyRequest(BaseModel):
    anchor_text: str = Field(min_length=1, max_length=4000)
    # N-880-02: bewusst unsignierter Altanker trotz konfiguriertem Schluessel.
    allow_unsigned: bool = False


class AuditAnchorVerification(BaseModel):
    ok: bool
    reasons: list[str]
    anchor_sequence: int
    anchor_created_at: str
    anchor_fingerprint: str
    anchor_verified_at_export: bool
    signature: Literal["valid", "none", "missing", "invalid", "key_missing"]
    unsigned_accepted: bool = False
    fingerprint_ok: bool
    chain_prefix_ok: bool
    head_match: bool
    legacy_seal_match: bool
    legacy_seal_ok: Optional[bool] = None
    current_sequence: int
    full_chain_ok: bool


# ---------------------------------------------------------------------------
# Sprint U-P28: Berater-Overrides für den Advisory-Report.
#
# Jedes Feld ist optional — leer/None bedeutet: der Aggregator nimmt den
# Auto-Default-Text. So bleiben Mandate ohne gepflegte Notizen voll
# kompatibel zum alten Verhalten.


class ReportNotesUpdate(BaseModel):
    """PUT /mandates/{id}/report-notes — Upsert-Payload.

    RESOURCE-002 (Codex-Audit 2026-08-27): alle neun Felder waren ohne
    Zeichen-/Item-/Itemlaengengrenze -- ein 4-MiB-Freitext oder 200'000
    To-dos wurden klaglos akzeptiert. jeder PUT haengt zudem einen
    Vorher/Nachher-Snapshot an die append-only Historie an
    (services/notes_versioning.py), die vollstaendig ausgeliefert wird --
    wiederholte grosse Edits vervielfachen die gespeicherte/ausgelieferte
    Groesse dauerhaft. Diese Feldschranken decken nur die akuteste
    Einzelfeld-Groesse ab; die weitergehenden Forderungen des Audits
    (normalisierte Notes-Tabelle, History-Pagination, Retention-/Legal-
    Hold-Policy, Tenant-Speicherquota) sind ein groesseres, separates
    Vorhaben und bewusst NICHT Teil dieses Fixes."""

    aa_anmerkungen: Optional[str] = Field(default=None, max_length=20_000)
    waehrungen_erklaerung: Optional[str] = Field(default=None, max_length=20_000)
    branchen_analyse: Optional[str] = Field(default=None, max_length=20_000)
    vorgehen_block_optimierungen: Optional[str] = Field(default=None, max_length=20_000)
    vorgehen_block_zielstrategie: Optional[str] = Field(default=None, max_length=20_000)
    vorgehen_offene_fragen: Optional[list[str]] = Field(default=None, max_length=200)
    vorgehen_naechster_termin: Optional[str] = Field(default=None, max_length=500)
    vorgehen_todos: Optional[list[str]] = Field(default=None, max_length=200)
    vorgehen_dokumente: Optional[list[str]] = Field(default=None, max_length=200)
    # Kontrollrunde 2026-09-21 (Data-Classification-Gate-Coverage-Audit):
    # dieser Endpunkt war nie an das Phase-0-Gate (enforce_data_classification)
    # angeschlossen -- Freitext, der explizit als "real" markiert wird, konnte
    # das Gate umgehen, obwohl er in den kundenseitigen Advisory-Report fliesst.
    data_classification: Optional[Literal["synthetic", "real"]] = None

    @field_validator(
        "vorgehen_offene_fragen", "vorgehen_todos", "vorgehen_dokumente",
    )
    @classmethod
    def validate_list_item_lengths(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return value
        for item in value:
            if len(item) > 2_000:
                raise ValueError("Listeneintrag darf maximal 2000 Zeichen lang sein")
        return value


class ReportNotesHistoryEntry(BaseResponse):
    """Sprint U-37b (2026-06-04): Ein Edit-Snapshot aus
    previous_versions_json."""

    edited_at: str
    edited_by: str
    changes: dict[str, dict[str, Optional[str]]] = Field(default_factory=dict)


class ReportNotesResponse(BaseResponse):
    """GET /mandates/{id}/report-notes — leere Felder bleiben None."""

    id: Optional[str] = None
    mandate_id: str
    aa_anmerkungen: Optional[str] = None
    waehrungen_erklaerung: Optional[str] = None
    branchen_analyse: Optional[str] = None
    vorgehen_block_optimierungen: Optional[str] = None
    vorgehen_block_zielstrategie: Optional[str] = None
    vorgehen_offene_fragen: list[str] = Field(default_factory=list)
    vorgehen_naechster_termin: Optional[str] = None
    vorgehen_todos: list[str] = Field(default_factory=list)
    vorgehen_dokumente: list[str] = Field(default_factory=list)
    last_edited_by: Optional[str] = None
    last_edited_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    # Sprint U-37b: Append-only History aller Edit-Snapshots,
    # neueste zuerst. Schliesst Lücke aus PR #140 Review-Befund.
    # RESOURCE-002 Teil 2 (Codex-Audit 2026-08-27): standardmaessig nur eine
    # Seite (siehe history_limit/history_offset im GET-Endpoint) statt der
    # vollen, unbegrenzt wachsenden Historie. previous_versions_total macht
    # das fuer den Client sichtbar (kein stilles Abschneiden).
    previous_versions: list[ReportNotesHistoryEntry] = Field(default_factory=list)
    previous_versions_total: int = 0


class ProductEligibilitySeenRule(BaseModel):
    rule_id: str = Field(min_length=1, max_length=200)
    rule_hash: str = Field(min_length=1, max_length=200)


class ProductEligibilityApprovalRequest(BaseModel):
    """ELIG-GOVERNANCE-001 (2026-10-22): Body fuer POST /products/{id}/
    eligibility-rule/approve. Standard ist Vier-Augen (leerer Body). Die
    Einzelberater-Ausnahme verlangt ausdruecklich
    single_approver_attestation=true UND eine Begruendung; ob sie zulaessig
    ist (genau eine freigabeberechtigte Person), prueft der Server."""
    single_approver_attestation: bool = False
    attestation_reason: str | None = Field(default=None, max_length=2000)
    # H-193 Fixrunde 1 (N-939-02): die gesehene Fassung -- je offene Regel
    # Regel-ID und Pruefwert (rule_hash) aus GET /products/eligibility-drafts.
    # Fuer die Pruefperson Pflicht; wird sie mitgesendet, gilt sie fuer jede
    # Rolle. Weicht sie vom offenen Stand ab -> 409 (typisiert).
    seen_rules: list[ProductEligibilitySeenRule] | None = Field(default=None, max_length=200)
    # Codex H-297 C297-01: Produkt ohne eigene offene Regel (z. B. nur ueber
    # eine Selektorregel zugelassen) -- Freigabe der angezeigten, offenen
    # wesentlichen Produktdaten-Version (Pflicht; Abweichung -> 409).
    seen_product_data_version: int | None = Field(default=None, ge=1)


class ProductEligibilityApprovalResponse(BaseModel):
    product_id: str
    approved_rule_ids: list[str]
    approval_mode: str


class ProductEligibilityDraftItem(BaseModel):
    """ROL-b (H-187 Nachtrag 3): zusaetzlich Produktbezeichnung, erfassende
    Person und Inhalt der Regel(n), damit die externe Pruefperson ohne Zugriff
    auf das Fondsuniversum beurteilen kann, was sie freigibt."""
    product_id: str
    rule_ids: list[str]
    authored_by_current_user: bool
    product_name: str | None = None
    isin: str | None = None
    asset_class: str | None = None
    authored_by_names: list[str] = Field(default_factory=list)
    rules: list[dict] = Field(default_factory=list)
    # Codex H-297 C297-01: offene wesentliche Produktdaten-Version (auch ohne
    # eigene Regel, z. B. nur ueber eine Selektorregel zugelassen). Bei der
    # Freigabe als ``seen_product_data_version`` mitsenden.
    product_data_version: int | None = None


class ProductEligibilityDraftsResponse(BaseModel):
    approver_count: int
    current_user_is_sole_approver: bool
    drafts: list[ProductEligibilityDraftItem]


# ===========================================================================
# AUDIT-2026-11 T1 (Audit 05 §4.1/§4.2): Nachhaltigkeits- und
# Ausschlussnachweise je Produkt, Hausstandard je Tenant.
# Die Literale spiegeln die Kataloge in models/product_eligibility.py
# (Quelle der Wahrheit; ein Sync-Test haelt beide gleich). Die fachliche
# Querpruefung (Art je Kategorie, Schwellen, Quelle, Gueltigkeit) liegt in
# services/product_eligibility_governance.py::sustainability_attribute_errors,
# damit Erfassen, Bearbeiten und Import dieselbe Regel nutzen.
# ===========================================================================

SustainabilityCategory = Literal[
    "controversial_weapons",
    "conventional_weapons",
    "weapons",
    "tobacco",
    "thermal_coal",
    "fossil_fuels",
    "gambling",
    "adult_entertainment",
    "alcohol",
    "nuclear_power",
    "animal_testing",
    "ungc_violation",
    "sfdr_classification",
    "impact_theme",
]
SustainabilityKind = Literal["exclusion_policy", "measured_exposure", "certification", "classification"]
SustainabilitySourceType = Literal[
    "prospectus",
    "fund_contract",
    "kid",
    "factsheet",
    "provider_exclusion_policy",
    "provider_confirmation",
    "data_vendor",
    "house_analysis",
]
# N-863-6: Katalog der neutralen Kunden-Quellbezeichnungen (Codes; Texte in
# models/product_eligibility.py::SUSTAINABILITY_CLIENT_SOURCE_LABELS).
SustainabilityClientSourceLabel = Literal[
    "prospectus",
    "fund_contract",
    "kid",
    "factsheet",
    "provider_exclusion_policy",
    "provider_confirmation",
    "data_vendor",
    "house_analysis",
]
SustainabilityStatus = Literal["draft", "approved", "retired"]
SustainabilityEvidenceStatus = Literal["draft", "retired", "not_yet_valid", "expired", "valid"]
SustainabilityScope = Literal["tenant", "global"]


def _strip_optional_text(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class ProductSustainabilityAttributeCreate(BaseModel):
    """Neuer Nachweis (immer als Entwurf). ``scope='global'`` = Plattform-
    Nachweis eines globalen Katalogfonds (Multi-Tenant: nur super_admin).
    Es gibt bewusst keinen Quellentyp fuer Seed-/Default-Werte (T-E2)."""
    scope: SustainabilityScope = "tenant"
    category: SustainabilityCategory
    kind: SustainabilityKind
    revenue_threshold_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    measured_exposure_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    value: Optional[str] = Field(default=None, max_length=200)
    source_type: SustainabilitySourceType
    source_reference: str = Field(min_length=1, max_length=500)
    source_provider: Optional[str] = Field(default=None, max_length=200)
    source_retrieved_on: Optional[date] = None
    source_document_title: Optional[str] = Field(default=None, max_length=300)
    source_document_version: Optional[str] = Field(default=None, max_length=100)
    source_document_date: Optional[date] = None
    source_document_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    client_source_label: Optional[SustainabilityClientSourceLabel] = Field(
        default=None,
        description="Wird aus source_type abgeleitet (N-863-8); eine abweichende Angabe ergibt 422.",
    )
    as_of: date
    valid_until: Optional[date] = Field(
        default=None,
        description="Leer = Stichtag + 12 Monate (T-E3); laenger ist nicht zulaessig.",
    )
    note: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("value", "source_reference", "source_provider", "note", "source_document_title",
                     "source_document_version", "client_source_label", mode="before")
    @classmethod
    def _strip_text(cls, value):
        return _strip_optional_text(value)

    @field_validator("source_document_sha256", mode="before")
    @classmethod
    def _normalize_sha256(cls, value):
        value = _strip_optional_text(value)
        return value.lower() if isinstance(value, str) else value


class ProductSustainabilityAttributeUpdate(BaseModel):
    """Bearbeiten nur im Entwurf. Kategorie, Art und Scope sind fest (sonst
    neuer Nachweis). Explizites null leert optionale Felder."""
    revenue_threshold_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    measured_exposure_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    value: Optional[str] = Field(default=None, max_length=200)
    source_type: Optional[SustainabilitySourceType] = None
    source_reference: Optional[str] = Field(default=None, min_length=1, max_length=500)
    source_provider: Optional[str] = Field(default=None, max_length=200)
    source_retrieved_on: Optional[date] = None
    source_document_title: Optional[str] = Field(default=None, max_length=300)
    source_document_version: Optional[str] = Field(default=None, max_length=100)
    source_document_date: Optional[date] = None
    source_document_sha256: Optional[str] = Field(default=None, min_length=64, max_length=64)
    client_source_label: Optional[SustainabilityClientSourceLabel] = Field(
        default=None,
        description="Wird aus source_type abgeleitet (N-863-8); eine abweichende Angabe ergibt 422.",
    )
    as_of: Optional[date] = None
    valid_until: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("value", "source_reference", "source_provider", "note", "source_document_title",
                     "source_document_version", "client_source_label", mode="before")
    @classmethod
    def _strip_text(cls, value):
        return _strip_optional_text(value)

    @field_validator("source_document_sha256", mode="before")
    @classmethod
    def _normalize_sha256(cls, value):
        value = _strip_optional_text(value)
        return value.lower() if isinstance(value, str) else value


class ProductSustainabilityAttributeImportItem(ProductSustainabilityAttributeCreate):
    """Import-Zeile: Produkt ueber product_id ODER isin."""
    product_id: Optional[str] = Field(default=None, max_length=64)
    isin: Optional[str] = Field(default=None, max_length=12)

    @field_validator("product_id", "isin", mode="before")
    @classmethod
    def _strip_reference(cls, value):
        return _strip_optional_text(value)

    @model_validator(mode="after")
    def _product_reference(self):
        if not self.product_id and not self.isin:
            raise ValueError("product_id oder isin angeben")
        return self


class ProductSustainabilityAttributeImportRequest(BaseModel):
    attributes: list[ProductSustainabilityAttributeImportItem] = Field(min_length=1, max_length=1000)


class ProductSustainabilityAttributeResponse(BaseResponse):
    id: str
    product_id: str
    tenant_id: Optional[str] = None
    scope: SustainabilityScope
    category: str
    kind: str
    revenue_threshold_bps: Optional[int] = None
    measured_exposure_bps: Optional[int] = None
    value: Optional[str] = None
    source_type: str
    source_reference: str
    source_provider: Optional[str] = None
    source_retrieved_on: Optional[str] = None
    source_document_title: Optional[str] = None
    source_document_version: Optional[str] = None
    source_document_date: Optional[str] = None
    source_document_sha256: Optional[str] = None
    client_source_label: Optional[str] = None
    client_source_label_text: Optional[str] = None
    as_of: str
    valid_until: str
    status: SustainabilityStatus
    evidence_status: SustainabilityEvidenceStatus
    note: Optional[str] = None
    created_by: str
    created_at: str
    approved_by: Optional[str] = None
    approved_at: Optional[str] = None
    approval_mode: Optional[str] = None
    retired_by: Optional[str] = None
    retired_at: Optional[str] = None
    supersedes_id: Optional[str] = None
    updated_at: str


class ProductSustainabilityImportResultItem(BaseModel):
    row: int
    status: Literal["created", "failed"]
    attribute_id: Optional[str] = None
    product_id: Optional[str] = None
    error: Optional[str] = None


class ProductSustainabilityImportResponse(BaseModel):
    processed: int
    created: int
    failed: int
    items: list[ProductSustainabilityImportResultItem] = Field(default_factory=list)


class ProductSustainabilityApprovalRequest(BaseModel):
    """Standard Vier-Augen (leerer Body). Einzelberater-Ausnahme wie bei den
    Eignungsregeln: Attest + Begruendung; der Server prueft, dass der Tenant
    genau eine freigabeberechtigte Person hat."""
    single_approver_attestation: bool = False
    attestation_reason: Optional[str] = Field(default=None, max_length=2000)


class ProductSustainabilityBatchApprovalRequest(ProductSustainabilityApprovalRequest):
    attribute_ids: list[str] = Field(min_length=1, max_length=1000)


class ProductSustainabilityApprovalResponse(BaseModel):
    approved_ids: list[str]
    retired_ids: list[str]
    approval_mode: str


class ProductSustainabilityRetireRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=2000)


class SustainabilityCategoryInfo(BaseModel):
    category: str
    criterion_type: Literal["revenue_threshold", "conduct", "classification"]
    kinds: list[str]
    default_threshold_bps: Optional[int] = None
    has_house_standard: bool


class SustainabilityCatalogResponse(BaseModel):
    categories: list[SustainabilityCategoryInfo]
    source_types: list[str]
    statuses: list[str]
    sfdr_values: list[str]
    evidence_validity_months: int
    client_source_labels: dict[str, str] = Field(default_factory=dict)


class SustainabilityStandardPending(BaseModel):
    """Offene Lockerung (H-1), wirkt erst nach Vier-Augen-Freigabe."""
    id: str
    max_revenue_threshold_bps: Optional[int] = None
    is_disabled: bool
    created_by: Optional[str] = None
    created_at: str
    note: Optional[str] = None


class SustainabilityStandardItem(BaseModel):
    category: str
    criterion_type: Literal["revenue_threshold", "conduct"]
    default_threshold_bps: Optional[int] = None
    tenant_threshold_bps: Optional[int] = None
    effective_threshold_bps: Optional[int] = None
    is_overridden: bool
    is_disabled: bool = False
    standard_id: Optional[str] = None
    valid_from: Optional[str] = None
    approved_by: Optional[str] = None
    approved_at: Optional[str] = None
    approval_mode: Optional[str] = None
    note: Optional[str] = None
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None
    pending: Optional[SustainabilityStandardPending] = None


class SustainabilityStandardsResponse(BaseModel):
    tenant_id: Optional[str] = None
    items: list[SustainabilityStandardItem]


class SustainabilityStandardUpdate(BaseModel):
    """Hausschwelle setzen. Bei UN Global Compact gibt es keine
    Umsatzschwelle (null). Schwelle ueber dem T-E1-Default oder
    is_disabled=true ist eine Lockerung und braucht eine Vier-Augen-Freigabe."""
    max_revenue_threshold_bps: Optional[int] = Field(default=None, ge=0, le=10000)
    is_disabled: bool = Field(
        default=False,
        description="Kategorie fuer diese Verwaltung deaktivieren (Lockerung, Vier-Augen-Freigabe).",
    )
    note: Optional[str] = Field(default=None, max_length=2000)


# ---------------------------------------------------------------------------
# H8 C-2 (Compliance-Audit 2026-11-07): Rechtliche Angaben der Firma und
# Abgabenachweis der Kundeninformation (Art. 8/9 FIDLEG).
# ---------------------------------------------------------------------------

_LEGAL_TEXT = Field(default=None, max_length=500)


class TenantLegalProfileUpdate(BaseModel):
    """Teil-Update der rechtlichen Angaben (nur gesetzte Felder). Leerer
    String loescht eine Angabe. Kein Feld hat einen Vorgabewert."""

    legal_name: Optional[str] = _LEGAL_TEXT
    address_street: Optional[str] = _LEGAL_TEXT
    address_postal_code: Optional[str] = Field(default=None, max_length=20)
    address_city: Optional[str] = _LEGAL_TEXT
    address_country: Optional[str] = Field(default=None, max_length=2)
    business_activity: Optional[str] = Field(default=None, max_length=2000)
    supervision_type: Optional[Literal[
        "vermoegensverwalter_finig",
        "andere_finma_bewilligung",
        "anlageberater_ohne_prudenzielle_aufsicht",
        "",
    ]] = None
    supervisory_authority: Optional[str] = _LEGAL_TEXT
    supervisory_organisation: Optional[str] = _LEGAL_TEXT
    license_reference: Optional[str] = _LEGAL_TEXT
    ombudsman_name: Optional[str] = _LEGAL_TEXT
    ombudsman_address: Optional[str] = _LEGAL_TEXT
    contact_phone: Optional[str] = Field(default=None, max_length=50)
    contact_email: Optional[str] = Field(default=None, max_length=200)
    contact_website: Optional[str] = Field(default=None, max_length=200)

    @field_validator("address_country")
    @classmethod
    def _country(cls, value: Optional[str]) -> Optional[str]:
        if value is None or value.strip() == "":
            return value
        code = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", code):
            raise ValueError("address_country muss ein ISO-3166-Alpha-2-Code sein (z.B. CH)")
        return code

    @field_validator("contact_email")
    @classmethod
    def _email(cls, value: Optional[str]) -> Optional[str]:
        if value is None or value.strip() == "":
            return value
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value.strip()):
            raise ValueError("contact_email ist keine gueltige E-Mail-Adresse")
        return value.strip()


class TenantLegalProfileResponse(BaseModel):
    tenant_id: str
    present: bool
    legal_name: Optional[str] = None
    address_street: Optional[str] = None
    address_postal_code: Optional[str] = None
    address_city: Optional[str] = None
    address_country: Optional[str] = None
    business_activity: Optional[str] = None
    supervision_type: Optional[str] = None
    supervisory_authority: Optional[str] = None
    supervisory_organisation: Optional[str] = None
    license_reference: Optional[str] = None
    ombudsman_name: Optional[str] = None
    ombudsman_address: Optional[str] = None
    contact_phone: Optional[str] = None
    contact_email: Optional[str] = None
    contact_website: Optional[str] = None
    revision: int = 0
    profile_hash: Optional[str] = None
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None
    missing_fields: list[str]
    missing_labels: list[str]
    field_labels: dict[str, str]
    supervision_labels: dict[str, str]
    complete: bool


class ClientInformationDeliveryCreate(BaseModel):
    """Abgabe der Kundeninformation: welche archivierte Fassung, wann, wie."""

    contract_document_id: str = Field(min_length=1, max_length=100)
    delivered_at: str
    delivery_channel: Literal["persoenlich_papier", "post", "email", "kundenportal"]
    # N-890-02: Pflicht, wenn die Uebergabe mehr als 24 h zurueckliegt.
    backdating_reason: Optional[str] = Field(default=None, max_length=2000)
    data_classification: Literal["synthetic", "real"] = "synthetic"

    @field_validator("delivered_at")
    @classmethod
    def _delivered_at(cls, value: str) -> str:
        raw = str(value or "").strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("delivered_at muss ein ISO-Zeitpunkt sein") from exc
        if parsed.tzinfo is None:
            raise ValueError("delivered_at braucht eine Zeitzone (z.B. ...Z oder +01:00)")
        return parsed.isoformat()


class ClientInformationDeliveryResponse(BaseResponse):
    id: str
    mandate_id: str
    client_id: str
    contract_document_id: str
    template_version: str
    legal_profile_revision: int
    legal_profile_hash: str
    pdf_sha256: str
    delivered_at: str
    delivery_channel: str
    delivery_timing: str
    backdating_reason: Optional[str] = None
    recorded_by: str
    recorded_at: str
    delivery_hash: str


class ClientOnboardingFinding(BaseModel):
    reason_code: str
    message: str
    owner_action: str
    scope: str
    missing_fields: Optional[list[str]] = None
    missing_labels: Optional[list[str]] = None
    confirmation_id: Optional[str] = None
    contract_concluded_at: Optional[str] = None
    # C-890-01: Wiedervorlage-Policy (gleicher Status/Policybezug in allen Kanaelen).
    kyc_review_status: Optional[str] = None
    policy_ref: Optional[dict[str, Any]] = None
    binding_defect: Optional[str] = None
    bound_next_review_due: Optional[str] = None
    current_max_due: Optional[str] = None
    shortened_by_policy_version: Optional[int] = None


class ClientOnboardingStatusResponse(BaseModel):
    mandate_id: str
    client_id: str
    release_ready: bool
    findings: list[ClientOnboardingFinding]
    legal_profile: dict[str, Any]
    contract_concluded_at: Optional[str] = None
    deliveries: list[dict[str, Any]]
    kyc_confirmation: Optional[dict[str, Any]] = None
    kyc_requires_second_approval: Optional[bool] = None
    template_version: str
    latest_document: Optional[dict[str, Any]] = None
    due_diligence: Optional[dict[str, Any]] = None
    kyc_review_policy: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------------------
# C-890-01: Wiedervorlage-Policy der KYC-Bestaetigung (je Tenant/Jurisdiktion)
# ---------------------------------------------------------------------------


class KycReviewPolicyCreate(BaseModel):
    """Neue Policy-Version (append-only). Alle Werte kommen vom Owner bzw.
    der Compliance; Ares belegt keine Frist vor. Die Abstaende sind ganze
    Kalendermonate ab dem Abschluss der GwG-Abklaerung. Inhaltliche Regeln
    (Abstand > 0, PEP/erhoehtes Risiko nie lockerer) prueft der Server mit
    eigenem Reason-Code."""

    jurisdiction: str = Field(min_length=2, max_length=2)
    policy_id: str = Field(min_length=3, max_length=64)
    normal_max_months: int
    elevated_max_months: Optional[int] = None
    valid_from: str
    valid_until: Optional[str] = None
    source_reference: str = Field(min_length=3, max_length=500)

    @model_validator(mode="after")
    def _normalize(self):
        self.jurisdiction = self.jurisdiction.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", self.jurisdiction):
            raise ValueError("jurisdiction muss ein ISO-3166-Alpha-2-Code sein")
        self.policy_id = self.policy_id.strip()
        self.source_reference = self.source_reference.strip()
        for name in ("valid_from", "valid_until"):
            value = getattr(self, name)
            if value is None:
                continue
            try:
                setattr(self, name, date.fromisoformat(str(value).strip()[:10]).isoformat())
            except ValueError as exc:
                raise ValueError(f"{name} muss ein ISO-Datum (JJJJ-MM-TT) sein") from exc
        return self


class KycReviewPolicyActivate(BaseModel):
    """Vier-Augen-Freigabe: die zweite Person bestaetigt den gesehenen
    Inhalts-Hash und nennt die unveraenderliche Freigabereferenz (z. B.
    Beschluss der Geschaeftsleitung bzw. Vorgabe der SRO/AO)."""

    policy_hash: str = Field(min_length=64, max_length=64)
    approval_reference: str = Field(min_length=3, max_length=500)


class KycReviewPolicyResponse(BaseModel):
    id: str
    tenant_id: str
    jurisdiction: str
    policy_id: str
    version: int
    normal_max_months: int
    elevated_max_months: Optional[int] = None
    valid_from: str
    valid_until: Optional[str] = None
    source_reference: str
    created_by: str
    created_at: str
    policy_hash: str
    status: str
    activation_id: Optional[str] = None
    predecessor_activation_id: Optional[str] = None
    approved_by: Optional[str] = None
    approved_at: Optional[str] = None
    approval_reference: Optional[str] = None
    effective_from: Optional[str] = None
    # N-897-02: Herkunft des Freigeberkontos (Freigabenachweis).
    approver_account: Optional[dict[str, Any]] = None


class KycReviewPolicyOverview(BaseModel):
    tenant_id: str
    jurisdiction: Optional[str] = None
    status: str
    reason_code: Optional[str] = None
    effective_policy: Optional[dict[str, Any]] = None
    policies: list[KycReviewPolicyResponse]


# ── E2b: Erfuellbarkeit der Strategie-Optionen ───────────────────────────────
class StrategyOptionEvidence(BaseModel):
    sub_asset_class: str
    product_id: str
    evidence_id: str


class StrategyOptionCoverage(BaseModel):
    key: str
    label: str
    available: bool
    reason: Optional[str] = None
    missing_sub_asset_classes: list[str] = []
    evidence: list[StrategyOptionEvidence] = []


class StrategyOptionCoverageResponse(BaseModel):
    as_of: str
    needed_sub_asset_classes: list[str] = []
    options: list[StrategyOptionCoverage] = []


# C-COMP-02: granularer, freizugebender Produktnachweis.
ProductEvidenceKind = Literal[
    "instrument_identity", "kid", "costs", "retrocession", "suitability",
    "liquidity", "currency", "sustainability", "price_source",
]
ProductEvidenceScope = Literal["tenant", "global"]


class ProductEvidenceItemCreate(BaseModel):
    scope: ProductEvidenceScope = "tenant"
    stable_instrument_id: str = Field(min_length=1, max_length=200)
    share_class_id: Optional[str] = Field(default=None, max_length=200)
    jurisdiction: str = Field(pattern="^[A-Z]{2,8}$")
    evidence_kind: ProductEvidenceKind
    source_type: str = Field(min_length=1, max_length=100)
    source_reference: str = Field(min_length=1, max_length=500)
    source_document_title: str = Field(min_length=1, max_length=300)
    source_document_version: Optional[str] = Field(default=None, max_length=100)
    source_document_date: Optional[date] = None
    retrieved_at: datetime
    source_document_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    payload: dict[str, Any]
    as_of: date
    valid_from: date
    valid_until: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=2000)
    supersedes_id: Optional[str] = None

    @field_validator(
        "stable_instrument_id", "share_class_id", "jurisdiction", "source_type",
        "source_reference", "source_document_title", "source_document_version", "note",
        mode="before",
    )
    @classmethod
    def _strip_evidence_text(cls, value):
        return _strip_optional_text(value)

    @field_validator("source_document_sha256", mode="before")
    @classmethod
    def _lower_evidence_sha(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("retrieved_at")
    @classmethod
    def _evidence_retrieved_aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Abrufzeitpunkt braucht eine Zeitzone (UTC).")
        return value

    @model_validator(mode="after")
    def _evidence_dates(self):
        if self.valid_until is not None and self.valid_until < self.valid_from:
            raise ValueError("Gültig-bis darf nicht vor Gültig-ab liegen.")
        return self


class ProductEvidenceImportItem(ProductEvidenceItemCreate):
    """K-28: eine Zeile des Sammelimports = Entwurf wie POST /{product_id}/evidence."""
    product_id: str = Field(min_length=1, max_length=64)


class ProductEvidenceImportRequest(BaseModel):
    """K-28 (H-282): Sammelimport von Produktnachweisen. Jede Zeile wird
    einzeln geprueft (ProductEvidenceImportItem); fehlerhafte Zeilen
    blockieren die uebrigen nicht. Es entstehen nur Entwuerfe -- die
    Freigabe (Vier Augen) bleibt der eigene Schritt."""
    items: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class ProductEvidenceImportError(BaseModel):
    index: int
    product_id: Optional[str] = None
    evidence_kind: Optional[str] = None
    detail: str


class ProductEvidenceImportResponse(BaseModel):
    created: list["ProductEvidenceItemResponse"]
    errors: list[ProductEvidenceImportError]


class ProductEvidenceSeenItem(BaseModel):
    """Genau der gesehene Entwurf: ID und Inhalts-Hash."""
    item_id: str = Field(min_length=1, max_length=64)
    canonical_payload_hash: str = Field(pattern="^[0-9a-f]{64}$")


class ProductEvidenceApprovalRequest(BaseModel):
    """Freigabe genau der gesehenen Menge (alle oder keine)."""
    items: list[ProductEvidenceSeenItem] = Field(min_length=1, max_length=100)
    attestation: Optional[str] = Field(default=None, max_length=1000)


class ProductEvidenceLifecycleRequest(BaseModel):
    reason_code: str = Field(pattern="^[A-Z][A-Z0-9_]{2,63}$")


class ProductEvidenceIssue(BaseModel):
    status: str
    reason_code: str
    product_id: Optional[str] = None
    evidence_kind: str
    message: str


class ProductEvidenceOverviewEntry(BaseModel):
    product_id: str
    product_name: str
    sub_asset_class: Optional[str] = None
    stable_instrument_id: str
    share_class_id: Optional[str] = None
    status: str
    issues: list[ProductEvidenceIssue] = []


class ProductEvidenceItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    tenant_id: Optional[str] = None
    product_id: str
    stable_instrument_id: str
    share_class_id: Optional[str] = None
    jurisdiction: str
    evidence_kind: str
    source_type: str
    source_reference: str
    source_document_title: str
    source_document_version: Optional[str] = None
    source_document_date: Optional[str] = None
    retrieved_at: str
    source_document_sha256: str
    canonical_payload_json: str
    canonical_payload_hash: str
    as_of: str
    valid_from: str
    valid_until: Optional[str] = None
    status: str
    note: Optional[str] = None
    created_by: str
    created_at: str
    approved_by: Optional[str] = None
    approved_at: Optional[str] = None
    approval_mode: Optional[str] = None
    supersedes_id: Optional[str] = None
    retired_or_revoked_by: Optional[str] = None
    retired_or_revoked_at: Optional[str] = None
    reason_code: Optional[str] = None
    updated_at: str


# H-179 L2/L3 Vertragsschicht: Owner-Inhalte, Gruende der Empfehlung, W033.
class OwnerContentCreate(BaseModel):
    """Neue Version eines Owner-Inhalts. Text (``body_text``) oder typisierter
    Wert (``value``) je nach Katalogart; der Server vergibt die Version."""

    content_key: str = Field(min_length=3, max_length=200)
    body_text: Optional[str] = Field(default=None, max_length=20000)
    value: Optional[Any] = None
    source_reference: str = Field(min_length=1, max_length=500)


class OwnerContentApprove(BaseModel):
    content_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    approval_reference: str = Field(min_length=1, max_length=500)


class AdviceRationaleCreate(BaseModel):
    client_needs: str = Field(min_length=1, max_length=10000)
    recommendation_reasons: str = Field(min_length=1, max_length=10000)


class W033DeclarationCreate(BaseModel):
    declaration_kind: Literal["angaben_wahr_meldepflicht", "horizont_abraten"]
    capture_channel: Literal["persoenlich_papier", "vor_ort", "kundenportal"]
    confirmed_at: str = Field(min_length=10, max_length=40)
    content_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


ProductEvidenceImportResponse.model_rebuild()
