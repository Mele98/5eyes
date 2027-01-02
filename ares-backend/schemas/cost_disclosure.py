"""FIDLEG Art. 8/9 Ex-ante Kostenausweis — Pydantic-Schemas.

Spiegelt die Datenstruktur aus services.cost_disclosure.build_cost_disclosure
und stellt sie als typsicheres Response-Schema bereit. Im pending-Fall
(noch keine Empfehlung) bleibt dieselbe Form (data_pending=True) — keine
401-Sonderbehandlung im Client noetig.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class CostItem(BaseModel):
    key: str = Field(..., description="Stabiler Identifier des Kostenpostens")
    label: str
    category: str
    frequency: str = Field(..., description="'einmalig' oder 'jaehrlich'")
    rate_bps: Optional[int] = Field(
        None,
        description=(
            "Satz in Basispunkten, sofern ein fixer Prozentsatz auf eine Basis "
            "angewendet wird. None fuer Positionen ohne Satzbezug (z.B. "
            "Retrozessionen -- absolute, offengelegte Betraege ohne Raten-Basis)."
        ),
    )
    amount_rappen: int
    basis_rappen: int
    basis_label: str
    source: str
    is_estimate: bool = False
    included_in_total: bool = True
    requires_resolution: bool = Field(
        False,
        description=(
            "True, wenn der Posten einen rechtlich UNGEKLAERTEN Zustand "
            "ausweist, der eine Beraterhandlung verlangt (aktuell: eine "
            "einbehaltene Retrozession ohne dokumentierten Kundenverzicht, "
            "BGE 132 III 460). Das Feld steht hier, weil Pydantic unbekannte "
            "Felder beim Serialisieren still verwirft -- ohne diese Zeile "
            "waere das Kennzeichen im Service gesetzt und im API-Payload "
            "unsichtbar."
        ),
    )


class ProductRetrocessionLine(BaseModel):
    """AUDIT-2026-11 P1 (L1): Retrozession je empfohlenem Produkt."""
    product_id: Optional[str] = None
    product_name: str
    isin: Optional[str] = None
    provider: Optional[str] = None
    amount_rappen: int = Field(0, description="Investiertes Volumen des Produkts im Vorschlag")
    rate_bps: Optional[int] = Field(
        None, description="Retrozessionssatz p.a.; None = unbekannt (gilt nie als retrozessionsfrei)"
    )
    source: Optional[str] = None
    status: Literal["unknown", "none", "present"]
    estimated_annual_rappen: Optional[int] = Field(
        None, description="Geschaetzter Jahresbetrag (Satz x Volumen); None bei unbekanntem Satz"
    )
    treatment: Literal[
        "reimbursed", "waiver_documented", "partially_covered", "unresolved", "not_applicable", "unknown",
    ]
    treatment_label: str
    covered_by_mandate_entry: bool = Field(
        False,
        description=(
            "True, wenn die manuelle Retrozessions-Zeile des Mandats (gleicher Anbieter) "
            "die Offenlegungszeile ist -- dann entsteht keine zweite Kostenzeile."
        ),
    )
    requires_resolution: bool = False
    # N-861-1: Abgleich mit der Mandatserfassung (Summe je Anbieter bzw.
    # Produktbindung, anteilig auf die Produkte verteilt). None = keine
    # Mandatszeile zugeordnet bzw. keine Retrozession.
    mandate_disclosed_rappen: Optional[int] = Field(
        None, description="Anteil des im Mandat aufgeklaerten (offengelegten) Betrags"
    )
    mandate_resolved_rappen: Optional[int] = Field(
        None, description="Davon geregelt (zurueckerstattet oder Verzicht belegt, jaehrlich)"
    )
    unresolved_rappen: Optional[int] = Field(
        None, description="Geschaetzter, nicht geregelter Rest (requires_resolution, wenn > 0)"
    )
    mandate_disclosed_other_rappen: Optional[int] = Field(
        None,
        description=(
            "Einmalig oder ohne Frequenz offengelegter Mandatsbetrag (anteilig); deckt die "
            "jaehrliche Retrozession nicht und gilt nicht als aufgeklaert (N-861-8)"
        ),
    )
    undisclosed_rappen: Optional[int] = Field(
        None, description="Geschaetzter, durch keine Mandatszeile offengelegter Teil (eigene Kostenzeile)"
    )


class ProductRetrocessionDisclosure(BaseModel):
    """AUDIT-2026-11 P1 (L1): produktgebundene Retrozessions-Offenlegung
    (Art. 26 FIDLEG). Fehlt bei Nachweisen, die vor P1 eingefroren wurden."""
    schema_version: int = 1
    lines: list[ProductRetrocessionLine] = Field(default_factory=list)
    unknown_count: int = 0
    present_count: int = 0
    unresolved_count: int = 0
    complete: bool = False
    legal_reference: str = ""


class CostVatAmounts(BaseModel):
    net_rappen: int = 0
    vat_rappen: int = 0
    gross_rappen: int = 0


class CostVat(BaseModel):
    """K-25c: Mehrwertsteuer auf die Dienstleistungskosten der Firma. Fehlt,
    wenn die Firma nicht steuerpflichtig ist (Default) und bei Nachweisen, die
    vorher eingefroren wurden."""
    liable: bool = True
    rate_bps: Optional[int] = Field(None, description="MWST-Satz in Basispunkten; None = Satz fehlt")
    complete: bool = False
    annual: Optional[CostVatAmounts] = None
    one_time: Optional[CostVatAmounts] = None


class CostDisplayAmounts(BaseModel):
    """H-318b: ausgewiesene Betraege der Kostentabelle (Rappen, ganze Einheiten
    bei ``decimals`` 0). Die Zeilen ergeben exakt die Totale: «Gesamtkosten
    erstes Jahr» ist das kaufmaennisch gerundete exakte Total, per groesstem
    Rest auf einmalig/laufend und deren Zeilen verteilt. Prozentsaetze bleiben
    exakt (``totals``)."""
    rule: str
    decimals: int = 0
    items: list[Optional[int]] = Field(default_factory=list, description="Parallel zu cost_items; None ohne Betrag.")
    one_time_rappen: int = 0
    annual_rappen: int = 0
    first_year_rappen: int = 0
    hinweis: Optional[str] = Field(None, description="H-318b P2-7: Fussnote zur Verteilung auf ganze Einheiten.")


class CostTotals(BaseModel):
    one_time_rappen: int = 0
    one_time_bps: Optional[int] = None
    annual_rappen: int = 0
    annual_bps: Optional[int] = None
    first_year_rappen: int = 0
    first_year_bps: Optional[int] = None


class TransactionCostBasisResponse(BaseModel):
    """H-306 AUD-DC-05 / H-310b A1: Herkunft der Transaktionskosten-Basis."""
    status: str = Field(..., description="'bewerteter_bestand' (Umschlag gegen das bewertete Depot), 'obergrenze' (Depotwert bekannt, Bestand nicht erfasst: Summe Zielbeträge + Depotwert), 'erstumsetzung' (Neugeld: kein Bestand und kein Depot erfasst) oder 'nicht_ausweisbar' (weder bewerteter Bestand noch Depotwert: keine Zahl, Finalisierung gesperrt).")
    basisart: Optional[str] = Field(None, description="'valued', 'upper_bound_unrecorded_holdings' oder 'initial_no_depot'; Teil des Inputs-Hash.")
    depotwert_rappen: Optional[int] = Field(None, description="Bei 'obergrenze': erfasster Depotwert, der als vollständig verkauft angenommen wird.")
    reason_code: Optional[str] = Field(None, description="'turnover_basis_not_valued' bei 'nicht_ausweisbar'.")
    grund: Optional[str] = Field(None, description="Grund bei 'nicht_ausweisbar': 'keine_bewertung', 'bestand_nicht_erfasst', 'teilbewertet' oder 'anderer_lauf'.")
    gehandeltes_volumen_rappen: Optional[int] = None
    quelle: Optional[str] = Field(None, description="'depotcheck_bewertung', 'depot_snapshot' oder 'kein_depot_erfasst'.")
    stichtag: Optional[str] = None
    inputs_hash: Optional[str] = Field(None, description="SHA-256 über Lauf, Ziel-/Bestandspaare, Depotwert und Stichtag der Bewertung.")
    recommendation_run_id: Optional[str] = None
    nicht_bewertet: bool = Field(False, description="True bei 'nicht_ausweisbar'.")


class CostImpactRow(BaseModel):
    """H-314 W4-3: eine Zeile der Kostenwirkung ueber die Zeit (Rappen bzw. Hundertstel-bp)."""

    years: int
    gross_rappen: Optional[int] = None
    net_rappen: Optional[int] = None
    difference_rappen: Optional[int] = None
    paid_costs_rappen: Optional[int] = None
    riy_bps_x100: Optional[int] = None
    cells: list[str] = Field(default_factory=list)


class CostImpactReason(BaseModel):
    reason_code: str
    text: str


class CostImpactOverTime(BaseModel):
    """H-314 W4-3: Tabelle «Wirkung der Kosten über die Zeit» (core.cost_impact).

    Alle Kanaele zeigen nur diese Zellen und Texte; keiner rechnet nach."""

    version: str
    title: str
    columns: list[str] = Field(default_factory=list)
    intro: Optional[str] = None
    notes: list[str] = Field(default_factory=list)
    reasons: list[CostImpactReason] = Field(default_factory=list)
    rows: list[CostImpactRow] = Field(default_factory=list)
    v0_rappen: int = 0
    one_time_rappen: int = 0
    mu_bps: Optional[int] = None
    ter_bps: float = 0
    transaction_cost_bps: Optional[int] = None
    transaction_costs_recorded: bool = False
    horizon_years: Optional[int] = None
    vat_rate_bps: Optional[int] = None
    ter_coverage_bps: int = 0
    is_complete: bool = False


class FeeScheduleWholeDrop(BaseModel):
    """H-340 C-H340-02: belegter Sprung der effektiven Gebuehr (ohne MWST, gerundet)."""

    limit_rappen: int
    fee_at_rappen: int
    fee_above_rappen: int


class FeeScheduleSummary(BaseModel):
    """H-314 W4-3: vereinbarte Gebuehrenstaffel samt Kundentext."""

    mode: str
    applies_to: str
    currency: str = "CHF"  # H-329 N1: Waehrung der Staffel (= Referenzwaehrung des Mandats)
    tiers: list[list[Optional[int]]] = Field(default_factory=list)
    minimum_fee_rappen: Optional[int] = None
    flat_fee_rappen: Optional[int] = None
    fee_rappen: int = 0
    effective_bps: Optional[int] = None
    tiers_text: str = ""
    whole_drop_limits_rappen: list[int] = Field(default_factory=list)  # H-324 P2-7
    whole_drops: list[FeeScheduleWholeDrop] = Field(default_factory=list)  # H-340 C-H340-02
    texts: list[str] = Field(default_factory=list)


class CostDisclosureResponse(BaseModel):
    """Ex-ante Kostenausweis-Payload, FIDLEG-konform.

    data_pending=True wenn fuer das Mandat noch keine Empfehlung vorliegt;
    cost_items ist dann leer, warnings beschreibt den Grund.
    """
    data_pending: bool
    currency: str = "CHF"
    as_of: Optional[str] = None
    source_run_id: Optional[str] = None
    transaction_cost_basis: Optional[TransactionCostBasisResponse] = None
    # fee6d: belegte Herkunft der Gebuehren des Laufs und der Umfangsatz daraus
    # (beim Lesen abgeleitet, nie Teil des eingefrorenen Nachweises).
    fee_origin: Optional[str] = None
    scope_included: Optional[str] = None
    # PK-33b (A1197 F7): Verweis auf die Fassung der Gebuehrenvereinbarung des
    # Laufs (core.customer_terms.fee_agreement_version_reference), sonst None.
    fee_agreement_reference: Optional[str] = None
    source_run_status: Optional[str] = Field(
        None,
        description=(
            "Status des Empfehlungslaufs, auf dem dieser Ausweis beruht "
            "('Final' = freigegeben, 'Draft' = vorlaeufig). Ohne dieses Feld "
            "ist ein Ausweis auf Entwurfsbasis von einem freigegebenen nicht "
            "zu unterscheiden (COST-CONTEXT-001a)."
        ),
    )
    evidence_frozen: bool = Field(
        False,
        description=(
            "True, wenn dieser Ausweis der bei der FINALISIERUNG eingefrorene "
            "Nachweis des Laufs ist und damit reproduzierbar. False heisst "
            "live gerechnet -- fuer Entwuerfe erwartet, bei einem "
            "freigegebenen Lauf ein Hinweis in `warnings` "
            "(COST-CONTEXT-001b)."
        ),
    )
    content_hash: Optional[str] = Field(
        None,
        description=(
            "SHA-256 ueber den kanonisierten Payload, nur bei "
            "`evidence_frozen=True`. Beim Lesen nachgerechnet; stimmt er "
            "nicht, wird der Snapshot verworfen statt ausgeliefert."
        ),
    )
    frozen_at: Optional[str] = Field(
        None, description="Zeitpunkt des Einfrierens (ISO), nur bei `evidence_frozen=True`."
    )
    evidence_status: Optional[
        Literal["certified", "preview", "legacy_unverified", "blocked", "pending"]
    ] = Field(
        None,
        description=(
            "Diskriminierter Nachweis-Status (COST-SNAPSHOT-BINDING-001): "
            "'certified' = eingefrorener, an Lauf/Version/Hash gebundener "
            "Nachweis; 'preview' = Entwurf, live; 'legacy_unverified' = "
            "freigegebener Lauf ohne Snapshot, live; 'blocked' = Snapshot "
            "vorhanden, aber ungueltig (keine Zahlen, siehe `evidence_error`); "
            "'pending' = keine Empfehlung/Kostenbasis."
        ),
    )
    evidence_error: Optional[str] = Field(
        None,
        description=(
            "Maschinenlesbarer Grund bei `evidence_status='blocked'`: "
            "snapshot_malformed | snapshot_schema_unsupported | "
            "snapshot_run_mismatch | snapshot_context_mismatch | "
            "snapshot_hash_mismatch."
        ),
    )
    snapshot_schema_version: Optional[int] = Field(
        None, description="Schema-Version des verifizierten Snapshots (nur 'certified')."
    )
    pending_reason_code: Optional[str] = Field(
        None,
        description=(
            "H-329 N1: maschinenlesbarer Grund, warum kein Kostenausweis gerechnet "
            "wird (z. B. FEE_SCHEDULE_CURRENCY_MISMATCH: Gebührenstaffel in anderer "
            "Währung als die Referenzwährung des Mandats)."
        ),
    )
    audit_degraded: bool = Field(
        False,
        description=(
            "True, wenn der Ausweis nicht belastbar ist (ungueltiger Nachweis "
            "oder fehlgeschlagene Berechnung) -- nie client-ready."
        ),
    )
    fidleg_basis: str
    advisory_wealth_rappen: int = 0
    invested_amount_rappen: int = 0
    product_cost_coverage_bps: int = 0
    cost_items: list[CostItem] = Field(default_factory=list)
    totals: CostTotals
    display_amounts: Optional[CostDisplayAmounts] = Field(
        None, description="H-318b: Anzeigebetraege (Zeilen = Total); None ohne berechneten Ausweis.")
    is_complete: bool = False
    has_estimates: bool = False
    warnings: list[str] = Field(default_factory=list)
    product_retrocessions: Optional[ProductRetrocessionDisclosure] = Field(
        None,
        description=(
            "Retrozession je empfohlenem Produkt (AUDIT-2026-11 P1). None, wenn der "
            "Ausweis ohne Produktbezug entstand oder vor P1 eingefroren wurde."
        ),
    )
    vat: Optional[CostVat] = Field(
        None,
        description=(
            "Mehrwertsteuer auf die Dienstleistungskosten (K-25c): Netto, MWST und "
            "Brutto je Turnus. None, wenn die Firma nicht steuerpflichtig ist."
        ),
    )

    cost_impact_over_time: Optional[CostImpactOverTime] = Field(
        None,
        description=(
            "Wirkung der Kosten über die Zeit (H-314 W4-3). None bei Ausweisen ohne "
            "Tabelle (eingefrorene Snapshot-Versionen 1 und 2, Entwurf ohne Basis)."
        ),
    )
    cost_impact_note: Optional[str] = Field(
        None, description="Satz statt Tabelle bei eingefrorenen Snapshot-Versionen 1 und 2."
    )
    fee_schedule: Optional[FeeScheduleSummary] = Field(
        None, description="Gebührenstaffel der Vereinbarung (H-314 W4-3), sonst None."
    )

    @property
    def legal_basis(self) -> str:
        """Laenderpaket X3: neutraler Lese-Alias fuer ``fidleg_basis``.

        Das Feld ``fidleg_basis`` bleibt der API-/PDF-Datenvertrag; der Alias
        ist eine Property und wird deshalb nicht serialisiert (Antworten und
        OpenAPI-Schema bleiben byte-gleich).
        """
        return self.fidleg_basis
