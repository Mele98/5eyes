"""Sprint U-P12 (2026-05-20): Depot-Check-Engine.

Analysiert das aktuelle IST-Depot eines Mandanten und liefert eine
strukturierte Diversifikations-Analyse:
- Asset-Klassen-Allokation (IST vs SOLL aus TargetAllocation)
- Sub-Asset-Class-Breakdown
- Country-, Sector-, Currency-Exposure (aggregiert aus Produkt-Exposures
  via services.product_exposures)
- Konzentrations-Scoring (HHI pro Dimension)
- Top-Positionen-Tabelle
- Fonds-Charakteristika: gewichtete TER, Duration (Bonds), ESG-Score
- Drift-zu-Soll (pro Bucket: aktuell vs target_bps + Toleranzband-Verstoß)
- Liquiditätsprofil (% Cash, % daily-liquide, % illiquide)

KEINE Datenmodell-Änderungen. Nur Service-Layer auf existierenden
WealthPosition + RecommendationPosition + Product-Tabellen.
"""
from __future__ import annotations

from datetime import date as _date
from fractions import Fraction
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from core.band_rule import FIXED_RESERVE_TOLERANCE_RAPPEN, fixed_band_label, in_band_amount, is_fixed_band
from core import external_holdings_rule as external_rule
from core.external_holdings_rule import (
    ORIGIN_EXTERNAL,
    STATUS_OK as EXTERNAL_STATUS_OK,
    STATUS_TEXT as EXTERNAL_STATUS_TEXT,
    recommendation_zero_message,
    unvalued_message,
)
from core.holdings_rule import DERIVED_IST_STATUS, ist_fully_derived, ist_partially_derived, select_valuation_runs  # noqa: F401
from core.reason_codes import DomainError, ReasonCode
from core.presentation_rounding import (
    allocation_pct_texts, format_amount_minor, format_pp_bps, split_largest_remainder, whole_units,
)
from core.customer_terms import sector_label  # H-306 rest2: deutsche Sektornamen
from core import customer_terms as _terms  # H-318b (A318b2): Texte der Depotbasis
from core.customer_terms import depot_check_view  # H-318b: Anzeige des Depotchecks (eine Quelle)
from core.bucket_apportionment import largest_remainder, largest_remainder_visible
from core.presentation_rounding import format_amount_minor, format_bps_as_pct, format_bps_signed_pct, format_number
from core.stress_hypothetical import HYPOTHETICAL_STRESS_CATALOG  # H-314 W4-1
# H-347 N-P2-4: Anzeigeschicht der Bonitaet (Zeilen, Satz, Hinweise) im Blatt core.credit_quality_display.
from core import credit_quality_display as _cqd
from core.credit_quality_display import (  # noqa: F401 - Re-Export
    CREDIT_STATUS_COMPUTED, HIGH_YIELD as _HIGH_YIELD, INVESTMENT_GRADE as _INVESTMENT_GRADE,
    RATING_CLASSES, RATING_GROUPS as _RATING_GROUPS, RATING_KEYS, RATING_NOT_RECORDED,
)
from models.allocation import CapitalMarketAssumption, TargetAllocation
from models.review import Product, RecommendationHolding, RecommendationPosition, RecommendationRun
from models.wealth import WealthPosition
from services import cost_disclosure as _cost_disclosure
from core.evidence import SCHEME_V1, SCHEME_V1_ASCII, evidence_hash
from services.fx_basis import FxBasisError, load_fx_basis, normalize_currency
from core.customer_terms import EXPOSURE_OPEN_SHARE_BELOW_TEXT, incomplete_valuation_text
from services.product_exposures import (
    UNASSIGNED_EXPOSURE_KEY,
    aggregate_exposures,
    assigned_exposure,
    assignment_from_coverage_bps,
    country_exposure_for_product,
    coverage_block_note,
    coverage_reaches_statement_minimum,
    currency_exposure_with_source,
    exposure_assignment,
    exposure_coverage_bps,
    herfindahl_hirschman_index,
    sector_exposure_for_product,
)

if TYPE_CHECKING:  # nur Annotationen (from __future__ import annotations)
    from models.mandates import Mandate


BUCKET_LABELS = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative Anlagen",
    "liquidity": "Liquidität",
}


# Sprint U-39 (2026-06-06): Schwellen fuer Concentration- und
# Drift-Warnings als benannte Konstanten — vorher als Magic-Numbers in
# der grossen compute_depot_check-Funktion verstreut.
# Kontrollrunde 2026-09-20: 5000 -> 2500. War inkonsistent mit dem PDF-
# Compliance-Ampel-System (services/advisory_report.py::_check_diversifikation,
# "rot" bereits ab HHI>2500) -- dieselbe Laender-Konzentration konnte auf der
# Live-Depot-Check-Seite "alles ok" zeigen, waehrend der gedruckte Bericht
# fuer dasselbe Mandat bereits "rot" auswies. Jetzt identischer Schwellenwert
# wie die PDF-Ampel (Sektor-Schwelle war bereits konsistent bei 2500).
_HHI_COUNTRY_WARNING_THRESHOLD = 2500  # > 2500 = Single-Country-dominiert (= PDF-Ampel "rot")
_HHI_SECTOR_WARNING_THRESHOLD = 2500   # > 2500 = wenig diversifiziert
_HHI_TOP_POSITIONS_WARNING_THRESHOLD = 1500
_ILLIQUID_WARNING_THRESHOLD_BPS = 3000
# Kontrollrunde 2026-09-20: eine Position ohne klassifizierbare Liquiditaets-
# Metadaten (weder Produktkatalog- noch WealthPosition-Heuristik greift)
# landet in "unknown", das bisher NIRGENDS in eine Warnung einfloss. Ein
# grosser unknown_bps-Anteil koennte echte, nur unklassifizierbare
# Illiquiditaet verstecken -- absichtlich eine EIGENE, ehrliche Warnung
# ("Daten unvollstaendig") statt unknown_bps stillschweigend zu
# illiquid_bps zu addieren (das waere factually falsch: unbekannt heisst
# nicht illiquide).
_UNKNOWN_LIQUIDITY_WARNING_THRESHOLD_BPS = 3000
_DRIFT_WARNING_THRESHOLD_BPS = 1500    # = 15 Prozentpunkte
_LIQUIDITY_BUCKETS = ("daily", "weekly", "monthly", "illiquid", "unknown")


def _norm_liquidity_text(value: object) -> str:
    return (
        str(value or "")
        .strip()
        .lower()
        .replace("-", " ")
        .replace("_", " ")
    )


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle in text for needle in needles)


def _product_liquidity_tier(product: Product, bucket: str) -> str:
    """Central IST liquidity classification.

    Mirrors the SOLL-methodology: Private Equity and direct real estate are
    genuinely illiquid. Gold, liquid alternatives, real-estate funds and REITs
    must not become illiquid because of stale product metadata.
    """
    fields = " ".join(
        _norm_liquidity_text(getattr(product, name, None))
        for name in ("product_type", "asset_class", "sub_asset_class", "product_name")
    )
    if _contains_any(fields, ("private equity",)):
        return "illiquid"
    if _contains_any(fields, ("direktimmobilien", "direkt immobilien", "direct real estate", "liegenschaft")):
        return "illiquid"
    if _contains_any(fields, ("immobilienfonds", "real estate fund", "reit")):
        return "weekly"
    if _contains_any(fields, ("gold", "rohstoffe", "liquid alternatives")):
        return "monthly"

    tier = _norm_liquidity_text(getattr(product, "liquidity_tier", None))
    if tier in _LIQUIDITY_BUCKETS:
        return tier
    if bucket == "liquidity":
        return "daily"
    product_type = str(getattr(product, "product_type", "") or "")
    if bucket in ("equities", "bonds") and product_type in ("ETF", "Fonds"):
        return "daily"
    if bucket == "real_estate" and "fonds" in _norm_liquidity_text(product_type):
        return "weekly"
    if bucket == "alternatives":
        return "monthly"
    return "unknown"


def _wealth_position_liquidity_tier(position: WealthPosition, bucket: str) -> str:
    fields = " ".join(
        _norm_liquidity_text(getattr(position, name, None))
        for name in ("position_type", "asset_subtype", "label", "asset_liquidity")
    )
    has_property_data = any(
        str(getattr(position, name, "") or "").strip()
        for name in ("property_address", "property_zip_city", "property_usage")
    )
    if _contains_any(fields, ("private equity",)):
        return "illiquid"
    if (
        _contains_any(fields, ("direktimmobilien", "direkt immobilien", "direct real estate", "liegenschaft"))
        or (bucket == "real_estate" and has_property_data)
    ):
        return "illiquid"
    if _contains_any(fields, ("immobilienfonds", "real estate fund", "reit")):
        return "weekly"
    if _contains_any(fields, ("gold", "rohstoffe", "liquid alternatives")):
        return "monthly"
    tier = _norm_liquidity_text(getattr(position, "asset_liquidity", None))
    if tier in _LIQUIDITY_BUCKETS:
        return tier
    if bucket == "liquidity":
        return "daily"
    if bucket == "alternatives":
        return "monthly"
    return "unknown"


# Explizite Zuordnung Product.asset_class -> Bucket. Geteilt mit
# services/depot_snapshot.py, das unbekannte Werte NICHT auf einen Bucket
# faellt, sondern fail-closed als "nicht zugeordnet" ausweist.
PRODUCT_ASSET_CLASS_ALIASES: dict[str, str] = {
    "aktien": "equities", "equities": "equities",
    "obligationen": "bonds", "anleihen": "bonds", "bonds": "bonds",
    "immobilien": "real_estate", "real estate": "real_estate", "real_estate": "real_estate",
    "alternative": "alternatives", "alternativen": "alternatives", "alternatives": "alternatives",
    "liquidität": "liquidity", "liquiditaet": "liquidity",
    "liquides vermoegen": "liquidity", "liquides vermögen": "liquidity",
    "cash": "liquidity", "liquidity": "liquidity",
}


def _bucket_key_from_product(product: Product) -> str:
    """Mappt Product.asset_class auf den Bucket-Key (englisch)."""
    raw = str(product.asset_class or "").strip().lower()
    return PRODUCT_ASSET_CLASS_ALIASES.get(raw, "alternatives")


def _compute_drift(
    ist: Mapping[str, int] | None,
    soll: Mapping[str, int] | None,
) -> dict[str, int]:
    """Drift IST − SOLL pro Key. Union-of-Keys, fehlende Werte gelten als 0.

    Positive Werte = Überhang im IST (zu viel von dieser Dimension);
    negative Werte = Unterhang (zu wenig laut Empfehlung).
    """
    ist = dict(ist or {})
    soll = dict(soll or {})
    keys = set(ist.keys()) | set(soll.keys())
    return {
        key: int(ist.get(key, 0) or 0) - int(soll.get(key, 0) or 0)
        for key in keys
    }


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _bucket_from_position_type(position_type: str | None) -> str:
    """Anlageklasse einer WealthPosition, deren TYP die Klasse bestimmt (ohne Produkt).

    ist1 (H-378 C-H378-03): «Depot» und «Vorsorge» tragen ihre Klasse NICHT im
    Typ, sondern in der erfassten Aufteilung (``wealth_position_split_bps``);
    sie stehen deshalb nicht mehr in dieser Tabelle (vorher Depot = 100 % Aktien).

    Kontrollrunde 2026-09-20: die DB-CHECK-Constraint auf WealthPosition.
    position_type (ares_schema.sql) erlaubt exakt 7 Werte:
    'Depot','Liquidität','Immobilien','Vorsorge','Alternative','Hypothek',
    'Custom'. Von diesen fehlten 'Liquidität' (mit Umlaut) UND 'Custom'
    bisher explizit im Alias-Dict und fielen beide still auf denselben
    Bare-Fallback -- fuer 'Liquidität' zufaellig korrekt (der alte Fallback
    war "liquidity"), fuer 'Custom' fachlich falsch: die Datenbank erlaubt
    'Custom' explizit fuer Alternative-Positionen (siehe Frontend, das
    'Custom' an zwei Stellen wie 'Alternative' behandelt), wurde hier aber
    als "Liquidität" eingestuft -- eine echte Risikoposition verschwand
    dadurch unsichtbar in der sichersten Kategorie, statt in der
    Compliance-Ampel (services/advisory_report.py::_check_asset_allocation,
    liest dc["buckets"] direkt) als Risiko zu erscheinen. 'Hypothek' ist
    absichtlich nicht gemappt: Hypotheken sind assignment='Verbindlichkeit'
    und erreichen ueber den assignment=='Beratungsvermögen'-Filter in
    _load_positions diese Funktion nie.

    Der verbleibende Bare-Fallback (fuer Werte ausserhalb der aktuellen
    Schema-Constraint, z.B. Alt-Daten aus vor deren Einfuehrung) faellt
    jetzt konsistent mit _bucket_key_from_product (Product-Pfad) auf
    "alternatives" -- eine unklassifizierbare Position soll als Risiko
    sichtbar bleiben, nicht in "Liquidität" verschwinden.
    """
    raw = str(position_type or "").strip().lower()
    aliases = {
        "aktien": "equities",
        "obligationen": "bonds",
        "anleihen": "bonds",
        "immobilien": "real_estate",
        "alternative": "alternatives",
        "alternativen": "alternatives",
        "custom": "alternatives",
        "liquidität": "liquidity",
        "liquiditaet": "liquidity",
        "kontoguthaben": "liquidity",
        "konto": "liquidity",
        "cash": "liquidity",
        "geldmarktfonds": "liquidity",
    }
    return aliases.get(raw, "alternatives")


#: ist1: Typen, deren Anlageklasse allein aus der erfassten Aufteilung folgt.
SPLIT_POSITION_TYPES = ("depot", "vorsorge")
_SPLIT_FIELDS = (("equities", "alloc_equities_bps"), ("bonds", "alloc_bonds_bps"),
                 ("real_estate", "alloc_real_estate_bps"), ("alternatives", "alloc_alternatives_bps"),
                 ("liquidity", "alloc_liquidity_bps"))


def wealth_position_split_bps(wp) -> dict[str, int] | None:
    """ist1 (H-378 C-H378-03): EINE Regel fuer die Anlageklassen einer
    Vermoegensposition ohne Titelbestand -- Depot/Vorsorge: die erfasste
    Teilquote (Summe exakt 10'000 bp, wie gespeichert); ohne gueltige Aufteilung
    ``None`` = ausdruecklich unbekannt (nie geraten). Alle anderen Typen: 100 %
    in der Klasse ihres Typs."""
    if str(getattr(wp, "position_type", "") or "").strip().lower() in SPLIT_POSITION_TYPES:
        split = {bucket: _safe_int(getattr(wp, attr, 0)) for bucket, attr in _SPLIT_FIELDS}
        if sum(split.values()) != 10000 or any(v < 0 for v in split.values()):
            return None
        return {bucket: bps for bucket, bps in split.items() if bps > 0}
    return {_bucket_from_position_type(getattr(wp, "position_type", "")): 10000}


def ist_from_wealth_positions(items) -> dict:
    """ist1 (H-378 C-H378-03/05): EINE Quelle fuer das IST je Anlageklasse aus
    den erfassten Vermoegenspositionen (Depotcheck, Beratungsbericht, Reporting,
    App ueber die API; Strategie-PDF ueber ``routers/pdf_reports``).

    ``items``: ``(position, betrag_in_mandatswaehrung)``. Je Position wird der
    Betrag nach groesstem Rest auf ihre Teilquote verteilt (Summe je Position
    exakt). ``depotwert_rappen`` zaehlt NUR Depotpositionen (Konten und uebrige
    Positionen gehoeren zum Beratungsvermoegen, nicht zum Depot); ``None``,
    wenn keine Depotposition erfasst ist. ``unbekannt``: Bezeichnungen der
    Positionen ohne Aufteilung -- dann ist das IST je Anlageklasse unbekannt."""
    keys = tuple(BUCKET_LABELS)
    amounts = {bucket: 0 for bucket in keys}
    parts: list[tuple[Any, dict[str, int] | None, int]] = []
    unknown: list[str] = []
    total = depot = 0
    depot_seen = False
    for wp, amount in items:
        amount = int(amount)
        if amount <= 0:
            continue
        total += amount
        if str(getattr(wp, "position_type", "") or "").strip().lower() == "depot":
            depot += amount
            depot_seen = True
        split = wealth_position_split_bps(wp)
        if split is None:
            unknown.append(str(getattr(wp, "label", "") or getattr(wp, "position_type", "") or "—"))
            parts.append((wp, None, amount))
            continue
        share = {bucket: value for bucket, value in largest_remainder(amount, split, keys).items() if value}
        for bucket, value in share.items():
            amounts[bucket] += value
        parts.append((wp, share, amount))
    return {"betraege": amounts, "total_rappen": total, "depotwert_rappen": depot if depot_seen else None,
            "unbekannt": unknown, "teile": parts}


def _init_result_dict(mandate: Mandate) -> dict:
    """Sprint U-39 (2026-06-06): Initialisiert das Result-Dict mit allen
    erwarteten Top-Level-Keys + Default-Werten. Extrahiert aus
    compute_depot_check, damit die Hauptfunktion uebersichtlicher wird.
    """
    return {
        "mandate_id": str(getattr(mandate, "id", "") or ""),
        "total_advisory_wealth_rappen": 0,
        # Kontrollrunde 2026-09-20: True wenn die fuer die Band-Vergleiche
        # unten genutzte TargetAllocation unter einem AELTEREN, nicht mehr
        # aktuellen Risikoprofil erstellt wurde. in_band/Ampel-Konsumenten
        # muessen das beruecksichtigen statt eine veraltete Band-Uebereinstimmung
        # als "alles in Ordnung" zu werten.
        "target_allocation_stale": False,
        # ALLOCATION-INPUT-STALENESS-001: Grund-Unterscheidung -- True wenn
        # target_allocation_stale wegen geaenderter Vermoegens-/Cashflow-/
        # Ziel-Inputs (input_snapshot_hash) gesetzt ist, nicht wegen des
        # Risikoprofils.
        "target_allocation_inputs_stale": False,
        # H-310 «bfs»: typisierte Ursache {kind, text} der Input-Veraltung
        # (text nur beim Tafelgrund "mortality_table"), sonst None.
        "target_allocation_inputs_stale_cause": None,
        # STALE-ALLOCATION-HIDE-TARGETS-001: True = Bucket-Zielzahlen
        # (soll/drift/band/in_band) sind genullt, weil veraltet.
        "soll_ausgeblendet": False,
        # H-318b P2-2 / P1-6: Anzeige der IST-Tabelle (gerundet, Summe exakt)
        # und Erklaerung des Punktbands in CHF -- eine Quelle fuer App und PDF.
        "ist_anzeige": None,
        "band_hinweise": [],
        # H-318b (A318b2): Ziel/Band des Depotchecks auf den Depotwert (None = Strategiequoten gelten).
        "depot_basis": None,
        "buckets": {},  # bucket → {ist_bps, soll_bps, ist_rappen, drift_bps, in_band, band}
        "country_exposure_bps": {},
        "sector_exposure_bps": {},
        "currency_exposure_bps": {},
        # PO-06: Herkunft des Waehrungs-Exposures je Quelle (bps des IST):
        # produktdaten / produktdaten_absicherung / produktname_absicherung /
        # sub_klassen_proxy /
        # produktwaehrung / unbekannt.
        "currency_exposure_source_bps": {},
        # H-306 AUD-DC-01: zugeordneter Anteil des Depots je Dimension (bps).
        # Der Rest steht im Exposure unter "nicht zugeordnet" -- nie
        # wegnormiert. 10000 = ganzes Depot zugeordnet.
        "country_exposure_coverage_bps": 0,
        "sector_exposure_coverage_bps": 0,
        "currency_exposure_coverage_bps": 0,
        # C-H333-09: ungerundete Grundlage der Abdeckung je Dimension
        # ({"zugeordnet": Betrag, "gesamt": Betrag}; "equity_sector" fuer die
        # Sektoren der Aktienquote). Nur daraus Grenzaussagen («unter 80 %»).
        "exposure_zuordnung": {},
        # Sprint U-P20 (2026-05-24): SOLL-Exposures + IST-SOLL-Drift pro
        # Country/Sector/Currency. Berechnet aus RecommendationPositions
        # target_amount_rappen (statt current_amount_rappen). Bleibt leer,
        # wenn kein RecommendationRun existiert — dann ist die Vergleichs-
        # Basis nicht definiert, Warning wird gesetzt.
        "soll_country_exposure_bps": {},
        "soll_sector_exposure_bps": {},
        "soll_currency_exposure_bps": {},
        # H-306 AUD-DC-01: Sektoren innerhalb der Aktienquote (IST/SOLL) und
        # Aktienanteil am Depot -- Quelle des Beratungsberichts (Branchen).
        "equity_share_bps": 0,
        "equity_sector_exposure_bps": {},
        "soll_equity_sector_exposure_bps": {},
        "country_exposure_drift_bps": {},
        "sector_exposure_drift_bps": {},
        "currency_exposure_drift_bps": {},
        "concentration_hhi": {
            "country": 0,
            "sector": 0,
            "currency": 0,
            "top_positions": 0,
        },
        # H-310b A2: HHI nur ueber den zugeordneten Teil und dessen Abdeckung (bps).
        "concentration_hhi_zugeordnet": {"country": 0, "sector": 0, "currency": 0},
        "concentration_hhi_abdeckung_bps": {"country": None, "sector": None, "currency": None},
        "top_positions": [],
        "fund_characteristics": {
            "weighted_ter_bps": 0,
            "weighted_duration_years_x10": 0,
            "weighted_esg_score_x10": 0,
            "covered_share_bps": 0,  # % der Positionen mit gepflegtem TER/Duration/ESG
            # H-314 W4-1: Anteil der Obligationen (Betrag) mit erfasster Duration
            # (NULL fehlt, 0 ist gueltig); None = keine Obligationen/IST nicht bewertet.
            "duration_coverage_bps": None,
            "duration_coverage_text": None,  # H-322 P2-11: App-Hinweis bei Teilabdeckung
        },
        "liquidity_profile": {
            "daily_bps": 0,
            "weekly_bps": 0,
            "monthly_bps": 0,
            "illiquid_bps": 0,
            "unknown_bps": 0,
        },
        # H-306 AUD-DC-09: "vollstaendig" | "unvollstaendig" (mindestens ein
        # Titel nicht bewertbar: keine Prozentangaben, kein Total) |
        # "abgeleitet" (IST ganz/teilweise aus Zielbetraegen) | "kein_bestand".
        "ist_bewertung_status": "kein_bestand",
        # ist1 (H-378 C-H378-05): Herkunft des IST ("vermoegenspositionen" = erfasste
        # Teilquoten ohne Titelbestand) und der Wert NUR der Depotpositionen.
        "ist_quelle": None,
        "depotwert_erfasst_rappen": None,
        # Summe der bewerteten Titel (CHF-Rappen); bei "unvollstaendig" ist das
        # NICHT der Depotwert.
        "bewerteter_teilbestand_rappen": 0,
        # H-306 AUD-DC-03: drei Groessen, eine Definition je Etikett (siehe
        # _wealth_basis). Leer, solange keine Soll-Allokation geladen ist.
        "vermoegensbasis": {},
        # [INT] 3c (CIO 24.12., AUD-DC-03): sichtbare Ueberleitung der drei
        # Groessen fuer App und PDF (siehe _wealth_basis_reconciliation).
        "vermoegensbasis_ueberleitung": [],
        # H-306 AUD-DC-05: Umschlagsbasis der Transaktionskosten aus dieser
        # Bewertung (siehe _turnover_basis); None = kein Lauf.
        "umschlagsbasis": None,
        # H-306 AUD-DC-09: Kundenhinweis bei "unvollstaendig", sonst None.
        "ist_bewertung_hinweis": None,
        # H-314 W4-6: Bonitaet der Obligationen aus dem erfassten Rating
        # (siehe _credit_quality_block); ohne Obligationen «nicht anwendbar».
        "bond_credit_quality": _credit_quality_unavailable(ReasonCode.RATING_NO_BOND_EXPOSURE.value),
        # H-314 W4-5: Tracking Error IST gegenueber SOLL (ex ante, CMA des Laufs).
        "tracking_error_exante": _tracking_error_unavailable(ReasonCode.TE_EXANTE_SOLL_HIDDEN.value),
        # H-314 W4-1: hypothetische Szenarien H1-H6 (IST/SOLL, siehe _hypo).
        "hypothetical_stress": factor_stress_unavailable(
            ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value, reference_currency=_mandate_currency(mandate)),
        "warnings": [],
    }


# --- H-314 W4-6: Bonitaetsverteilung der Obligationen ------------------------
#: Kontext der Anzeige (Texte, Rundung, Format aus je einer Quelle).
_CREDIT_CTX = {
    "apportion": largest_remainder_visible, "pct_tenths": lambda t: format_bps_as_pct(int(t) * 10, decimals=1),
    "labels": _terms.CREDIT_GROUP_LABELS, "parts": _terms.CREDIT_QUALITY_PARTS, "lead": _terms.CREDIT_QUALITY_LEAD,
    "no_value": _terms.CREDIT_NO_STRATEGY_VALUE, "threshold_text": _terms.CREDIT_THRESHOLD_TEXT,
    "basis_text": _terms.CREDIT_THRESHOLD_BASIS_TEXT, "rounding_text": _terms.CREDIT_ROUNDING_TEXT,
    "ic": _terms.IC_UNRELEASED_FOOTER,
}


def _credit_group_tenths(distribution):
    return _cqd.credit_group_tenths(distribution, _CREDIT_CTX)


def _credit_tenths_text(view, group):
    return _cqd.credit_tenths_text(view, group, _CREDIT_CTX)


def credit_quality_view(block):
    return _cqd.credit_quality_view(block, _CREDIT_CTX)


def _credit_quality_sentence(ist):
    return _cqd.credit_quality_sentence(ist, _CREDIT_CTX)
#: Katalogwert mit Version (Vorschlag E-15 an die IC, nicht freigegeben):
#: Hinweis, wenn High Yield + ohne Rating mehr als X des Obligationenbetrags sind.
CREDIT_QUALITY_CATALOG = {
    "version": "credit_quality_catalog_v1",
    "hy_unrated_hint_threshold_bps": 1000,
    "ic_released": False,
}
CREDIT_QUALITY_CATALOG_HASH = evidence_hash(CREDIT_QUALITY_CATALOG)
CREDIT_STATUS_NOT_APPLICABLE = "nicht_anwendbar"
CREDIT_STATUS_NOT_COMPUTED = "nicht_berechnet"


def _credit_rating_class(product) -> str:
    """Erfasstes Rating (``Product.credit_rating``) als Klasse; leer oder
    unbekannt = «nicht erfasst». Kein Proxy aus Name oder Sub-Klasse."""
    raw = str(getattr(product, "credit_rating", None) or "").strip().upper()
    return raw if raw in RATING_CLASSES else RATING_NOT_RECORDED


def _rating_distribution(position_amounts: Mapping[str, int], position_rating: Mapping[str, str]) -> dict | None:
    """W4-6: Verteilung des Obligationenbetrags O auf die Ratingklassen.

    s_k = Summe der Betraege mit Rating k / O, in bp mit groesstem Rest
    (Summe 10000); NR und «nicht erfasst» getrennt, keines zaehlt zu
    Investment Grade. Abdeckung = Anteil von O mit erfasstem Wert (inkl. NR).
    Ohne Obligationen ``None`` («nicht anwendbar», nie 0 %)."""
    amounts = {key: 0 for key in RATING_KEYS}
    for key, amount in position_amounts.items():
        if int(amount or 0) > 0:
            amounts[position_rating.get(key, RATING_NOT_RECORDED)] += int(amount)
    total = sum(amounts.values())
    if total <= 0:
        return None
    group_amounts = {
        "investment_grade": sum(amounts[k] for k in _INVESTMENT_GRADE),
        "high_yield": sum(amounts[k] for k in _HIGH_YIELD),
        "nr": amounts["NR"],
        "nicht_erfasst": amounts[RATING_NOT_RECORDED],
    }
    groups = largest_remainder(10000, group_amounts, _RATING_GROUPS)
    return {
        "betrag_rappen": total,
        "betrag_je_klasse_rappen": amounts,
        "klassen_bps": largest_remainder(10000, amounts, RATING_KEYS),
        "investment_grade_bps": groups["investment_grade"],
        "high_yield_bps": groups["high_yield"],
        "ohne_rating_bps": groups["nr"] + groups["nicht_erfasst"],
        "nr_bps": groups["nr"],
        "nicht_erfasst_bps": groups["nicht_erfasst"],
        "abdeckung_bps": int(round((total - amounts[RATING_NOT_RECORDED]) / total * 10000)),
        "high_yield_ohne_rating_rappen": group_amounts["high_yield"] + amounts["NR"] + amounts[RATING_NOT_RECORDED],
    }


def _credit_quality_unavailable(reason_code: str) -> dict:
    """Bonitaet ohne Zahl: «nicht anwendbar» (keine Obligationen) oder
    «nicht berechnet» (IST nicht vollstaendig bewertet)."""
    if reason_code == ReasonCode.RATING_NO_BOND_EXPOSURE.value:
        status, lines = CREDIT_STATUS_NOT_APPLICABLE, [_terms.CREDIT_NOT_APPLICABLE_TEXT]
    else:
        status = CREDIT_STATUS_NOT_COMPUTED
        lines = [_terms.not_computed_line(_terms.CREDIT_QUALITY_TITLE, _terms.CREDIT_REASON_TEXTS.get(reason_code))]
    return {"status": status, "reason_code": reason_code, "ist": None, "soll": None,
            "texte": lines, "hinweise": []}


def _credit_quality_block(result: dict, ist_amounts: Mapping[str, int], soll_amounts: Mapping[str, int],
                          position_rating: Mapping[str, str], subclass_hy_unrated: int,
                          currency: str = "CHF") -> dict:
    """W4-6: Bonitaetsblock des Depot-Checks (eine Rechenstelle, API/App/PDF
    lesen ihn). Bezug O = Obligationen des bewerteten IST inklusive
    Fremdtitel (ohne Rating = «nicht erfasst»); SOLL aus den Zielbetraegen."""
    if result.get("ist_bewertung_status") != IST_STATUS_COMPLETE:
        return _credit_quality_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
    ist = _rating_distribution(ist_amounts, position_rating)
    if ist is None:
        return _credit_quality_unavailable(ReasonCode.RATING_NO_BOND_EXPOSURE.value)
    soll = None if result.get("soll_ausgeblendet") else _rating_distribution(soll_amounts, position_rating)
    depot = int(result.get("total_advisory_wealth_rappen") or 0)
    threshold = CREDIT_QUALITY_CATALOG["hy_unrated_hint_threshold_bps"]
    exceeded = ist["high_yield_ohne_rating_rappen"] * 10000 > threshold * ist["betrag_rappen"]
    # C-H351-01: Quote aus den Rohbetraegen, Rundungshinweis bei Abweichung von den Zeilen.
    hints = (_cqd.credit_threshold_hints(ist, format_bps_as_pct(threshold, decimals=1), currency, _CREDIT_CTX)
             if exceeded else [])
    if subclass_hy_unrated:
        hints.append(_terms.CREDIT_SUBCLASS_HY_TEXT.format(n=subclass_hy_unrated))
    block = {
        "status": CREDIT_STATUS_COMPUTED, "reason_code": None,
        "ist": ist, "soll": soll,
        # Anteil High Yield + ohne Rating am ganzen Depot V (bp von V).
        "high_yield_ohne_rating_depot_bps": (
            int(round(ist["high_yield_ohne_rating_rappen"] / depot * 10000)) if depot > 0 else None),
        "schwelle_bps": threshold, "schwelle_ueberschritten": exceeded,
        "katalog_version": CREDIT_QUALITY_CATALOG["version"], "katalog_hash": CREDIT_QUALITY_CATALOG_HASH,
        "texte": [
            # C-H333-07: Satz aus denselben Anzeigewerten wie die Tabelle.
            _credit_quality_sentence(ist),
            # H-342 P2-6: die Erklaerung zu High Yield nur, wenn ein Titel High Yield ist.
            *([_terms.CREDIT_HY_TEXT] if any(view["amounts"]["high_yield"] > 0 for view in
                                             (_credit_group_tenths(ist), _credit_group_tenths(soll)) if view) else []),
            _terms.CREDIT_FUND_LIMIT_TEXT,
        ],
        "hinweise": hints,
    }
    block["anzeige"] = credit_quality_view(block)
    return block


# --- H-314 W4-5: Tracking Error IST gegenueber SOLL (ex ante) -----------------
TE_STATUS_COMPUTED = "berechnet"
TE_STATUS_NOT_COMPUTED = "nicht_berechnet"


def _tracking_error_unavailable(reason_code: str) -> dict:
    """Tracking Error ohne Zahl (Grund als Reason-Code und Kundensatz)."""
    return {
        "status": TE_STATUS_NOT_COMPUTED, "reason_code": reason_code, "te_exante_bps": None,
        "beitraege_bps": None, "aktive_gewichte_bps": None, "groesster_beitrag": None,
        "cma_id": None, "cma_hash": None, "correlation_source": None, "correlation_matrix_digest": None,
        "etikett": "Modellwert",
        "texte": [_terms.not_computed_line(_terms.TE_EXANTE_TITLE, _terms.TE_EXANTE_REASON_TEXTS.get(reason_code))],
    }


def _tracking_error_block(db: Session, result: dict, ta, run_cma_id, exante_tracking_error,
                          cma_content_binding) -> dict:
    """W4-5: TE = √(dᵀΣd) mit d = IST - SOLL je Anlageklasse (IST = dieselbe
    Bewertung wie Drift und Band) und Σ aus der CMA des Laufs
    (``RecommendationRun.capital_market_assumptions_id``; ohne Eintrag die
    CMA, mit der die Soll-Allokation erstellt wurde -- nie die aktuelle)."""
    if result.get("ist_bewertung_status") != IST_STATUS_COMPLETE:
        return _tracking_error_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
    if ta is None or result.get("soll_ausgeblendet"):
        return _tracking_error_unavailable(ReasonCode.TE_EXANTE_SOLL_HIDDEN.value)
    cma_id = run_cma_id or getattr(ta, "capital_market_assumptions_id", None)
    cma = db.get(CapitalMarketAssumption, cma_id) if cma_id else None
    if cma is None:
        return _tracking_error_unavailable(ReasonCode.TE_EXANTE_CMA_MISSING.value)
    ist = {key: int(info.get("ist_bps") or 0) for key, info in result["buckets"].items()}
    soll = {key: _safe_int(getattr(ta, f"target_{key}_bps", 0)) for key in BUCKET_LABELS}
    try:
        te = exante_tracking_error(ist, soll, cma)
        binding = cma_content_binding(cma)
    except (ValueError, TypeError):  # CMAValidationError / ungueltige Korrelation
        return _tracking_error_unavailable(ReasonCode.TE_EXANTE_CMA_MISSING.value)
    lines = [_terms.TE_EXANTE_TEXT.format(x=format_bps_as_pct(te["te_exante_bps"], decimals=2))]
    largest = None
    if te["te_exante_bps"] > 0:
        key = max(te["beitraege_bps"], key=lambda k: (te["beitraege_bps"][k], -list(BUCKET_LABELS).index(k)))
        active = te["aktive_gewichte_bps"][key]
        largest = {"bucket": key, "beitrag_bps": te["beitraege_bps"][key], "aktives_gewicht_bps": active}
        lines.append(_terms.TE_LARGEST_TEXT.format(
            asset_class=BUCKET_LABELS[key], y=format_number(abs(active) / 100, decimals=1),
            direction=_terms.TE_DIRECTION_ABOVE if active > 0 else _terms.TE_DIRECTION_BELOW))
    lines.append(_terms.TE_LIMIT_TEXT)
    return {
        "status": TE_STATUS_COMPUTED, "reason_code": None, "te_exante_bps": te["te_exante_bps"],
        "beitraege_bps": te["beitraege_bps"], "aktive_gewichte_bps": te["aktive_gewichte_bps"],
        "bucket_volatilitaet_bps": te["bucket_volatilitaet_bps"], "groesster_beitrag": largest,
        "cma_id": binding["cma_id"], "cma_hash": binding["cma_hash"],
        "correlation_source": te["correlation_source"],
        "correlation_matrix_digest": te["correlation_matrix_digest"],
        "etikett": "Modellwert", "texte": lines,
        "herkunft": _terms.TE_PROVENANCE_TEXT.format(
            source=_terms.TE_CORRELATION_SOURCE_CMA if str(te["correlation_source"] or "").startswith("cma")
            else _terms.TE_CORRELATION_SOURCE_DEFAULT, ic=_terms.IC_UNRELEASED_FOOTER),
    }


#: H-306 AUD-DC-09: Status der IST-Bewertung.
IST_STATUS_COMPLETE = "vollstaendig"
IST_STATUS_INCOMPLETE = "unvollstaendig"
IST_STATUS_DERIVED = "abgeleitet"
IST_STATUS_NONE = "kein_bestand"
#: ist1: IST aus den erfassten Vermoegenspositionen (Teilquoten), kein Titelbestand.
IST_SOURCE_WEALTH = "vermoegenspositionen"


# --- H-314 W4-1: hypothetische Faktorschocks H1-H6 und Titelstress -----------
#
# Eine Rechenstelle (Architektur-Ratsche: keine neue Modulkante des
# Depot-Checks, daher hier statt in einem eigenen Modul). ``compute_factor_stress``
# ist eine reine Funktion ueber eine Positionsliste (Betrag in Rappen der
# Referenzwaehrung, Anlageklasse, Waehrungs-Exposure, Duration, Rating, Beta).
# Exakt in ``Fraction``; gerundet wird genau einmal je ausgegebener Zahl mit
# ``round`` (half-even). Verluste sind negativ. Fehlende Daten (H-314 §4): nie 0
# und nie ein stiller Ersatzwert -- Referenzwaehrung != CHF: H1-H3 nicht
# anwendbar; Obligation ohne Duration: H4/H6 ohne Zahl (Positionen benannt);
# ohne Rating die strenge Annahme; nicht zugeordnete Waehrung zaehlt in H1-H3
# als betroffen; Aktie ohne Produktdaten mit dem strengen Beta.

FS_STATUS_COMPUTED = "berechnet"
FS_STATUS_NOT_COMPUTED = "nicht_berechnet"
FS_CELL_NOT_SHOWN = "nicht_ausgewiesen"

BETA_ORIGIN_PRODUCT = "produktdaten"
BETA_ORIGIN_SECTOR = "sektor_proxy"
BETA_ORIGIN_NO_SECTOR = "ohne_branchendaten"  # H-332: Einzeltitel/Thema ohne Sektordaten
BETA_ORIGIN_FUND = "fonds"
BETA_ORIGIN_NO_PRODUCT = "ohne_produktdaten"
BETA_ORIGINS = (BETA_ORIGIN_PRODUCT, BETA_ORIGIN_SECTOR, BETA_ORIGIN_NO_SECTOR, BETA_ORIGIN_FUND,
                BETA_ORIGIN_NO_PRODUCT)

DURATION_ORIGIN_PRODUCT = "produktdaten"
DURATION_ORIGIN_PROXY = "proxy"
DURATION_ORIGIN_MISSING = "fehlt"
DURATION_ORIGINS = (DURATION_ORIGIN_PRODUCT, DURATION_ORIGIN_PROXY, DURATION_ORIGIN_MISSING)

FS_SINGLE_STOCK_TYPE = "Einzeltitel"
FS_THEME_PREFIX = "Thema "


# --- Beta (Titelstress) -----------------------------------------------------

def _fs_x100(value: int) -> Fraction:
    return Fraction(int(value), 100)


def _fs_sector_beta(sector_exposure: Mapping[str, int], catalog: Mapping) -> Fraction:
    """Sektor-Beta gewichtet über das Sektor-Exposure; Anteil ohne Katalog-Beta
    (nicht zugeordnet) mit dem strengen Wert ``sector_beta_unassigned_x100``."""
    table = catalog["sector_beta_x100"]
    unassigned = _fs_x100(catalog["sector_beta_unassigned_x100"])
    weights = {str(k): max(0, int(v or 0)) for k, v in (sector_exposure or {}).items()}
    total = sum(weights.values())
    if total <= 0:
        return unassigned
    beta = Fraction(0)
    for sector, weight in weights.items():
        beta += Fraction(weight, total) * (_fs_x100(table[sector]) if sector in table else unassigned)
    return beta


def _fs_single_stock_beta(base: Fraction, catalog: Mapping) -> Fraction:
    return max(_fs_x100(catalog["single_stock_floor_x100"]), base) + _fs_x100(catalog["single_stock_surcharge_x100"])


def equity_beta(product, catalog: Mapping = HYPOTHETICAL_STRESS_CATALOG) -> tuple[Fraction, str]:
    """Beta einer Aktienposition und seine Herkunft (H-314 §2, Rangfolge).

    1. erfasstes ``equity_beta_x100`` (Einzeltitel: Boden 1.00);
    2. Einzeltitel oder Themenprodukt: Sektor-Beta (Einzeltitel zusätzlich
       ``max(1.00, β) + 0.20``);
    3. sonst (breiter Fonds/ETF) 1.00."""
    single = str(getattr(product, "product_type", "") or "").strip() == FS_SINGLE_STOCK_TYPE
    recorded = getattr(product, "equity_beta_x100", None)
    if recorded is not None:
        beta = _fs_x100(recorded)
        if single:
            beta = max(beta, _fs_x100(catalog["single_stock_floor_x100"]))
        return beta, BETA_ORIGIN_PRODUCT
    theme = str(getattr(product, "sub_asset_class", "") or "").startswith(FS_THEME_PREFIX)
    if single or theme:
        sectors = sector_exposure_for_product(
            getattr(product, "sector_exposure_json", None), getattr(product, "sub_asset_class", None))
        beta = _fs_sector_beta(sectors, catalog)
        # H-332: ohne Sektordaten ist es die strenge Annahme, kein Branchenwert.
        known = any(max(0, int(v or 0)) for v in (sectors or {}).values())
        return ((_fs_single_stock_beta(beta, catalog) if single else beta),
                BETA_ORIGIN_SECTOR if known else BETA_ORIGIN_NO_SECTOR)
    return _fs_x100(catalog["fund_beta_x100"]), BETA_ORIGIN_FUND


def equity_beta_without_product(catalog: Mapping = HYPOTHETICAL_STRESS_CATALOG) -> tuple[Fraction, str]:
    """Aktie ohne Produktdaten: strenge Annahme wie Einzeltitel ohne Sektordaten."""
    return _fs_single_stock_beta(_fs_x100(catalog["sector_beta_unassigned_x100"]), catalog), BETA_ORIGIN_NO_PRODUCT


# --- Positionen ---------------------------------------------------------------

def position_from_product(key: str, label: str, amount_rappen: int, bucket: str, product,
                          currency_exposure: Mapping[str, int], rating: str) -> dict:
    """Positionseintrag für ``compute_factor_stress`` aus einem Produkt."""
    raw_duration = getattr(product, "duration_years_x10", None)
    beta, origin = equity_beta(product) if bucket == "equities" else (None, None)
    recorded = origin == BETA_ORIGIN_PRODUCT
    return {
        "key": str(key), "label": str(label or "—"), "amount_rappen": int(amount_rappen), "bucket": bucket,
        "currency_exposure": dict(currency_exposure or {}),
        # H-314 §3: NULL fehlt, 0 ist eine gültige Duration.
        "duration_years_x10": None if raw_duration is None else int(raw_duration),
        "sub_asset_class": str(getattr(product, "sub_asset_class", "") or ""),
        "rating": rating or RATING_NOT_RECORDED, "beta": beta, "beta_origin": origin,
        # Herkunft eines erfassten Betas (Grenzen-Satz; gebunden im Ergebnis).
        "beta_source": (str(getattr(product, "beta_source", "") or "").strip() or None) if recorded else None,
        "beta_as_of": (str(getattr(product, "beta_as_of", "") or "").strip() or None) if recorded else None,
    }


def position_without_product(key: str, label: str, amount_rappen: int, bucket: str,
                             currency_exposure: Mapping[str, int]) -> dict:
    """Fremdtitel bzw. Vermögensposition: keine Duration, kein Rating, strenges Beta."""
    beta, origin = equity_beta_without_product() if bucket == "equities" else (None, None)
    return {
        "key": str(key), "label": str(label or "—"), "amount_rappen": int(amount_rappen), "bucket": bucket,
        "currency_exposure": dict(currency_exposure or {}), "duration_years_x10": None,
        "sub_asset_class": "", "rating": RATING_NOT_RECORDED, "beta": beta, "beta_origin": origin,
        "beta_source": None, "beta_as_of": None,
    }


def _fs_event_basis(rows: Iterable[Mapping]) -> tuple[dict[str, int], int | None]:
    """Gewichte je Anlageklasse (bp, Summe 10000) und mittleres Aktien-Beta
    (x10000) einer Positionsliste -- die Bezugsgrösse von E1/E2 für den
    Vorschlag (dieselben Zielbeträge wie H1-H6)."""
    amounts: dict[str, int] = {}
    equity, weighted = 0, Fraction(0)
    for p in rows:
        amount = int(p.get("amount_rappen") or 0)
        if amount <= 0:
            continue
        amounts[p["bucket"]] = amounts.get(p["bucket"], 0) + amount
        if p["bucket"] == "equities":
            equity += amount
            weighted += p["beta"] * amount
    weights = largest_remainder(10000, amounts, sorted(amounts)) if amounts else {}
    return weights, (int(round(weighted / equity * 10000)) if equity else None)


def _fs_shares(exposure: Mapping[str, int]) -> tuple[dict[str, Fraction], Fraction]:
    """Exposure einer Position als Anteile (normiert innerhalb der Position wie
    ``aggregate_exposures``) und der nicht zugeordnete Anteil."""
    clean = {str(k).strip(): max(0, int(v or 0)) for k, v in (exposure or {}).items()}
    total = sum(clean.values())
    if total <= 0:
        return {}, Fraction(1)
    return {k: Fraction(v, total) for k, v in clean.items() if v > 0}, Fraction(0)


def _fs_duration(position: Mapping, catalog: Mapping) -> tuple[Fraction | None, str]:
    raw = position.get("duration_years_x10")
    if raw is not None:
        return Fraction(int(raw), 10), DURATION_ORIGIN_PRODUCT
    proxies = catalog.get("duration_proxy_years_x100") or {}
    sub = position.get("sub_asset_class") or ""
    if catalog.get("duration_proxy_released") and sub in proxies:
        return Fraction(int(proxies[sub]), 100), DURATION_ORIGIN_PROXY
    return None, DURATION_ORIGIN_MISSING


# --- Rechnung -----------------------------------------------------------------

def _fs_cell(loss: Fraction, value: int, currency: str) -> dict:
    loss_rappen = int(round(loss))
    loss_bps = int(round(loss / value * 10000))
    return {
        "status": FS_STATUS_COMPUTED, "loss_rappen": loss_rappen, "loss_bps": loss_bps,
        "betrag_text": format_amount_minor(loss_rappen, currency),
        "prozent_text": format_bps_signed_pct(loss_bps, decimals=1),
    }


def _fs_not_shown(reason_code: str, positions: Iterable[str] = ()) -> dict:
    return {"status": FS_CELL_NOT_SHOWN, "reason_code": reason_code, "loss_rappen": None, "loss_bps": None,
            "betrag_text": "—", "prozent_text": "—",
            "grund": _terms.HYPO_STRESS_REASON_TEXTS[reason_code], "positionen": list(positions)}


def compute_factor_stress(positions: list[Mapping[str, Any]], *, reference_currency: str,
                          catalog: Mapping = HYPOTHETICAL_STRESS_CATALOG) -> dict:
    """Verlust je Szenario H1-H6 für eine Positionsliste (H-314 §2).

    ``positions``: Einträge aus ``position_from_product`` /
    ``position_without_product``, ``amount_rappen > 0`` in der
    Referenzwährung. V = Σ amount. Liefert ``scenarios`` (je ID eine Zelle),
    ``coverage`` (Anteile in bp) und die Positionen ohne Duration."""
    ref = str(reference_currency or "CHF").upper()
    rows = [p for p in positions if int(p.get("amount_rappen") or 0) > 0]
    value = sum(int(p["amount_rappen"]) for p in rows)
    if value <= 0:
        raise ValueError("compute_factor_stress braucht einen positiven Depotwert")
    bonds = [p for p in rows if p["bucket"] == "bonds"]
    equities = [p for p in rows if p["bucket"] == "equities"]
    durations = {p["key"]: _fs_duration(p, catalog) for p in bonds}
    missing = [p for p in sorted(bonds, key=lambda p: (-int(p["amount_rappen"]), p["label"]))
               if durations[p["key"]][0] is None]
    spreads = catalog["spread_widening_bps"]

    scenarios: dict[str, dict] = {}
    for sc in catalog["scenarios"]:
        sid, kind = sc["id"], sc["kind"]
        if sc.get("currency_scope") and ref != sc["currency_scope"]:
            scenarios[sid] = _fs_not_shown(ReasonCode.STRESS_HYPO_REFERENCE_CURRENCY_UNSUPPORTED.value)
            continue
        if kind in ("rates", "spread") and missing:
            scenarios[sid] = _fs_not_shown(ReasonCode.STRESS_RATE_DURATION_MISSING.value,
                                        [p["label"] for p in missing])
            continue
        loss = Fraction(0)
        if kind in ("fx_all", "fx_single"):
            shock = Fraction(int(sc["shock_bps"]), 10000)
            for p in rows:
                shares, unassigned = _fs_shares(p["currency_exposure"])
                if kind == "fx_all":
                    affected = sum((s for c, s in shares.items() if c != ref), Fraction(0))
                else:
                    affected = shares.get(sc["currency"], Fraction(0))
                loss -= shock * int(p["amount_rappen"]) * (affected + unassigned)
        elif kind == "rates":
            shift = Fraction(int(sc["shift_bps"]), 10000)
            for p in bonds:
                loss -= durations[p["key"]][0] * shift * int(p["amount_rappen"])
        elif kind == "spread":
            for p in bonds:
                widening = Fraction(int(spreads.get(p.get("rating") or RATING_NOT_RECORDED,
                                                    spreads[RATING_NOT_RECORDED])), 10000)
                loss -= durations[p["key"]][0] * widening * int(p["amount_rappen"])
        elif kind == "equity":
            shock = Fraction(int(sc["shock_bps"]), 10000)
            for p in equities:
                loss -= shock * p["beta"] * int(p["amount_rappen"])
        else:  # pragma: no cover - Katalogvertrag
            raise ValueError(f"unbekannte Szenarioart {kind!r}")
        scenarios[sid] = _fs_cell(loss, value, ref)

    unassigned_amount = sum((_fs_shares(p["currency_exposure"])[1] * int(p["amount_rappen"]) for p in rows), Fraction(0))
    bond_amount = sum(int(p["amount_rappen"]) for p in bonds)
    equity_amount = sum(int(p["amount_rappen"]) for p in equities)
    duration_amounts = {o: 0 for o in DURATION_ORIGINS}
    for p in bonds:
        duration_amounts[durations[p["key"]][1]] += int(p["amount_rappen"])
    beta_amounts = {o: 0 for o in BETA_ORIGINS}
    for p in equities:
        beta_amounts[p["beta_origin"]] += int(p["amount_rappen"])
    # H-342 N-P1-2: Anteile aus den Betraegen; ein Betrag > 0 bleibt >= 1 bp, ein Teil
    # damit < 10'000 bp -- nie «100.0 % erfasst» neben «Keine Duration erfasst für …».
    duration_bps = largest_remainder_visible(10000, duration_amounts, DURATION_ORIGINS) if bond_amount else None
    beta_bps = largest_remainder_visible(10000, beta_amounts, BETA_ORIGINS) if equity_amount else None
    unrated = sum(int(p["amount_rappen"]) for p in bonds if (p.get("rating") or RATING_NOT_RECORDED) == RATING_NOT_RECORDED)
    bucket_weights, beta_x10000 = _fs_event_basis(rows)
    recorded = [p for p in equities if p["beta_origin"] == BETA_ORIGIN_PRODUCT]
    recorded_dates = sorted(p["beta_as_of"] for p in recorded if p.get("beta_as_of"))
    coverage = {
        "depot_value_rappen": value,
        "currency_unassigned_bps": _fs_share_bps(unassigned_amount, value),
        "bond_amount_rappen": bond_amount,
        "duration_coverage_bps": duration_bps[DURATION_ORIGIN_PRODUCT] if duration_bps else None,
        "duration_proxy_bps": duration_bps[DURATION_ORIGIN_PROXY] if duration_bps else None,
        "duration_missing_bps": duration_bps[DURATION_ORIGIN_MISSING] if duration_bps else None,
        "rating_missing_bps": _fs_share_bps(unrated, bond_amount) if bond_amount else None,
        "equity_amount_rappen": equity_amount,
        "beta_origin_bps": beta_bps,
        # Mittleres Beta (x10000); E1/E2 rechnen genau mit diesem Wert.
        "equity_beta_x10000": beta_x10000,
        # Herkunft erfasster Betas: Quellen, ältester Stichtag, ob einer fehlt.
        "beta_sources": sorted({p["beta_source"] for p in recorded if p.get("beta_source")}),
        "beta_as_of_min": recorded_dates[0] if recorded_dates else None,
        "beta_as_of_missing": any(not p.get("beta_as_of") for p in recorded),
        # Gewichte je Anlageklasse (bp): Bezugsgrösse von E1/E2 für diese Seite.
        "bucket_weights_bps": bucket_weights,
    }
    return {"status": FS_STATUS_COMPUTED, "scenarios": scenarios, "coverage": coverage,
            "missing_duration_positions": [p["label"] for p in missing]}


# --- Block für den Depot-Check -------------------------------------------------

def _fs_share_bps(part, total) -> int:
    """Anteil in bp, gerundet; H-332: ein Teil > 0 bleibt > 0 bp, ein Teil
    unter dem Ganzen bleibt < 10'000 bp (sonst fiele er weg bzw. hiesse «alle»)."""
    share = Fraction(part) / Fraction(total) * 10000
    bps = int(round(share))
    if 0 < share and bps == 0:
        return 1
    if share < 10000 and bps == 10000:
        return 9999
    return bps


def _fs_pct(bps) -> str:
    """Anteil mit einer Nachkommastelle; H-332 (Grenzaussagen): ein Teil wird nie
    als «100.0 %» bzw. «0.0 %» ausgewiesen, wenn er es nicht genau ist."""
    text = format_bps_as_pct(bps, decimals=1)
    if bps is None:
        return text
    if 0 < int(bps) < 10000 and text == format_bps_as_pct(10000, decimals=1):
        return "> " + format_bps_as_pct(9990, decimals=1)
    if 0 < int(bps) and text == format_bps_as_pct(0, decimals=1):
        return "< " + format_bps_as_pct(10, decimals=1)
    return text


def duration_coverage_text(bps) -> str | None:
    """App-Hinweis zur Duration (H-322 P2-11): nur bei Teilabdeckung."""
    if bps is None or not 0 < int(bps) < 10000:
        return None
    return _terms.DC_DURATION_COVERAGE_TEXT.format(x=_fs_pct(bps))


def coverage_lines(scope: Mapping) -> list[str]:
    """Abdeckungssätze eines Ergebnisses (Kundentexte, aus den bp formatiert)."""
    cov = scope["coverage"]
    lines = []
    if cov["bond_amount_rappen"]:
        shares = (("erfasst", cov["duration_coverage_bps"]), ("annahme", cov["duration_proxy_bps"]),
                  ("fehlt", cov["duration_missing_bps"]))
        lines.append(_terms.HYPO_DURATION_COVERAGE_TEXT.format(teile=", ".join(
            _terms.HYPO_DURATION_COVERAGE_PARTS[key].format(x=_fs_pct(bps)) for key, bps in shares if bps)))
        if scope["missing_duration_positions"]:
            lines.append(_terms.HYPO_DURATION_MISSING_POSITIONS_TEXT.format(
                names=", ".join(scope["missing_duration_positions"])))
        if cov["rating_missing_bps"]:
            lines.append(_terms.HYPO_RATING_MISSING_TEXT.format(x=_fs_pct(cov["rating_missing_bps"])))
    if cov["currency_unassigned_bps"]:
        lines.append(_terms.HYPO_CURRENCY_UNASSIGNED_TEXT.format(x=_fs_pct(cov["currency_unassigned_bps"])))
    return lines


def _fs_swiss_date(iso: str) -> str:
    year, month, day = (int(part) for part in str(iso).split("-"))
    return f"{day:02d}.{month:02d}.{year}"  # wie alle Daten im Dokument: 30.06.2025


def beta_origin_parts(cov: Mapping) -> str | None:
    """Herkunft des Betas nach Anteil (nur Anteile > 0), mit Quelle und
    ältestem Stichtag erfasster Betas; ohne Aktien ``None``."""
    if not cov.get("equity_amount_rappen"):
        return None
    origin = cov["beta_origin_bps"]
    parts = []
    for key in BETA_ORIGINS:
        if not origin.get(key):
            continue
        fmt = _terms.HYPO_BETA_ORIGIN_PARTS[key]
        if key == BETA_ORIGIN_PRODUCT:
            oldest = cov.get("beta_as_of_min")
            if not oldest:
                stand = _terms.HYPO_BETA_STAND_MISSING
            elif cov.get("beta_as_of_missing"):
                stand = _terms.HYPO_BETA_STAND_PARTLY.format(stand=_fs_swiss_date(oldest))
            else:
                stand = _terms.HYPO_BETA_STAND_OLDEST.format(stand=_fs_swiss_date(oldest))
            parts.append(fmt.format(x=_fs_pct(origin[key]), stand=stand,
                                    quelle="; ".join(cov.get("beta_sources") or []) or _terms.HYPO_BETA_SOURCE_MISSING))
        else:
            parts.append(fmt.format(x=_fs_pct(origin[key])))
    return f"{cov['equity_beta_x10000'] / 10000:.2f}; " + ", ".join(parts)


def factor_stress_block(ist_positions: list[Mapping] | None, soll_positions: list[Mapping] | None, *,
                        reference_currency: str, ist_reason: str | None = None,
                        soll_reason: str | None = None,
                        catalog: Mapping = HYPOTHETICAL_STRESS_CATALOG) -> dict:
    """Block ``hypothetical_stress`` des Depot-Checks: IST und SOLL je Szenario,
    Abdeckung, gegliederte Hinweise und der Freigabevermerk."""
    ref = str(reference_currency or "CHF").upper()

    def _scope(positions, reason, reason_code):
        # ``reason``: Grund des Aufrufers; ``reason_code``: Grund dieser Seite,
        # wenn sie keine Positionen hat (IST: nicht bewertet, SOLL: kein Vorschlag).
        if reason:
            return None, reason
        if not positions or sum(int(p.get("amount_rappen") or 0) for p in positions) <= 0:
            return None, reason_code
        return compute_factor_stress(positions, reference_currency=ref, catalog=catalog), None

    ist, ist_code = _scope(ist_positions, ist_reason, ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
    soll, soll_code = _scope(soll_positions, soll_reason, ReasonCode.STRESS_SOLL_NOT_AVAILABLE.value)
    rows = []
    for sc in catalog["scenarios"]:
        sid = sc["id"]
        rows.append({
            "id": sid, "label": _terms.HYPO_STRESS_LABELS[sid], "beschreibung": _terms.HYPO_STRESS_DESCRIPTIONS[sid],
            "ist": ist["scenarios"][sid] if ist else _fs_not_shown(ist_code),
            "soll": soll["scenarios"][sid] if soll else _fs_not_shown(soll_code),
        })
    side_label = {"ist": _terms.HYPO_SIDE_LABELS["ist"], "soll": _terms.HYPO_SIDE_LABELS["soll"]}
    scope_code = {"ist": ist_code, "soll": soll_code}
    # Abdeckung: (Satz, Seite) -- Seite "ist"/"soll"/"beide", damit ein Kanal
    # mit nur einer Spalte (Beratungsbericht: Vorschlag) nur deren Saetze zeigt.
    items: list[tuple[str, str]] = []
    for side in ("ist", "soll"):
        if scope_code[side]:
            items.append((_terms.HYPO_SIDE_NOT_COMPUTED_TEXT.format(
                side=side_label[side], titel=_terms.HYPO_STRESS_TITLE,
                grund=_terms.HYPO_STRESS_REASON_TEXTS[scope_code[side]]), side, None))
    # Nicht ausgewiesene Zellen: je Grund EIN Satz mit den betroffenen Szenarien.
    grouped: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        for side in ("ist", "soll"):
            cell = row[side]
            if cell["status"] == FS_CELL_NOT_SHOWN and cell["reason_code"] != scope_code[side]:
                grouped.setdefault((side, cell["grund"]), []).append(row["label"])
    done: set[tuple[str, str]] = set()
    for (side, grund), labels in grouped.items():
        if (side, grund) in done:
            continue
        other = "soll" if side == "ist" else "ist"
        if grouped.get((other, grund)) == labels:
            done.add((other, grund))
            items.append((_terms.HYPO_CELLS_NOT_SHOWN_TEXT.format(
                side=_terms.HYPO_BOTH_SIDES_LABEL, labels=", ".join(labels), grund=grund), "beide",
                {s: _terms.HYPO_CELLS_NOT_SHOWN_TEXT.format(side=side_label[s], labels=", ".join(labels), grund=grund)
                 for s in ("ist", "soll")}))
        else:
            items.append((_terms.HYPO_CELLS_NOT_SHOWN_TEXT.format(
                side=side_label[side], labels=", ".join(labels), grund=grund), side, None))
    # Abdeckung je Seite; ein für beide Seiten gleicher Satz steht einmal.
    cov_lines = {side: coverage_lines(scope) for side, scope in (("ist", ist), ("soll", soll)) if scope}
    shared = [line for line in cov_lines.get("ist", []) if line in cov_lines.get("soll", [])]
    for line in shared:
        items.append((f"{_terms.HYPO_BOTH_SIDES_LABEL}: {line}", "beide",
                      {s: f"{side_label[s]}: {line}" for s in ("ist", "soll")}))
    for side, lines in cov_lines.items():
        items.extend((f"{side_label[side]}: {line}", side, None) for line in lines if line not in shared)
    # Grenzen: Herkunft des Betas nach tatsächlichem Anteil je Seite (gleich: ein Satz).
    limits: list[tuple] = []
    origin_parts = {side: beta_origin_parts(scope["coverage"]) for side, scope in (("ist", ist), ("soll", soll))
                    if scope and beta_origin_parts(scope["coverage"])}
    if len(origin_parts) == 2 and origin_parts["ist"] == origin_parts["soll"]:
        limits.append((_terms.HYPO_BETA_ORIGIN_TEXT.format(side=_terms.HYPO_BOTH_SIDES_LABEL, teile=origin_parts["ist"]),
                       "beide", {s: _terms.HYPO_BETA_ORIGIN_TEXT.format(side=side_label[s], teile=origin_parts[s])
                                 for s in ("ist", "soll")}))
    else:
        limits.extend((_terms.HYPO_BETA_ORIGIN_TEXT.format(side=side_label[s], teile=t), s, None)
                      for s, t in origin_parts.items())
    limits.extend((line, "beide", None) for line in _terms.HYPO_LIMIT_TEXTS)
    notes = [(_terms.HYPO_NOTE_HEADINGS[0], items), (_terms.HYPO_NOTE_HEADINGS[1], limits)]
    released = bool(catalog.get("ic_released"))
    return {
        "status": FS_STATUS_COMPUTED if (ist or soll) else FS_STATUS_NOT_COMPUTED,
        "titel": _terms.HYPO_STRESS_TITLE, "einleitung": _terms.HYPO_STRESS_INTRO,
        "katalog_version": catalog["version"], "katalog_hash": hypothetical_stress_catalog_hash(),
        "ic_freigegeben": released, "fusstext": None if released else _terms.IC_UNRELEASED_FOOTER,
        "freigabe_text": None if released else _terms.HYPO_RELEASE_TEXT.format(fusstext=_terms.IC_UNRELEASED_FOOTER),
        "referenzwaehrung": ref,
        "ist": ist, "ist_reason_code": ist_code, "soll": soll, "soll_reason_code": soll_code,
        "zeilen": rows,
        # ``einzeln``: für Sätze beider Seiten die Fassung je Seite (Kanal mit nur
        # einer Spalte, z. B. Beratungsbericht); sonst None.
        "hinweise": [{"titel": title, "punkte": [entry[0] for entry in entries],
                      "seiten": [entry[1] for entry in entries],
                      "einzeln": [entry[2] for entry in entries]} for title, entries in notes if entries],
    }


def factor_stress_unavailable(reason_code: str, *, reference_currency: str) -> dict:
    """Block ohne IST und SOLL (z. B. Bewertung gesperrt)."""
    return factor_stress_block(None, None, reference_currency=reference_currency,
                               ist_reason=reason_code, soll_reason=reason_code)


def soll_event_basis(db: Session, mandate) -> dict | None:
    """Bezugsgrösse von E1/E2 für den Vorschlag: Gewichte je Anlageklasse und
    mittleres Aktien-Beta aller Zielbeträge des massgebenden Laufs -- derselbe
    Lauf, dieselben Positionen (auch ungehaltene) und dieselbe Beta-Regel wie
    der SOLL-Block der Faktorschocks. Ohne Lauf bzw. Zielbeträge ``None``."""
    run, _has_holdings, _external = _select_latest_run_holdings_external(db, mandate)
    if run is None:
        return None
    rows = (
        db.query(RecommendationPosition, Product)
        .join(Product, Product.id == RecommendationPosition.product_id)
        .filter(RecommendationPosition.run_id == run.id)
        .all()
    )
    positions = [position_from_product(pos.id, getattr(product, "product_name", None),
                                       _safe_int(getattr(pos, "target_amount_rappen", 0)),
                                       _bucket_key_from_product(product), product, {}, None)
                 for pos, product in rows if _safe_int(getattr(pos, "target_amount_rappen", 0)) > 0]
    weights, beta = _fs_event_basis(positions)
    return {"weights_bps": weights, "equity_beta_x10000": beta} if weights else None



def ist_equity_beta_from_snapshot(db: Session, snapshot: Mapping) -> int | None:
    """Mittleres Aktien-Beta des IST aus einem Depot-Snapshot (E1/E2 des
    heutigen Depots): Aktienanteil je Position x Betrag, Beta nach
    ``equity_beta``; Fremdtitel (ohne Produkt) mit der strengen Annahme.
    Ohne Aktien ``None``."""
    positions = list(snapshot.get("positions") or [])
    ids = sorted({str(p["product_id"]) for p in positions if p.get("product_id")})
    products = {p.id: p for p in db.query(Product).filter(Product.id.in_(ids)).all()} if ids else {}
    total, weighted = Fraction(0), Fraction(0)
    for p in positions:
        share = Fraction(_safe_int((p.get("bucket_weights_bps") or {}).get("equities", 0)), 10000)
        amount = _safe_int(p.get("amount_base_rappen"))
        if share <= 0 or amount <= 0:
            continue
        product = products.get(str(p.get("product_id") or ""))
        beta = equity_beta(product)[0] if product is not None else equity_beta_without_product()[0]
        total += share * amount
        weighted += share * amount * beta
    return int(round(weighted / total * 10000)) if total else None


def hypothetical_stress_catalog_hash() -> str:
    """Pruefwert des Katalogs (Bindung im DepotCheckAnalysisV3)."""
    return evidence_hash(HYPOTHETICAL_STRESS_CATALOG, scheme=SCHEME_V1_ASCII)


def _product_currency_exposure(prod) -> tuple[dict, str]:
    """PO-06 (Audit 2026-11): Exposure aus den Produktdaten (gepflegtes JSON,
    sonst Absicherungs-Kennzeichen + Produktwaehrung); der Sub-Klassen-Proxy
    nur, wenn Produktdaten fehlen. Liefert (Exposure, Herkunft)."""
    return currency_exposure_with_source(
        getattr(prod, "currency_exposure_json", None),
        getattr(prod, "sub_asset_class", None),
        product_currency=getattr(prod, "currency", None),
        product_name=getattr(prod, "product_name", None),
        product_type=getattr(prod, "product_type", None),
        # N-856-1: Stammdatenfeld (P1), dreiwertig; None = unbekannt -> Namens-Heuristik/Proxy.
        is_hedged=getattr(prod, "is_hedged", None),
        hedge_currency=getattr(prod, "hedge_currency", None),
    )


def _hypothetical_stress_block(result: dict, mandate, stress_ist: list[dict], soll_pairs,
                               position_currency_exp: Mapping, position_rating: Mapping) -> dict:
    """H-314 W4-1: Faktorschocks H1-H6 auf das bewertete IST (dieselben Betraege
    wie das Exposure) und auf ALLE Zielbetraege des Laufs (SOLL) -- auch auf
    Titel, die (noch) nicht gehalten werden."""
    soll = []
    for rec_pos, prod in soll_pairs:
        target = _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
        if target <= 0:
            continue
        bucket = _bucket_key_from_product(prod)
        exposure = position_currency_exp.get(rec_pos.id)
        rating = position_rating.get(rec_pos.id)
        if exposure is None:  # nicht im IST-Durchlauf (ungehalten): dieselbe Regel
            exposure = _product_currency_exposure(prod)[0]
            rating = _credit_rating_class(prod) if bucket == "bonds" else None
        soll.append(position_from_product(
            rec_pos.id, getattr(prod, "product_name", None), target, bucket, prod, exposure or {}, rating))
    complete = result.get("ist_bewertung_status") == IST_STATUS_COMPLETE
    return factor_stress_block(
        stress_ist if complete else None, soll if not result.get("soll_ausgeblendet") else None,
        reference_currency=_mandate_currency(mandate),
        ist_reason=None if complete else ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value,
        soll_reason=ReasonCode.STRESS_SOLL_NOT_AVAILABLE.value if result.get("soll_ausgeblendet") or not soll else None)


def _withhold_partial_ist(result: dict) -> None:
    """H-306 AUD-DC-09: ist ein Titel nicht bewertbar, gibt es keine Aussage
    ueber das ganze Depot -- kein Total, keine Quote, kein HHI, kein Exposure,
    keine Drift. Betraege der bewerteten Titel bleiben (absolute Zahlen)."""
    result["ist_bewertung_status"] = IST_STATUS_INCOMPLETE
    result["total_advisory_wealth_rappen"] = None
    for info in result["buckets"].values():
        info.update(ist_bps=None, drift_bps=None, in_band=None)
    for dim in ("country", "sector", "currency"):
        result[f"{dim}_exposure_bps"] = {}
        result[f"{dim}_exposure_drift_bps"] = {}
        result[f"{dim}_exposure_coverage_bps"] = None
    result["exposure_zuordnung"] = {}
    result["currency_exposure_source_bps"] = {}
    result["equity_share_bps"] = None
    result["equity_sector_exposure_bps"] = {}
    result["concentration_hhi"] = {key: None for key in result["concentration_hhi"]}
    result["concentration_hhi_zugeordnet"] = {key: None for key in result["concentration_hhi_zugeordnet"]}
    result["concentration_hhi_abdeckung_bps"] = {key: None for key in result["concentration_hhi_abdeckung_bps"]}
    for row in result["top_positions"]:
        row["weight_bps"] = None
    for row in result.get("fremdbestand") or []:
        row["weight_bps"] = None
    result["fund_characteristics"]["covered_share_bps"] = None
    result["liquidity_profile"] = {key: None for key in result["liquidity_profile"]}


def _wealth_basis(ta, positions_with_products, result: dict) -> dict:
    """H-306 AUD-DC-03: die drei Vermoegensgroessen des Depotchecks, je eine
    Definition (Owner-Fachlogik: Cashflow = IST/Gesamtvermoegen, Torte =
    SOLL/Beratungsvermoegen):

    * ``beratungsvermoegen_rappen``: Beratungsvermoegen bei Berechnung der
      Strategie (Summe der Vermoegenspositionen "Beratungsvermoegen",
      ``TargetAllocation.advisory_wealth_at_generation_rappen``) -- dieselbe Zahl
      wie Strategie und Kostenausweis (Etikett «Beratungsvermögen»).
    * ``investierbares_vermoegen_rappen``: Beratungsvermoegen minus
      Liquiditaetsreserve ausserhalb der Strategie = Basis der Zielbetraege:
      Zielquote (``target_weight_bps``) x Basis = Zielbetrag.
    * ``depotwert_ist_rappen``: bewerteter Bestand des Depots (Empfehlungstitel
      Stueck x Kurs plus Titel ausserhalb der Empfehlung, FX); ``None``, wenn
      das IST nicht vollstaendig belegt ist (Etikett «Depotwert»).
    """
    advisory = getattr(ta, "advisory_wealth_at_generation_rappen", None) if ta is not None else None
    reserve = getattr(ta, "external_reserve_at_generation_rappen", None) if ta is not None else None
    advisory = None if advisory is None else int(advisory)
    reserve = 0 if reserve is None else max(0, int(reserve))
    targets = [_safe_int(getattr(rec, "target_amount_rappen", 0)) for rec, _prod in positions_with_products]
    wealth_path = result.get("ist_quelle") == IST_SOURCE_WEALTH
    complete = result.get("ist_bewertung_status") == IST_STATUS_COMPLETE
    return {
        "beratungsvermoegen_rappen": advisory,
        "liquiditaetsreserve_rappen": None if advisory is None else reserve,
        "investierbares_vermoegen_rappen": None if advisory is None else max(0, advisory - reserve),
        "zielbetraege_summe_rappen": sum(t for t in targets if t > 0),
        # ist1 (C-H378-05): ohne Titelbestand nur die Depotpositionen, nie Konten.
        "depotwert_ist_rappen": (
            (result.get("depotwert_erfasst_rappen") if wealth_path else result.get("total_advisory_wealth_rappen"))
            if complete else None),
        "depotwert_art": "erfasst" if wealth_path and complete else "bewertet",
    }


def _amount_text(currency: str, minor, *, whole: bool = False) -> str:
    """Betrag in Rappen -> ``CHF 148'200.50`` (Kundentext); ``whole``: ganze
    Einheiten half-up wie die Betraege im PDF (``CHF 2'053'139``)."""
    minor = max(0, int(minor or 0))
    francs, rappen = ((minor + 50) // 100, 0) if whole else divmod(minor, 100)
    return f"{currency} " + f"{francs:,}".replace(",", "'") + (f".{rappen:02d}" if rappen else "")


def ist_bucket_display(buckets: Mapping, total_rappen) -> dict | None:
    """H-318b P2-2: Anzeige der IST-Tabelle (Anlageklassen heute) -- gerundet
    wird NUR die Anzeige, Status und Hinweise bleiben ungerundet:

    * «Anteil heute» in Zehntelprozent nach groesstem Rest auf den exakten
      Betraegen (Summe exakt 100.0 %), «Wert heute» in ganzen Einheiten nach
      groesstem Rest (Summe = Depotwert in ganzen Einheiten);
    * «Ziel» wie ueberall apportioniert (``allocation_pct_texts``), die
      «Abweichung» aus den angezeigten Werten (IST − Ziel geht in der Zeile auf).

    EINE Quelle fuer API/App (``ist_anzeige``), PDF und Hinweistexte; ``None``
    ohne bewerteten Bestand."""
    total = int(total_rappen or 0) if total_rappen is not None else 0
    keys = [key for key in BUCKET_LABELS if key in (buckets or {})]
    if total <= 0 or not keys:
        return None
    amounts = [max(0, int((buckets[key] or {}).get("ist_rappen") or 0)) for key in keys]
    tenths = split_largest_remainder(1000, amounts, keys)
    units = split_largest_remainder(whole_units(total), amounts, keys)
    soll = {key: int((buckets[key] or {}).get("soll_bps") or 0) for key in keys
            if (buckets[key] or {}).get("soll_bps") is not None}
    soll_text = allocation_pct_texts(soll) if any(soll.values()) else {}
    rows = {}
    for key, tenth, unit in zip(keys, tenths, units):
        row = {"anteil_text": f"{tenth // 10}.{tenth % 10} %", "anteil_zehntel": tenth, "wert_einheiten": unit}
        if key in soll_text:
            soll_tenths = int(round(float(soll_text[key].replace("%", "").strip()) * 10))
            drift = tenth - soll_tenths
            row["ziel_text"] = soll_text[key]
            row["abweichung_text"] = format_pp_bps(drift * 10)  # H-318b A2: eine Einheit
        rows[key] = row
    return {"zeilen": rows, "total": {"anteil_text": "100.0 %", "wert_einheiten": whole_units(total)}}


def ist_position_display(display: Mapping | None, records, bucket_of) -> dict:
    """H-318b P2-3: Anteil und Wert je Position, apportioniert auf den
    angezeigten Wert ihrer Anlageklasse (``ist_bucket_display``): eine Position,
    die allein eine Anlageklasse bildet, zeigt in beiden Tabellen dieselbe Zahl,
    und die Positionen einer Klasse summieren auf die Klassenzeile.
    ``records`` = alle bewerteten Positionen, ``bucket_of(record)`` = Klasse."""
    rows = (display or {}).get("zeilen") or {}
    members: dict[str, list] = {}
    for rec in records or []:
        bucket = bucket_of(rec)
        if bucket in rows and int(rec.get("amount_rappen") or 0) > 0:
            members.setdefault(bucket, []).append(rec)
    out: dict[str, dict] = {}
    for bucket, recs in members.items():
        amounts = [int(r["amount_rappen"]) for r in recs]
        ids = [str(r["position_id"]) for r in recs]
        tenths = split_largest_remainder(int(rows[bucket]["anteil_zehntel"]), amounts, ids)
        units = split_largest_remainder(int(rows[bucket]["wert_einheiten"]), amounts, ids)
        for pid, tenth, unit in zip(ids, tenths, units):
            out[pid] = {"anteil_text": f"{tenth // 10}.{tenth % 10} %", "wert_einheiten": unit}
    return out


def depot_check_basis(ta, target_bucket_rappen: Mapping, buckets: Mapping, depot_rappen,
                      ist_status: str | None, currency: str) -> dict | None:
    """H-318b (Pruefer A318b2, Koordinator-Entscheide P1-1/P1-2/P2-1/P2-3):
    Ziel und Band des DEPOTCHECKS auf den Depotwert D. Die Strategiequoten in
    ``buckets[*].soll_bps/band_*/in_band`` bleiben unveraendert (Beratungsbericht,
    Erkenntnisse, Reporting lesen sie); die Depotbasis steht in eigenen Feldern.

    Annahme (offengelegt): die fixe Reserve R der Strategie liegt ganz in
    diesem Depot. Dann ist das Ziel der Reserve R_b / D, die uebrigen Klassen
    teilen den Rest D - R im Verhaeltnis ihrer Strategiequoten w_b:
    w_b x (D - R) / (D x W), W = Summe der w_b ausserhalb der Reserve. Die Ziele
    ergeben zusammen exakt 100 % (groesster Rest auf 10000 bps). Bei D <= R ist
    das Ziel 100 % Reserve (mehrere Reserven anteilig R_b / R), die uebrigen
    Klassen 0 % -- Status «ausserhalb», sobald dort Bestand liegt.

    ``None``: ohne Punktband mit Reserve, ohne Depotwert, bei D = S (die
    Strategiequoten gelten unveraendert), bei einer Strategie nur aus Reserve
    mit D > R oder mit ausgeblendetem Soll. Ist der
    Bestand unvollstaendig bewertet oder abgeleitet, gibt es keine Umrechnung,
    nur den typisierten Grund (``status`` nicht_bewertbar, ``grund``)."""
    terms = _terms
    if ta is None:
        return None
    fixed = [bucket for bucket in BUCKET_LABELS
             if is_fixed_band(getattr(ta, f"band_{bucket}_min_bps", None), getattr(ta, f"band_{bucket}_max_bps", None))
             and int(target_bucket_rappen.get(bucket) or 0) > 0]
    if not fixed:
        return None
    strategy = sum(max(0, int(v or 0)) for v in target_bucket_rappen.values())
    reserve_by_bucket = {bucket: int(target_bucket_rappen[bucket]) for bucket in fixed}
    reserve = sum(reserve_by_bucket.values())
    ccy = str(currency or "CHF").upper()
    out = {"status": None, "grund": None, "hinweis": None, "erlaeuterung": None, "depot_basis_rappen": None,
           "strategie_rappen": strategy, "reserve_rappen": reserve}
    if ist_status in (IST_STATUS_INCOMPLETE, IST_STATUS_DERIVED):
        grund = (terms.DEPOT_BASIS_REASON_INCOMPLETE if ist_status == IST_STATUS_INCOMPLETE
                 else terms.DEPOT_BASIS_REASON_DERIVED)
        return {**out, "status": terms.DEPOT_BASIS_NOT_ASSESSABLE, "grund": grund,
                "hinweis": terms.DEPOT_BASIS_TEXTS[grund]}
    depot = int(depot_rappen or 0)
    if depot <= 0 or depot == strategy:
        return None
    weights = {bucket: max(0, _safe_int(getattr(ta, f"target_{bucket}_bps", 0)))
               for bucket in BUCKET_LABELS if bucket not in fixed}
    total_weight = sum(weights.values())
    if total_weight <= 0 and depot > reserve:
        # H-326 N4: Strategie nur aus Reserve -- keine Klasse traegt den Rest D - R;
        # die Strategiequoten gelten (Reserve per Betragsvergleich), kein «reicht nicht».
        return None
    below = depot <= reserve
    keys = list(BUCKET_LABELS)
    numerators = {bucket: reserve_by_bucket[bucket] * (1 if below else total_weight) for bucket in fixed}
    numerators.update({bucket: 0 if below else weights[bucket] * (depot - reserve) for bucket in weights})
    targets = dict(zip(keys, split_largest_remainder(10000, [numerators[k] for k in keys], keys)))
    rows = {}
    for bucket in keys:
        info = (buckets or {}).get(bucket) or {}
        amount = int(info.get("ist_rappen") or 0)
        if bucket in fixed:
            low = high = targets[bucket]
            in_band = info.get("in_band")  # Punktband: Betragsvergleich, unabhaengig von der Basis
        elif below:
            low = high = 0
            in_band = in_band_amount(amount, depot, 0, 0)  # Ziel 0 %: im Band nur ohne Bestand
        else:
            raw_min = getattr(ta, f"band_{bucket}_min_bps", None)
            raw_max = getattr(ta, f"band_{bucket}_max_bps", None)

            def scaled(bps):
                return None if bps is None else (2 * int(bps) * (depot - reserve) * 10000 + depot * total_weight) \
                    // (2 * depot * total_weight)
            low, high = scaled(raw_min), scaled(raw_max)
            # ungerundet: Anteil a / D gegen Grenze x (D - R) / (D x W)  <=>  a x W gegen Grenze x (D - R)
            in_band = in_band_amount(amount * total_weight, (depot - reserve) * 10000, raw_min, raw_max)
        ist_bps = info.get("ist_bps")
        rows[bucket] = {"soll_bps": targets[bucket], "band_min_bps": low, "band_max_bps": high,
                        "in_band": in_band, "drift_bps": None if ist_bps is None else int(ist_bps) - targets[bucket]}
    grund = terms.DEPOT_BASIS_REASON_BELOW_RESERVE if below else None
    amounts = {"depot": _whole(ccy, depot), "reserve": _whole(ccy, reserve),
               "rest": _whole(ccy, max(0, depot - reserve)), "strategy": _whole(ccy, strategy)}
    key = grund or terms.DEPOT_BASIS_APPLIED
    return {**out, "status": terms.DEPOT_BASIS_APPLIED, "grund": grund,
            "hinweis": terms.DEPOT_BASIS_TEXTS[key].format(**amounts),
            "erlaeuterung": terms.DEPOT_BASIS_DETAIL_TEXTS[key].format(**amounts),
            "depot_basis_rappen": depot, "zeilen": rows}


def _apply_depot_check_basis(result: dict, ta, target_bucket_rappen: Mapping, depot_rappen, currency: str) -> None:
    basis = None if result.get("soll_ausgeblendet") else depot_check_basis(
        ta, target_bucket_rappen, result["buckets"], depot_rappen, result.get("ist_bewertung_status"), currency)
    rows = (basis or {}).pop("zeilen", None) or {}
    result["depot_basis"] = basis
    for bucket, info in result["buckets"].items():
        info["depot_basis"] = rows.get(bucket)


def advisory_basis_comparison(ta, buckets: Mapping, total_rappen, currency: str) -> dict | None:
    """ist1 (H-378, Basisentscheid): Bestand und Ziel auf DERSELBEN Basis, wenn
    das IST aus den erfassten Vermoegenspositionen stammt (kein Titelbestand).

    Basis = Beratungsvermoegen vor Reserve B: das IST umfasst jede Position des
    Beratungsvermoegens (Depot nach Teilquote, Konten als Liquiditaet). Die
    Torte der Strategie summiert auf dieselbe Groesse: Zielbetraege
    ``T_b = w_b x S`` (S = B0 - R, groesster Rest) plus Liquiditaetsreserve R in
    der Liquiditaet = B0 (Beratungsvermoegen bei Berechnung). Ziel_b =
    (T_b + R[Liq]) / B0; Band (ungerundet) = (Grenze_b x S + R[Liq]) / B0;
    Urteil mit ganzzahligem Kreuzvergleich
    ``(Grenze_b x S + 10'000 x R[Liq]) x B  <=  a_b x 10'000 x B0``; Punktband
    als Frankenbetrag ``|a_b x B0 - (T_b + R[Liq]) x B| <= 100 x B0`` (+/- CHF 1
    auf der heutigen Basis). Eine Basis "nach Reserve" ist nicht definiert,
    sobald die Liquiditaet die Reserve nicht deckt (Persona A: 102'500 gegen
    242'179.08 -> negative Quote); das Depot allein liesse die Konten des
    Beratungsvermoegens weg.

    ``None``: ohne Soll-Allokation, ohne Beratungsvermoegen bei Berechnung oder
    ohne Reserve und ohne Punktband (dann S = B und die Strategiequoten gelten
    unveraendert)."""
    if ta is None:
        return None
    advisory0 = getattr(ta, "advisory_wealth_at_generation_rappen", None)
    total = int(total_rappen or 0)
    if advisory0 is None or int(advisory0) <= 0 or total <= 0:
        return None
    advisory0 = int(advisory0)
    reserve = min(advisory0, max(0, _safe_int(getattr(ta, "external_reserve_at_generation_rappen", 0))))
    strategy = advisory0 - reserve
    keys = tuple(BUCKET_LABELS)
    bands = {b: (getattr(ta, f"band_{b}_min_bps", None), getattr(ta, f"band_{b}_max_bps", None)) for b in keys}
    if reserve == 0 and not any(is_fixed_band(*band) for band in bands.values()):
        return None
    weights = {b: max(0, _safe_int(getattr(ta, f"target_{b}_bps", 0))) for b in keys}
    torte = largest_remainder(strategy, weights, keys)
    torte["liquidity"] += reserve
    targets = largest_remainder(10000, torte, keys)
    rows = {}
    for bucket in keys:
        info = (buckets or {}).get(bucket) or {}
        amount = int(info.get("ist_rappen") or 0)
        extra = 10000 * reserve if bucket == "liquidity" else 0
        raw_min, raw_max = bands[bucket]
        if raw_min is None or raw_max is None:
            low = high = in_band = None
        elif is_fixed_band(raw_min, raw_max):
            low = high = targets[bucket]
            in_band = abs(amount * advisory0 - torte[bucket] * total) <= FIXED_RESERVE_TOLERANCE_RAPPEN * advisory0
        else:
            lo_num, hi_num = int(raw_min) * strategy + extra, int(raw_max) * strategy + extra
            low, high = (2 * lo_num + advisory0) // (2 * advisory0), (2 * hi_num + advisory0) // (2 * advisory0)
            in_band = lo_num * total <= amount * 10000 * advisory0 <= hi_num * total
        ist_bps = info.get("ist_bps")
        rows[bucket] = {"soll_bps": targets[bucket], "band_min_bps": low, "band_max_bps": high,
                        "in_band": in_band, "drift_bps": None if ist_bps is None else int(ist_bps) - targets[bucket]}
    ccy = str(currency or "CHF").upper()
    amounts = {"advisory": _whole(ccy, total), "reserve": _whole(ccy, reserve), "strategy": _whole(ccy, strategy)}
    return {"status": _terms.DEPOT_BASIS_APPLIED, "grund": None, "basis": _terms.DEPOT_BASIS_KIND_ADVISORY,
            "hinweis": _terms.ADVISORY_BASIS_TEXT.format(**amounts),
            "erlaeuterung": _terms.ADVISORY_BASIS_DETAIL_TEXT.format(**amounts),
            "depot_basis_rappen": total, "strategie_rappen": strategy, "reserve_rappen": reserve, "zeilen": rows}


def _apply_advisory_basis(result: dict, ta, currency: str) -> None:
    """ist1: Vergleich auf dem Beratungsvermoegen in die Felder der Depotbasis
    (App, Depotcheck-PDF, Beratungsbericht lesen sie); das Urteil ``in_band``
    der Anlageklasse folgt derselben Rechnung (Sektion 7/8 lesen es)."""
    basis = advisory_basis_comparison(ta, result["buckets"], result.get("total_advisory_wealth_rappen"), currency)
    rows = (basis or {}).pop("zeilen", None) or {}
    result["depot_basis"] = basis
    for bucket, info in result["buckets"].items():
        row = rows.get(bucket)
        info["depot_basis"] = row
        if row is not None:
            info["in_band"] = row["in_band"]


def fixed_reserve_notes(buckets: Mapping, currency: str) -> list[str]:
    """H-310b / H-318b P1-6: Punktband als Frankenbetrag erklaert -- verlangt,
    gehalten und Differenz in der Mandatswaehrung auf den Rappen (P2-6: keine
    ganzen Franken neben einer Rappendifferenz), geprueft mit Toleranz +/- 1
    (core.band_rule). EINE Textquelle fuer App (``band_hinweise``) und PDF."""
    ccy = str(currency or "CHF").upper()
    notes = []
    for bucket in BUCKET_LABELS:
        item = (buckets or {}).get(bucket) or {}
        reserve = item.get("band_fixed_reserve_rappen")
        if not item.get("band_fixed_label") or reserve is None or item.get("in_band") is None:
            continue
        held = int(item.get("ist_rappen") or 0)
        gap = held - int(reserve)
        sign = "+" if gap > 0 else "−" if gap < 0 else ""

        def exact(minor: int) -> str:
            return f"{ccy} " + f"{minor // 100:,}".replace(",", "'") + f".{minor % 100:02d}"
        notes.append(
            f"{item.get('label') or BUCKET_LABELS[bucket]}: {item['band_fixed_label']} (Reservebetrag der "
            f"Strategie) {exact(int(reserve))}, gehalten {exact(held)}, Differenz "
            f"{sign}{exact(abs(gap))} – {'im Band' if item.get('in_band') else 'ausserhalb'}. "
            f"Geprüft wird der Betrag (Toleranz ± {ccy} 1.00); die Prozentangaben sind gerundete Quoten."
        )
    return notes


def _whole(ccy: str, minor) -> str:
    return format_amount_minor(int(minor or 0), ccy)


def _mandate_currency(mandate) -> str:
    return str(getattr(mandate, "base_currency", None) or "CHF").upper()


def _incomplete_valuation_note(result: dict) -> str:
    """H-306 AUD-DC-09: Kundenhinweis statt "IST aus Zielbetraegen" -- das
    Depot ist erfasst, aber nicht jeder Titel hat einen belegten Wert.
    C-H333-08: nur Anzahl und Grund; der bewertete Teilbestand ist kein
    Kundenwert (er bleibt intern in ``bewerteter_teilbestand_rappen``)."""
    return incomplete_valuation_text(int(result.get("fremdbestand_nicht_bewertbar") or 0))


def _exposure_assignment_of(result: dict, dim: str) -> dict[str, int]:
    """C-H333-09: ungerundete Abdeckung; fehlt sie (Altdaten), die Untergrenze
    aus den gerundeten bps -- nie die gerundete Quote als Schranke."""
    exact = (result.get("exposure_zuordnung") or {}).get(dim)
    if exact and int(exact.get("gesamt") or 0) > 0:
        return {"zugeordnet": int(exact["zugeordnet"]), "gesamt": int(exact["gesamt"])}
    # Wie bisher: zugeordnet = 10000 - «nicht zugeordnet» (gerundete bp der IST-Verteilung).
    open_bps = int((result.get(f"{dim}_exposure_bps") or {}).get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)
    return assignment_from_coverage_bps(10000 - open_bps)


def _exposure_has_open_part(result: dict, dim: str) -> bool:
    exact = (result.get("exposure_zuordnung") or {}).get(dim)
    if exact and int(exact.get("gesamt") or 0) > 0:
        return int(exact["zugeordnet"]) < int(exact["gesamt"])
    return int(result.get(f"{dim}_exposure_coverage_bps") or 0) < 10000


def _open_share_text(result: dict, dim: str) -> str:
    shown = f"{(10000 - int(result.get(f'{dim}_exposure_coverage_bps') or 0)) / 100:.1f} %"
    return EXPOSURE_OPEN_SHARE_BELOW_TEXT if shown == "0.0 %" else shown


def _wealth_basis_reconciliation(basis: dict, currency: str) -> list[str]:
    """[INT] 3c (CIO 24.12., AUD-DC-03): sichtbare Ueberleitung
    Beratungsvermoegen - Reserve = investierbares Vermoegen = Basis der
    Zielbetraege, daneben der Depotwert IST mit dem Grund der Abweichung.
    Eine Textquelle fuer App und Depot-Check-PDF; Betraege in ganzen Einheiten
    wie im PDF."""
    advisory = basis.get("beratungsvermoegen_rappen")
    investable = basis.get("investierbares_vermoegen_rappen")
    if advisory is None or investable is None:
        return []
    depot = basis.get("depotwert_ist_rappen")

    def amount(minor) -> str:
        return _amount_text(currency, minor, whole=True)

    lines = [
        f"Beratungsvermögen bei Berechnung der Strategie: {amount(advisory)}",
        f"abzüglich Liquiditätsreserve ausserhalb der Strategie: {amount(basis.get('liquiditaetsreserve_rappen'))}",
        f"= investierbares Vermögen = Basis der Zielbeträge: {amount(investable)}",
    ]
    if basis.get("depotwert_art") == "erfasst":
        # ist1 (C-H378-05): ohne Titelbestand ist der Depotwert der erfasste Wert
        # der Depotpositionen -- kein «bewerteter Bestand», keine Konten.
        lines.append(_terms.recorded_depot_value_line(None if depot is None else amount(depot)))
    elif depot is None:
        lines.append("Depotwert IST: nicht ausgewiesen, weil der Bestand nicht erfasst oder "
                     "nicht vollständig bewertet ist.")
    elif amount(depot) == amount(investable):
        lines.append(f"Depotwert IST (bewerteter Bestand im Depot): {amount(depot)}, gleich dem "
                     "investierbaren Vermögen.")
    else:
        # H-310b A2: keine Pauschalbegruendung -- die Herkunft der Differenz
        # steht je Posten in ``wealth_basis_breakdown`` (Vermoegenspositionen).
        word = "höher" if int(depot) > int(investable) else "tiefer"
        lines.append(
            f"Depotwert IST (bewerteter Bestand im Depot): {amount(depot)}, "
            f"{amount(abs(int(depot) - int(investable)))} {word} als das investierbare Vermögen."
        )
    return lines


def wealth_basis_breakdown(db: Session, mandate: Mandate, result: Mapping) -> list[str]:
    """H-310b A2 (Pruefer B 4.5): Ueberleitung je Posten -- welche
    Vermoegensposition des Beratungsvermoegens im Depot steht und welche
    ausserhalb (Konten, Festgeld ...), mit Betrag; dazu die Bewertungsdifferenz
    zwischen erfasstem Depot-Vermoegenswert und heute bewertetem Depot. Nur
    Positionen in Mandatswaehrung werden verrechnet; eine Fremdwaehrung steht
    mit eigenem Betrag ohne Summe. Eine Abfrage, nur fuer App und PDF."""
    basis = result.get("vermoegensbasis") or {}
    if basis.get("beratungsvermoegen_rappen") is None or not getattr(mandate, "client_id", None):
        return []
    ccy = _mandate_currency(mandate)
    rows = db.query(WealthPosition).filter(
        WealthPosition.client_id == mandate.client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.is_active == 1,
        func.trim(WealthPosition.assignment).in_(external_rule.ADVISORY_ASSIGNMENTS),
    ).order_by(WealthPosition.position_type.asc(), WealthPosition.id.asc()).all()
    if not rows:
        return []

    def amount(minor, currency=ccy) -> str:
        return _amount_text(currency, minor, whole=True)

    same_ccy = all(str(row.currency or ccy).upper() == ccy for row in rows)
    depot_rows = [row for row in rows if external_rule.is_advisory_depot(row)]
    lines = []
    for row in rows:
        where = "im Depot" if row in depot_rows else "ausserhalb des Depots"
        lines.append(f"{row.label or row.position_type} ({row.position_type}, {where}): "
                     f"{amount(int(row.current_value_rappen or 0), str(row.currency or ccy).upper())}")
    if not same_ccy:
        return lines
    recorded = sum(int(row.current_value_rappen or 0) for row in rows)
    outside = sum(int(row.current_value_rappen or 0) for row in rows if row not in depot_rows)
    depot_recorded = recorded - outside
    lines.append(f"= Beratungsvermögen heute erfasst: {amount(recorded)} (davon im Depot {amount(depot_recorded)}, "
                 f"ausserhalb des Depots {amount(outside)})")
    at_generation = int(basis["beratungsvermoegen_rappen"])
    if recorded != at_generation:
        diff = recorded - at_generation
        lines.append(f"Veränderung seit Berechnung der Strategie: {'+' if diff > 0 else '−'}{amount(abs(diff))}")
    depot = basis.get("depotwert_ist_rappen")
    if depot is not None and depot_rows:
        lines.extend(_depot_value_reconciliation(int(depot), depot_recorded, result, amount))
    return lines


def _depot_value_reconciliation(depot: int, depot_recorded: int, result: Mapping, amount) -> list[str]:
    """H-318b P1-3: Depotwert IST gegen den erfassten Depot-Vermoegenswert.
    Ohne Titel mit 0 ist die ganze Differenz Bewertung (Stueck x Kurs x FX
    heute). Zaehlen Titel der Empfehlung ohne erfassten Bestand mit 0, steckt
    ihr Wert im erfassten Depot-Vermoegenswert, aber in keinem Titel: die
    Differenz heisst dann «nicht durch erfasste Titel belegt» und nennt beide
    Ursachen -- eine Frankenaufteilung braeuchte einen Wert je Titel, den es
    ohne Bestand nicht gibt (keine erfundene Zahl). Die Gleichung geht auf."""
    diff = depot - depot_recorded
    sign = "+" if diff >= 0 else "−"
    zero = list(result.get("empfehlung_ohne_bestand") or [])
    if not zero or diff >= 0:
        return [f"Depotwert IST {amount(depot)} = erfasster Depot-Vermögenswert {amount(depot_recorded)} "
                f"{sign} Bewertungsdifferenz {amount(abs(diff))} (Stück × Kurs × FX heute)"]
    return [
        f"Depotwert IST {amount(depot)} = erfasster Depot-Vermögenswert {amount(depot_recorded)} "
        f"− nicht durch erfasste Titel belegt {amount(abs(diff))}",
        f"davon {len(zero)} Titel der Empfehlung ohne erfassten Bestand (mit 0 gezählt, Wert nicht "
        "erfasst) und die Bewertungsdifferenz der erfassten Titel (Stück × Kurs × FX heute); "
        "getrennt bezifferbar erst mit erfasstem Bestand je Titel",
    ]


#: H-306 AUD-DC-05: Quelle der Umschlagsbasis.
TURNOVER_SOURCE_LIVE = "depotcheck_bewertung"
TURNOVER_SOURCE_SNAPSHOT = "depot_snapshot"


def _turnover_inputs_hash(run_id, turnover_pairs, depot: int, status: str, as_of,
                          basisart: str = _cost_disclosure.BASISART_VALUED) -> str:
    """H-310b A1: Inputs-Hash der Umschlagsbasis (Lauf, Ziel-/Bestandspaare,
    Depotwert, Status, Basisart, Stichtag) -- belegt, aus welcher Bewertung die Zahl stammt."""
    return evidence_hash({"run": str(run_id or ""), "pairs": [list(p) for p in turnover_pairs],
                          "depot": int(depot), "status": status, "basisart": basisart,
                          "stichtag": str(as_of or "")[:10]}, scheme=SCHEME_V1)


def _turnover_basis(result: dict, turnover_pairs, *, source: str, as_of: str | None,
                    run_id=None) -> dict | None:
    """H-306 AUD-DC-05 / H-310b A1: gehandeltes Volumen der Umsetzung aus der
    Bewertung dieses Depotchecks (Stueck x Kurs x FX bzw. Snapshot-Wert):

        Summe |Zielbetrag - Bestand| ueber die Titel des Laufs
        + Verkauf alles uebrigen bewerteten Bestands (Titel ausserhalb der
          Empfehlung, nicht uebernommene Bestaende) = Depotwert - Bestand der
          Lauf-Titel.

    Nur ein VOLLSTAENDIG bewertetes Depot liefert eine Zahl
    (``status="bewerteter_bestand"``). Teilbewertet oder IST aus Zielbetraegen
    abgeleitet: ``status="nicht_ausweisbar"`` ohne Betrag -- jede Ersatzzahl
    waere eine Untergrenze (der Verkauf nicht bewerteter Titel fehlt), also
    nicht konservativ. Ohne Lauf: None."""
    status = result.get("ist_bewertung_status")
    if not turnover_pairs:
        return None
    stichtag = str(as_of or "")[:10] or None
    common = {"quelle": source, "stichtag": stichtag,
              "recommendation_run_id": str(run_id) if run_id is not None else None}
    if status != IST_STATUS_COMPLETE:
        grund = (_cost_disclosure.TURNOVER_GROUND_PARTIAL if status == IST_STATUS_INCOMPLETE
                 else _cost_disclosure.TURNOVER_GROUND_NOT_RECORDED)
        return {"status": _cost_disclosure.TURNOVER_BASIS_NOT_DISCLOSABLE, "basisart": None, "grund": grund,
                "gehandeltes_volumen_rappen": None, "inputs_hash": None,
                "kein_bestand_erfasst": bool(result.get("ist_basiert_auf_soll")), **common}
    depot = int(result.get("total_advisory_wealth_rappen") or 0)
    run_held = sum(max(0, held) for _target, held in turnover_pairs)
    traded = sum(abs(max(0, target) - max(0, held)) for target, held in turnover_pairs)
    traded += max(0, depot - run_held)
    return {"status": _cost_disclosure.TURNOVER_BASIS_VALUED, "basisart": _cost_disclosure.BASISART_VALUED,
            "grund": None, "gehandeltes_volumen_rappen": int(traded),
            "inputs_hash": _turnover_inputs_hash(run_id, turnover_pairs, depot, status, stichtag),
            "kein_bestand_erfasst": False, **common}


def upper_bound_turnover_basis(basis: dict | None, turnover_pairs, depot_value_rappen) -> dict | None:
    """Koordinator 24.12. (Variante b): Depot mit bekanntem Wert, Bestand nicht
    erfasst -> Obergrenze = Summe Zielbetraege + Depotwert (vollstaendige
    Umschichtung: alles verkaufen, alle Zielbetraege kaufen). Nie zu tief:
    |Ziel - Bestand| <= Ziel + Bestand je Titel, Summe Bestand <= Depotwert.
    Nur fuer ``bestand_nicht_erfasst`` ohne jeden erfassten Titel; sonst
    unveraendert."""
    if not basis or basis.get("status") != _cost_disclosure.TURNOVER_BASIS_NOT_DISCLOSABLE \
            or basis.get("grund") != _cost_disclosure.TURNOVER_GROUND_NOT_RECORDED \
            or not basis.get("kein_bestand_erfasst") or not depot_value_rappen or depot_value_rappen <= 0:
        return basis
    targets = sum(max(0, int(target)) for target, _held in turnover_pairs or [])
    upper = targets + int(depot_value_rappen)
    art = _cost_disclosure.BASISART_UPPER_BOUND
    return {**basis, "status": _cost_disclosure.TURNOVER_BASIS_UPPER_BOUND, "basisart": art,
            "grund": _cost_disclosure.TURNOVER_GROUND_NOT_RECORDED,
            "gehandeltes_volumen_rappen": upper, "depotwert_rappen": int(depot_value_rappen),
            "inputs_hash": _turnover_inputs_hash(
                basis.get("recommendation_run_id"), turnover_pairs or [], int(depot_value_rappen),
                _cost_disclosure.TURNOVER_BASIS_UPPER_BOUND, basis.get("stichtag"), art)}


def _advisory_depot_value(db: Session, mandate: Mandate, prefetched=None) -> int | None:
    """Erfasster Wert der Wertschriftendepots im Beratungsvermoegen in der
    Mandatswaehrung; Fremdwaehrung mit dem belegten Kurs (fail-closed: ohne
    verwendbaren Kurs -> None, kein Wert belegt). ``prefetched`` = (Summe,
    Anzahl Waehrungen, Waehrung) aus der Lauf-Abfrage: eine Waehrung = die
    Mandatswaehrung -> keine Abfrage."""
    ccy = _mandate_currency(mandate)
    if prefetched is not None and len(prefetched) >= 6:
        total, n_ccy, one_ccy = prefetched[3:6]
        if not total:
            return None
        if int(n_ccy or 0) == 1 and normalize_currency(one_ccy or ccy) == ccy:
            return int(total)
    rows = db.query(WealthPosition.current_value_rappen, WealthPosition.currency,
                    WealthPosition.assignment, WealthPosition.is_active).filter(
        WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
        WealthPosition.current_value_rappen > 0,
    ).all()
    rows = [r for r in rows if r.is_active != 0
            and str(r.assignment or "").strip() in external_rule.ADVISORY_ASSIGNMENTS]
    if not rows:
        return None
    foreign = {normalize_currency(r.currency or ccy) for r in rows} - {ccy}
    if not foreign:
        return sum(int(r.current_value_rappen) for r in rows)
    try:
        basis = load_fx_basis(db, ccy, foreign, tenant_id=getattr(mandate, "tenant_id", None))
        return sum(int(basis.convert(int(r.current_value_rappen), r.currency or ccy).converted_amount_minor)
                   for r in rows)
    except (FxBasisError, DomainError, ValueError):
        return None


def valued_turnover_basis(db: Session, mandate: Mandate, run) -> dict:
    """H-310b A1: bewertete Umschlagsbasis fuer den Kostenausweis (PDF/JSON,
    Kundeninformation, Finalisierungs-Nachweis) -- DIESELBE Bewertung wie der
    Depotcheck (``compute_depot_check``), gebunden an den Lauf des
    Kostenausweises. Nie eine Ersatzzahl: ohne vollstaendige Bewertung dieses
    Laufs ``status="nicht_ausweisbar"`` mit Grund."""
    not_disclosable = {"status": _cost_disclosure.TURNOVER_BASIS_NOT_DISCLOSABLE,
                       "gehandeltes_volumen_rappen": None, "quelle": TURNOVER_SOURCE_LIVE,
                       "stichtag": _date.today().isoformat(), "inputs_hash": None,
                       "recommendation_run_id": str(getattr(run, "id", "") or "") or None,
                       "kein_bestand_erfasst": False}
    try:
        basis = compute_depot_check(db, mandate).get("umschlagsbasis")
    except (DomainError, ValueError):
        return {**not_disclosable, "grund": _cost_disclosure.TURNOVER_GROUND_NOT_VALUED}
    if not basis:
        return {**not_disclosable, "grund": _cost_disclosure.TURNOVER_GROUND_NOT_RECORDED}
    if run is not None and basis.get("recommendation_run_id") != str(getattr(run, "id", "")):
        return {**not_disclosable, "grund": _cost_disclosure.TURNOVER_GROUND_OTHER_RUN}
    # H-318b P0: die Erstumsetzung (Neugeld ohne Depot) entscheidet
    # compute_depot_check selbst (_is_initial_investment) -- dieselbe Basis wie
    # im Depotcheck-PDF.
    return dict(basis)


def _is_initial_investment(db: Session, mandate: Mandate, basis: dict | None, depot_value,
                           prefetched=None) -> bool:
    """Neugeld: weder Bestand noch Titel ausserhalb der Empfehlung noch ein
    Wertschriftendepot im Beratungsvermoegen -- es gibt nichts zu bewerten.
    Mit erfasstem Depot ohne Bestand bleibt es «Obergrenze» bzw. «nicht
    ausweisbar» (dieselbe Regel wie die Handelsliste, HANDOFF-NEWMONEY)."""
    if not basis or basis.get("status") != _cost_disclosure.TURNOVER_BASIS_NOT_DISCLOSABLE \
            or not basis.get("kein_bestand_erfasst") or depot_value:
        return False
    if prefetched is not None and len(prefetched) >= 6 and not prefetched[3]:
        return True  # Lauf-Abfrage: kein Depot mit Wert im Beratungsvermoegen (keine Abfrage)
    return not _advisory_depot_recorded(db, mandate)


def _advisory_depot_recorded(db: Session, mandate: Mandate) -> bool:
    """Wertschriftendepot mit Wert im Beratungsvermoegen (wie
    services.portfolio_handoff._advisory_depot_recorded)."""
    rows = db.query(WealthPosition.assignment, WealthPosition.is_active).filter(
        WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
        WealthPosition.current_value_rappen > 0,
    ).all()
    return any(row.is_active != 0 and str(row.assignment or "").strip() in external_rule.ADVISORY_ASSIGNMENTS
               for row in rows)


def _known_ter(product) -> int | None:
    value = getattr(product, "ter_bps", None)
    return None if value is None else _safe_int(value)


def _select_latest_run(db: Session, mandate: Mandate) -> RecommendationRun | None:
    """Der fuer den Depot-Check gueltige Lauf: Final vor Draft vor juengstem."""
    # Kontrollrunde 2026-09-20: RecommendationRun.result_status ist entweder
    # "Draft" (vorgeschlagen, vom Berater noch nicht freigegeben), "Final"
    # (freigegeben -- das, was der Kunde tatsaechlich haelt/halten soll) oder
    # "Superseded" (durch eine neuere Final-Zeile abgeloest, siehe
    # routers/review.py::finalize_recommendation). Die vorherige Version
    # waehlte hier einfach die per created_at JUENGSTE Zeile, unabhaengig vom
    # Status -- ein rein exploratorischer Draft-Lauf (z.B. "was waere wenn
    # mehr Private Equity") konnte dadurch als das tatsaechliche IST-Depot in
    # den Depot-Check (inkl. Liquiditaets-Warnung) einfliessen, obwohl der
    # Kunde diesen Lauf nie hielt. Gleiches Final-zuerst-Fallback-Muster wie
    # bereits etabliert in routers/review.py:2520-2524 und
    # services/review_engine.py:396 -- EINE Quelle der Wahrheit fuer "welcher
    # Lauf gilt gerade" statt einer vierten, divergierenden Auswahl-Logik.
    # KN5 / N-917R4-03: dieselbe Regel wie das Live-Rebalancing
    # (core.holdings_rule.select_valuation_runs).
    runs = (
        db.query(RecommendationRun)
        .filter(RecommendationRun.mandate_id == mandate.id)
        .order_by(RecommendationRun.created_at.desc(), RecommendationRun.id.desc())
        .all()
    )
    return select_valuation_runs(runs)[0]


def _load_snapshot_positions(
    db: Session, mandate: Mandate, holdings_snapshot: Mapping,
) -> tuple[list, list, int, str | None]:
    """DEPOT-E2E-SNAPSHOT-001: IST = Bestand eines verifizierten DepotSnapshotV1.

    Je Produkt ein Eintrag: ``current_amount_rappen`` = Snapshot-Wert in
    Basiswaehrung, ``target_amount_rappen`` = Zielbetrag des gueltigen Laufs
    (SOLL-Vergleich). Kein Rueckfall auf Lauf-Kopien oder Zielbetraege als IST,
    keine Vermoegenspositionen. Fehlende Produktstammdaten -> ValueError.
    """
    held: dict[str, int] = {}
    external_total = 0
    for item in holdings_snapshot.get("positions") or []:
        if item.get("source_kind") == ORIGIN_EXTERNAL:  # K3: Fremdtitel, eigene Zeilen
            external_total += _safe_int(item.get("amount_base_rappen"))
            continue
        pid = str(item.get("product_id") or "")
        held[pid] = held.get(pid, 0) + _safe_int(item.get("amount_base_rappen"))
    target: dict[str, int] = {}
    run = _select_latest_run(db, mandate)
    if run is not None:
        for rec_pos in db.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all():
            if rec_pos.product_id:
                pid = str(rec_pos.product_id)
                target[pid] = target.get(pid, 0) + _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
    product_ids = sorted(set(held) | set(target))
    products = {
        str(p.id): p for p in db.query(Product).filter(Product.id.in_(product_ids)).all()
    } if product_ids else {}
    missing = sorted(pid for pid in held if pid not in products)
    if missing:
        raise ValueError(
            f"{len(missing)} Produkt(e) des Depot-Snapshots ohne Produktstammdaten."
        )
    positions = [
        (SimpleNamespace(
            id=pid,
            current_amount_rappen=held.get(pid, 0),
            target_amount_rappen=target.get(pid, 0),
        ), products[pid])
        for pid in product_ids
        if pid in products
    ]
    return positions, [], sum(held.values()) + external_total, (str(run.id) if run is not None else None)


def _snapshot_external_items(holdings_snapshot: Mapping) -> list[dict]:
    """K3: Fremdtitel eines Depot-Snapshots im Format von
    ``services.external_holdings.value_external_holdings`` (alle bewertet --
    ein Snapshot entsteht nur bei vollstaendiger Bewertung)."""
    items = []
    for item in holdings_snapshot.get("positions") or []:
        if item.get("source_kind") != ORIGIN_EXTERNAL:
            continue
        items.append({
            "id": item["position_id"], "label": item.get("label") or "Titel ohne Bezeichnung",
            "isin": item.get("isin"), "asset_class": item.get("asset_class"),
            "bucket": next(iter(item.get("bucket_weights_bps") or {}), None),
            "currency": item.get("product_currency"), "valuation_date": item.get("holding_as_of_date"),
            "amount_base_rappen": _safe_int(item.get("amount_base_rappen")),
            "market_value_rappen": item.get("original_amount_minor"),  # H-306 AUD-DC-13
            "status": EXTERNAL_STATUS_OK, "status_text": EXTERNAL_STATUS_TEXT[EXTERNAL_STATUS_OK],
        })
    return items


def advisory_depots(db: Session, client_id) -> list[WealthPosition]:
    """K3: aktive Depot-Positionen des Beratungsvermoegens (stabile Reihenfolge)."""
    if not client_id:
        return []
    rows = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
    ).order_by(WealthPosition.id.asc()).all()
    return [row for row in rows if external_rule.is_advisory_depot(row)]


def has_external_holdings(db: Session, mandate: Mandate) -> bool:
    """K3: ist fuer den Mandatskunden Fremdbestand erfasst?"""
    return any(external_rule.parse_items(row.external_holdings_json)
               for row in advisory_depots(db, getattr(mandate, "client_id", None)))


def run_isins(db: Session, run) -> set[str]:
    """K3: ISINs der Produkte eines Laufs (Doppelzaehlungs-Pruefung)."""
    if run is None:
        return set()
    rows = db.query(Product.isin).join(
        RecommendationPosition, RecommendationPosition.product_id == Product.id,
    ).filter(RecommendationPosition.run_id == run.id).all()
    return {external_rule.normalize_isin(row[0]) for row in rows if external_rule.normalize_isin(row[0])}


def _external_depot_columns(client_id):
    """K3 / N-937-04: "Fremdbestand an Depots des Kunden" als Zusatzspalten
    einer bestehenden Abfrage (kein zusaetzlicher SELECT im Report-Pfad):
    Anzahl der aktiven Beratungs-Depots mit gespeicherter Liste sowie Id und
    Inhalt des ersten. Bei genau einem Depot (Normalfall) braucht der
    Depotcheck danach keine eigene Depot-Abfrage mehr."""
    where = (
        WealthPosition.client_id == client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot", WealthPosition.external_holdings_json.isnot(None),
        WealthPosition.is_active == 1,
        func.trim(WealthPosition.assignment).in_(external_rule.ADVISORY_ASSIGNMENTS),
    )
    first = select(WealthPosition.id).where(*where).order_by(WealthPosition.id.asc()).limit(1)
    return (
        select(func.count(WealthPosition.id)).where(*where).scalar_subquery(),
        first.scalar_subquery(),
        select(WealthPosition.external_holdings_json).where(*where)
        .order_by(WealthPosition.id.asc()).limit(1).scalar_subquery(),
    )


def _advisory_depot_value_columns(client_id):
    """H-310b A1 (Variante b): erfasster Wert der Wertschriftendepots im
    Beratungsvermoegen als Zusatzspalten derselben Lauf-Abfrage (kein
    zusaetzlicher SELECT): Summe, Anzahl Waehrungen, Waehrung."""
    where = (
        WealthPosition.client_id == client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot", WealthPosition.current_value_rappen > 0,
        WealthPosition.is_active == 1,
        func.trim(WealthPosition.assignment).in_(external_rule.ADVISORY_ASSIGNMENTS),
    )
    return (
        select(func.sum(WealthPosition.current_value_rappen)).where(*where).scalar_subquery(),
        select(func.count(func.distinct(WealthPosition.currency))).where(*where).scalar_subquery(),
        select(func.min(WealthPosition.currency)).where(*where).scalar_subquery(),
    )


def _external_depots(db: Session, mandate: Mandate, prefetched=None) -> list[tuple[str, str]]:
    """``(wealth_position_id, external_holdings_json)`` der aktiven Depots im
    Beratungsvermoegen mit gespeicherter Liste. ``prefetched`` = (Anzahl, Id,
    Inhalt) aus ``_external_depot_columns``: 0 -> keine Abfrage, 1 -> direkt,
    sonst (oder unbekannt) eine Abfrage."""
    if prefetched is not None:
        count, first_id, first_json = prefetched[:3]
        if not count:
            return []
        if int(count) == 1 and first_id is not None:
            return [(first_id, first_json)]
    return [(row.id, row.external_holdings_json)
            for row in advisory_depots(db, getattr(mandate, "client_id", None)) if row.external_holdings_json]


def external_holdings_valuation(db: Session, mandate: Mandate, run, *, convert=None, today=None,
                                depots=None, exclude_isins=None) -> dict:
    """K3 / N-915-06: Fremdbestand des Mandatskunden, bewertet nach
    ``core.external_holdings_rule.evaluate``. Ohne ``convert``: strikte FX-Basis
    der Mandatswaehrung (wie die Vermoegenspositionen dieses Depotchecks).
    ``depots``/``exclude_isins``: vom Aufrufer bereits geladen (Depotcheck:
    aus seiner Lauf-Abfrage bzw. den geladenen Produkten) -- keine Abfrage."""
    target = getattr(mandate, "base_currency", None) or "CHF"
    today_text = str(today or _date.today())
    if depots is None:
        depots = _external_depots(db, mandate)
    depots = [(wp_id, raw) for wp_id, raw in depots if raw]
    if not depots:
        return external_rule.evaluate([], convert=external_rule.strict_converter(None, target), today=today_text)
    if convert is None:
        currencies = {str(i.get("currency") or "").upper().strip()
                      for _id, raw in depots for i in external_rule.parse_items(raw)}
        try:
            basis = load_fx_basis(db, target, currencies - {""}, tenant_id=getattr(mandate, "tenant_id", None))
        except DomainError:
            basis = None
        convert = external_rule.strict_converter(basis, target)
    if exclude_isins is None:
        exclude_isins = run_isins(db, run)
    return external_rule.evaluate(depots, convert=convert, exclude_isins=exclude_isins, today=today_text)


def _recommendation_titles_counted_zero(positions_with_products, held_amounts: Mapping[str, int] | None,
                                        *, snapshot: bool) -> list[str]:
    """K3 / N-937-02: Titel der Empfehlung, die bei erfasstem Fremdbestand
    ohne erfassten Bestand mit 0 zaehlen (ohne Doppel). H-318b P2-4: Reihenfolge
    der Empfehlung nach Zielbetrag absteigend, dann Name -- live und im Snapshot
    gleich (vorher Abfrage- bzw. Produkt-ID-Reihenfolge)."""
    names: list[str] = []
    ordered = sorted(positions_with_products, key=lambda pair: (
        -_safe_int(getattr(pair[0], "target_amount_rappen", 0)),
        " ".join(str(getattr(pair[1], "product_name", "") or "").split())))
    for rec_pos, prod in ordered:
        if not snapshot and str(rec_pos.id) in (held_amounts or {}):
            continue
        if _safe_int(getattr(rec_pos, "current_amount_rappen", 0)) > 0:
            continue
        name = " ".join(str(getattr(prod, "product_name", "") or "").split()) or "Titel ohne Bezeichnung"
        if name not in names:
            names.append(name)
    return names


#: H-306 AUD-DC-01: Sektor, der allein aus der Anlageklasse feststeht (ein
#: Konto ist Liquiditaet, ein Immobilienfonds Immobilien). Fuer Aktien,
#: Obligationen und Alternative ist der Sektor ohne Produktdaten unbekannt.
_SECTOR_BY_BUCKET_WITHOUT_PRODUCT_DATA = {"liquidity": "Cash & Equivalents", "real_estate": "Real Estate"}
CURRENCY_SOURCE_EXTERNAL_TRADING_CURRENCY = "fremdtitel_handelswaehrung"
CURRENCY_SOURCE_WEALTH_POSITION = "vermoegensposition_waehrung"


def _exposures_without_product_data(bucket: str, currency) -> tuple[dict, dict, dict]:
    """H-306 AUD-DC-01: (Land, Sektor, Waehrung) einer Position ohne
    Produkt-Exposure (Fremdtitel, Vermoegensposition). Waehrung = erfasste
    Handels-/Kontowaehrung; Land immer «nicht zugeordnet» (ISIN-Praefix =
    Emittentendomizil, kein Exposure); Sektor nur, wo die Anlageklasse ihn
    festlegt. Leer = «nicht zugeordnet» (aggregate_exposures)."""
    ccy = normalize_currency(currency)
    sector = _SECTOR_BY_BUCKET_WITHOUT_PRODUCT_DATA.get(bucket)
    return {}, ({sector: 10000} if sector else {}), ({ccy: 10000} if ccy else {})


def _apply_external_items(result: dict, items: list[dict], total_rappen: int,
                          bucket_amounts_rappen: dict, liquidity_buckets: dict, top: list) -> None:
    """K3: Fremdtitel in IST, Top-Positionen und Liquiditaetsprofil; SOLL 0.
    Ein nicht bewertbarer Titel erscheint mit Status, ohne Betrag."""
    public = []
    for item in items:
        amount = item.get("amount_base_rappen")
        weight = int(round(amount / total_rappen * 10000)) if amount and total_rappen > 0 else None
        public.append({
            "label": item["label"], "isin": item.get("isin") or "", "asset_class": item.get("asset_class") or "",
            "currency": item.get("currency") or "", "valuation_date": item.get("valuation_date"),
            "amount_rappen": amount, "weight_bps": weight,
            "status": item["status"], "status_text": item["status_text"],
            # H-306 AUD-DC-13: erfasster Betrag in Originalwaehrung (Minor-Units).
            "original_amount_minor": item.get("market_value_rappen"),
        })
        if amount is None or item["status"] != EXTERNAL_STATUS_OK:
            continue
        bucket = item["bucket"]  # bewertet => gueltige Anlageklasse (core/external_holdings_rule._status)
        bucket_amounts_rappen[bucket] = bucket_amounts_rappen.get(bucket, 0) + amount
        top.append({
            "position_id": item["id"], "product_name": item["label"], "isin": item.get("isin") or "",
            "asset_class": BUCKET_LABELS.get(bucket, bucket), "sub_asset_class": "",
            "currency": item.get("currency") or "", "amount_rappen": amount, "weight_bps": weight or 0,
            # H-306 AUD-DC-10: ohne Produktdaten ist die TER unbekannt (None),
            # nie 0 (C-COMP-02); gewichtete TER/Abdeckung zaehlen den Titel nicht.
            "ter_bps": None, "ausserhalb_empfehlung": True,
        })
        # Ohne Produktdaten ist nur Liquiditaet sicher taeglich verfuegbar.
        liquidity_buckets["daily" if bucket == "liquidity" else "unknown"] += amount
    result["fremdbestand"] = public
    result["fremdbestand_rappen"] = sum(p["amount_rappen"] or 0 for p in public)
    result["fremdbestand_nicht_bewertbar"] = sum(1 for p in public if p["status"] != EXTERNAL_STATUS_OK)


def _select_latest_run_with_holdings(db: Session, mandate: Mandate) -> tuple[RecommendationRun | None, bool]:
    run, has_holdings, _external = _select_latest_run_holdings_external(db, mandate)
    return run, has_holdings


def _select_latest_run_holdings_external(
    db: Session, mandate: Mandate,
) -> tuple[RecommendationRun | None, bool, tuple | None]:
    """Wie ``_select_latest_run``, plus "gibt es Holdings?" in DERSELBEN
    Abfrage (KN4-B / EXT-01: kein zusaetzlicher SELECT im Report-Pfad).

    KN5 / N-917R4-03: Lauf und Holdings nach DERSELBEN Regel wie das Live-
    Rebalancing (``core.holdings_rule.select_valuation_runs``): Holdings stehen
    am bewerteten Lauf ODER am Holdings-Lauf (juengster Draft/Final; je Produkt
    uebernommen). Welche Position tatsaechlich einen Bestand hat, entscheidet
    danach die Live-Bewertung selbst (``holding_present``)."""
    has_holdings = exists().where(
        RecommendationHolding.run_id == RecommendationRun.id,
        RecommendationHolding.deleted_at.is_(None),
    )
    # K3 / N-937-04: Fremdbestand-Depots in DERSELBEN Abfrage (dritter Wert:
    # (Anzahl, Id, Inhalt); None = keine Zeile, also unbekannt -> der Aufrufer fragt selbst).
    ext_count, ext_id, ext_json = _external_depot_columns(getattr(mandate, "client_id", None))
    dep_sum, dep_ccys, dep_ccy = _advisory_depot_value_columns(getattr(mandate, "client_id", None))
    rows = (
        db.query(RecommendationRun, has_holdings, ext_count, ext_id, ext_json, dep_sum, dep_ccys, dep_ccy)
        .filter(RecommendationRun.mandate_id == mandate.id)
        .order_by(RecommendationRun.created_at.desc(), RecommendationRun.id.desc())
        .all()
    )
    external_present = (rows[0][2], rows[0][3], rows[0][4], rows[0][5], rows[0][6], rows[0][7]) if rows else None
    chosen, holdings_run = select_valuation_runs(rows, status=lambda row: row[0].result_status)
    if chosen is None:
        return None, False, external_present
    return (chosen[0], bool(chosen[1]) or bool(holdings_run is not None and holdings_run[1]),
            external_present)


def _live_holding_amounts(db: Session, mandate: Mandate, build_live_payload, run=None,
                          has_holdings=None) -> dict[str, int]:
    """KN4-B / EXT-01 (CTO-Entscheid): Bestaende aus der oeffentlichen Holding-
    Route (``recommendation_holdings``) mit DERSELBEN Bewertung wie das Live-
    Rebalancing (``build_live_rebalancing_payload``: Stueckzahl x Preis bzw.
    Marktwert, strikte FX-Basis). Ergebnis: Positions-ID -> Bestandswert, nur fuer
    Positionen mit erfasstem Bestand. Ohne Holdings oder Soll-Allokation leer."""
    if has_holdings is None:
        run, has_holdings = _select_latest_run_with_holdings(db, mandate)
    if run is None or not has_holdings:
        return {}
    ta = db.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1,
        TargetAllocation.deleted_at.is_(None),
    ).first()
    positions = db.query(RecommendationPosition).filter(RecommendationPosition.run_id == run.id).all()
    if ta is None or not positions:
        return {}
    product_ids = [p.product_id for p in positions if p.product_id]
    currencies = {normalize_currency(row[0]) for row in db.query(Product.currency).filter(
        Product.id.in_(product_ids)).all()} if product_ids else set()
    base = getattr(mandate, "base_currency", None) or "CHF"
    basis = load_fx_basis(db, base, currencies - {""}, tenant_id=getattr(mandate, "tenant_id", None))
    payload = build_live_payload(
        db=db, allocation=ta, run=run, advisory_wealth_rappen=0, positions=positions,
        fx_source=basis, target_currency=normalize_currency(base),
    ) or {}
    return {
        str(entry["id"]): int(entry.get("current_market_value_rappen") or 0)
        for entry in payload.get("position_drifts") or []
        if entry.get("holding_present") and not entry.get("fx_conversion_failed")
    }


def _position_amount(rec_pos, held_amounts: Mapping[str, int], *, depot_recorded: bool = False) -> int:
    """EIN Bestandswert je Position: Holding (Live-Bewertung), sonst
    ``current_amount_rappen``, sonst Rueckfall auf den Zielbetrag.

    K3 / N-915-06: ist Fremdbestand erfasst (``depot_recorded``), ist das Depot
    erfasst -- ein Titel der Empfehlung ohne Bestand zaehlt 0, nie sein
    Zielbetrag (sonst stuende das Soll neben dem echten Bestand: doppelt)."""
    if str(rec_pos.id) in held_amounts:
        return int(held_amounts[str(rec_pos.id)])
    amount = _safe_int(getattr(rec_pos, "current_amount_rappen", 0))
    if amount <= 0:
        amount = 0 if depot_recorded else _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
    return amount


def _load_positions(
    db: Session, mandate: Mandate, held_amounts: Mapping[str, int] | None = None, *, latest_run=False,
    depot_recorded: bool = False, soll_pairs: list | None = None,
) -> tuple[list[tuple[RecommendationPosition, Product]], list[tuple[WealthPosition, str]], int]:
    """Sprint U-39 (2026-06-06): Laedt Holdings + berechnet total_rappen.

    Returns (positions_with_products, wealth_only_positions, total_rappen).
    Bevorzugt RecommendationRun-basierte Positionen, faellt auf WealthPosition
    zurueck wenn kein Run vorhanden oder leer. Verhalten 1:1 wie der
    Original-Block in compute_depot_check.
    """
    positions_with_products: list[tuple[RecommendationPosition, Product]] = []
    # ist1: (Position, Betrag je Anlageklasse oder None = Aufteilung unbekannt, Betrag)
    wealth_only_positions: list[tuple[WealthPosition, dict[str, int] | None, int]] = []
    total_rappen = 0

    if latest_run is False:  # nicht vorgegeben -> selbst waehlen
        latest_run = _select_latest_run(db, mandate)
    if latest_run is not None:
        rec_positions = (
            db.query(RecommendationPosition)
            .filter(RecommendationPosition.run_id == latest_run.id)
            .all()
        )
        product_ids = [p.product_id for p in rec_positions if p.product_id]
        products_map = {}
        if product_ids:
            rows = db.query(Product).filter(Product.id.in_(product_ids)).all()
            products_map = {p.id: p for p in rows}
        for rec_pos in rec_positions:
            prod = products_map.get(rec_pos.product_id)
            if prod is None:
                continue
            if soll_pairs is not None:  # H-314 W4-1: alle Laufpositionen fuer das SOLL
                soll_pairs.append((rec_pos, prod))
            # KN4-B / EXT-01: Holding-Bestand (Live-Bewertung) vor current_amount,
            # Rueckfall auf target_amount nur ohne jeden erfassten Bestand.
            current_amount = _position_amount(rec_pos, held_amounts or {}, depot_recorded=depot_recorded)
            if current_amount > 0 or depot_recorded:
                # K3: bei erfasstem Depot auch ungehaltene Titel (IST 0) fuer den SOLL-Vergleich.
                positions_with_products.append((rec_pos, prod))
                total_rappen += current_amount

    # Fallback: WealthPositions wenn keine RecommendationPositions. K3: nicht bei
    # erfasstem Fremdbestand -- der Depotwert stuende sonst neben seinen Titeln.
    if not positions_with_products and not depot_recorded:
        client_id = getattr(mandate, "client_id", None)
        if client_id:
            wp_rows = (
                db.query(WealthPosition)
                .filter(
                    WealthPosition.client_id == client_id,
                    WealthPosition.is_active == 1,
                    WealthPosition.deleted_at.is_(None),
                    WealthPosition.assignment == "Beratungsvermögen",
                )
                .all()
            )
            # N-913-04 (K1-Nachtrag 1): zeilenweise ueber die strikte FX-Basis in
            # die Mandatswaehrung -- nie eine nominale Summe ueber Waehrungen;
            # fehlender/abgelaufener/Ersatzkurs -> typisierter CCX_FX_BASIS_*-Block.
            wp_rows = [wp for wp in wp_rows if _safe_int(getattr(wp, "current_value_rappen", 0)) > 0]
            currencies = {normalize_currency(getattr(wp, "currency", None)) for wp in wp_rows}
            basis = load_fx_basis(db, getattr(mandate, "base_currency", None) or "CHF", currencies - {""},
                                  tenant_id=getattr(mandate, "tenant_id", None))
            basis.require_convertible(currencies)
            # ist1 (H-378 C-H378-03): EINE IST-Quelle -- erfasste Teilquote je Position.
            ist = ist_from_wealth_positions(
                (wp, basis.convert(_safe_int(wp.current_value_rappen), wp.currency).converted_amount_minor)
                for wp in wp_rows)
            wealth_only_positions.extend(ist["teile"])
            total_rappen += ist["total_rappen"]

    return positions_with_products, wealth_only_positions, total_rappen


_DIMENSION_PLURAL = {"country": "Länder", "sector": "Sektoren", "currency": "Währungen"}
#: H-318b P1-4: Bezug der Kennzahl-Hinweise ohne erfassten Bestand (IST = Zielbetraege).
DERIVED_BASIS_TEXT = "auf Basis der Empfehlung (kein Depotbestand erfasst)"


def stale_inputs_cause_text(result: dict | None) -> str | None:
    """H-310 «bfs» / H-318b P1-1/P1-2: konkreter Veraltet-Grund aus dem
    Depot-Check (Sterbetafel, Wechselkurs mit Waehrung, Berechnungsgrundlage,
    Policy nicht mehr aktuell), sonst None = bisheriger Hinweis (Eingaben)."""
    cause = (result or {}).get("target_allocation_inputs_stale_cause")
    return (cause.get("text") or None) if isinstance(cause, dict) else None


def _aggregate_warnings(result: dict) -> None:
    """Sprint U-39 (2026-06-06): Sammelt alle Warning-Texte in result['warnings'].

    Mutiert die uebergebene result-Dict (kein Return). Schwellen sind als
    Modul-Konstanten benannt (siehe oben), nicht mehr Magic-Numbers.
    """
    if result.get("target_allocation_inputs_stale"):
        result["warnings"].append(
            "Soll-Allokation ist veraltet: "
            + (
                stale_inputs_cause_text(result)
                or "Vermögen, Cashflows oder Ziele haben sich seit der Berechnung geändert"
            )
            + " -- Band-Vergleiche unten sind nicht aussagekräftig. Strategie neu berechnen."
        )
    elif result.get("target_allocation_stale"):
        result["warnings"].append(
            "Soll-Allokation basiert auf einem früheren, nicht mehr "
            "aktuellen Risikoprofil -- Band-Vergleiche unten sind nicht "
            "aussagekräftig. Strategie neu berechnen."
        )

    if result.get("ist_bewertung_status") == IST_STATUS_INCOMPLETE:
        return  # H-306 AUD-DC-09: keine Kennzahl-Hinweise aus einem Teilbestand
    if result.get("ist_teilweise_abgeleitet") and not result.get("ist_basiert_auf_soll"):
        return  # H-318b P1-4: gemischt aus Bestand und Zielbetraegen -- weder Depot noch Empfehlung
    # H-318b P1-4: ohne erfassten Bestand (IST = Zielbetraege, z. B. Erstanlage)
    # gibt es kein Depot -- die Kennzahlen beschreiben die Empfehlung.
    of_whole = "der Empfehlung (kein Depotbestand erfasst)" if result.get("ist_basiert_auf_soll") else "des Depots"
    basis = f" {DERIVED_BASIS_TEXT}" if result.get("ist_basiert_auf_soll") else ""
    hhi = result["concentration_hhi"]
    if hhi["country"] > _HHI_COUNTRY_WARNING_THRESHOLD:
        result["warnings"].append(
            # KN6 / N-917R5-03: Kundentext statt «Single-Country-dominiert».
            # H-306 AUD-DC-12: dieselbe Stufe wie PDF und App.
            f"Erhöhte Länder-Konzentration{basis} (Herfindahl-Index {hhi['country']}; "
            f"über {_HHI_COUNTRY_WARNING_THRESHOLD} dominiert ein einzelnes Land)"
        )
    if hhi["sector"] > _HHI_SECTOR_WARNING_THRESHOLD:
        result["warnings"].append(
            f"Erhöhte Sektor-Konzentration{basis} (Herfindahl-Index {hhi['sector']}; "
            f"über {_HHI_SECTOR_WARNING_THRESHOLD} wenig diversifiziert)"
        )
    if hhi["top_positions"] > _HHI_TOP_POSITIONS_WARNING_THRESHOLD:
        top_3_weight = sum(p["weight_bps"] for p in result["top_positions"][:3])
        result["warnings"].append(
            f"Top-3-Positionen = {top_3_weight/100:.1f}% " + (
                "der Empfehlung (Konzentrations-Risiko; kein Depotbestand erfasst)"
                if result.get("ist_basiert_auf_soll") else "des Depots (Konzentrations-Risiko)")
        )
    if result["liquidity_profile"]["illiquid_bps"] > _ILLIQUID_WARNING_THRESHOLD_BPS:
        result["warnings"].append(
            f"Illiquider Anteil{basis} = {result['liquidity_profile']['illiquid_bps']/100:.1f}% "
            f"(>{_ILLIQUID_WARNING_THRESHOLD_BPS//100}%)"
        )
    if result["liquidity_profile"]["unknown_bps"] > _UNKNOWN_LIQUIDITY_WARNING_THRESHOLD_BPS:
        result["warnings"].append(
            f"Liquiditäts-Einstufung unklar für "
            f"{result['liquidity_profile']['unknown_bps']/100:.1f}% {of_whole} "
            f"(>{_UNKNOWN_LIQUIDITY_WARNING_THRESHOLD_BPS//100}%) -- Produkt-/"
            "Positions-Metadaten pflegen, verdeckte Illiquidität kann "
            "andernfalls unerkannt bleiben."
        )

    # Bandbreiten-Verstoesse
    shown = ((result.get("ist_anzeige") or {}).get("zeilen")) or {}
    for bucket_key, bucket_info in depot_check_view(result["buckets"]).items():  # H-318b: wie die Tabelle
        if bucket_info.get("in_band") is False:
            ist_pct = bucket_info["ist_bps"] / 100
            band_text = (
                f"{bucket_info['band_min_bps']/100:.1f}%-"
                f"{bucket_info['band_max_bps']/100:.1f}%"
            )
            fixed = bucket_info.get("band_fixed_label")
            reserve = bucket_info.get("band_fixed_reserve_rappen")
            if fixed and reserve is not None:
                # H-310b: Punktband als Frankenbetrag (Reservebetrag, nicht Quote).
                ccy = str(result.get("currency") or "CHF")
                result["warnings"].append(
                    f"{bucket_info['label']} weicht von der fixen Liquiditätsreserve ab: gehalten "
                    f"{_amount_text(ccy, bucket_info.get('ist_rappen'), whole=True)}, verlangt "
                    f"{_amount_text(ccy, reserve, whole=True)} (Toleranz ± {ccy} 1)."
                )
                continue
            # H-318b P2-2: derselbe Anteil wie in der Tabelle (eine Anzeige je Position).
            ist_text = shown.get(bucket_key, {}).get("anteil_text", "").replace(" %", "%") or f"{ist_pct:.1f}%"
            result["warnings"].append(
                f"{bucket_info['label']} ausserhalb Toleranzband: "
                f"{ist_text} (Band: {band_text})" if not fixed else
                f"{bucket_info['label']} weicht von der Zielquote ab: "
                f"{ist_text} ({fixed} {bucket_info['band_min_bps']/100:.1f}%)"
            )

    # Drift-Warnings fuer Country/Sector/Currency-Einzelpositionen.
    # Kontrollrunde 2026-09-20: vorher wurde per max(..., key=abs) nur der
    # EINE schlimmste Ausreisser pro Dimension gemeldet -- verletzten z.B.
    # gleichzeitig CH (+18pp) UND US (-19pp) die Toleranz, erschien nur "US"
    # in der Hinweisliste, "CH" blieb unsichtbar. Die PDF-Ampel selbst war
    # davon nicht betroffen (rechnet unabhaengig ueber alle Buckets), aber
    # die Live-Depot-Check-Hinweisliste unterschaetzte den Umfang des
    # Handlungsbedarfs. Jetzt: ALLE Ausreisser pro Dimension, absteigend
    # nach Betrag sortiert.
    # H-306 AUD-DC-01: Abdeckung offenlegen statt hochrechnen.
    # C-H333-09: offen ist ein Teil, sobald ein Betrag ohne Zuordnung bleibt
    # (ungerundet); eine Quote, die auf 0.0 % rundet, heisst «unter 0.1 %».
    open_parts = [
        f"{label} {_open_share_text(result, dim)}"
        for label, dim in (("Länder", "country"), ("Sektoren", "sector"), ("Währungen", "currency"))
        if result.get(f"{dim}_exposure_bps") and _exposure_has_open_part(result, dim)
    ]
    if open_parts:
        result["warnings"].append(
            ("Ohne Zuordnung (Anteil an der Empfehlung, kein Depotbestand erfasst): "
             if result.get("ist_basiert_auf_soll") else "Ohne Zuordnung (Anteil am Depot): ")
            + ", ".join(open_parts)
            + ". Konzentration und Abweichungen dieser Dimensionen beziehen sich nur auf den zugeordneten Teil."
        )
    for dimension_label, dim in (("Land", "country"), ("Sektor", "sector"), ("Währung", "currency")):
        drift_map = result.get(f"{dim}_exposure_drift_bps") or {}
        if not drift_map:
            continue
        # H-306 AUD-DC-01: mit «nicht zugeordnet» ist das IST je Schluessel nur
        # eine Untergrenze (der unbekannte Teil koennte dazugehoeren), ebenso das
        # SOLL. Gemeldet wird nur eine belegte Abweichung: Unterhang, wenn auch
        # IST + unbekannt das SOLL um die Schwelle verfehlt; Ueberhang, wenn das
        # IST auch SOLL + unbekannt um die Schwelle uebersteigt. (Reines CHF-Konto
        # gegen eine Empfehlung mit Laender-Daten: kein «Unterhang CH».)
        ist_open = int((result.get(f"{dim}_exposure_bps") or {}).get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)
        soll_open = int((result.get(f"soll_{dim}_exposure_bps") or {}).get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)
        # C-H333-09: Schwelle aus den ungerundeten Betraegen (79'999 von
        # 100'000 ist «unter 80 %», auch wenn die bps auf 8000 runden).
        assignment = _exposure_assignment_of(result, dim)
        if not coverage_reaches_statement_minimum(assignment):
            # H-310b A2: zu wenig zugeordnet -- keine Gewichtsaussage, mit Grund.
            result["warnings"].append(coverage_block_note(_DIMENSION_PLURAL[dim], assignment))
            continue

        def _proven(value: int) -> bool:
            value = int(value or 0)
            if value < 0:
                return value + ist_open <= -_DRIFT_WARNING_THRESHOLD_BPS
            return value - soll_open >= _DRIFT_WARNING_THRESHOLD_BPS

        offenders = sorted(
            ((key, value) for key, value in drift_map.items() if _proven(value)),
            key=lambda kv: -abs(int(kv[1] or 0)),
        )
        for key, value in offenders:
            direction = "Überhang" if value > 0 else "Unterhang"
            shown = sector_label(key) if dimension_label == "Sektor" else key
            result["warnings"].append(
                f"{dimension_label}-Drift {direction} bei '{shown}': "
                f"{value/100:+.1f} Prozentpunkte gegenüber Empfehlung."
            )


_LOAD_CURRENT_TA = object()


def compute_depot_check(
    db: Session, mandate: Mandate, *, holdings_snapshot: Mapping | None = None,
    current_ta: Any = _LOAD_CURRENT_TA,
) -> dict:
    """Liefert eine vollständige Depot-Check-Analyse für einen Mandanten.

    Verwendet primär RecommendationPositions (aktuelle Holdings mit
    konkreten Produkten) und fällt zurück auf WealthPositions (allgemeine
    Beratungs-Positionen ohne ISIN/Produkt-Mapping).

    Sprint U-39 (2026-06-06): Helfer-Extraktion fuer Zyklomatik-Reduktion.
    Top-Level-Flow nun klar 4-stufig:
      1. _init_result_dict — Default-Struktur
      2. _load_positions — Holdings laden + total_rappen
      3. Aggregation der Buckets/Exposures/HHI/Top-Positionen
      4. _aggregate_warnings — Warning-Texte zusammenstellen

    DEPOT-E2E-SNAPSHOT-001: mit ``holdings_snapshot`` (verifizierter
    DepotSnapshotV1, services/depot_check_snapshot.py) ist der IST genau der
    Snapshot-Bestand -- ohne Rueckfall auf Zielbetraege.
    """
    result = _init_result_dict(mandate)
    # Lookup zur Laufzeit (Zyklus-Haertung; eine Lazy-Kante fuer die ganze Funktion).
    from services.portfolio_engine import (
        _current_risk_assessment_or_none, build_live_rebalancing_payload, cma_content_binding,
        exante_tracking_error, risk_assessment_semantics,
    )
    held_amounts: dict[str, int] = {}
    external_items: list[dict] = []
    depot_value_prefetched = None

    # Sprint U-39 (2026-06-06): Step 1+2 extrahiert in _load_positions().
    if holdings_snapshot is not None:
        positions_with_products, wealth_only_positions, total_rappen, valuation_run_id = _load_snapshot_positions(
            db, mandate, holdings_snapshot,
        )
        external_items = _snapshot_external_items(holdings_snapshot)
        soll_pairs = list(positions_with_products)  # Snapshot: alle Laufprodukte (auch ungehalten)
    else:
        soll_pairs = []
        try:
            # KN4-B / EXT-01: dieselbe Bestandsquelle wie das Live-Rebalancing.
            run, run_has_holdings, external_prefetched = _select_latest_run_holdings_external(db, mandate)
            depot_value_prefetched = external_prefetched
            valuation_run_id = str(run.id) if run is not None else None
            held_amounts = _live_holding_amounts(
                db, mandate, build_live_rebalancing_payload, run=run, has_holdings=run_has_holdings)
            # K3 / N-915-06: Fremdbestand aus derselben Quelle wie Snapshot und Handelsliste.
            depots = _external_depots(db, mandate, external_prefetched)
            depot_recorded = any(external_rule.parse_items(raw) for _id, raw in depots)
            positions_with_products, wealth_only_positions, total_rappen = _load_positions(
                db, mandate, held_amounts, latest_run=run, depot_recorded=depot_recorded, soll_pairs=soll_pairs)
            # N-937-04: Doppel-Pruefung gegen die bereits geladenen Produkte des Laufs
            # (bei erfasstem Depot sind alle Positionen mit Produkt geladen) -- keine Abfrage.
            external = external_holdings_valuation(
                db, mandate, run, depots=depots,
                exclude_isins={prod.isin for _rec, prod in positions_with_products if prod.isin})
            external_items = external["items"]
            total_rappen += external["total_rappen"]
        except DomainError as exc:  # N-913-04: FX-Sperre statt Rohsumme, Analyse ohne Betraege
            if db.query(TargetAllocation.id).filter(
                TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1,
                TargetAllocation.deleted_at.is_(None),
            ).first() is not None:
                raise  # mit Soll-Allokation sperren die Kundenkanaele typisiert (wie bisher, P3)
            result["total_advisory_wealth_rappen"] = None
            result["ist_bewertung_status"] = IST_STATUS_INCOMPLETE
            result["fx_block_reason_code"] = str(exc.reason_code)
            result["warnings"].append(exc.message)
            result["bond_credit_quality"] = _credit_quality_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
            result["tracking_error_exante"] = _tracking_error_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
            return result

    result["total_advisory_wealth_rappen"] = total_rappen
    # H-172: ohne erfassten Bestand ist das IST der Rueckfall auf die Zielbetraege
    # (IST = SOLL per Konstruktion) -- dann ist keine Bandaussage moeglich.
    # KN4-B / N-917R3-03 + EXT-01: eine Definition (core/holdings_rule.py).
    # ``ist_basiert_auf_soll``: kein einziger erfasster Bestand (IST = SOLL);
    # ``ist_teilweise_abgeleitet``: mindestens eine Position faellt auf den
    # Zielbetrag zurueck -- beides ohne Bandaussage.
    held_ids = tuple((held_amounts or {}).keys()) if holdings_snapshot is None else ()
    run_positions = [rec for rec, _prod in positions_with_products]
    result["ist_basiert_auf_soll"] = bool(run_positions) and holdings_snapshot is None and (
        ist_fully_derived(run_positions, held_ids))
    result["ist_teilweise_abgeleitet"] = bool(run_positions) and holdings_snapshot is None and (
        ist_partially_derived(run_positions, held_ids))
    if external_items:
        # K3: erfasstes Depot -- kein Titel faellt auf seinen Zielbetrag zurueck.
        result["ist_basiert_auf_soll"] = result["ist_teilweise_abgeleitet"] = False
        # N-937-02: "nicht gehalten" und "nicht erfasst" sind ohne Bestaetigung
        # nicht unterscheidbar -- die Annahme 0 muss sichtbar sein.
        zero_titles = _recommendation_titles_counted_zero(
            positions_with_products, held_amounts, snapshot=holdings_snapshot is not None)
        result["empfehlung_ohne_bestand"] = zero_titles
        if zero_titles:
            result["warnings"].append(recommendation_zero_message(zero_titles))
    if total_rappen <= 0:
        if external_items:  # K3: nur nicht bewertbarer Fremdbestand -- sichtbar, ohne Betrag
            _apply_external_items(result, external_items, 0, {}, {"daily": 0, "unknown": 0}, [])
            result["warnings"].append(unvalued_message(external_items))
            result["total_advisory_wealth_rappen"] = None  # H-306 AUD-DC-09: kein Depotwert
            result["ist_bewertung_status"] = IST_STATUS_INCOMPLETE
            result["ist_bewertung_hinweis"] = _incomplete_valuation_note(result)
            result["bond_credit_quality"] = _credit_quality_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
            result["tracking_error_exante"] = _tracking_error_unavailable(ReasonCode.STRESS_EXPOSURE_NOT_VALUED.value)
            return result
        result["warnings"].append("Kein Beratungsvermögen erfasst. Bitte WealthPositions oder RecommendationRun anlegen.")
        return result

    # 3. Bucket-Aggregation (IST)
    bucket_amounts_rappen: dict[str, int] = {b: 0 for b in BUCKET_LABELS}
    # H-306 AUD-DC-01: Betrag je Position (Gewicht fuer aggregate_exposures) und Anlageklasse
    position_weights: dict[str, int] = {}
    position_bucket: dict[str, str] = {}
    position_country_exp: dict[str, dict[str, int]] = {}
    position_sector_exp: dict[str, dict[str, int]] = {}
    position_currency_exp: dict[str, dict[str, int]] = {}
    position_currency_source: dict[str, str] = {}
    # H-314 W4-6: erfasstes Rating je Obligationenposition (Fremdtitel und
    # Vermoegenspositionen ohne Produktdaten: «nicht erfasst»).
    position_rating: dict[str, str] = {}
    subclass_hy_unrated = 0
    position_records_for_top: list[dict] = []
    stress_ist: list[dict] = []  # H-314 W4-1: Positionen fuer die Faktorschocks (IST)
    ter_weighted_sum = 0
    duration_weighted_sum = 0
    esg_weighted_sum = 0
    covered_amount = 0
    duration_covered_amount = 0
    esg_covered_amount = 0
    liquidity_buckets = {"daily": 0, "weekly": 0, "monthly": 0, "illiquid": 0, "unknown": 0}

    turnover_pairs: list[tuple[int, int]] = []  # H-306 AUD-DC-05: (Zielbetrag, Bestand)
    for rec_pos, prod in positions_with_products:
        # Kontrollrunde 2026-09-20: MUSS exakt dieselbe Fallback-Logik wie
        # _load_positions() (oben, current_amount<=0 -> target_amount)
        # verwenden, nicht das frueher hier stehende "or"-Idiom. Fuer einen
        # (aktuell ueber keinen bekannten Schreibpfad erreichbaren, aber von
        # keiner DB-Constraint verhinderten) NEGATIVEN current_amount_rappen
        # ist ein Wert wie -100 in Python truthy -- "or" wuerde NICHT auf
        # target_amount zurueckfallen, obwohl _load_positions das (per <=0)
        # bereits getan und die Position deshalb ueberhaupt erst in
        # total_rappen eingerechnet hat. Divergierende Fallback-Logik an
        # zwei Stellen fuer dieselbe Position haette total_rappen (Nenner
        # JEDER Prozentangabe im gesamten Depot-Check) von der Summe der
        # tatsaechlich gebuckten Betraege abkoppeln koennen.
        if holdings_snapshot is None:
            amount = _position_amount(rec_pos, held_amounts or {}, depot_recorded=bool(external_items))
        else:
            amount = _safe_int(getattr(rec_pos, "current_amount_rappen", 0))
        turnover_pairs.append((_safe_int(getattr(rec_pos, "target_amount_rappen", 0)), amount))
        # Exposures vor dem Ueberspringen: im Snapshot-Modus braucht der
        # SOLL-Vergleich (5b) auch Produkte, die (noch) nicht gehalten werden.
        # Ohne Snapshot ist hier jede Position > 0 (_load_positions filtert).
        position_country_exp[rec_pos.id] = country_exposure_for_product(
            getattr(prod, "country_exposure_json", None),
            getattr(prod, "sub_asset_class", None),
        )
        position_sector_exp[rec_pos.id] = sector_exposure_for_product(
            getattr(prod, "sector_exposure_json", None),
            getattr(prod, "sub_asset_class", None),
        )
        # PO-06 (Audit 2026-11): Exposure aus den Produktdaten (gepflegtes
        # JSON, sonst Absicherungs-Kennzeichen + Produktwaehrung); der
        # Sub-Klassen-Proxy nur, wenn Produktdaten fehlen. Herkunft je Position.
        position_currency_exp[rec_pos.id], currency_source = _product_currency_exposure(prod)
        position_currency_source[rec_pos.id] = currency_source
        if _bucket_key_from_product(prod) == "bonds":  # W4-6: auch fuer den SOLL-Vergleich
            position_rating[rec_pos.id] = _credit_rating_class(prod)
        if amount <= 0:
            continue
        bucket = _bucket_key_from_product(prod)
        if bucket == "bonds" and position_rating[rec_pos.id] == RATING_NOT_RECORDED and "high yield" in \
                _norm_liquidity_text(getattr(prod, "sub_asset_class", None)):
            subclass_hy_unrated += 1  # W4-6: nur Hinweistext, kein Wert
        bucket_amounts_rappen[bucket] = bucket_amounts_rappen.get(bucket, 0) + amount
        weight_bps = int(round(amount / total_rappen * 10000))
        position_weights[rec_pos.id] = amount  # H-306 AUD-DC-01: exakter Betrag als Gewicht
        position_bucket[rec_pos.id] = bucket
        position_records_for_top.append({
            "position_id": rec_pos.id,
            "product_name": str(getattr(prod, "product_name", "—") or "—"),
            "isin": str(getattr(prod, "isin", "") or ""),
            "asset_class": str(getattr(prod, "asset_class", "") or ""),
            "sub_asset_class": str(getattr(prod, "sub_asset_class", "") or ""),
            "currency": str(getattr(prod, "currency", "") or ""),
            "amount_rappen": amount,
            "weight_bps": weight_bps,
            # IST-Analyse bestehender Bestaende (keine Empfehlung): Stammdatum,
            # fehlend = None und nie 0 (C-COMP-02).
            "ter_bps": _known_ter(prod),
            "currency_exposure_source": position_currency_source[rec_pos.id],
            # H-314 W4-6: Spalte «Rating» aus demselben Feld wie die Bonitaet.
            "credit_rating": position_rating.get(rec_pos.id),
        })
        # Fund-Characteristics gewichtet
        ter = _known_ter(prod)
        if ter is not None:
            ter_weighted_sum += ter * amount
            covered_amount += amount
        # H-314 W4-1: NULL = fehlt, 0 = gueltige Duration (Geldmarkt, Floater);
        # Bezug sind die Obligationen (eine Duration auf Aktien verduennte sonst).
        duration = getattr(prod, "duration_years_x10", None)
        if bucket == "bonds" and duration is not None:
            duration_weighted_sum += _safe_int(duration) * amount
            duration_covered_amount += amount
        esg = _safe_int(getattr(prod, "esg_score_x10", 0))
        if esg > 0:
            esg_weighted_sum += esg * amount
            esg_covered_amount += amount
        tier = _product_liquidity_tier(prod, bucket)
        liquidity_buckets[tier] += amount
        stress_ist.append(position_from_product(
            rec_pos.id, getattr(prod, "product_name", None), amount, bucket, prod,
            position_currency_exp[rec_pos.id], position_rating.get(rec_pos.id)))

    if external_items:
        _apply_external_items(result, external_items, total_rappen, bucket_amounts_rappen,
                              liquidity_buckets, position_records_for_top)
        if result["fremdbestand_nicht_bewertbar"]:
            result["warnings"].append(unvalued_message(external_items))
        # H-306 AUD-DC-01: jeder bewertete Fremdtitel zaehlt mit seinem Betrag in
        # allen drei Exposures (Waehrung = Handelswaehrung, sonst «nicht zugeordnet»).
        for item in external_items:
            amount = item.get("amount_base_rappen")
            if not amount or item["status"] != EXTERNAL_STATUS_OK:
                continue
            key = f"ext:{item['id']}"
            position_weights[key] = int(amount)
            position_bucket[key] = item["bucket"]
            (position_country_exp[key], position_sector_exp[key],
             position_currency_exp[key]) = _exposures_without_product_data(item["bucket"], item.get("currency"))
            position_currency_source[key] = CURRENCY_SOURCE_EXTERNAL_TRADING_CURRENCY
            stress_ist.append(position_without_product(
                key, item.get("label"), int(amount), item["bucket"], position_currency_exp[key]))

    # Fallback aus WealthPositions (kein Produkt → keine Exposure-Tiefe). ist1
    # (H-378 C-H378-03): je Position ihre erfasste Teilquote; eine gemischte
    # Position (Depot) erscheint je Anlageklasse mit ihrem Teilbetrag.
    split_unknown = [str(getattr(wp, "label", "") or getattr(wp, "position_type", "") or "—")
                     for wp, share, _amount in wealth_only_positions if share is None]
    for wp, share, _amount in wealth_only_positions:  # Betraege in Mandatswaehrung (N-913-04)
        for bucket, amount in (share or {}).items():
            # Eine Klasse: Kennung wie bisher; mehrere Klassen: je Teil eine Kennung.
            part_id = wp.id if len(share) == 1 else f"{wp.id}:{bucket}"
            key = f"wp:{part_id}"  # H-306 AUD-DC-01: Kontowaehrung bekannt, Land/Sektor nicht
            position_weights[key] = int(amount)
            position_bucket[key] = bucket
            (position_country_exp[key], position_sector_exp[key],
             position_currency_exp[key]) = _exposures_without_product_data(bucket, getattr(wp, "currency", None))
            position_currency_source[key] = CURRENCY_SOURCE_WEALTH_POSITION
            stress_ist.append(position_without_product(
                key, getattr(wp, "label", None), int(amount), bucket, position_currency_exp[key]))
            bucket_amounts_rappen[bucket] = bucket_amounts_rappen.get(bucket, 0) + amount
            position_records_for_top.append({
                "position_id": part_id,
                "product_name": str(getattr(wp, "label", "—") or "—"),
                "isin": "",
                "asset_class": BUCKET_LABELS.get(bucket, bucket),
                "sub_asset_class": "",
                "currency": str(getattr(wp, "currency", "") or "CHF"),
                "amount_rappen": amount,
                "weight_bps": int(round(amount / total_rappen * 10000)),
                "ter_bps": None,
            })
            liquidity_buckets[_wealth_position_liquidity_tier(wp, bucket)] += amount
    if wealth_only_positions:
        result["ist_quelle"] = IST_SOURCE_WEALTH
        depot_amounts = [amount for wp, _share, amount in wealth_only_positions
                         if str(getattr(wp, "position_type", "") or "").strip().lower() == "depot"]
        result["depotwert_erfasst_rappen"] = sum(depot_amounts) if depot_amounts else None

    # 4. Bucket-Drift gegen TargetAllocation (Soll). ``current_ta``: bereits
    # geladene aktuelle Soll-Allokation (Beratungsbericht, call-scoped Cache,
    # gleicher Filter); sonst wird sie hier geladen.
    ta = current_ta if current_ta is not _LOAD_CURRENT_TA else (
        db.query(TargetAllocation)
        .filter(
            TargetAllocation.mandate_id == mandate.id,
            TargetAllocation.is_current == 1,
            TargetAllocation.deleted_at.is_(None),
        )
        .first()
    )
    # Kontrollrunde 2026-09-20 (direkte Folge von SUITABILITY-ALLOCATION-
    # STALENESS-001 vom selben Tag): compute_depot_check las diese
    # TargetAllocation bisher OHNE zu pruefen, ob sie noch unter dem
    # AKTUELLEN Risikoprofil erstellt wurde -- exakt dieselbe Luecke, die
    # der Compliance-Audit (services/suitability_audit.py, Report-Sektion 19)
    # bereits erkennt. Ohne diesen Check konnte Sektion 7 "in Band, alles
    # gruen" zeigen, waehrend Sektion 19 im selben Report bereits nicht-
    # konform meldete -- ein intern widerspruechliches Dokument. Siehe
    # services.risk_assessment_semantics.target_allocation_predates_current_
    # assessment fuer die (jetzt EINE, geteilte) Pruef-Logik.
    current_ra = _current_risk_assessment_or_none(db, mandate.id)
    # Lookup zur Laufzeit ueber das Modul (eine Kante weniger, N-913-04).
    result["target_allocation_stale"] = risk_assessment_semantics.target_allocation_predates_current_assessment(
        ta, getattr(current_ra, "id", None), current_ra
    )
    # ALLOCATION-INPUT-STALENESS-001: Payload/Finalisierung/Strategie-PDF
    # lehnen eine Allokation auch ab, wenn sich Vermoegen, Cashflows oder
    # Ziele seit der Berechnung geaendert haben (input_snapshot_hash). Ohne
    # diese Pruefung zeigte der Depot-Check die alten Soll-Werte als aktuell.
    # Nur pruefen, wenn das Risikoprofil-Kriterium noch nicht greift (spart
    # die Anker-Neuberechnung).
    if not result["target_allocation_stale"]:
        from services.allocation_input_staleness import allocation_inputs_stale_cause
        cause = allocation_inputs_stale_cause(db, mandate, ta, assessment=current_ra)
        result["target_allocation_inputs_stale"] = cause is not None
        result["target_allocation_inputs_stale_cause"] = cause
        result["target_allocation_stale"] = result["target_allocation_inputs_stale"]
    # H-310b: verlangte Betraege je Anlageklasse (Zielbetraege des Laufs) --
    # beim Punktband ist das die Reserve in CHF, gegen die das IST in CHF gilt.
    target_bucket_rappen: dict[str, int] = {}
    for rec_pos, prod in positions_with_products:
        key = _bucket_key_from_product(prod)
        target_bucket_rappen[key] = target_bucket_rappen.get(key, 0) + max(
            0, _safe_int(getattr(rec_pos, "target_amount_rappen", 0)))
    for bucket in BUCKET_LABELS:
        amount_rappen = bucket_amounts_rappen.get(bucket, 0)
        ist_bps = int(round(amount_rappen / total_rappen * 10000)) if total_rappen > 0 else 0
        fixed_reserve_rappen = None
        soll_bps = 0
        # H-318b P2-9: ohne Soll-Allokation gibt es keine Grenze (None), nie
        # 0/0 -- das hiesse nach core/band_rule.py «Obergrenze 0».
        band_min_bps = None
        band_max_bps = None
        in_band = None  # ohne Soll-Allokation: nicht bewertbar
        if ta is not None:
            soll_bps = _safe_int(getattr(ta, f"target_{bucket}_bps", 0))
            raw_min = getattr(ta, f"band_{bucket}_min_bps", None)
            raw_max = getattr(ta, f"band_{bucket}_max_bps", None)
            band_min_bps = _safe_int(raw_min)
            band_max_bps = _safe_int(raw_max)
            # KN3-B Nachtrag 2 (CTO): 0/0 = Obergrenze 0 (core/band_rule.py);
            # nur eine fehlende Grenze (None) ist "nicht bewertbar".
            if is_fixed_band(raw_min, raw_max) and target_bucket_rappen.get(bucket):
                fixed_reserve_rappen = target_bucket_rappen[bucket]
            in_band = None if (result.get("ist_basiert_auf_soll") or result.get("ist_teilweise_abgeleitet")
                               or result.get("fremdbestand_nicht_bewertbar")) \
                else in_band_amount(amount_rappen, total_rappen, raw_min, raw_max,
                                    reserve_rappen=fixed_reserve_rappen)  # H-318b: ungerundet; H-310b: Punktband in CHF
        result["buckets"][bucket] = {
            "label": BUCKET_LABELS[bucket],
            "ist_bps": ist_bps,
            "soll_bps": soll_bps,
            "ist_rappen": amount_rappen,
            "drift_bps": ist_bps - soll_bps,
            "band_min_bps": band_min_bps,
            "band_max_bps": band_max_bps,
            "in_band": in_band,
            # H-306 rest2: Punktband (z. B. fixe Liquiditaetsreserve) benannt.
            "band_fixed_label": fixed_band_label(bucket) if ta is not None and is_fixed_band(raw_min, raw_max) else None,
            # H-310b: verlangte Reserve (CHF-Rappen) des Punktbands; Toleranz +/- CHF 1.
            "band_fixed_reserve_rappen": fixed_reserve_rappen,
        }
    # STALE-ALLOCATION-HIDE-TARGETS-001 (CIO-Entscheid): ist die Soll-
    # Allokation veraltet (Risikoprofil ODER geaenderte Inputs), werden ihre
    # Zielzahlen nicht ausgeliefert -- weder Soll noch Drift noch Band noch
    # Band-Status. Konsumenten zeigen stattdessen den Hinweis "Strategie neu
    # berechnen". Damit entfallen auch die Band-Warnungen gegen alte Baender.
    result["soll_ausgeblendet"] = bool(result["target_allocation_stale"])
    if result["soll_ausgeblendet"]:
        for bucket_info in result["buckets"].values():
            bucket_info.update(
                soll_bps=None, drift_bps=None,
                band_min_bps=None, band_max_bps=None, in_band=None, band_fixed_label=None,
                band_fixed_reserve_rappen=None,
            )

    # 5. Aggregierte Country/Sector/Currency-Exposures (IST)
    # H-306 AUD-DC-01: Gewichte = Betraege ALLER bewerteten Positionen (Produkte,
    # Fremdtitel, Vermoegenspositionen); Summe = total_rappen. Ohne Daten ->
    # «nicht zugeordnet», nie hochskaliert.
    if position_weights:
        for dim, exp_map in (("country", position_country_exp), ("sector", position_sector_exp),
                             ("currency", position_currency_exp)):
            result[f"{dim}_exposure_bps"] = aggregate_exposures(position_weights, exp_map)
            result[f"{dim}_exposure_coverage_bps"] = exposure_coverage_bps(result[f"{dim}_exposure_bps"])
            result["exposure_zuordnung"][dim] = exposure_assignment(position_weights, exp_map)
        # PO-06: Herkunft des Waehrungs-Exposures (Anteil am Depot je Quelle, bps).
        source_amounts: dict[str, int] = {}
        for pos_id, amount in position_weights.items():
            source = position_currency_source.get(pos_id, "unbekannt")
            source_amounts[source] = source_amounts.get(source, 0) + int(amount or 0)
        result["currency_exposure_source_bps"] = {
            source: int(round(amount / total_rappen * 10000)) for source, amount in sorted(source_amounts.items())
        }

    # 5b. Sprint U-P20: SOLL-Exposures + IST-SOLL-Drift pro Dimension.
    # SOLL = target_amount_rappen aus RecommendationPositions (das was der
    # Berater empfohlen hat). Wenn kein RecommendationRun existiert oder
    # alle target_amount == 0 sind, bleiben die SOLL-Maps leer (keine
    # Vergleichs-Basis möglich).
    soll_total_target_rappen = 0
    position_target_weights_bps: dict[str, int] = {}
    for rec_pos, prod in positions_with_products:
        target_amount = _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
        if target_amount > 0:
            soll_total_target_rappen += target_amount
    if soll_total_target_rappen > 0:
        for rec_pos, prod in positions_with_products:
            target_amount = _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
            if target_amount <= 0:
                continue
            position_target_weights_bps[rec_pos.id] = target_amount  # H-306: exakter Betrag
        result["soll_country_exposure_bps"] = aggregate_exposures(
            position_target_weights_bps, position_country_exp
        )
        result["soll_sector_exposure_bps"] = aggregate_exposures(
            position_target_weights_bps, position_sector_exp
        )
        result["soll_currency_exposure_bps"] = aggregate_exposures(
            position_target_weights_bps, position_currency_exp
        )
        # Drift = IST - SOLL pro Key. Union beider Key-Sets damit
        # auch Keys auftauchen, die nur in einem von beiden vorkommen
        # (z.B. Land, das der Berater empfiehlt aber Kunde noch nicht hat).
        # H-306 AUD-DC-01: Drift nur ueber zugeordnete Schluessel; «nicht
        # zugeordnet» ist keine Laender-/Sektor-/Waehrungsaussage.
        for dim in ("country", "sector", "currency"):
            result[f"{dim}_exposure_drift_bps"] = _compute_drift(
                assigned_exposure(result[f"{dim}_exposure_bps"]),
                assigned_exposure(result[f"soll_{dim}_exposure_bps"]),
            )
    # H-306 AUD-DC-01: Sektoren innerhalb der Aktienquote (Beratungsbericht,
    # Sektion Branchen) aus DERSELBEN Bewertung -- Fremdaktien inklusive (ohne
    # Sektordaten «nicht zugeordnet»), nie aus Zielbetraegen als IST.
    equity_ist = {key: amount for key, amount in position_weights.items()
                  if position_bucket.get(key) == "equities"}
    equity_soll = {rec_pos.id: _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
                   for rec_pos, prod in positions_with_products
                   if _bucket_key_from_product(prod) == "equities"
                   and _safe_int(getattr(rec_pos, "target_amount_rappen", 0)) > 0}
    result["equity_share_bps"] = int(round(sum(equity_ist.values()) / total_rappen * 10000))
    result["equity_sector_exposure_bps"] = aggregate_exposures(equity_ist, position_sector_exp)
    result["exposure_zuordnung"]["equity_sector"] = exposure_assignment(equity_ist, position_sector_exp)
    result["soll_equity_sector_exposure_bps"] = aggregate_exposures(equity_soll, position_sector_exp)
    if result["soll_ausgeblendet"]:
        result["soll_equity_sector_exposure_bps"] = {}
        # STALE-ALLOCATION-HIDE-TARGETS-001 (Nachtrag Sektion 9/10): die
        # SOLL-Exposures stammen aus der Empfehlung zur veralteten Allokation
        # -- wie die Bucket-Ziele nicht ausliefern.
        for dim in ("country", "sector", "currency"):
            result[f"soll_{dim}_exposure_bps"] = {}
            result[f"{dim}_exposure_drift_bps"] = {}
    elif soll_total_target_rappen <= 0 and positions_with_products:
        # RecommendationPositions vorhanden, aber kein target_amount gepflegt.
        # Berater hat noch nicht „Empfehlung übernehmen" geklickt.
        result["warnings"].append(
            "SOLL-Vergleich nicht möglich: kein target_amount in den "
            "Empfehlungs-Positionen gepflegt. Bitte im Portfolio-Tab eine "
            "Empfehlung generieren und übernehmen."
        )

    # 6. Konzentrations-HHI pro Dimension
    # H-310b A2 (Pruefer B 4.6): der HHI nur ueber den zugeordneten Teil
    # unterschaetzt die Konzentration (Depot B: 60 % in einer Aktie ohne
    # Sektordaten -> «Mittlere» 2216). Massgeblich (Stufe) ist die konservative
    # Rechnung mit «nicht zugeordnet» als EIN Block auf dem ganzen Depot; der
    # zugeordnete Wert und die Abdeckung stehen daneben.
    for dim in ("country", "sector", "currency"):
        exposure = result[f"{dim}_exposure_bps"]
        coverage = exposure_coverage_bps(exposure) if exposure else None
        # Nichts zugeordnet: keine Konzentrationsaussage (0 = nicht beurteilbar).
        result["concentration_hhi"][dim] = herfindahl_hirschman_index(exposure) if coverage else 0
        result["concentration_hhi_zugeordnet"][dim] = herfindahl_hirschman_index(assigned_exposure(exposure))
        result["concentration_hhi_abdeckung_bps"][dim] = coverage
    # Top-Positionen-HHI: über alle Position-Weights
    pos_weight_dict = {rec["position_id"]: rec["weight_bps"] for rec in position_records_for_top}
    result["concentration_hhi"]["top_positions"] = herfindahl_hirschman_index(pos_weight_dict)

    # 7. Top-Positionen (sortiert nach amount, top 10)
    position_records_for_top.sort(key=lambda p: -p["amount_rappen"])
    all_position_records = list(position_records_for_top)
    result["top_positions"] = position_records_for_top[:10]

    # 8. Fund-Characteristics
    if covered_amount > 0:
        result["fund_characteristics"]["weighted_ter_bps"] = int(round(ter_weighted_sum / covered_amount))
        result["fund_characteristics"]["covered_share_bps"] = int(round(covered_amount / total_rappen * 10000))
    if duration_covered_amount > 0:
        result["fund_characteristics"]["weighted_duration_years_x10"] = int(round(duration_weighted_sum / duration_covered_amount))
    if esg_covered_amount > 0:
        result["fund_characteristics"]["weighted_esg_score_x10"] = int(round(esg_weighted_sum / esg_covered_amount))

    # 9. Liquidity-Profil als bps
    for tier, amount in liquidity_buckets.items():
        result["liquidity_profile"][f"{tier}_bps"] = int(round(amount / total_rappen * 10000)) if total_rappen > 0 else 0

    # H-306 AUD-DC-09: Status der IST-Bewertung; Teilbestand nie als Depot.
    result["bewerteter_teilbestand_rappen"] = total_rappen
    if result.get("fremdbestand_nicht_bewertbar"):
        _withhold_partial_ist(result)
        result["ist_bewertung_hinweis"] = _incomplete_valuation_note(result)
    elif split_unknown:
        # ist1 (H-378 C-H378-03): Aufteilung einer Position fehlt -> IST je Klasse
        # ausdruecklich unbekannt (null bis zur Anzeige), nie geraten.
        _withhold_partial_ist(result)
        result["ist_bewertung_hinweis"] = _terms.ist_split_unknown_text(split_unknown)
        result["warnings"].append(result["ist_bewertung_hinweis"])
    elif result.get("ist_basiert_auf_soll") or result.get("ist_teilweise_abgeleitet"):
        result["ist_bewertung_status"] = IST_STATUS_DERIVED
    else:
        result["ist_bewertung_status"] = IST_STATUS_COMPLETE
    # H-314 W4-6: Bonitaet der Obligationen (IST aus den bewerteten Betraegen,
    # SOLL aus den Zielbetraegen wie die Exposures in 5b).
    result["bond_credit_quality"] = _credit_quality_block(
        result,
        {key: amount for key, amount in position_weights.items() if position_bucket.get(key) == "bonds"},
        {rec_pos.id: _safe_int(getattr(rec_pos, "target_amount_rappen", 0))
         for rec_pos, prod in positions_with_products if rec_pos.id in position_rating},
        position_rating, subclass_hy_unrated, _mandate_currency(mandate),
    )
    result["warnings"].extend(result["bond_credit_quality"]["hinweise"])
    result["hypothetical_stress"] = _hypothetical_stress_block(
        result, mandate, stress_ist, soll_pairs, position_currency_exp, position_rating)
    result["fund_characteristics"]["duration_coverage_bps"] = (
        ((result["hypothetical_stress"].get("ist") or {}).get("coverage") or {}).get("duration_coverage_bps"))
    result["fund_characteristics"]["duration_coverage_text"] = duration_coverage_text(
        result["fund_characteristics"]["duration_coverage_bps"])
    valuation_run = db.get(RecommendationRun, valuation_run_id) if valuation_run_id else None
    result["tracking_error_exante"] = _tracking_error_block(
        db, result, ta, getattr(valuation_run, "capital_market_assumptions_id", None),
        exante_tracking_error, cma_content_binding)
    result["vermoegensbasis"] = _wealth_basis(ta, positions_with_products, result)
    result["vermoegensbasis_ueberleitung"] = _wealth_basis_reconciliation(
        result["vermoegensbasis"], _mandate_currency(mandate))
    if holdings_snapshot is not None:
        result["umschlagsbasis"] = _turnover_basis(
            result, turnover_pairs, source=TURNOVER_SOURCE_SNAPSHOT,
            as_of=holdings_snapshot.get("holdings_as_of") or holdings_snapshot.get("as_of"),
            run_id=valuation_run_id)
    else:
        result["umschlagsbasis"] = _turnover_basis(
            result, turnover_pairs, source=TURNOVER_SOURCE_LIVE, as_of=_date.today().isoformat(),
            run_id=valuation_run_id)
    if (result["umschlagsbasis"] or {}).get("grund") == _cost_disclosure.TURNOVER_GROUND_NOT_RECORDED:
        depot_value = _advisory_depot_value(db, mandate, depot_value_prefetched)
        result["umschlagsbasis"] = upper_bound_turnover_basis(result["umschlagsbasis"], turnover_pairs, depot_value)
        if holdings_snapshot is None and _is_initial_investment(
                db, mandate, result["umschlagsbasis"], depot_value, depot_value_prefetched):
            # H-318b P0: Erstanlage ohne Depot -- die Kaeufe der Erstumsetzung
            # sind der ganze Umschlag. EINE Quelle fuer Depotcheck-PDF,
            # Kostenausweis und Kundeninformation (valued_turnover_basis).
            result["umschlagsbasis"] = _cost_disclosure.initial_turnover_basis(
                SimpleNamespace(id=valuation_run_id))
    # H-318b (A318b2): Depotbasis des Depotchecks in eigenen Feldern, erst nach
    # dem Entscheid ueber die Bewertung (Teilbestand/abgeleitet: nur der Grund).
    if (result.get("ist_quelle") == IST_SOURCE_WEALTH and result["ist_bewertung_status"] == IST_STATUS_COMPLETE
            and not result.get("soll_ausgeblendet")):
        _apply_advisory_basis(result, ta, _mandate_currency(mandate))  # ist1: eine Basis fuer IST und SOLL
    else:
        _apply_depot_check_basis(result, ta, target_bucket_rappen, total_rappen, _mandate_currency(mandate))
    # H-318b P2-2: gerundete Anzeige der IST-Tabelle (Summe exakt), nur mit Bestand;
    # P2-3: die Positionen auf den Wert ihrer Klasse apportioniert.
    result["ist_anzeige"] = (ist_bucket_display(depot_check_view(result["buckets"]), total_rappen)
                             if result["ist_bewertung_status"] == IST_STATUS_COMPLETE else None)
    if result["ist_anzeige"] is not None:
        label_bucket = {label: key for key, label in BUCKET_LABELS.items()}
        shown = ist_position_display(
            result["ist_anzeige"], all_position_records,
            lambda rec: position_bucket.get(rec["position_id"]) or label_bucket.get(rec.get("asset_class")))
        result["ist_anzeige"]["positionen"] = {
            str(rec["position_id"]): shown[str(rec["position_id"])]
            for rec in result["top_positions"] if str(rec["position_id"]) in shown}
    basis = result["depot_basis"] or {}
    basis_notes = [text for text in (basis.get("hinweis"), basis.get("erlaeuterung")) if text]
    result["band_hinweise"] = basis_notes + fixed_reserve_notes(result["buckets"], _mandate_currency(mandate))
    # Sprint U-39 (2026-06-06): Warnings-Aggregation extrahiert.
    _aggregate_warnings(result)
    return result


class ExternalHoldingsWriteError(ValueError):
    """K3: Fremdbestand nicht speicherbar (``status_code`` 404/409/422)."""

    def __init__(self, status_code: int, detail):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def external_holdings_overview(db: Session, mandate: Mandate) -> dict:
    """K3: Fremdbestand je Depot mit Status (dieselbe Bewertung wie der Depotcheck)."""
    valuation = external_holdings_valuation(db, mandate, _select_latest_run(db, mandate))
    by_depot: dict[str, list[dict]] = {}
    for item in valuation["items"]:
        by_depot.setdefault(item["wealth_position_id"], []).append(item)
    return {
        "mandate_id": str(mandate.id),
        "base_currency": str(getattr(mandate, "base_currency", None) or "CHF").upper(),
        "depots": [{
            "wealth_position_id": str(depot.id),
            "depot_label": str(depot.label or "").strip() or "Depot",
            "items": by_depot.get(str(depot.id), []),
        } for depot in advisory_depots(db, mandate.client_id)],
        "total_base_rappen": valuation["total_rappen"],
        "unvalued_count": valuation["unvalued_count"],
    }


def replace_external_holdings(db: Session, mandate: Mandate, wp_id: str, items: list[dict], *, now: str):
    """K3: ersetzt die Fremdtitel eines Depots (leere Liste = keine). Nur an einem
    aktiven Depot im Beratungsvermoegen; eine ISIN der aktuellen Empfehlung wird
    abgelehnt (Doppelzaehlung). Returns ``(alte Anzahl, neue Anzahl)`` oder
    ``None``, wenn sich nichts aendert. Kein Commit."""
    depot = db.query(WealthPosition).filter(
        WealthPosition.id == wp_id, WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if depot is None:
        raise ExternalHoldingsWriteError(404, "Vermögensposition nicht gefunden")
    if not external_rule.is_advisory_depot(depot):
        raise ExternalHoldingsWriteError(422, (
            "Titel ausserhalb der Empfehlung lassen sich nur an einem aktiven Wertschriftendepot "
            "im Beratungsvermögen erfassen."))
    repeated = external_rule.duplicate_isins(items)
    if repeated:
        # N-937-03: dieselbe ISIN zweimal im selben Depot wuerde doppelt zaehlen.
        raise ExternalHoldingsWriteError(422, {
            "reason_code": "EXTERNAL_HOLDING_DUPLICATE_ISIN",
            "message": (f"{', '.join(repeated)} steht mehrfach in der Liste. Jeden Titel bitte nur "
                        "einmal je Depot erfassen, sonst wird er doppelt gezählt."),
        })
    in_recommendation = run_isins(db, _select_latest_run(db, mandate))
    duplicates = sorted({i["isin"] for i in items if i.get("isin") and i["isin"] in in_recommendation})
    if duplicates:
        raise ExternalHoldingsWriteError(409, {
            "reason_code": "EXTERNAL_HOLDING_IN_RECOMMENDATION",
            "message": (f"{', '.join(duplicates)} steht in der Empfehlung. Den Bestand bitte bei der "
                        "Empfehlungsposition erfassen, sonst wird er doppelt gezählt."),
        })
    new_json = external_rule.dump_items(items)
    if new_json == depot.external_holdings_json:
        return None
    old_count = len(external_rule.parse_items(depot.external_holdings_json))
    depot.external_holdings_json = new_json
    depot.updated_at = now
    return depot.id, old_count, len(items)


# H-310b A1: der Kostenausweis (services.cost_disclosure) bewertet keinen
# Bestand selbst; er erhaelt diese Bewertung als Umschlagsbasis (eine Quelle
# fuer Depotcheck, Kostenausweis, Kundeninformation und Finalisierungs-Nachweis).
_cost_disclosure.register_turnover_valuer(valued_turnover_basis)

# ---------------------------------------------------------------------------
# H-316 (Owner-Konzept H-315): Gebuehr je Vergleichsseite -- Datenzugriff.
# Regeln und Texte im Stdlib-Blatt ``core.fee_agreement`` (eine Quelle).
# IST: ``wealth_positions.provider_fee_json`` je aktivem Wertschriftendepot im
# Beratungsvermoegen (der Vertrag beim heutigen Anbieter gehoert zum Depot; die
# Position haengt am Kunden, gilt also fuer alle seine Mandate). Benchmark:
# ``mandates.benchmark_fee_json`` (NULL = Index vor Kosten). Schreiben nur ueber
# die eigenen Routen mit Aenderungsprotokoll; kein Commit hier.
# ---------------------------------------------------------------------------
from core.fee_agreement import (  # noqa: E402
    IST_STALE_MONTHS,
    SIDE_BENCHMARK,
    SIDE_IST,
    SideFeeInvalid,
    blended_ist_status_text,
    depot_cost_comparison,
    depot_label,
    ist_fee_blend_from_positions,
    is_provider_fee_depot,
    normalize_side_fee,
    parse_side_fee_json,
    provider_fee_of,
    side_fee_audit_text,
    side_fee_json,
)


class SideFeeWriteError(Exception):
    def __init__(self, status_code: int, detail) -> None:
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def provider_fee_depots(db: Session, client_id) -> list[WealthPosition]:
    rows = db.query(WealthPosition).filter(
        WealthPosition.client_id == client_id, WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
    ).order_by(WealthPosition.created_at, WealthPosition.id).all()
    return [row for row in rows if is_provider_fee_depot(row)]


def ist_fee_blend(db: Session, mandate: Any, *, convert, total_rappen: int) -> dict:
    return ist_fee_blend_from_positions(provider_fee_depots(db, mandate.client_id), convert, total_rappen)


def fee_age_note(canonical: dict | None, today: _date | None = None) -> str | None:
    """H-316 F10: Hinweis, wenn die Angabe aelter als 12 Monate ist (keine Sperre)."""
    if not canonical or not canonical.get("as_of"):
        return None
    today = today or _date.today()
    as_of = _date.fromisoformat(str(canonical["as_of"]))
    months = (today.year - as_of.year) * 12 + today.month - as_of.month - (today.day < as_of.day)
    if months >= IST_STALE_MONTHS:
        return f"Angabe zur Vermögensverwaltungsgebühr älter als {IST_STALE_MONTHS} Monate."
    return None


def provider_fees_overview(db: Session, mandate: Any) -> dict:
    """Je Beratungsdepot: Gebuehr (kanonisch), Kundensatz und Status des Mandats.
    Werte in der Erfassungswaehrung der Position (Anzeige); der gewichtete Satz
    der Prognose rechnet in der Referenzwaehrung."""
    depots = provider_fee_depots(db, mandate.client_id)
    same_ccy = len({str(d.currency or "CHF").upper() for d in depots}) <= 1
    blend = ist_fee_blend_from_positions(depots, lambda p: int(p.current_value_rappen or 0),
                                         sum(int(d.current_value_rappen or 0) for d in depots))
    items = []
    for depot, row in zip(depots, blend["depots"]):
        fee = row["fee"]
        items.append({
            "wp_id": row["wp_id"], "label": row["label"], "depot_bank": depot.depot_bank,
            "value_rappen": int(depot.current_value_rappen or 0), "currency": str(depot.currency or "CHF"),
            "fee": fee, "invalid": row["invalid"], "fee_text": row["text"],
            "age_note": fee_age_note(fee),
        })
    return {
        "mandate_id": str(mandate.id), "status": blend["status"],
        "status_text": blended_ist_status_text(blend),
        "depot_count": blend["depot_count"], "recorded_count": blend["recorded_count"],
        "missing": blend["missing"], "same_currency": same_ccy, "depots": items,
    }


def replace_provider_fee(db: Session, mandate: Any, wp_id: str, data: dict | None, *, now: str):
    """Setzt (oder entfernt mit ``None``) die Gebuehr eines Beratungsdepots.
    Rueckgabe ``(wp_id, alt, neu)`` als Kurzsatz fuer das Protokoll oder
    ``None`` ohne Aenderung. Kein Commit."""
    depot = db.query(WealthPosition).filter(
        WealthPosition.id == wp_id, WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
    ).first()
    if depot is None:
        raise SideFeeWriteError(404, "Vermögensposition nicht gefunden")
    if not is_provider_fee_depot(depot):
        raise SideFeeWriteError(422, {
            "reason_code": "PROVIDER_FEE_NOT_ADVISORY_DEPOT", "field": "wp_id",
            "message": ("Die Vermögensverwaltungsgebühr des heutigen Anbieters lässt sich nur an "
                        "einem aktiven Wertschriftendepot im Beratungsvermögen erfassen."),
        })
    canonical = None
    if data is not None:
        payload = dict(data)
        if payload.get("fee_origin") == "assumed_user_input" and not payload.get("as_of"):
            payload["as_of"] = _date.today().isoformat()  # Erfassungstag
        try:
            canonical = normalize_side_fee(payload, side=SIDE_IST, today=_date.today().isoformat())
        except SideFeeInvalid as exc:
            raise SideFeeWriteError(422, exc.as_detail()) from exc
    new_json = side_fee_json(canonical)
    if new_json == depot.provider_fee_json:
        return None
    old, _invalid = provider_fee_of(depot)
    depot.provider_fee_json = new_json
    depot.updated_at = now
    return depot.id, side_fee_audit_text(old, SIDE_IST), side_fee_audit_text(canonical, SIDE_IST)


def mandate_benchmark_fee(mandate: Any) -> dict | None:
    """Gespeicherte Benchmark-Gebuehr; unlesbar -> ``SideFeeInvalid`` (fail-closed)."""
    return parse_side_fee_json(getattr(mandate, "benchmark_fee_json", None), side=SIDE_BENCHMARK)


def set_benchmark_fee(mandate: Any, data: dict | None, *, now: str):
    canonical = None
    if data is not None:
        payload = dict(data)
        payload.setdefault("fee_origin", "assumed_user_input")
        if not payload.get("as_of"):
            payload["as_of"] = _date.today().isoformat()
        try:
            canonical = normalize_side_fee(payload, side=SIDE_BENCHMARK, today=_date.today().isoformat())
        except SideFeeInvalid as exc:
            raise SideFeeWriteError(422, exc.as_detail()) from exc
    new_json = side_fee_json(canonical)
    if new_json == getattr(mandate, "benchmark_fee_json", None):
        return None
    try:
        old = mandate_benchmark_fee(mandate)
    except SideFeeInvalid:
        old = None
    mandate.benchmark_fee_json = new_json
    mandate.updated_at = now
    return side_fee_audit_text(old, SIDE_BENCHMARK), side_fee_audit_text(canonical, SIDE_BENCHMARK)


def benchmark_fee_overview(mandate: Any) -> dict:
    try:
        fee, invalid = mandate_benchmark_fee(mandate), False
    except SideFeeInvalid:
        fee, invalid = None, True
    text = side_fee_audit_text(fee, SIDE_BENCHMARK)
    if invalid:
        text = "Benchmark-Gebühr unlesbar erfasst – nicht verwendet."
    return {"mandate_id": str(mandate.id), "fee": fee, "invalid": invalid, "text": text}


def provider_fee_depots_valued(db: Session, mandate: Any) -> list[dict]:
    """Beratungsdepots mit Gebuehr (kanonisch) und Wert in der Mandatswaehrung
    (belegter Kurs wie ``_advisory_depot_value``; ohne Kurs: nicht bewertbar,
    dann gilt die Gebuehr als nicht verwendbar -- nie 1:1)."""
    ccy = _mandate_currency(mandate)
    depots = provider_fee_depots(db, mandate.client_id)
    foreign = {normalize_currency(d.currency or ccy) for d in depots} - {ccy}
    basis = None
    if foreign:
        try:
            basis = load_fx_basis(db, ccy, foreign, tenant_id=getattr(mandate, "tenant_id", None))
        except (FxBasisError, DomainError, ValueError):
            basis = None
    out = []
    for depot in depots:
        fee, invalid = provider_fee_of(depot)
        raw = max(0, int(depot.current_value_rappen or 0))
        value = raw
        if normalize_currency(depot.currency or ccy) != ccy:
            try:
                value = int(basis.convert(raw, depot.currency).converted_amount_minor) if basis else None
            except (FxBasisError, DomainError, ValueError):
                value = None
        out.append({"wp_id": str(depot.id), "label": depot_label(depot), "value_rappen": value or 0,
                    "fee": fee, "invalid": invalid or value is None})
    return out


def live_cost_comparison(db: Session, mandate: Any, cost_disclosure: Mapping | None = None) -> dict:
    """H-316 §5.1 (Live-Antwort): Kostenvergleich IST gegen SOLL."""
    if cost_disclosure is None:
        try:
            cost_disclosure = _cost_disclosure.build_cost_disclosure(db, mandate)
        except (DomainError, ValueError):
            cost_disclosure = None
    return depot_cost_comparison(provider_fee_depots_valued(db, mandate), cost_disclosure)
