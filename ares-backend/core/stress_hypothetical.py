"""H-314 W4-1: Katalog der hypothetischen Faktorschocks H1-H6 (reines Blatt).

Nur Daten (Standardbibliothek), versioniert; gehasht wird in
``services.depot_check.hypothetical_stress_catalog_hash``. Gerechnet wird im
Abschnitt «H-314 W4-1» von ``services/depot_check.py`` (eine Rechenstelle);
App, PDF und API lesen das Ergebnis.

Alle Werte sind ein **Vorschlag an die IC** und nicht freigegeben
(``ic_released = False``): jedes Kundendokument druckt deshalb den Fusstext
``core.customer_terms.IC_UNRELEASED_FOOTER``. H7 (kombiniertes Szenario) ist
bewusst nicht enthalten -- es folgt erst nach der IC-Freigabe (H-314 §12).

Herleitung der Grössenordnungen (Belege, keine Rechenwerte):

* H1-H3, 15 %: EZB-Referenzkurs EUR/CHF 14.1.2015 1.2010, 15.1.2015 1.0280
  (-14.4 %), 16.1.2015 1.0128 (-15.7 % zum 14.1.); USD/CHF als EZB-Kreuzkurs
  1.0200 -> 0.8780 -> 0.8740 (-14.3 %). Quelle: EZB Statistical Data
  Warehouse, Reihen ``EXR.D.CHF.EUR.SP00.A`` und ``EXR.D.USD.EUR.SP00.A``
  (https://data-api.ecb.europa.eu/service/data/EXR/D.CHF+USD.EUR.SP00.A),
  abgerufen am 26.12.2026. Die Tageskurse des Ares-Kursspeichers
  (``asset_class_fx_history``) belegen dasselbe Ereignis im Szenario E2.
* H4, +200 bp parallel: Grössenordnung des Anstiegs 2022; Kassazinssatz
  10-jähriger Bundesobligationen Dezember 2021 -0.127 %, Dezember 2022 1.565 %
  (+1.69 Prozentpunkte; SNB-Datenportal, Würfel ``rendoblim``, D0 = 10J,
  abgerufen am 26.12.2026). Isoliert und ohne Konvexität -- für
  Festsatzanleihen konservativ.
* H5, -30 %: zwischen dem Covid-Rückgang (Hoch-Tief rund -34 %) und dem
  Jahresverlust 2008 (rund -42 %) des Ares-Szenariokatalogs.
* H6, Spread je Rating: Grössenordnung der Ausweitung im März 2020 --
  **noch nicht mit einer amtlichen Quelle belegt** (die öffentlichen
  Spread-Reihen sind für 2020 nicht mehr frei abrufbar). Offener Punkt für die
  IC-Freigabe; bis dahin Vorlagewert mit Fusstext. Ohne Rating gilt die
  strenge Annahme wie B/NR.
"""
from __future__ import annotations

HYPOTHETICAL_STRESS_VERSION = "2026-12.w4-1.v1"

#: Szenarien in Ausgabereihenfolge. ``currency_scope``: nur für Mandate mit
#: dieser Referenzwährung (H1-H3); ``None`` = währungsneutral (H4-H6).
HYPOTHETICAL_SCENARIOS = (
    {"id": "H1", "kind": "fx_all", "shock_bps": 1500, "currency_scope": "CHF"},
    {"id": "H2", "kind": "fx_single", "currency": "EUR", "shock_bps": 1500, "currency_scope": "CHF"},
    {"id": "H3", "kind": "fx_single", "currency": "USD", "shock_bps": 1500, "currency_scope": "CHF"},
    {"id": "H4", "kind": "rates", "shift_bps": 200, "currency_scope": None},
    {"id": "H5", "kind": "equity", "shock_bps": 3000, "currency_scope": None},
    {"id": "H6", "kind": "spread", "currency_scope": None},
)

#: H6: Ausweitung des Kreditspreads je Ratingklasse (bp). «nicht_erfasst»
#: (kein Rating erfasst) = strenge Annahme wie B/NR.
SPREAD_WIDENING_BPS = {
    "AAA": 25, "AA": 50, "A": 100, "BBB": 200, "BB": 450, "B": 650, "CCC": 1000,
    "NR": 650, "nicht_erfasst": 650,
}

#: Titelstress (H5, E1/E2): Sektor-Beta relativ zum Weltaktienindex, x100.
SECTOR_BETA_X100 = {
    "Information Technology": 120, "Consumer Discretionary": 120, "Financials": 110,
    "Industrials": 110, "Materials": 110, "Energy": 110, "Communication Services": 100,
    "Real Estate": 100, "Health Care": 85, "Consumer Staples": 75, "Utilities": 75,
}

HYPOTHETICAL_STRESS_CATALOG = {
    "version": HYPOTHETICAL_STRESS_VERSION,
    "ic_released": False,
    "scenarios": [dict(s) for s in HYPOTHETICAL_SCENARIOS],
    "spread_widening_bps": dict(SPREAD_WIDENING_BPS),
    "sector_beta_x100": dict(SECTOR_BETA_X100),
    # Sektoranteil ohne Katalog-Beta (nicht zugeordnet, unbekannter Sektor):
    # strenge Annahme = höchstes Katalog-Beta.
    "sector_beta_unassigned_x100": 120,
    # Einzeltitel: Boden 1.00 und idiosynkratischer Zuschlag 0.20.
    "single_stock_floor_x100": 100,
    "single_stock_surcharge_x100": 20,
    # Breit diversifizierter Fonds/ETF.
    "fund_beta_x100": 100,
    # Aktienposition ohne Produktdaten (Fremdtitel, Vermögensposition): ob Fonds
    # oder Einzeltitel ist unbekannt -> strenge Annahme wie ein Einzeltitel
    # ohne Sektordaten (max(1.00, 1.20) + 0.20 = 1.40).
    "no_product_data_beta": "single_stock_unassigned",
    # Proxy-Duration je Sub-Klasse (Jahre x100, Geldmarkt 0.25) -- Vorschlag an die IC. Solange
    # ``duration_proxy_released`` False ist, gilt eine Obligation ohne Duration
    # als fehlend (H-314 §0: ein Proxy ohne Freigabe gilt als fehlend).
    "duration_proxy_released": False,
    "duration_proxy_years_x100": {
        "Obligationen CHF IG": 800, "Obligationen Global Hedged": 700,
        "Obligationen High Yield": 450, "Obligationen Emerging": 700, "Geldmarktfonds": 25,
    },
}
