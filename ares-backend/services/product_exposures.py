"""Sprint U-P10 (2026-05-20): Diversifikations-Tiefe pro Produkt.

Wenn ein Produkt keine eigenen country_exposure_json/sector_exposure_json/
currency_exposure_json-Werte hat, liefert dieses Modul Default-Proxys
abgeleitet aus der `sub_asset_class`-Bezeichnung. Damit ist der Depot-Check
sofort sinnvoll auswertbar, ohne dass der Berater jede einzelne Position
manuell taggen muss.

Werte basieren auf:
- Laendergewichtung eines globalen Aktien-Referenzindex (Stand 2025)
- Sektorgewichtung in den grossen ETF-Universen
- Waehrungsaufteilung der Geldmarkt-/Obligationen-Referenzsaetze

Berater kann Defaults via PUT /admin/products/{id} ueberschreiben — dann
greifen die explizit gepflegten JSON-Strings statt der Proxys.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Mapping

from core.customer_terms import (
    EXPOSURE_STATEMENT_MIN_COVERAGE_PCT,
    exposure_coverage_legacy_text,
    exposure_coverage_too_low_text,
)

logger = logging.getLogger(__name__)

# ===== COUNTRY EXPOSURE (bps, sum = 10000) =====

_COUNTRY_PROXIES_BY_SUB_CLASS: dict[str, dict[str, int]] = {
    # Aktien
    "Aktien Schweiz": {"CH": 10000},
    "Aktien Schweiz Small/Mid": {"CH": 10000},
    "Aktien Global": {
        "US": 6500, "CH": 300, "GB": 400, "JP": 600,
        "DE": 250, "FR": 350, "NL": 150, "RoW": 1450,
    },
    "Aktien Europa": {
        "GB": 1800, "FR": 1700, "DE": 1500, "CH": 1300,
        "NL": 800, "SE": 500, "ES": 400, "IT": 400, "RoW": 1600,
    },
    "Aktien Schwellenlaender": {
        "CN": 2800, "IN": 1900, "TW": 1700, "KR": 1200,
        "BR": 500, "ZA": 300, "MX": 300, "RoW": 1300,
    },
    # Themes (alle approx global Mix)
    "Thema Verteidigung": {"US": 6000, "EU": 2500, "RoW": 1500},
    "Thema Fossile Energie": {"US": 4000, "EU": 1500, "MidEast": 2000, "RoW": 2500},
    "Thema Tabak": {"US": 5000, "GB": 2500, "RoW": 2500},
    "Thema Alkohol": {"FR": 2500, "US": 3000, "GB": 1500, "RoW": 3000},
    "Thema Gluecksspiel": {"US": 5000, "AU": 1500, "RoW": 3500},
    "Thema Kernenergie": {"US": 3500, "FR": 1500, "JP": 1000, "RoW": 4000},
    # Bonds
    "Obligationen CHF IG": {"CH": 10000},
    "Obligationen Global Hedged": {
        "US": 4500, "EU": 2500, "JP": 1500, "GB": 800, "RoW": 700,
    },
    "Obligationen High Yield": {
        "US": 7000, "EU": 1800, "GB": 600, "RoW": 600,
    },
    "Obligationen Emerging": {
        "CN": 2000, "BR": 1500, "MX": 1300, "ID": 800,
        "TR": 700, "ZA": 600, "RoW": 3100,
    },
    # Real Estate
    "Immobilien Schweiz": {"CH": 10000},
    "Immobilien Global": {
        "US": 6000, "JP": 1200, "GB": 700, "AU": 600,
        "DE": 400, "RoW": 1100,
    },
    # Alternatives
    "Gold / Rohstoffe": {"Global": 10000},  # ungeografisch
    "Liquid Alternatives": {"US": 7000, "EU": 2000, "RoW": 1000},
    "Hedge Funds": {"US": 6500, "EU": 2000, "RoW": 1500},
    "Private Equity": {"US": 6500, "EU": 2500, "RoW": 1000},
    "Krypto": {"Global": 10000},
    # Liquidity
    "Geldmarktfonds": {"CH": 10000},
    "Festgeld": {"CH": 10000},
    "Cash CHF": {"CH": 10000},
    "Kontoguthaben": {"CH": 10000},
}


# ===== SECTOR EXPOSURE (Wirtschaftssektoren, bps) =====
# Quelle: Sektorgewichtungen globaler Aktien-Referenzindizes 2025.
# Schluessel bleiben englisch (Produktdaten); Anzeige deutsch ueber
# core.customer_terms.sector_label (H-306 rest2).
_SECTOR_PROXIES_BY_SUB_CLASS: dict[str, dict[str, int]] = {
    # Aktien Global / Diversifiziert (nahe der Verteilung eines globalen Referenzindex)
    "Aktien Global": {
        "Information Technology": 2400, "Financials": 1600, "Health Care": 1100,
        "Consumer Discretionary": 1100, "Industrials": 1000, "Communication Services": 800,
        "Consumer Staples": 600, "Energy": 450, "Materials": 400,
        "Utilities": 300, "Real Estate": 240,
    },
    "Aktien Schweiz": {
        # Schweizer Gesamtmarkt ~ 30% Health Care, 25% Consumer Staples, 18% Financials
        "Health Care": 3000, "Consumer Staples": 2500, "Financials": 1800,
        "Industrials": 800, "Materials": 600, "Information Technology": 400,
        "Real Estate": 300, "Consumer Discretionary": 300, "Communication Services": 200,
        "Energy": 50, "Utilities": 50,
    },
    "Aktien Europa": {
        "Financials": 1800, "Industrials": 1500, "Health Care": 1400,
        "Consumer Staples": 1100, "Consumer Discretionary": 900,
        "Materials": 800, "Information Technology": 700, "Energy": 600,
        "Communication Services": 500, "Utilities": 400, "Real Estate": 300,
    },
    "Aktien Schwellenlaender": {
        "Information Technology": 2300, "Financials": 2000, "Consumer Discretionary": 1400,
        "Communication Services": 900, "Industrials": 700, "Materials": 700,
        "Energy": 600, "Health Care": 400, "Consumer Staples": 400,
        "Utilities": 300, "Real Estate": 300,
    },
    # Themes — Single-Sektor-Konzentration
    "Thema Verteidigung": {"Industrials": 9500, "Information Technology": 500},
    "Thema Fossile Energie": {"Energy": 10000},
    "Thema Tabak": {"Consumer Staples": 10000},
    "Thema Alkohol": {"Consumer Staples": 10000},
    "Thema Gluecksspiel": {"Consumer Discretionary": 10000},
    "Thema Kernenergie": {"Utilities": 5000, "Energy": 3000, "Industrials": 2000},
    # Bonds (kein Wirtschaftssektor — wir markieren als "Bonds")
    "Obligationen CHF IG": {"Bonds Govt+Corp IG": 10000},
    "Obligationen Global Hedged": {"Bonds Govt+Corp IG": 10000},
    "Obligationen High Yield": {"Bonds High Yield": 10000},
    "Obligationen Emerging": {"Bonds Emerging Markets": 10000},
    # RE/Alts
    "Immobilien Schweiz": {"Real Estate": 10000},
    "Immobilien Global": {"Real Estate": 10000},
    "Gold / Rohstoffe": {"Commodities": 10000},
    "Liquid Alternatives": {"Alternatives": 10000},
    "Hedge Funds": {"Alternatives": 10000},
    "Private Equity": {"Private Equity": 10000},
    "Krypto": {"Digital Assets": 10000},
    "Geldmarktfonds": {"Cash & Equivalents": 10000},
    "Festgeld": {"Cash & Equivalents": 10000},
}


# ===== CURRENCY EXPOSURE (bps) =====
# Tatsaechliche Waehrungs-Exposure (NACH Hedging fuer "Hedged"-Produkte).
_CURRENCY_PROXIES_BY_SUB_CLASS: dict[str, dict[str, int]] = {
    "Aktien Schweiz": {"CHF": 10000},
    "Aktien Schweiz Small/Mid": {"CHF": 10000},
    "Aktien Global": {
        "USD": 6500, "EUR": 1300, "JPY": 600, "GBP": 400, "CHF": 300, "RoW": 900,
    },
    "Aktien Europa": {"EUR": 5500, "GBP": 1800, "CHF": 1300, "SEK": 400, "RoW": 1000},
    "Aktien Schwellenlaender": {
        "USD": 3500, "CNY": 1800, "INR": 1200, "TWD": 800, "KRW": 700, "RoW": 2000,
    },
    "Thema Verteidigung": {"USD": 6500, "EUR": 2000, "RoW": 1500},
    "Thema Fossile Energie": {"USD": 5500, "EUR": 1500, "RoW": 3000},
    "Thema Tabak": {"USD": 6500, "GBP": 2500, "RoW": 1000},
    "Thema Alkohol": {"EUR": 3500, "USD": 3000, "GBP": 1500, "RoW": 2000},
    "Thema Gluecksspiel": {"USD": 6500, "AUD": 1500, "RoW": 2000},
    "Thema Kernenergie": {"USD": 4500, "EUR": 2500, "JPY": 1000, "RoW": 2000},
    "Obligationen CHF IG": {"CHF": 10000},
    "Obligationen Global Hedged": {"CHF": 10000},  # hedged → CHF
    "Obligationen High Yield": {"USD": 7500, "EUR": 2000, "RoW": 500},
    "Obligationen Emerging": {"USD": 5500, "Local FX EM": 4500},
    "Immobilien Schweiz": {"CHF": 10000},
    "Immobilien Global": {"USD": 6000, "JPY": 1200, "EUR": 800, "GBP": 700, "RoW": 1300},
    "Gold / Rohstoffe": {"USD": 10000},
    "Liquid Alternatives": {"USD": 7000, "EUR": 2000, "RoW": 1000},
    "Hedge Funds": {"USD": 7000, "EUR": 2000, "RoW": 1000},
    "Private Equity": {"USD": 7000, "EUR": 2500, "RoW": 500},
    "Krypto": {"USD": 10000},
    "Geldmarktfonds": {"CHF": 10000},
    "Festgeld": {"CHF": 10000},
    "Cash CHF": {"CHF": 10000},
    "Kontoguthaben": {"CHF": 10000},
}


def _parse_or_proxy(
    raw_json: str | None,
    proxy_map: dict[str, dict[str, int]],
    sub_asset_class: str | None,
) -> dict[str, int]:
    """Wenn raw_json gesetzt + parsable: nutze diesen Wert. Sonst Proxy aus
    sub_asset_class. Fallback: leerer Dict.

    2026-09-05 (Codex-Audit PROD-DOMAIN-001): schemas/review.py::ProductCreate/
    ProductUpdate validieren jetzt am API-Rand, sodass NEUE Daten nie mehr
    kaputtes/unparsebares JSON in die DB schreiben koennen. Diese Funktion
    liest aber weiterhin JEDEN bestehenden Product-Datensatz -- inkl. evtl.
    schon vor dem Fix gespeicherter, kaputter Legacy-Werte -- und darf dafuer
    nicht crashen. Frueher wurde ein explizit gesetzter, aber kaputter Wert
    (raw_json truthy, aber nicht parsebares JSON / kein dict) STILLSCHWEIGEND
    wie "gar nicht gepflegt" behandelt und lautlos durch den Proxy ersetzt --
    nicht von einem echten "Feld ist leer" zu unterscheiden. Jetzt wird dieser
    Fall laut geloggt (er bedeutet: es gibt echte, aber verunreinigte Daten,
    die ein Admin bereinigen sollte), auch wenn der Proxy-Fallback aus
    Konsumenten-Sicht weiterhin greift, um Depot-Check/Kostenausweis nicht
    crashen zu lassen."""
    if raw_json:
        try:
            parsed = json.loads(raw_json)
            if not isinstance(parsed, dict):
                raise ValueError(f"erwartetes JSON-Objekt, erhalten {type(parsed).__name__}")
            return {str(k): int(v) for k, v in parsed.items() if v is not None}
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            # Explizit gesetzt, aber kaputt/falsch geformt -- KEIN "nicht
            # angegeben". Laut flaggen statt lautlos wie leer zu behandeln,
            # bevor auf den Proxy zurueckgefallen wird.
            logger.warning(
                "product_exposures: gespeichertes Exposure-JSON ist explizit "
                "gesetzt, aber ungueltig (%s) -- falle auf Proxy fuer "
                "sub_asset_class=%r zurueck. Legacy-Daten bereinigen.",
                exc, sub_asset_class,
            )
    if not sub_asset_class:
        return {}
    return dict(proxy_map.get(str(sub_asset_class), {}))


def country_exposure_for_product(
    country_exposure_json: str | None,
    sub_asset_class: str | None,
) -> dict[str, int]:
    """Returns {country_iso: bps} mit Σ ≈ 10000. Wenn weder explizit gepflegt
    noch Sub-Class-Proxy bekannt: leerer Dict (Depot-Check zeigt 'unbekannt')."""
    return _parse_or_proxy(country_exposure_json, _COUNTRY_PROXIES_BY_SUB_CLASS, sub_asset_class)


def sector_exposure_for_product(
    sector_exposure_json: str | None,
    sub_asset_class: str | None,
) -> dict[str, int]:
    """Returns {gics_sector: bps} mit Σ ≈ 10000."""
    return _parse_or_proxy(sector_exposure_json, _SECTOR_PROXIES_BY_SUB_CLASS, sub_asset_class)


def currency_exposure_for_product(
    currency_exposure_json: str | None,
    sub_asset_class: str | None,
    fallback_currency: str | None = None,
) -> dict[str, int]:
    """Returns {currency_iso: bps} mit Σ ≈ 10000. Fallback: 100% in
    fallback_currency (= product.currency) wenn weder explizit noch Sub-Class-
    Proxy verfügbar."""
    result = _parse_or_proxy(currency_exposure_json, _CURRENCY_PROXIES_BY_SUB_CLASS, sub_asset_class)
    if not result and fallback_currency:
        result = {str(fallback_currency).upper(): 10000}
    return result


#: PO-06 (Audit 2026-11) / N-856-1 / N-856-8: Absicherung aus dem Produktnamen.
#: Wortbasiert: der Name wird in Buchstabenwoerter zerlegt ("CHF-abgesichert"
#: -> "chf", "abgesichert"; "un-hedged" -> "un", "hedged").
#: Bewusst nicht "hedge": ein "Hedge Fund" ist keine Absicherung.
#: N-856-10: "gesichert" allein ist KEIN Marker (meist Kapitalschutz), nur
#: die eindeutigen Formen zaehlen.
_HEDGE_MARKER_WORDS = frozenset({
    "hedged", "abgesichert", "waehrungsgesichert", "währungsgesichert",
    "waehrungsabgesichert", "währungsabgesichert",
    "absicherung", "waehrungsabsicherung", "währungsabsicherung",
})
#: N-856-10/-12: nur EINDEUTIGE Kapitalschutz-Formen fuehren zum Proxy.
#: Wortanfaenge allein ("capital", "kapital", "garant" ...) waren zu breit
#: ("Capitalisation CHF Hedged Acc", "Kapitalmarkt", "Garant Fonds").
_CAPITAL_PROTECTION_WORD_PREFIXES = (
    "kapitalschutz", "kapitalgeschützt", "kapitalgeschuetzt", "garantiezertifikat",
)
_CAPITAL_WORDS = frozenset({"capital", "kapital"})
_CAPITAL_PROTECTION_PAIRS = frozenset({
    ("kapital", "gesichert"), ("capital", "protected"), ("capital", "guaranteed"),
    ("capital", "protection"),
})
_GUARANTEE_WORDS = frozenset({"garantiert", "guaranteed"})


def _is_capital_protection(words: list[str]) -> bool:
    if any(word.startswith(_CAPITAL_PROTECTION_WORD_PREFIXES) for word in words):
        return True
    for left, right in zip(words, words[1:]):
        if (left, right) in _CAPITAL_PROTECTION_PAIRS:
            return True
        if (left in _GUARANTEE_WORDS and right in _CAPITAL_WORDS) or (
            left in _CAPITAL_WORDS and right in _GUARANTEE_WORDS
        ):
            return True
    return False
#: Zusammengesetzte Negations-/Teilwoerter: immer KEINE volle Absicherung.
_HEDGE_NEGATED_COMPOUNDS = frozenset({
    "unhedged", "nonhedged", "ungesichert", "unabgesichert",
    "teilgesichert", "teilabgesichert", "teilhedged",
})
#: N-856-8: Negations-/Teilwoerter im Fenster vor dem Marker. Steht eine
#: Waehrung dazwischen ("not CHF hedged", "nicht in CHF abgesichert"), gilt
#: die Negation trotzdem. Teilabsicherung = konservativ wie ungesichert.
_HEDGE_NEGATION_WORDS = frozenset({
    "not", "non", "un", "no", "nicht", "ohne", "kein", "keine",
    "partially", "partial", "teilweise", "teil",
})
_HEDGE_NEGATION_WINDOW = 3  # Woerter vor dem Marker
_HEDGE_TARGET_PREPOSITIONS = frozenset({"to", "in", "into", "nach", "auf"})
#: ISO-4217-Codes, die als Absicherungswaehrung in Produktnamen vorkommen.
#: Ein beliebiges Dreibuchstabenwort ("ETF", "IMI") ist keine Waehrung.
_HEDGE_CURRENCIES = frozenset({
    "CHF", "EUR", "USD", "GBP", "JPY", "SEK", "NOK", "DKK", "AUD", "CAD",
    "NZD", "SGD", "HKD", "CNY", "CNH", "PLN", "CZK", "HUF",
})
_NAME_WORD_RE = re.compile(r"[a-zäöüß]+")
_NO_COMPOUND_RE = re.compile(r"\bno-(?=[a-zäöüß])")
_NO_LOAD_SPACED_RE = re.compile(r"\bno\s+load\b")

#: Herkunft des Waehrungs-Exposures (wird im Depot-Check ausgewiesen).
CURRENCY_SOURCE_PRODUCT_DATA = "produktdaten"
CURRENCY_SOURCE_HEDGE_FLAG = "produktdaten_absicherung"
CURRENCY_SOURCE_HEDGE_NAME = "produktname_absicherung"
CURRENCY_SOURCE_SUB_CLASS_PROXY = "sub_klassen_proxy"
CURRENCY_SOURCE_PRODUCT_CURRENCY = "produktwaehrung"
CURRENCY_SOURCE_UNKNOWN = "unbekannt"


def hedge_from_product_name(product_name: str | None, product_type: str | None = None) -> tuple[bool | None, str | None]:
    """N-856-1/-8: (abgesichert?, Absicherungswaehrung) aus dem Produktnamen.

    ``(False, None)`` bei Negation oder Teilabsicherung (zusammengesetzt wie
    "unhedged" oder als Wort bis zu drei Woerter vor dem Marker, auch mit
    Waehrung dazwischen); ``(True, CCY)`` bei Marker mit Waehrung -- eine
    Zielwaehrung nach dem Marker ("hedged to CHF") hat Vorrang vor einer
    Waehrung davor ("USD hedged"); ``(True, None)`` bei Marker ohne Waehrung;
    ``(None, None)`` ohne Hinweis. Die Handelswaehrung zaehlt nie als
    Absicherungswaehrung.
    """
    text = f"{product_name or ''} {product_type or ''}".lower()
    # N-856-11: "No-Load" (und andere "no-<Wort>"-Komposita) ist keine
    # Negation -- zusammenziehen, bevor in Woerter zerlegt wird.
    text = _NO_COMPOUND_RE.sub("no", text)
    text = _NO_LOAD_SPACED_RE.sub("noload", text)  # N-856-12: "No Load" wie "No-Load"
    words = _NAME_WORD_RE.findall(text)
    if any(word in _HEDGE_NEGATED_COMPOUNDS for word in words):
        return False, None
    markers = [i for i, word in enumerate(words) if word in _HEDGE_MARKER_WORDS]
    if not markers:
        return None, None
    if _is_capital_protection(words):
        return None, None  # N-856-10/-12: Kapitalschutz, keine Waehrungsabsicherung
    for i in markers:
        if any(word in _HEDGE_NEGATION_WORDS for word in words[max(0, i - _HEDGE_NEGATION_WINDOW):i]):
            return False, None
    for i in markers:
        if i + 2 < len(words) and words[i + 1] in _HEDGE_TARGET_PREPOSITIONS:
            target = words[i + 2].upper()
            # N-856-11: "hedged in USD terms" nennt keine Zielwaehrung.
            if target in _HEDGE_CURRENCIES and (i + 3 >= len(words) or words[i + 3] != "terms"):
                return True, target
    for i in markers:
        for word in reversed(words[max(0, i - 2):i]):
            if word.upper() in _HEDGE_CURRENCIES:
                return True, word.upper()
    return True, None


def product_is_currency_hedged(product_name: str | None, product_type: str | None = None) -> bool:
    """True, wenn der Produktname eine (nicht negierte) Absicherung ausweist."""
    return hedge_from_product_name(product_name, product_type)[0] is True


def currency_exposure_with_source(
    currency_exposure_json: str | None,
    sub_asset_class: str | None,
    *,
    product_currency: str | None = None,
    product_name: str | None = None,
    product_type: str | None = None,
    is_hedged: bool | None = None,
    hedge_currency: str | None = None,
) -> tuple[dict[str, int], str]:
    """PO-06 / N-856-1: Waehrungs-Exposure eines Produkts samt Herkunft.

    Rangfolge (Dok. 86, Pruefrunde #856):
      1. gepflegtes ``currency_exposure_json``
      2. ``is_hedged is True`` (Stammdatenfeld, P1) mit Absicherungswaehrung
         aus den Stammdaten bzw. dem Namen
      3. ``is_hedged is False`` -> Proxy, ausdruecklich VOR dem Namensmarker
      4. nur bei ``is_hedged is None``: Namens-Heuristik (Negation -> Proxy,
         Marker mit Waehrung -> 100 % dieser Waehrung)
      5. Sub-Klassen-Proxy (auch fuer "abgesichert, Waehrung unbekannt":
         im Zweifel konservativ Fremdwaehrung)
      6. 100 % Produktwaehrung
    """
    if currency_exposure_json:
        explicit = _parse_or_proxy(currency_exposure_json, {}, None)
        if explicit:
            return explicit, CURRENCY_SOURCE_PRODUCT_DATA
    name_hedged, name_ccy = hedge_from_product_name(product_name, product_type)
    if is_hedged is True:
        ccy = str(hedge_currency or "").strip().upper() or name_ccy
        if ccy:
            return {ccy: 10000}, CURRENCY_SOURCE_HEDGE_FLAG
    elif is_hedged is None and name_hedged is True and name_ccy:
        return {name_ccy: 10000}, CURRENCY_SOURCE_HEDGE_NAME
    proxy = _parse_or_proxy(None, _CURRENCY_PROXIES_BY_SUB_CLASS, sub_asset_class)
    if proxy:
        return proxy, CURRENCY_SOURCE_SUB_CLASS_PROXY
    currency = str(product_currency or "").strip().upper()
    if currency:
        return {currency: 10000}, CURRENCY_SOURCE_PRODUCT_CURRENCY
    return {}, CURRENCY_SOURCE_UNKNOWN


#: H-306 AUD-DC-01: Gewicht ohne Exposure-Daten (z.B. Titel ausserhalb der
#: Empfehlung ohne Laender-/Sektorangabe). Eigener Schluessel, nie wegnormiert.
UNASSIGNED_EXPOSURE_KEY = "nicht zugeordnet"
#: H-310b A2: unter dieser Abdeckung (zugeordneter Anteil, bps) gibt es je
#: Dimension keine Ueber-/Untergewichtsaussage -- der nicht zugeordnete Teil
#: koennte jede Abweichung erklaeren oder aufheben.
EXPOSURE_STATEMENT_MIN_COVERAGE_BPS = EXPOSURE_STATEMENT_MIN_COVERAGE_PCT * 100


def coverage_too_low_note(dimension_label: str, assigned: int, total: int) -> str:
    """Kundentext, wenn die Abdeckung fuer eine Gewichtsaussage nicht reicht.

    C-H333-09: ``assigned``/``total`` sind ungerundete Betraege; die gedruckte
    Quote ist abgerundet und bleibt damit unter der Schwelle."""
    return exposure_coverage_too_low_text(dimension_label, assigned, total)


def coverage_block_note(dimension_label: str, assignment: Mapping[str, int]) -> str:
    """C-H343-01: Kundentext zur verfehlten Mindestabdeckung. Mit exakten
    Betraegen die abgerundete Quote (``coverage_too_low_note``); aus nur
    gerundeten Altdaten (``assignment_from_coverage_bps``) nie eine Quote,
    an der Schwelle «nicht sicher bestimmbar»."""
    if assignment.get("gerundet_bps") is not None:
        return exposure_coverage_legacy_text(dimension_label, int(assignment["gerundet_bps"]))
    return coverage_too_low_note(dimension_label, int(assignment["zugeordnet"]), int(assignment["gesamt"]))


def exposure_assignment(
    position_weights: Mapping[str, int],
    exposure_per_position: Mapping[str, dict[str, int]],
) -> dict[str, int]:
    """C-H333-09: zugeordnetes Gewicht und Gesamtgewicht, ungerundet.

    Dieselbe Regel wie ``aggregate_exposures``: eine Position ohne
    Exposure-Daten zaehlt ganz zu «nicht zugeordnet», jede andere ganz zum
    zugeordneten Teil. Grundlage aller Grenzaussagen zur Abdeckung (die bps
    in ``aggregate_exposures`` sind gerundet)."""
    total = 0
    assigned = 0
    for pos_id, weight in position_weights.items():
        w = max(0, int(weight or 0))
        if w <= 0:
            continue
        total += w
        exp = exposure_per_position.get(pos_id) or {}
        if sum(max(0, int(v or 0)) for v in exp.values()) > 0:
            assigned += w
    return {"zugeordnet": assigned, "gesamt": total}


def assignment_from_coverage_bps(coverage_bps: int) -> dict[str, int]:
    """Untergrenze einer nur gerundet vorliegenden Abdeckung (Altdaten):
    ``coverage_bps`` kann bis 0.5 bp ueber dem wahren Wert liegen.
    C-H343-01: ``gerundet_bps`` kennzeichnet die Herkunft (keine Betraege) --
    daraus wird nie eine tatsaechliche Quote behauptet (``coverage_block_note``)."""
    return {"zugeordnet": max(0, 2 * int(coverage_bps or 0) - 1), "gesamt": 20000,
            "gerundet_bps": int(coverage_bps or 0)}


def coverage_reaches_statement_minimum(assignment: Mapping[str, int]) -> bool:
    """C-H333-09: exakt ``zugeordnet / gesamt >= 80 %`` (ganze Zahlen, keine Rundung)."""
    total = int(assignment.get("gesamt") or 0)
    return total > 0 and int(assignment.get("zugeordnet") or 0) * 10000 >= EXPOSURE_STATEMENT_MIN_COVERAGE_BPS * total


def aggregate_exposures(
    position_weights_bps: Mapping[str, int],
    exposure_per_position: Mapping[str, dict[str, int]],
) -> dict[str, int]:
    """Aggregiert Position-Level-Exposures auf Portfolio-Level.

    position_weights_bps: {position_id: Gewicht} (bps oder Betrag; normiert
    wird auf die Summe ALLER uebergebenen Gewichte)
    exposure_per_position: {position_id: {country/sector/currency: sub_bps}}

    Returns: {country/sector/currency: portfolio_bps} (Σ ≈ 10000)

    H-306 AUD-DC-01: eine Position ohne Exposure-Daten zaehlt mit ihrem
    Gewicht unter ``UNASSIGNED_EXPOSURE_KEY``. Vorher fiel sie weg und der
    Rest wurde still auf 100 % hochgerechnet (Depot mit 41 % Fremdtiteln:
    USD 3.3 % statt 12.2 %). Die Abdeckung ist 10000 minus diesen Anteil
    (``exposure_coverage_bps``).
    """
    total_weight = sum(max(0, int(w or 0)) for w in position_weights_bps.values())
    if total_weight <= 0:
        return {}
    aggregated: dict[str, float] = {}
    for pos_id, weight in position_weights_bps.items():
        w = max(0, int(weight or 0))
        if w <= 0:
            continue
        exp = exposure_per_position.get(pos_id) or {}
        exp_total = sum(max(0, int(v or 0)) for v in exp.values())
        if exp_total <= 0:
            aggregated[UNASSIGNED_EXPOSURE_KEY] = aggregated.get(UNASSIGNED_EXPOSURE_KEY, 0.0) + w / total_weight
            continue
        # Normiert wird nur innerhalb der Position (gepflegte Aufteilung mit
        # Rundungsrest), nie ueber das Portfolio.
        for key, sub_bps in exp.items():
            contribution = (w / total_weight) * (max(0, int(sub_bps or 0)) / exp_total)
            aggregated[key] = aggregated.get(key, 0.0) + contribution
    return {k: int(round(v * 10000)) for k, v in aggregated.items() if int(round(v * 10000)) > 0}


def exposure_coverage_bps(exposure_bps: Mapping[str, int]) -> int:
    """H-306 AUD-DC-01: zugeordneter Anteil eines aggregierten Exposures (bps)."""
    if not exposure_bps:
        return 0
    return max(0, 10000 - max(0, int(exposure_bps.get(UNASSIGNED_EXPOSURE_KEY, 0) or 0)))


def assigned_exposure(exposure_bps: Mapping[str, int]) -> dict[str, int]:
    """Exposure ohne den Anteil «nicht zugeordnet» (z.B. fuer den HHI)."""
    return {k: v for k, v in (exposure_bps or {}).items() if k != UNASSIGNED_EXPOSURE_KEY}


def herfindahl_hirschman_index(weights_bps: Mapping[str, int]) -> int:
    """HHI-Konzentrationsindex in bps. 10000 = perfekt konzentriert (1 Position),
    < 1500 = wenig konzentriert (US-Antitrust-Grenze).

    Standardformel: HHI = Σ (w_i in %)^2  → 0..10000.
    Bei bps-Input: konvertiert intern.
    """
    total = sum(max(0, int(w or 0)) for w in weights_bps.values())
    if total <= 0:
        return 0
    hhi = 0.0
    for w in weights_bps.values():
        share_pct = max(0, int(w or 0)) / total * 100.0
        hhi += share_pct * share_pct
    return int(round(hhi))
