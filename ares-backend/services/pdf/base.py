"""PDFRenderer-Protocol + gemeinsame Daten-Strukturen.

Engine-agnostisch: Documents werden mit einer PDFRenderer-Instanz erzeugt.
Tausch der Lib (ReportLab → WeasyPrint) erfordert nur neue Klasse die
das Protocol erfuellt.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Protocol, Sequence, runtime_checkable

from jurisdictions.resolve import resolve_pack


def resolve_pdf_jurisdiction(mandate) -> str:
    """H7 N-884-02: Laendercode des Mandats fuer PDF-Texte ueber den zentralen
    Resolver (jurisdictions.resolve, NULL = Altsemantik CH) -- kein eigener
    Inline-Rueckgriff in den Textbausteinen."""
    return str(resolve_pack(mandate).code)


@dataclass(frozen=True)
class PDFContext:
    """Eingabe-Metadata fuer jedes PDF-Dokument."""

    mandate_name: str
    advisor_name: str
    report_date: date
    advisor_org: str | None = None
    audit_hash: str | None = None
    locale: str = "de-CH"
    # Sprint 9 Phase 4: Mandate-Currency fuer Report-Anzeige.
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen-Betraege, die in die
    # Daten-Bundles unten einfliessen, sind bereits in mandate.base_currency
    # berechnet (portfolio_engine._load_allocation_inputs, target_currency=
    # mandate.base_currency) -- KEINE interne CHF-Basis mehr, KEINE weitere
    # FX-Konvertierung beim Formatieren.
    base_currency: str = "CHF"
    # WP-B (2026-08-01): {jurisdiction, cma_status, message}-Dict aus
    # services.pdf.provisional_notice.resolve_pdf_provisional_notice, sonst
    # None. Nur von den 5 CMA-/Allokations-abhaengigen Dokumenttypen
    # (Anlagestrategie, Asset Allocation, Portfolio, Kostenausweis,
    # Backtest) gesetzt/gerendert -- fuer CH IMMER None (kein DB-Zugriff,
    # siehe resolve_pdf_provisional_notice).
    provisional_notice: Mapping[str, object] | None = None
    # H7 C-3: Mandatstyp und Jurisdiktion fuer den Disclaimer je Mandat
    # (services/pdf/components/static_texts.py::disclaimer_paragraphs).
    mandate_type: str | None = None
    jurisdiction: str | None = None
    # pk69c/pk69e (A1182b P1-1): Vertragsabschluss dieses Mandats belegt, d. h.
    # der KUNDE hat einen nicht geloeschten Vertrag unterschrieben
    # (recommendation_release_gate.contract_concluded_for); nur dann nennen die
    # Texte einen Auftrag, die Haftung nach Vertrag und «Ihr Vertrag».
    # Vorgabe: nicht belegt.
    contract_concluded: bool = False
    # pk69e (A1182b P1-1): der Kunde hat genau diese Strategiefassung (Soll-
    # Allokation und versiegelter Entscheid des Laufs) unterschrieben
    # (recommendation_release_gate.strategy_agreed_for). Nur dann «vereinbarte
    # Strategie/Bandbreiten»; gelesen wird ``strategy_wording_agreed``.
    strategy_agreed: bool = False
    # C-890-01 Nachtrag 4 (N-897-12): "vorvertrag" fuer kundenwirksame Berichte
    # ohne jede KYC-Bestaetigung (Entwurf vor Vertragsabschluss), sonst "none".
    watermark_mode: str = "none"
    # H-193 Fixrunde 1 (N-939-05): bei einer Ansicht durch "Lesend"
    # (watermark_mode "ansicht") der Modus, den die Fassung fuer einen
    # Mitarbeiter mit Schreibrecht haette (z. B. "unpublished"); None = final.
    view_reason: str | None = None
    # CCX P5 (Vertrag §8): Envelope-Hash/Version des versiegelten, auslieferbaren
    # Beratungsentscheids fuer den Fuss jedes Kunden-PDFs; None = kein solcher
    # Entscheid gebunden (Entwurf oder Dokument ohne Entscheid).
    decision_ref: Mapping[str, str] | None = None
    # pk69h (A1182e P3-1): Inhaltskennung (Inhalts-Hash aus den Quelldaten), die
    # das PDF im Info-Feld /Keywords traegt; das Archiv prueft sie beim Lesen
    # (services.document_archive.verified_archive_bytes). None = keine Kennung.
    archive_mark: str | None = None

    @property
    def strategy_wording_agreed(self) -> bool:
        """pk69e: «vereinbart» fuer Strategie und Bandbreiten nur mit Vertrag,
        unterschriebener Fassung und als finale Fassung (ein Entwurf oder eine
        Ansicht ist nie die unterschriebene Fassung; fail-closed)."""
        return bool(self.strategy_agreed and self.contract_concluded and self.watermark_mode == "none")


# E2E2-03: Verzehr-Hinweis fuer die Kunden-PDFs (pure Funktion, eine Quelle:
# core/depletion_display.py; Re-Export fuer bestehende Aufrufer).
from core.depletion_display import depletion_note  # noqa: E402,F401


# PK-01 (H-323 M2): Version der Anlagestrategie-Vorlage (statische Kundentexte
# in services/pdf/components/static_texts.py und produkte.py). Teil des
# Archiv-Inhalts-Hashes (document_archive.content_hash_for): ohne sie lieferte
# das Archiv nach einer reinen Textaenderung die alte Fassung als "inhalts-
# gleich" zurueck. Bei jeder sichtbaren Textaenderung erhoehen. Bereits
# archivierte und uebergebene Fassungen bleiben unveraendert gueltig.
# H-331 (27.12., zweite Fassung des Tages): Herleitung ohne Luecke und je Grund,
# Risikomass benannt, Kosten je Herkunft, Investitionsansatz je Mandatstyp,
# US-Satz eingegrenzt (vorher 2026-12-27 H-327, davor 2026-12-26 PK-01).
# H-335 (27.12., dritte Fassung): Zielgroesse statt Risikomass bei max_return,
# Vorsatz nur belegt, Gebuehrenherkunft ein Begriff, VV-/AB-Ueberpruefung,
# US-Definition aus den Produktunterlagen, Liquiditaets-/Emittentenrisiko.
# H-340 (Codex 27.12.): Gebuehrenherkunft ohne unbelegte Vereinbarung
# (Firmenvorgabe / Herkunft nicht dokumentiert), Quantile als Schwelle, VaR als Verlust.
# pk69f (A1182c, 31.12.): Unterschriftsformel je Mandatstyp (VV: «Vermoegens-
# verwalter»), Risikofragebogen 9 pt, Vertragswortlaut nur mit Kundennachweis.
ANLAGESTRATEGIE_TEMPLATE_VERSION = "ares.anlagestrategie.pdf.2026-12-31"


def _stored_constraints(effective_constraints: object) -> dict | None:
    import json

    data = effective_constraints
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data or "{}")
        except (TypeError, ValueError):
            return None
    return data if isinstance(data, dict) else None


def optimization_disclosure_state(effective_constraints: object) -> str:
    """Herleitung der gespeicherten Allokation (``effective_constraints_json``
    der TargetAllocation, als JSON-Text oder dict). Liest nur gespeicherte
    Entscheide; was nicht belegt ist, ergibt ``unknown`` (neutraler Satz).
    Rueckgabewerte = static_texts.OPTIMIZATION_* (H-327 P1-1, H-331)."""
    data = _stored_constraints(effective_constraints)
    if data is None:
        return "unknown"
    method = str(data.get("active_method") or "")
    if method == "house_matrix":
        return "house_only"
    if method == "fallback_house_matrix":  # H-331 N6: Optimierung lief, verworfen
        return "house_fallback"
    if method == "manual_override":
        return "manual"
    basis = data.get("optimization_model_basis")
    resampling = basis.get("resampling") if isinstance(basis, dict) else None
    if method != "stochastic" or not isinstance(resampling, dict):
        return "unknown"
    decision = str(resampling.get("decision") or "")
    prior = resampling.get("house_prior")
    significance = resampling.get("significance")
    reason = ""
    if decision.startswith("house_prior") and isinstance(prior, dict):
        reason = str(prior.get("reason") or "")
    elif isinstance(significance, dict):
        reason = str(significance.get("reason") or "")
    if reason in ("identical_to_house_anchor", "within_solver_tolerance_of_house_anchor"):
        return "no_deviation"
    if decision == "house_prior":
        if reason == "not_significantly_worse_than_house":
            return "house_prior"
        if reason == "disclosure_disabled":
            return "house_prior_untested"
        return "unknown"
    # H-331 N1: ohne Validierungswuerfel gab es keine Pruefstichprobe.
    if decision == "house_prior_fail_closed" or (
            decision == "house_matrix" and reason == "no_validation_cube"):
        return "house_kept_unverified"
    if decision in ("house_prior_guard", "house_matrix"):
        return "house_kept"
    if decision == "optimizer" and isinstance(significance, dict):
        if significance.get("decision_level") == "risk_measure_only":
            return "optimizer_risk_measure"
        return "optimizer_significant"
    if decision == "optimizer_untested":  # H-331 N4: Grund wie gespeichert
        if reason == "test_disabled":
            return "optimizer_untested_disabled"
        if reason in ("no_house_anchor", "invalid_house_anchor", "house_anchor_not_projectable"):
            return "optimizer_untested_no_anchor"
        return "optimizer_untested"
    return "unknown"


def optimization_objective_mode(effective_constraints: object) -> str | None:
    """H-331 N5: gespeicherte Zielfunktion der Allokation
    (``optimization_model_basis.objective.mode``, dieselbe Quelle wie
    services.advisory_report.strategy_objective_text). ``goal_shortfall`` ist
    kein Risikomass und ergibt None."""
    data = _stored_constraints(effective_constraints)
    basis = data.get("optimization_model_basis") if data else None
    objective = basis.get("objective") if isinstance(basis, dict) else None
    mode = objective.get("mode") if isinstance(objective, dict) else None
    if not isinstance(mode, str) or not mode or mode == "goal_shortfall":
        return None
    return mode


@dataclass(frozen=True)
class AnlagestrategieData:
    """Daten-Bundle fuer Anlagestrategie-PDF (Sprint 11 vollumfaenglich).

    Replikat-Datenstruktur fuer Frontend-Vorlage buildAnlagestrategieDocHtml.
    Felder mit Default = Optional (Sektion wird ausgelassen wenn leer).
    """

    target_allocation_bps: Mapping[str, int]
    """{'equities': 4000, 'bonds': 3000, ...} - Bucket-Allokation in bps"""

    cma_expected_return_bps: int
    """Erwartete Portfolio-Rendite in bps p.a."""

    cma_expected_vol_bps: int
    """Erwartete Portfolio-Volatilitaet in bps p.a."""

    horizon_years: int
    """Anlagehorizont"""

    monte_carlo_stats: Mapping[str, float] | None = None
    """Optional: {'p10': ..., 'p50': ..., 'p90': ...} - End-Wealth-Statistik"""

    optimizer_reasoning: str | None = None
    """Optional: Klartextliche Begruendung der SAA"""

    risk_profile_label: str | None = None
    """Optional: 'Ausgewogen', 'Wachstum', etc."""

    # ---- Sprint 11: erweiterte Felder fuer Frontend-Vorlagen-Replikation ----

    mandate_number: str | None = None
    """Mandat-Nummer fuer Header-Rechts."""

    advisory_wealth_rappen: int | None = None
    """Beratungsvermoegen in Rappen fuer Header + Soll-Tabelle-Total."""

    risk_score_x10: int | None = None
    """Risk-Score 0-100 fuer interne Herleitung; im Kunden-PDF nicht anzeigen."""

    risk_is_overridden: bool = False
    """True, wenn das Risikoprofil manuell uebersteuert wurde."""

    risk_override_reason: str | None = None
    """Dokumentierte Begruendung fuer eine manuelle Risikoprofil-Uebersteuerung."""

    investment_horizon_years: int | None = None
    """Anlagehorizont aus Risk-Assessment (kann von horizon_years abweichen)."""

    mandate_type: str | None = None
    """'Anlageberatung' | 'Vermoegensverwaltung' | etc. fuer Risikoprofil-Box."""

    knowledge_services: Mapping[str, bool] = field(default_factory=dict)
    """{'Anlageberatung': True, 'Verwaltung': False} — Eignungspruefung."""

    knowledge_instruments: Mapping[str, bool] = field(default_factory=dict)
    """{'Aktien': True, 'Anleihen': True, 'Derivate': False}."""

    bucket_bands_bps: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    """{'equities': (min_bps, max_bps), ...} fuer Toleranzbaender-Spalte."""

    bucket_amounts_rappen: Mapping[str, int] = field(default_factory=dict)
    """{'equities': target_amount_rappen, ...} fuer Betrag-Spalte.

    Live-Test 2026-11 H2/H3: Betraege auf der Strategiebasis
    (``strategy_base_rappen``), auf die sich die SAA-Gewichte beziehen."""

    strategy_base_rappen: int | None = None
    """Strategiebasis = Beratungsvermoegen minus externe Liquiditaetsreserve
    (Engine: ``strategy_base_rappen``). None = keine Reserve-Angabe."""

    external_reserve_rappen: int = 0
    """Ausserhalb der Anlagestrategie gehaltene Liquiditaetsreserve; wird als
    eigene Zeile ausgewiesen, damit die Betraege auf das Beratungsvermoegen
    summieren."""

    strategy_basis_note: str | None = None
    """N-858-2: Hinweis, wenn das aktuelle Beratungsvermoegen vom Vermoegen bei
    Generierung der Strategie abweicht (Betraege beziehen sich auf letzteres)."""

    sub_allocations: list = field(default_factory=list)
    """SAA-Subanlageklassen (nicht Produktmix): dicts mit asset_class
    (Bucket-Key), sub_asset_class, target_weight_bps, target_amount_rappen."""

    products: list = field(default_factory=list)
    """ISIN-Produkt-Liste. Jedes Element ist dict mit:
    name, isin, asset_class, sub_asset_class, target_weight_bps,
    target_amount_rappen, currency, ter_bps, provider."""

    recommendation_status: str | None = None
    """PDF-RUN-RESOLVER-001: 'keine aktuelle Produktempfehlung', wenn zur
    aktuellen TargetAllocation kein Final-/Draft-Run existiert (products
    ist dann leer); sonst None."""

    goal_analysis: list = field(default_factory=list)
    """Goal-Analysis-Liste. Jedes Element ist dict mit:
    rank, label, achievement_score (0-100), target_text."""

    max_drawdown_bps: int | None = None
    """Max Drawdown aus Stress-Tests."""

    var_95_bps: int | None = None
    """Value-at-Risk 95% (1-Jahr)."""

    median_cagr_bps: int | None = None
    """Median CAGR aus MC-Simulation."""

    # ---- Sprint 14: Cover-Seite Daten ----
    client_address_lines: list[str] = field(default_factory=list)
    """Klient-Adress-Zeilen fuer Cover, dynamisch aus Kundendaten."""
    client_phone: str | None = None

    # ---- Sprint 14 Phase 2: Eignungspruefung Frage-Antwort ----
    risk_answers: list = field(default_factory=list)
    """Liste von RiskAssessmentAnswer-Dicts mit question_number,
    answer_label, answer_points fuer FINMA-konforme Eignungspruefung."""

    # ---- Vermoegensuebersicht ----
    advisory_positions: list = field(default_factory=list)
    """Beratungsvermoegen-Positionen mit asset_class, sub_asset_class,
    current_amount_rappen fuer hierarchische Vermoegensuebersicht."""
    other_wealth_positions: list = field(default_factory=list)
    """Anderes Vermoegen (Hypothek, externe Immobilien, BVG/3a, etc.)."""

    # ---- Cashflows + Goals (Seite 12 der Vorlage) ----
    cashflow_events: list = field(default_factory=list)
    # pk69e (A1182b P2-5): Abfluesse (z. B. Lebenshaltung) aus derselben Quelle
    # wie die Projektion -- vorher fehlten sie und die Seite sagte «nichts erfasst».
    cashflow_outflows: list = field(default_factory=list)
    """Liste von Cashflow-Events mit name, recurrence, start_label,
    amount_rappen."""
    goals_list: list = field(default_factory=list)
    """Liste von Goals mit name, category, recurrence, start_label,
    amount_rappen oder target_pct."""

    # ---- IST-Allokation fuer 2-Donut-Vergleich ----
    current_allocation_bps: Mapping[str, int] = field(default_factory=dict)
    """{'equities': 3868, ...} aus IST-Bestand (Ausgangslage)."""

    allocation_preferences: Mapping[str, object] = field(default_factory=dict)
    """Gespeicherte Anlagepraeferenzen aus TargetAllocation.preferences_json."""

    # ---- Stage 7 (Stochastic Goal Engine): persistierte Achievability + Limiting-Factor ----
    limiting_factor: str | None = None
    """Aus TargetAllocation.limiting_factor (Stages 2/3). Einer der Codes
    risikoprofil / liquiditaetsreserve / bandbreite / zielkonflikt /
    solver_konvergenz, oder None wenn nicht klassifiziert."""
    goal_achievability: list = field(default_factory=list)
    """Aus TargetAllocation.goal_achievability_json (Stage 3). Liste von
    Dicts mit goal_id, label, target_kind/goal_type, probability, status,
    hardness. Leer wenn keine quantifizierbaren Goals oder Stage 3 nicht
    aktiv (house_matrix-Modus ohne Solver-Lauf)."""
    goal_shortfall: list = field(default_factory=list)
    """R-00d (H-307 Q4): je Ziel goal_id, rank, label, M-3-Statusfelder und
    ``goal_shortfall`` (Eintrag des gebundenen Fehlbetrags-Snapshots,
    core/goal_metric_contract.goal_shortfall_entries; None = nicht verfuegbar).
    Leer = kein Snapshot gespeichert."""

    # ---- Roadmap #57/#58 (Standpunkt 2026-08-07): SOLL/IST-Vergleich +
    # Risiko-Kennzahlen ins PDF. Im Frontend (Roadmap #35-38) laengst da,
    # im gedruckten Beratungsprotokoll bisher nicht -- alle Werte kommen aus
    # demselben engine_payload["monte_carlo"], das die PDF-Erzeugung ohnehin
    # schon fuer die SOLL-Risiko-Metriken-Sektion laedt (kein zweiter,
    # teurer Engine-Lauf noetig).

    current_goal_analysis: list = field(default_factory=list)
    """IST-Pendant zu goal_analysis -- gleiche Struktur (u.a. goal_id, label,
    median_achievement_pct, pessimistic_shortfall_rappen), aber gegen die
    heutige IST-Allokation simuliert statt gegen die SOLL-Strategie."""

    target_median_end_rappen: int | None = None
    target_p90_end_rappen: int | None = None
    target_p10_end_rappen: int | None = None
    """Endwerte der SOLL-Monte-Carlo-Pfade (target_p50/p90/p10_series_rappen,
    letztes Jahr) INKLUSIVE der externen Reserve, die die Optimizer-Simulation
    aus dem investierten Kapital herausrechnet -- Backend rechnet sie fuer die
    Anzeige wieder dazu (identisch zur Frontend-Logik in aaShowProjection())."""

    current_median_end_rappen: int | None = None
    current_p90_end_rappen: int | None = None
    current_p10_end_rappen: int | None = None
    """Endwerte der IST-Monte-Carlo-Pfade -- OHNE Reserve-Aufschlag (die
    externe Reserve ist ein SOLL-Strategie-Konzept, nicht IST-Bestandsgroesse)."""

    current_annualized_return_p50_bps: int | None = None
    """IST-Pendant zu median_cagr_bps (oben, bereits bestehend -- das ist
    target_annualized_return_p50_bps aus derselben Monte-Carlo-Quelle)."""

    target_volatility_1y_bps: int | None = None
    current_volatility_1y_bps: int | None = None
    projection_end_year_label: str | None = None
    """H9 Nachtrag 3: letztes Jahreslabel der Monte-Carlo-Pfade (Stand nach
    dem letzten inklusiven Jahr); das PDF zeigt es als "Ende JJJJ" wie die App."""
    """1-Jahres-Volatilitaet aus der Monte-Carlo-Pfadsimulation (NICHT
    identisch zu cma_expected_vol_bps oben, das die theoretische CMA-Vola
    ist -- hier die tatsaechlich simulierte Pfad-Statistik, Basis fuer die
    Sharpe-Ratio)."""

    target_depletion_note: str | None = None
    current_depletion_note: str | None = None
    longevity: dict | None = None  # W4-4: projection_horizon.longevity des Laufs (Saetze vom Server)
    horizon_sentence: str | None = None  # H-330 H2: projection_horizon.sentence (erste Zeile wie im Bericht)
    """E2E2-03 / H-325 N3: "Vermögen aufgebraucht bis Ende JJJJ" (bzw. "Finanzierungslücke ab
    JJJJ"), wenn der mittlere Verlauf (P50) unter null faellt -- gleiche Regel
    wie die App (advisor-guidance.js ``depletionYear``). Dann sind Median-
    Rendite, Drawdown und Sharpe nicht aussagekraeftig (sonst -100 %)."""

    risk_free_bps: int | None = None
    """K-25a: risikofreier Satz der Sharpe-Ratio = Liquiditaetsrendite der CMA
    des Berechnungslaufs (monte_carlo.risk_free_bps). Kein Festwert: ohne Satz
    weist das PDF keine Sharpe-Ratio aus und nennt den Grund."""
    risk_free_source: str | None = None
    risk_free_missing_reason: str | None = None
    forecast_cost_note: str | None = None
    forecast_cost_status: str | None = None
    """H-310c: Status der Kostenbasis des Laufs (``net_of_mandate_fees`` /
    ``gross_before_mandate_fees``); das Glossar folgt ihm."""
    """R-00c (H-307 Q2): Kostenbasis der Simulation (monte_carlo.cost_basis,
    derselbe Text wie App und Bericht). None = Altpayload: Brutto-Hinweis."""
    forecast_comparison_label: str | None = None  # H-316: Vergleich IST gegen SOLL (Server-Text)

    # ---- BAND-DEVIATION-REASON-REQUIRED-001 ----
    band_house_deviations: list = field(default_factory=list)
    """Buckets, deren Mandatsbandbreite die Hausmatrix-Bandbreite verlaesst:
    dicts mit bucket, bucket_label, house_min_bps, house_max_bps,
    mandate_min_bps, mandate_max_bps (advisor_band_house_deviations)."""
    band_house_profile: str | None = None
    """Hausmatrix-Profil, gegen das abgeglichen wurde."""
    band_deviation_reason: str | None = None
    """Dokumentierte Begruendung der Abweichung (bandDeviationReason)."""

    # ---- H-311 WM-01 ----
    tail_distribution_state: str | None = None
    """Verteilungsform der Simulation (static_texts.tail_distribution_state:
    tail | partial | lognormal | unknown) fuer das Kennzahlen-Glossar.
    None = nicht belegt (neutraler Satz)."""

    # ---- H-327 ----
    optimization_state: str | None = None
    """Herleitung der Allokation (optimization_disclosure_state oben
    aus effective_constraints_json). None = nicht belegt (neutraler Satz)."""

    # ---- H-331 ----
    optimization_objective_mode: str | None = None
    """Gespeicherte Zielfunktion (optimization_objective_mode; H-335 F1:
    Risikomass oder Zielgroesse)."""
    optimization_objective_label: str | None = None
    """Kundenetikett des Risikomasses (config.OBJECTIVE_CUSTOMER_LABELS zum
    gespeicherten objective.mode); None = nicht genannt."""
    forecast_fee_origin: str | None = None
    """Herkunft der abgezogenen Mandatsgebuehren (monte_carlo.cost_basis.
    fee_origin, core/fee_agreement.FEE_ORIGIN_*); None = nicht belegt."""

    # ---- PK-01 ----
    template_version: str | None = ANLAGESTRATEGIE_TEMPLATE_VERSION
    """Vorlagenversion der statischen Texte (Teil des Archiv-Hashes)."""


@dataclass(frozen=True)
class VertragData:
    """Sprint 12: Vertrags-PDF Daten-Bundle (ContractDocument)."""
    document_title: str = "Beratungsdokument"
    document_type: str | None = None
    praeambel: str = ""
    haftungsklausel: str = ""
    sondervereinbarungen: str | None = None
    # H-179 V-1: Ort ist Pflichtfeld ohne Vorgabewert (frueher "Zürich").
    ort_unterzeichnung: str = ""
    vereinbarungs_datum: str = ""
    mandate_number: str | None = None
    advisory_wealth_rappen: int | None = None
    # H-179 V-1: Klauseln der Vertragsvorlage (Bezeichnung, freigegebener Text
    # oder None = Text der Firma ausstehend) -- nur beim Beratungsvertrag.
    contract_clauses: tuple = ()
    contract_catalog_version: str | None = None
    contract_template_hash: str | None = None
    # N-927-07: Herkunft (ContractDocument-ID des Quelldokuments), Archivnachweis.
    source_document_id: str | None = None


@dataclass(frozen=True)
class KundeninformationData:
    """H8 C-2 (Compliance-Audit 2026-11-07): Kundeninformation nach Art. 8/9
    FIDLEG. Alle Angaben zum Finanzdienstleister stammen aus den rechtlichen
    Angaben des Tenants (keine Vorbelegung); Kosten, Retrozessionen,
    wirtschaftliche Bindungen und Marktangebot aus den bestehenden Daten.
    ``template_version`` geht in den Inhalts-Hash ein -- eine Textaenderung der
    Vorlage braucht eine neue Version (sonst liefert das Archiv die alte
    Fassung)."""

    template_version: str
    legal_profile_revision: int
    legal_profile_hash: str
    provider_lines: tuple = ()
    """(Bezeichnung, Wert)-Paare: Firma, Adresse, Kontakt, Taetigkeitsfeld,
    Aufsichtsstatus, Aufsichtsbehoerde/-organisation, Register."""
    ombudsman_name: str = ""
    ombudsman_address: str = ""
    mandate_number: str | None = None
    mandate_type: str = ""
    cost_lines: tuple = ()
    """(Bezeichnung, Wert)-Paare aus dem Ex-ante-Kostenausweis; leer =
    noch kein Kostenausweis (Hinweis wird gedruckt)."""
    cost_note: str = ""
    retrocession_lines: tuple = ()
    economic_ties: tuple = ()
    market_offer_lines: tuple = ()
    depot_bank: str | None = None
    document_kind: str = "kundeninformation"
    # H-179 D-1 (Art. 19 DSG): (Bezeichnung, freigegebener Text der Firma).
    privacy_lines: tuple = ()
    # H-179 R-1: Zuwendungen der Depotbank (sachliche Wiedergabe der Angabe).
    depot_bank_inducement_lines: tuple = ()
    # N-935-03 (H-187): Kostenteil ohne vereinbarte Dienstleistungsgebuehr ->
    # Entwurf (Router: Wasserzeichen, nie archiviert).
    fee_agreement_missing: bool = False


@dataclass(frozen=True)
class ContractSignoffData:
    """Final customer sign-off for the documented advisory decision."""

    mandate_number: str | None = None
    advisory_wealth_rappen: int | None = None
    risk_profile_label: str | None = None
    risk_is_overridden: bool = False
    risk_override_reason: str | None = None
    strategy_name: str | None = None
    strategy_method: str | None = None
    limiting_factor: str | None = None
    target_allocation_bps: Mapping[str, int] = field(default_factory=dict)
    bucket_bands_bps: Mapping[str, Sequence[int]] = field(default_factory=dict)
    sub_allocations: list = field(default_factory=list)
    portfolio_orientation: str | None = None
    consultation_summary: list = field(default_factory=list)
    final_recommendation: str | None = None
    client_acknowledgements: list[str] = field(default_factory=list)
    # BAND-DEVIATION-REASON-REQUIRED-001: Abweichung vom Eignungsrahmen des
    # Risikoprofils (Mandatsbandbreite ausserhalb der Hausmatrix) + Begruendung.
    band_house_deviations: list = field(default_factory=list)
    band_house_profile: str | None = None
    band_deviation_reason: str | None = None
    # KN7 (H-181, CTO-Nachtrag Punkt 1): Pruefgrundlage aus dem Suitability-
    # Audit (services/suitability_audit). Die Bestaetigungstexte richten sich
    # danach (services/pdf/components/compliance_audit.customer_suitability_text);
    # ohne Angabe gilt «Pruefgrundlage nicht dokumentiert», nie «geprueft».
    suitability_basis: str | None = None
    suitability_is_compliant: bool | None = None
    suitability_audit_degraded: bool = False
    # pk69f (A1182c P2-5): dieselbe Rechenbasis wie die Anlagestrategie
    # (routers/pdf_reports._strategy_presentation_amounts). Die Zielbetraege der
    # Anlageklassen beziehen sich auf die Strategiebasis (Beratungsvermoegen
    # ohne Liquiditaetsreserve); vorher rechnete S. 3 auf dem Beratungsvermoegen,
    # S. 4 auf der Strategiebasis. None = keine Angabe (Basis = Beratungsvermoegen).
    bucket_amounts_rappen: Mapping[str, int] = field(default_factory=dict)
    strategy_base_rappen: int | None = None
    external_reserve_rappen: int = 0


@dataclass(frozen=True)
class PortfolioData:
    """Sprint 11 Phase 6: Portfolio-PDF Daten-Bundle.

    Fokus auf konkrete Positionen mit Soll-vs-IST + Drift.
    """
    mandate_number: str | None = None
    advisory_wealth_rappen: int | None = None
    positions: list = field(default_factory=list)
    """Liste von Position-Dicts mit: name, isin, asset_class, sub_asset_class,
    target_weight_bps, current_weight_bps, drift_bps,
    target_amount_rappen, current_amount_rappen, currency,
    ter_bps, provider."""


@dataclass(frozen=True)
class ProtokollData:
    """Beratungsprotokoll-PDF Daten-Bundle.

    Dokumentiert Advisory-Log, getroffene Entscheide und naechste Schritte.
    """
    mandate_number: str | None = None
    advisory_wealth_rappen: int | None = None
    entries: list = field(default_factory=list)
    """Liste von AdvisoryLog-Dicts mit entry_date, entry_type, title,
    description, decision, status."""
    latest_recommendation_summary: str | None = None
    conflict_messages: list = field(default_factory=list)
    """Stage 7: severity='conflict'-Messages aus
    optimizer_reasoning_json/classify_messages. Werden bei Vorhandensein
    am Protokoll-Ende als Pflichthinweis fuer FINMA-Audit angehaengt."""

    # Bug-#13b (2026-06-08): Vom Berater pro Mandat ausgewaehlte Bausteine
    # aus der Bibliothek (PR #244/#245). Liste von Dicts mit den Keys
    # title (str), content_md (str), category (str|None), sort_order (int),
    # custom_override_md (str|None). Wenn vorhanden, rendert das Protokoll-
    # PDF einen eigenen 'Bausteine'-Abschnitt vor dem Konflikt-Hinweis.
    selected_bausteine: list = field(default_factory=list)

    # RISK-PROFILE-SIGNOFF-001 (2026-10-20): Signoff-/Decision-Referenz des
    # aktuellen Risikoprofils -- identische Zeilen wie im Risikoprofil-PDF.
    risk_signoff_state: str | None = None
    risk_signoff_id: str | None = None
    risk_signoff_hash: str | None = None
    risk_signoff_lines: tuple = ()

    # KNOWLEDGE-GAP-ASSET-CLASS-001 (2026-10-21): SAA-Anlageklassen ohne
    # dokumentierte Kenntnis/Aufklaerung (Reason-Code KNOWLEDGE_GAP_ASSET_CLASS).
    # Reiner Hinweis -- die Allokation wurde dadurch nicht veraendert.
    knowledge_gap_hints: list = field(default_factory=list)

    # H8 Luecke 10 (ZGB): erfasste Vertretungen/Verfuegungsberechtigungen als
    # Hinweiszeilen (dokumentarisch). Leer = keine erfasst (kein Abschnitt).
    representation_lines: tuple = ()

    # E2a Nachhaltigkeitspraeferenzen (Dok. 106): Zeilen (Label, Wert) und
    # Hinweise (was im Portfolio heute nicht beruecksichtigt wird, Review).
    # state: Pflichtzustand (core/sustainability_preference.py::STATES).
    sustainability_state: str | None = None
    sustainability_lines: tuple = ()
    sustainability_notes: tuple = ()

    # H-179 P-1 (Art. 15 FIDLEG): Abschnitte der Anlageberatung. ``None`` beim
    # Mandatstyp ohne Pflicht; sonst (Bezeichnung, Text) bzw. Hinweiszeilen.
    advice_sections_required: bool = False
    client_needs: str | None = None
    recommendation_reasons: str | None = None
    rationale_recorded_at: str | None = None
    warnings_given: tuple = ()
    information_given: tuple = ()


@dataclass(frozen=True)
class CostDisclosurePDFData:
    """FIDLEG Art. 8/9 Ex-ante Kostenausweis als Standalone-PDF.

    payload ist 1:1 das dict aus services.cost_disclosure.build_cost_disclosure
    (Single-Source-of-Truth mit JSON-Endpoint + DepotCheck-PDF-Subsection +
    Aggregator-Sektion). Das standalone PDF wrappt das gleiche Component
    services.pdf.components.kostenausweis.build_kostenausweis_flowables.
    """
    mandate_number: str | None = None
    advisory_wealth_rappen: int = 0
    payload: Mapping[str, object] = field(default_factory=dict)
    # H-179 R-1: Zuwendungen der Depotbank (nur bei freigegebener, gueltiger Angabe).
    depot_bank_inducement_lines: tuple = ()


@dataclass(frozen=True)
class DepotCheckData:
    """Depotcheck-PDF Daten-Bundle fuer die reine SOLL-Analyse."""
    mandate_number: str | None = None
    total_advisory_wealth_rappen: int = 0
    target_allocation_bps: Mapping[str, int] = field(default_factory=dict)
    bucket_bands_bps: Mapping[str, Sequence[int]] = field(default_factory=dict)
    sub_allocations: list = field(default_factory=list)
    risk_profile_label: str | None = None
    risk_metrics: Mapping[str, object] = field(default_factory=dict)
    # Bucket-Drift (IST vs SOLL)
    buckets: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    """{'equities': {label, ist_bps, soll_bps, drift_bps, band_min_bps,
                     band_max_bps, in_band, ist_rappen}, ...}"""
    # Aggregierte Exposures
    country_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    sector_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    currency_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    soll_country_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    soll_sector_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    soll_currency_exposure_bps: Mapping[str, int] = field(default_factory=dict)
    concentration_hhi: Mapping[str, int] = field(default_factory=dict)
    # H-310b A2: HHI nur ueber den zugeordneten Teil und dessen Abdeckung (bps).
    concentration_hhi_assigned: Mapping[str, int] = field(default_factory=dict)
    concentration_hhi_coverage_bps: Mapping[str, int] = field(default_factory=dict)
    soll_concentration_hhi: Mapping[str, int] = field(default_factory=dict)
    """{country, sector, currency, top_positions} → HHI 0-10000"""
    # Top-Positionen
    top_positions: list = field(default_factory=list)
    """Liste mit product_name, isin, asset_class, sub_asset_class, currency,
    amount_rappen, weight_bps, ter_bps."""
    # Fund-Charakteristika (gewichtet)
    weighted_ter_bps: int = 0
    weighted_duration_years_x10: int = 0
    weighted_esg_score_x10: int = 0
    covered_share_bps: int = 0
    """Anteil Positionen mit gepflegtem TER/Duration/ESG (für Confidence)."""
    # Liquiditäts-Profil
    liquidity_profile_bps: Mapping[str, int] = field(default_factory=dict)
    """{daily_bps, weekly_bps, monthly_bps, illiquid_bps, unknown_bps}."""
    # Stress-Replays
    stress_scenarios: list = field(default_factory=list)
    """Liste mit id, label, period, cumulative_return_bps, max_drawdown_bps,
    recovery_months, annual_breakdown."""
    # H-294: Hinweis statt Stresstabelle, solange nicht fuer Kunden freigegeben.
    stress_note: str | None = None
    # H-306 Rest 1: gebundener Waehrungshinweis der Stresszahlen (Referenzwaehrung,
    # nicht umrechenbare Szenarien); fehlt er (aeltere gebundene Inputs), gilt der
    # Hinweis «nicht umgerechnet».
    stress_currency_note: str | None = None
    # Auto-Warnings
    warnings: list[str] = field(default_factory=list)
    # K3 / N-915-06: Titel ausserhalb der Empfehlung (Depotcheck ``fremdbestand``).
    external_holdings: list = field(default_factory=list)
    # K3 / N-937-02: Titel der Empfehlung, die dabei ohne erfassten Bestand 0 zaehlen.
    recommendation_zero_titles: list = field(default_factory=list)
    cost_disclosure: Mapping[str, object] = field(default_factory=dict)
    # H-316: Kostenvergleich IST (Anbietergebuehr) gegen SOLL (Kostenausweis).
    cost_comparison: Mapping[str, object] | None = None
    performance: Mapping[str, object] = field(default_factory=dict)
    qualitative_assessment: str | None = None
    # DEPOT-E2E-SNAPSHOT-001: Identitaet des gespeicherten Depot-Checks, aus
    # dem die bestandsabhaengigen Teile stammen (gleich wie im JSON).
    analysis_snapshot_id: str | None = None
    snapshot_id: str | None = None
    snapshot_hash: str | None = None
    as_of: str | None = None
    # H-306 AUD-DC-07: Bestandsstichtag (aeltester Stichtag des Bestands) und
    # Hinweis, wenn er aelter ist als die Depot-Policy erlaubt. ``as_of`` ist
    # der Bewertungsstichtag (Kurse/FX), nicht der Bestand.
    holdings_as_of: str | None = None
    holdings_age_note: str | None = None
    result_hash: str | None = None
    # True nur fuer Mandate ohne erfassten Depotbestand: reine SOLL-Analyse
    # ohne Snapshot-Bindung, im PDF sichtbar gekennzeichnet.
    without_holdings: bool = False
    # KN4-B / E2E4-04: ein Depot ist als Vermoegensposition erfasst (Aufteilung
    # je Anlageklasse), aber kein Bestand je Titel -- dann nie "kein Depot erfasst".
    depot_position_recorded: bool = False
    # H-306 AUD-DC-02: Teil «Ihr heutiges Depot» aus dem gespeicherten
    # Depot-Check (``analysis["result"]``): Depotwert, IST-Positionen, IST-TER
    # mit Abdeckung, Herkunft der Waehrungszuordnung, IST-Stress (nur mit
    # Kundenfreigabe) und die Hinweise des Depot-Checks (IST) getrennt von den
    # Datenqualitaetshinweisen des Vorschlags.
    depot_value_rappen: int | None = None
    # [INT] 3c (#1148 x #1149 AUD-DC-03): Basis der Zielbetraege aus
    # ``vermoegensbasis.investierbares_vermoegen_rappen`` (Zielquote x Basis =
    # Zielbetrag); ohne Feld (aeltere Analyse) die Summe der Zielbetraege.
    target_basis_rappen: int | None = None
    # [INT] 3c (CIO 24.12.): ``vermoegensbasis_ueberleitung`` des Depot-Checks.
    wealth_basis_lines: list = field(default_factory=list)
    # H-310b A2: Ueberleitung je Vermoegensposition (services.depot_check.wealth_basis_breakdown)
    wealth_basis_breakdown_lines: list = field(default_factory=list)
    ist_top_positions: list = field(default_factory=list)
    ist_weighted_ter_bps: int | None = None
    ist_currency_source_bps: Mapping[str, int] = field(default_factory=dict)
    ist_stress_scenarios: list = field(default_factory=list)
    ist_stress_note: str | None = None
    # [INT] 3c (#1148 x #1150 Rest 1): Waehrungsbasis der IST-Stresszahlen und
    # die mangels Kursen nicht ausgewiesenen Szenarien (wie die SOLL-Tabelle).
    ist_stress_currency_note: str | None = None
    # IST aus Zielbetraegen abgeleitet (``ist_basiert_auf_soll`` /
    # ``ist_teilweise_abgeleitet``): keine IST-Zahl drucken.
    ist_unavailable: bool = False
    soll_hidden: bool = False
    depot_warnings: list[str] = field(default_factory=list)
    # DEPOT-E2E-SNAPSHOT-001 (c): Hinweis, wenn die im Depot-Check gebundenen
    # Kosten-/Benchmark-/Stress-Inputs vom Live-Stand abweichen ("Stand vom").
    inputs_note: str | None = None
    # H-314 W4-5 / W4-6: gespeicherte Kennzahlbloecke des Depot-Checks
    # (Tracking Error ex ante, Bonitaet der Obligationen); None = Version vor 3.
    tracking_error_exante: dict | None = None
    bond_credit_quality: dict | None = None
    # H-318b P1-5: gespeicherter Depot-Check, der heutige Bestand weicht ab
    # («Stand der Analyse vom ...; der Bestand hat sich seither geändert»).
    holdings_changed_note: str | None = None
    # H-318b P1-6/P2-6: Punktband-Erklaerung (dieselben Saetze wie in der App).
    band_notes: list[str] = field(default_factory=list)
    # H-318b (A318b2): Depotbasis bzw. Grund ohne Umrechnung, unter der IST-Tabelle.
    depot_basis_note: str | None = None
    # H-318b P2-2: Anzeige der IST-Tabelle (services.depot_check.ist_bucket_display).
    ist_display: Mapping[str, object] | None = None
    # H-314 W4-1: gespeicherter Block der hypothetischen Szenarien (None =
    # Version vor 3) und die CHF-Ereignisse E1/E2 (SOLL aus dem gebundenen
    # Stress-Input, IST aus dem Snapshot; None = nicht freigegeben/nicht gebunden).
    hypothetical_stress: dict | None = None
    chf_events_soll: dict | None = None
    chf_events_ist: dict | None = None
    chf_events_note: str | None = None


@dataclass(frozen=True)
class RisikoprofilData:
    """Daten-Bundle fuer Risikoprofil-PDF (FINMA W305.02/W305.03)."""

    risk_profile_label: str
    risk_capacity_score: int
    risk_tolerance_score: int
    risk_score_x10: int | None = None
    mandate_number: str | None = None
    advisory_wealth_rappen: int | None = None
    mandate_type: str | None = None
    knowledge_services: Mapping[str, bool] = field(default_factory=dict)
    knowledge_instruments: Mapping[str, bool] = field(default_factory=dict)
    risk_answers: list = field(default_factory=list)
    experience_years: int = 0
    # H285-04: gespeichertes Horizont-Label (Frage 8); der Kopf zeigt dessen
    # Fragebogen-Wortlaut (z. B. «3 bis 5 Jahre»). experience_years ist nur der
    # Matrix-Stuetzwert (Rueckfall fuer Altaufrufe ohne Label).
    investment_horizon_label: str | None = None
    suitability_note: str = ""
    # H285-05: True = der Satz der Beraterdokumentation wird aus den
    # gedruckten Antworten abgeleitet (vollstaendig / teilweise / keine Angabe
    # zu Kenntnissen und Erfahrungen) statt fest behauptet.
    suitability_note_from_answers: bool = False
    is_overridden: bool = False
    # H285-07: bei einer Uebersteuerung das aus dem Fragebogen BERECHNETE Profil
    # (final_profile); risk_profile_label ist dann das uebersteuerte, wirksame.
    calculated_profile_label: str | None = None
    override_reason: str | None = None
    override_client_confirmed: bool | None = None
    override_warning_delivered: bool | None = None
    # RISK-OVERRIDE-WRITE-BOUNDARY-001 Restbefund B (2026-10-19): Referenz auf
    # die wirksame RiskOverrideDecisionV1. verified = Hash der Decision-Zeile
    # beim Rendern neu berechnet und mit Pointer + gespeichertem Hash
    # abgeglichen (None = kein Decision-Nachweis, Altbestand).
    override_decision_id: str | None = None
    override_decision_hash: str | None = None
    override_decision_verified: bool | None = None
    # RISK-PROFILE-SIGNOFF-001 (2026-10-20): Zustand + Referenz des aktuellen
    # RiskProfileSignoffV1 (services/risk_profile_signoff.py::build_signoff_
    # view). signoff_lines = dieselben (Label, Text)-Zeilen wie im
    # Beratungsprotokoll-PDF.
    signoff_state: str | None = None
    signoff_id: str | None = None
    signoff_hash: str | None = None
    signoff_lines: tuple = ()
    # RISK-CAPACITY-PLAUSIBILITY-001: neutraler Berater-Satz, wenn die
    # Fragebogen-Angaben den erfassten Finanzdaten widersprechen.
    capacity_plausibility_note: str = ""
    # H-179 E-1 (W033): (Titel, freigegebener Text der Firma) -- Erklaerung
    # "Angaben wahr / Meldepflicht", Abraten bei kurzem Horizont, Ausschuettung.
    w033_lines: tuple = ()


# H-294 (D10): Version der Backtest-PDF-Vorlage (services/pdf/documents/
# backtest.py). Bei jeder sichtbaren Aenderung der Vorlage erhoehen; sie ist
# Teil des Archiv-Hashes und des Archiv-Manifests.
# H-331 N8 (27.12., zweite Fassung): Ersatzreihen und Rueckschau statt
# Produktabsaetzen (vorher 2026-12-27 H-327, davor 2026-12-26 PK-01).
# H-335 (dritte Fassung): Ersatzreihe ohne Klammer, Liquiditaets-/Emittentenrisiko.
# int4c (#1175 x H-331/H-335 x #1176 H-340): W4-2 Ergebnis zuerst, Jahresrenditen,
# TE/IR, Anhang (2026-12-26), dritte Fassung der Ersatzreihen (2026-12-27c) und
# SOLL-Seitentext bei Firmenvorgabe ohne Vertragsbehauptung (2026-12-27d).
BACKTEST_TEMPLATE_VERSION = "ares.backtest.pdf.2026-12-29"


@dataclass(frozen=True)
class BacktestData:
    """Sprint U-P17c (2026-05-22): Strategie-Backtest-PDF-Daten-Bundle.

    Spiegelt das run_strategy_backtest-Output. Zeigt:
    - Wealth-Index-Pfad und Drawdown-Pfad für SOLL (Rebalanced)
    - Optional Benchmark-Mix (Rebalanced) für Side-by-Side-Vergleich
    - Kennzahlen-Tabelle (CAGR/Vol/Sharpe/MaxDD/Best/Worst/Win-Rate)

    Im PDF wird bewusst nur Rebalanced gezeigt (No-Rebal-Linie hätte
    weniger Aussagekraft für den Kunden — Buy-and-Hold ist eine
    technische Variante und kann interaktiv im Modal eingesehen werden).
    """

    mandate_number: str | None = None
    initial_value_rappen: int = 0
    # H-306 AUD-BT-08: ``"index"`` = ohne ermittelbares Beratungsvermoegen auf
    # Start = 100 indexiert (BT-17); dann zeigt das PDF keinen Waehrungsbetrag.
    value_basis: str = "amount"
    soll_weights_bps: Mapping[str, int] = field(default_factory=dict)
    start_year: int | None = None
    end_year: int | None = None
    available_years: Sequence[int] = field(default_factory=tuple)

    # SOLL-Strategie (Rebalanced)
    soll_wealth_path_rappen: Sequence[Sequence] = field(default_factory=tuple)
    """[(year, total_rappen), ...] inkl. Initial-Eintrag (start_year-1)"""

    soll_drawdown_path_bps: Sequence[Mapping] = field(default_factory=tuple)
    """[{"year": int, "drawdown_bps": int}, ...] — bps ≤ 0"""

    soll_metrics: Mapping[str, object] = field(default_factory=dict)
    """Kennzahlen-Dict aus compute_metrics"""

    # Optional Benchmark (Rebalanced)
    benchmark_weights_bps: Mapping[str, int] | None = None
    benchmark_wealth_path_rappen: Sequence[Sequence] = field(default_factory=tuple)
    benchmark_drawdown_path_bps: Sequence[Mapping] = field(default_factory=tuple)
    benchmark_metrics: Mapping[str, object] | None = None

    warnings: Sequence[str] = field(default_factory=tuple)

    # Bug-#8b (2026-06-08): Fee-Vergleich (Bug-#8a Backend-Daten).
    # Wenn strategy_fee_bps>0 ODER benchmark_fee_bps>0, enthaelt das PDF einen
    # 'Brutto vs. Netto'-Vergleichsblock fuer Strategie und Benchmark. Erlaubt
    # die ehrliche Aussage 'Strategie schlaegt Benchmark nach Fees' bzw.
    # 'Indexvergleich ist nicht investierbar — Fee-bereinigt liegt die
    # Strategie naeher dran'.
    strategy_fee_bps: int = 0
    benchmark_fee_bps: int = 0
    soll_gross_wealth_path_rappen: Sequence[Sequence] = field(default_factory=tuple)
    soll_gross_metrics: Mapping[str, object] | None = None
    benchmark_gross_wealth_path_rappen: Sequence[Sequence] = field(default_factory=tuple)
    benchmark_gross_metrics: Mapping[str, object] | None = None

    # MC-CONTEXT-001: gesetzt, wenn das Report-Projection-Gate die Soll-
    # Allokation ausblendet (stale/blocked). Das PDF zeigt dann keinen
    # Soll-Backtest, sondern diesen Hinweis; ein gewaehlter Benchmark-Mix
    # bleibt als eigenstaendige Historie sichtbar.
    projection_hidden_hint: str | None = None

    # H-292 BT-04: derselbe Benchmark-Kontext wie JSON und App
    # (services/backtest_strategy.py) und die tatsaechlich verwendete Aufloesung.
    benchmark_context: Mapping[str, object] | None = None
    resolution_used: str = "annual"
    # H-292 BT-07 (D5): Grundlage der Pflichthinweise
    # (core/customer_terms.py, Abschnitt H-292 BT-07). Ohne Beleg der Umrechnung bzw. der
    # Gebuehrenvereinbarung nennt das PDF «ohne Umrechnung» bzw. «vor Gebühren».
    return_currency: str | None = None
    converted_currencies: Sequence[str] = field(default_factory=tuple)
    fee_basis: str | None = None
    # H-306 AUD-BT-10: abgezogene Saetze der Gebuehrenvereinbarung
    # (``[{"key", "label", "bps"}]``); Produktkosten (TER) sind nicht enthalten.
    fee_components: Sequence[Mapping[str, object]] = field(default_factory=tuple)
    # H-306 Rest 6: Herkunft der Gebuehrenannahme (Mandat bzw. Firma).
    fee_source: str | None = None
    # C305-01 (Codex H-305): Herkunft je Seite (``{"strategy", "benchmark"}``,
    # Werte core.customer_terms.FEE_ORIGIN_*), getrennt vom Abzug; gleich wie API.
    fee_origin: Mapping[str, str] | None = None
    # C305-01: Abzug je Seite (Satz exkl. MWST, MWST-Status/-Satz, abgezogener Satz).
    fee_deduction: Mapping[str, Mapping[str, object]] | None = None
    # H-316: Benchmark-Seitengebuehr (kanonisch) und Gleichwertigkeit des
    # Vergleichs (core.fee_agreement.comparison_equivalence), wie API/App.
    benchmark_side_fee: Mapping[str, object] | None = None
    comparison_equivalence: Mapping[str, object] | None = None
    # H-306 AUD-BT-03: Renditebasis je gezeigter Reihe (``[[Bezeichnung, Basis]]``,
    # Engine ``return_basis_series``); ``None`` = Daten ohne Basisangabe.
    return_basis_series: Sequence[Sequence] | None = None
    # H-306 (CIO-Punkt): ``[[Bezeichnung, Proxy | None, [Waehrungen], Art | None]]``
    # (H-318a F-2: Art der Ersatzreihe, fehlt in aelteren Ergebnissen).
    data_source_series: Sequence[Sequence] | None = None
    # H-328 P0-1a: Herkunft der Tageskurse je gezeigter Reihe
    # (``[[Bezeichnung, Anbieter, Basis, Bereinigungsstand]]``, Engine
    # ``daily_price_provenance``); ``None`` = Jahresmodus.
    daily_price_provenance: Sequence[Sequence] | None = None
    # H-318a F-3: tatsaechlicher Basis- und letzter Kurstag im Tagesmodus
    # (``{"anchor_date", "first_return_date", "last_date"}`` der Engine).
    period_dates: Mapping[str, object] | None = None
    # H-294 (C294-03): Grund, warum Kennzahlen nicht messbar sind (None-Werte).
    metrics_reason: str | None = None

    # H-292 BT-16 / D10: Fingerabdruck der Backtest-Eingaben (SHA-256). Teil
    # des Archiv-Inhalts-Hashes; im PDF als Pruefnummer ausgewiesen.
    input_evidence_hash: str | None = None
    # H-294 (D10): Parameter-Hash, Methoden- und Vorlagenversion (Teil des
    # Archiv-Hashes) und Kennzeichnung einer Neuberechnung nach Datenkorrektur.
    input_parameters_hash: str | None = None
    method_version: str | None = None
    template_version: str | None = BACKTEST_TEMPLATE_VERSION
    recalculation_note: str | None = None
    # H-310a (f): typisierte Ablehnung des Backtests (``blocked`` des Ergebnisses:
    # reason_code, message, ...); ``None`` = gerechnet.
    blocked: Mapping[str, object] | None = None
    # H-314 W4-2: Jahresrenditetabelle, feste Fenster und relative Kennzahlen
    # (TE/IR/Differenz CAGR) aus dem Rechenkern (core.backtest_relative), wie API/App.
    annual_table: Mapping[str, object] | None = None
    windows: Mapping[str, object] | None = None
    relative_metrics: Mapping[str, object] | None = None
    # H-324 P1-2: Gleichwertigkeit netto (Beschriftung, nicht ausgewiesene Werte).
    relative_comparison: Mapping[str, object] | None = None
    # H-324 P1-1 (b): Staffel im Backtest (Kostenhinweis nennt sie und ihre Abzugsregel).
    fee_schedule: Mapping[str, object] | None = None
    # H-336 d: Staffel in anderer Waehrung nicht angewendet (Grund im Kopf).
    fee_schedule_not_applied: Mapping[str, object] | None = None


@runtime_checkable
class PDFRenderer(Protocol):
    """Universal-Interface fuer PDF-Renderer."""

    def render_anlagestrategie(
        self, ctx: PDFContext, data: AnlagestrategieData
    ) -> bytes:
        """Returns PDF-Bytes (komplettes Dokument)."""
        ...

    def render_asset_allocation(
        self, ctx: PDFContext, data: AnlagestrategieData
    ) -> bytes:
        """Returns PDF-Bytes fuer die reine Asset-Allocation-Uebersicht."""
        ...

    def render_risikoprofil(
        self, ctx: PDFContext, data: RisikoprofilData
    ) -> bytes:
        """Returns PDF-Bytes (komplettes Dokument)."""
        ...

    def render_portfolio(self, ctx: PDFContext, data: PortfolioData) -> bytes:
        """Returns PDF-Bytes fuer Portfolio/Umsetzung."""
        ...

    def render_vertrag(self, ctx: PDFContext, data: VertragData) -> bytes:
        """Returns PDF-Bytes fuer Vertragsdokumente."""
        ...

    def render_contract_signoff(
        self, ctx: PDFContext, data: ContractSignoffData
    ) -> bytes:
        """Returns the final advisory sign-off PDF."""
        ...

    def render_protokoll(self, ctx: PDFContext, data: ProtokollData) -> bytes:
        """Returns PDF-Bytes fuer das Beratungsprotokoll."""
        ...

    def render_depotcheck(self, ctx: PDFContext, data: DepotCheckData) -> bytes:
        """Returns PDF-Bytes fuer den Depot-Check-Report (Sprint U-P16)."""
        ...

    def render_backtest(self, ctx: PDFContext, data: BacktestData) -> bytes:
        """Returns PDF-Bytes fuer den Strategie-Backtest-Report (Sprint U-P17c)."""
        ...
