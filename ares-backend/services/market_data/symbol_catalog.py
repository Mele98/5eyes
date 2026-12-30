"""Sub-Asset-Catalog (Phase 1 von SMI-1988 + Sub-Anlageklassen-Sprint).

Mappt 19 Berater-relevante Sub-Anlageklassen auf konkrete Index-/ETF-Symbole
pro Provider. Pro Sub-Asset eine Cascade-Order: Provider mit fruehestem
Daten-Start gewinnt fuer historische Jahre, taegliche Aktualisierungen
laufen dann ueber den schnellsten Provider.

Convention:
- Top-Level-Anlageklassen bleiben unveraendert (Aktien, Obligationen,
  Immobilien, Alternative, Liquiditaet). Das aktuelle Schema (NULL =
  Top-Level-Aggregat) bleibt funktional.
- Sub-Asset-Schluessel sind <TopLevel>_<Region>_<Detail> auf Deutsch
  (z.B. "Aktien_CH_Large"). Konsistent mit bestehenden Top-Level-Keys.
- Provider-Names matchen `MarketDataProvider.name` aus services/market_data.

Bloomberg-Marker: BloombergProvider ist heute KEIN aktiver Provider (siehe
Phase 5 fuer Discovery-Pattern). Symbole sind dokumentiert damit ein
externes Paket den Catalog direkt nutzen kann.

Daten-Vorbehalt: pre_tr_dividend_yield_bps ist die historische Dividenden-
Schaetzung fuer Perioden mit nur Price-Index (z.B. SMI 1988-1998). Wird in
Phase 2 (Backfill) zur Total-Return-Approximation addiert. Quelle der
Schaetzungen ist im docstring jedes Sub-Assets verlinkt.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional


# Codex H-297 / C297-05: Quotierungen von Zinssatzreihen (Prozent p.a.).
YIELD_QUOTE_MONEY_MARKET_ACT360 = "MONEY_MARKET_ACT360"
YIELD_QUOTE_DISCOUNT_ACT360 = "DISCOUNT_ACT360"
YIELD_QUOTES: frozenset[str] = frozenset({YIELD_QUOTE_MONEY_MARKET_ACT360, YIELD_QUOTE_DISCOUNT_ACT360})


@dataclass(frozen=True)
class ProviderSymbol:
    """Konkrete Ticker-Konvention eines Sub-Assets pro Provider.

    `data_starts` ist das Jahr ab dem dieser Provider Daten fuer dieses
    Symbol liefert. None heisst unbekannt / Placeholder (z.B. Bloomberg
    bevor BloombergProvider implementiert ist).

    `is_total_return` = True wenn das Symbol Total-Return (inkl.
    Dividenden) liefert. False = nur Price-Index, dann braucht der
    Backfill-Service den pre_tr_dividend_yield_bps aus der SubAssetClass.

    `is_yield` (H-292 BT-18) = True, wenn die Reihe ein ZINSSATZ in Prozent
    p.a. ist (z. B. T-Bill-Rendite), kein Kurs. Das Verhaeltnis zweier
    Zinssaetze ist keine Rendite (2.2 % -> 3.9 % ergab +77 %); der Backfill
    rechnet solche Reihen ueber die Zinsabgrenzung in einen Periodenertrag um.

    `yield_quote` (Codex H-297 / C297-05) = Quotierung einer Zinssatzreihe:
    ``YIELD_QUOTE_MONEY_MARKET_ACT360`` (einfacher Geldmarktsatz, ACT/360:
    Ertrag ueber t Jahre = r*t) oder ``YIELD_QUOTE_DISCOUNT_ACT360``
    (Diskontsatz, ACT/360: Preis 1-d*t, Ertrag bis Faelligkeit
    1/(1-d*t)-1). ``None`` = Quotierung nicht belegt -> der Backfill rechnet
    NICHT (typisiert ``YIELD_QUOTE_UNDOCUMENTED``).
    """
    provider: str  # "yfinance" | "stooq" | "alphavantage" | "twelvedata" | "bloomberg"
    symbol: str
    data_starts: Optional[int] = None
    is_total_return: bool = True
    is_yield: bool = False
    yield_quote: Optional[str] = None
    # D1-12: Handelsplatz (MIC) des Kalenders, nach dem die Reihe ihre
    # Handelstage fuehrt. Der Jahres-Backfill rechnet ein Jahr nur mit Kursen
    # genau am letzten Handelstag von Vorjahr und Jahr dieses Platzes
    # (services.trading_calendar). ``None`` = Kalender nicht hinterlegt (z. B.
    # Indexanbieter mit eigenem Kalender, Futures, Devisen/Edelmetall-Spot,
    # Krypto, Zinssaetze) -> kein Jahreswert, typisiert gemeldet.
    # US-Boersen (NYSE, NYSE Arca, Nasdaq) haben dieselben Schliesstage und
    # fuehren den Kalender XNYS; S&P- und Russell-Indizes werden an diesen
    # Tagen berechnet, SIX-Indizes (SMI, SPI Extra, SBI, SXI) an SIX-Tagen.
    trading_venue: Optional[str] = None
    # H-341 P1-2 / H-345 N9: Notierungswaehrung (Pflicht, ISO-3; ohne Angabe
    # passt die Reihe nie) und Absicherung (``None`` = ungesichert,
    # ``HEDGE_UNPROVEN`` = nicht belegt). Eine abweichende oder unbelegte
    # Reihe wird nie als Ersatz gerechnet.
    currency: Optional[str] = None
    hedged_to: Optional[str] = None
    # H-349 P2-1: Art des Instruments (Pflicht, ``INSTRUMENT_KINDS``). Sie
    # bestimmt Kundenbezeichnung und Kostenbasis der Reihe (ETF = Kurse nach
    # Fondskosten, Index = Indexwert ohne Produktkosten); nie aus «hat einen
    # Proxy-Namen» abgeleitet. Ohne gueltige Angabe ist die Zeile ein Fehler.
    instrument_kind: Optional[str] = None
    # D1-8 (H-328 P1-1): Zinssatzreihe, deren Ertrag ueber KALENDERTAGE vom
    # 31.12. des Vorjahres bis zum 31.12. des Jahres aufgezinst wird (Satz des
    # letzten Fixings an oder vor jedem Kalendertag, ACT/360) -- dieselbe
    # Definition wie die Liquiditaet im Stresskatalog. Braucht keinen
    # Handelskalender (``trading_venue`` bleibt ``None``).
    calendar_day_accrual: bool = False

    def __post_init__(self) -> None:
        if self.instrument_kind not in INSTRUMENT_KINDS:
            raise ValueError(
                f"Katalogzeile {self.provider}:{self.symbol} ohne gueltige Instrumentart "
                f"({self.instrument_kind!r}; erlaubt: {sorted(INSTRUMENT_KINDS)})")


# H-349 P2-1: Instrumentarten der Katalogzeilen. ETF und Index sind die
# Kursreihen; Terminkontrakt, Kassakurs und Zinssatz sind weder Fonds noch
# Index und werden als solche benannt (nie still einer der beiden).
KIND_ETF = "ETF"
KIND_INDEX = "INDEX"
KIND_FUTURE = "FUTURE"
KIND_SPOT = "SPOT"
KIND_RATE = "RATE"
INSTRUMENT_KINDS: frozenset[str] = frozenset({KIND_ETF, KIND_INDEX, KIND_FUTURE, KIND_SPOT, KIND_RATE})

# D1-8 (H-328 P1-1): Anbieter ausserhalb des Marktdaten-Aggregators.
# ``snb``: SNB-Datenportal (Wuerfel ``zirepo``, SARON), Symbol
# ``<Wuerfel>/<Dimensionsauswahl>``. ``reference``: amtliche Jahreswerte aus
# dem versionierten Referenzpaket ``config/reference_returns_sbi_aaa_bbb_tr.json``
# (Lader ``load_reference_package`` unten), kein Netzabruf.
PROVIDER_SNB = "snb"
PROVIDER_REFERENCE = "reference"


@dataclass(frozen=True)
class SubAssetClass:
    """Berater-relevante Sub-Anlageklasse mit Provider-Cascade."""
    key: str
    display_name: str
    top_level: str
    currency: str  # ISO-3, native Notierungswaehrung des Index
    index_start_year: int  # ab wann der zugrundeliegende Index existiert
    tr_start_year: int  # ab wann Total-Return-Index existiert (>= index_start_year)
    pre_tr_dividend_yield_bps: int  # Annahme fuer Perioden index_start..tr_start-1
    provider_symbols: tuple[ProviderSymbol, ...]
    notes: str = ""
    # H-341 P1-2: Absicherungswaehrung der Anlageklasse (``None`` = ungesichert).
    hedged_to: Optional[str] = None

    def cascade(self) -> tuple[ProviderSymbol, ...]:
        """Provider-Order fuer Backfill: fruehester Daten-Start zuerst."""
        return tuple(sorted(
            self.provider_symbols,
            key=lambda s: (s.data_starts or 9999, s.provider),
        ))


RETURN_SERIES_CURRENCY_MISMATCH = "RETURN_SERIES_CURRENCY_MISMATCH"


# H-345 N9: Absicherung einer Reihe nicht belegt -> passt nie.
HEDGE_UNPROVEN = "unbelegt"


def _series_terms(ps: Optional[ProviderSymbol], sub: SubAssetClass) -> tuple[Optional[str], Optional[str]]:
    """(Waehrung, Absicherung). H-345 N9: eine Katalogzeile erbt nichts von der
    Klasse -- ohne eigene Waehrungsangabe ist sie nicht belegt."""
    if ps is None:
        return sub.currency, sub.hedged_to
    return ps.currency, ps.hedged_to


def series_matches_sub_asset(ps: ProviderSymbol, sub: SubAssetClass) -> bool:
    """H-341 P1-2 / H-345 N9: Reihe belegt in Waehrung und Absicherung der
    Sub-Anlageklasse? Ohne Waehrungsangabe oder mit unbelegter Absicherung nie."""
    currency, hedged = _series_terms(ps, sub)
    if not currency or hedged == HEDGE_UNPROVEN:
        return False
    return (currency, hedged) == _series_terms(None, sub)


def series_currency_label(ps: Optional[ProviderSymbol], sub: SubAssetClass) -> str:
    """«USD», «CHF gehedgt», «USD, Absicherung nicht belegt» -- fuer Meldungen."""
    currency, hedged = _series_terms(ps, sub)
    if not currency:
        return "eine nicht angegebene Währung"
    if hedged == HEDGE_UNPROVEN:
        return f"{currency}, Absicherung nicht belegt"
    if hedged:
        return f"{currency} (gegen {hedged} abgesichert)" if hedged != currency else f"{currency} gehedgt"
    return currency


# Top-Level-Set MUSS mit _VALID_ASSET_CLASSES in routers/system.py +
# DEFAULT_SYMBOL_MAP in annual_returns_backfill.py konsistent sein.
TOP_LEVEL_ASSET_CLASSES: frozenset[str] = frozenset({
    "Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet",
})


SUB_ASSET_CATALOG: Mapping[str, SubAssetClass] = {
    # ============================================================
    # AKTIEN (7 Sub-Assets)
    # ============================================================
    "Aktien_CH_Large": SubAssetClass(
        key="Aktien_CH_Large",
        display_name="Aktien CH Large Cap",
        top_level="Aktien",
        currency="CHF",
        index_start_year=1988,  # SMI-Einfuehrung
        tr_start_year=1999,  # SMIC (SMI Total Return) ab 1999
        pre_tr_dividend_yield_bps=250,  # 2.5% p.a. CH-Dividendenrendite historisch
        provider_symbols=(
            ProviderSymbol("yfinance", "^SSMI", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1990, is_total_return=False, trading_venue="XSWX"),
            ProviderSymbol("stooq", "^smi", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1988, is_total_return=False, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "SMI Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1988, is_total_return=False, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "SMIC Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1999, is_total_return=True, trading_venue="XSWX"),
        ),
        notes="SMI Price-Index ab 1988. SMIC (Total Return) erst ab 1999. "
              "Fuer 1988-1998 wird pre_tr_dividend_yield_bps addiert.",
    ),
    # D1-8 (H-328 P1-1): Schweizer Aktien gesamt (SPI, Gesamtrendite). Die
    # Yahoo-Reihe ^SSHI ist der Indexwert selbst: ihre Jahresendstaende
    # 2018-2024 stimmen mit den amtlichen Jahreskennzahlen des Indexanbieters
    # auf die publizierte Stelle ueberein (tests/test_h328_d1_8_chf_proxys.py,
    # Beleg-Fixture). Kurse ab 5.3.2013, erstes Renditejahr 2014.
    # Fonds-Reihen auf denselben Index (CHSPI.SW, CSSMI.SW) fuehren beim
    # Anbieter doppelt erfasste Ausschuettungen (bereinigter Kurs 1.6-3.3
    # Pp. p.a. zu hoch) und sind nicht im Katalog.
    "Aktien_CH": SubAssetClass(
        key="Aktien_CH",
        display_name="Aktien CH (Gesamtmarkt)",
        top_level="Aktien",
        currency="CHF",
        index_start_year=1987,
        tr_start_year=1987,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "^SSHI", instrument_kind=KIND_INDEX, currency="CHF", data_starts=2013,
                           is_total_return=True, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "SPI Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1987,
                           is_total_return=True, trading_venue="XSWX"),
        ),
        notes="SPI (Performance-Index = Gesamtrendite) ab 1987; frei ab 2013.",
    ),
    "Aktien_CH_SmallMid": SubAssetClass(
        key="Aktien_CH_SmallMid",
        display_name="Aktien CH Small/Mid Cap",
        top_level="Aktien",
        currency="CHF",
        index_start_year=2004,  # SPI Extra Launch
        tr_start_year=2004,
        pre_tr_dividend_yield_bps=200,
        provider_symbols=(
            # D1-9 (H-328 P1-3): ^SPIEX liefert beim Anbieter keine Kurse mehr
            # (Abruf 28.12.2026: keine Daten, Vertragstest); entfernt.
            ProviderSymbol("bloomberg", "SPIEX Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=2004, is_total_return=True, trading_venue="XSWX"),
        ),
    ),
    "Aktien_EU_Large": SubAssetClass(
        key="Aktien_EU_Large",
        display_name="Aktien EU Large Cap",
        top_level="Aktien",
        currency="EUR",
        index_start_year=1991,  # Stoxx 600 Backfill seit 1986 verfuegbar bei Bloomberg
        tr_start_year=1991,
        pre_tr_dividend_yield_bps=300,
        provider_symbols=(
            ProviderSymbol("yfinance", "^STOXX", instrument_kind=KIND_INDEX, currency="EUR", data_starts=2004, is_total_return=False),
            ProviderSymbol("stooq", "^stoxx", instrument_kind=KIND_INDEX, currency="EUR", data_starts=1991, is_total_return=False),
            ProviderSymbol("bloomberg", "SXXP Index", instrument_kind=KIND_INDEX, currency="EUR", data_starts=1986, is_total_return=False),
            ProviderSymbol("bloomberg", "SXXR Index", instrument_kind=KIND_INDEX, currency="EUR", data_starts=1991, is_total_return=True),
        ),
    ),
    "Aktien_US_Large": SubAssetClass(
        key="Aktien_US_Large",
        display_name="Aktien US Large Cap",
        top_level="Aktien",
        currency="USD",
        index_start_year=1950,
        tr_start_year=1988,  # SPXT (S&P 500 TR) tracked ab 1988
        pre_tr_dividend_yield_bps=200,
        provider_symbols=(
            ProviderSymbol("yfinance", "^GSPC", instrument_kind=KIND_INDEX, currency="USD", data_starts=1950, is_total_return=False, trading_venue="XNYS"),
            ProviderSymbol("yfinance", "^SP500TR", instrument_kind=KIND_INDEX, currency="USD", data_starts=1988, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("stooq", "^spx", instrument_kind=KIND_INDEX, currency="USD", data_starts=1950, is_total_return=False, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "SPX Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1950, is_total_return=False, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "SPXT Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1988, is_total_return=True, trading_venue="XNYS"),
        ),
    ),
    "Aktien_US_Small": SubAssetClass(
        key="Aktien_US_Small",
        display_name="Aktien US Small Cap",
        top_level="Aktien",
        currency="USD",
        index_start_year=1987,  # Russell 2000 Launch
        tr_start_year=1987,
        pre_tr_dividend_yield_bps=150,
        provider_symbols=(
            ProviderSymbol("yfinance", "^RUT", instrument_kind=KIND_INDEX, currency="USD", data_starts=1987, is_total_return=False, trading_venue="XNYS"),
            ProviderSymbol("yfinance", "IWM", instrument_kind=KIND_ETF, currency="USD", data_starts=2000, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "RTY Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1987, is_total_return=False, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "RU20INTR Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1987, is_total_return=True, trading_venue="XNYS"),
        ),
    ),
    "Aktien_EM": SubAssetClass(
        key="Aktien_EM",
        display_name="Aktien Emerging Markets",
        top_level="Aktien",
        currency="USD",
        index_start_year=1988,  # MSCI EM Index Launch
        tr_start_year=1988,  # MSCI Standard Indizes als NTR/GTR verfuegbar
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "EEM", instrument_kind=KIND_ETF, currency="USD", data_starts=2003, is_total_return=True, trading_venue="XNYS"),
            # H-345 N9: MXEF ist der MSCI-EM-KURSindex (Gesamtrendite: NDUEEGF).
            ProviderSymbol("bloomberg", "MXEF Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1988, is_total_return=False),
        ),
        notes="ETF (EEM) erst ab 2003. MSCI-EM-Index existiert seit 1988, "
              "aber yfinance hat keine direkten Index-Daten — Bloomberg "
              "noetig fuer Vor-2003-Daten.",
    ),
    "Aktien_Welt": SubAssetClass(
        key="Aktien_Welt",
        display_name="Aktien Welt (Developed Markets)",
        top_level="Aktien",
        currency="USD",
        index_start_year=1969,  # MSCI World Launch
        tr_start_year=1969,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "URTH", instrument_kind=KIND_ETF, currency="USD", data_starts=2012, is_total_return=True, trading_venue="XNYS"),
            # H-345 N9: MXWO ist der MSCI-World-KURSindex (Gesamtrendite: NDDUWI).
            ProviderSymbol("bloomberg", "MXWO Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1969, is_total_return=False),
        ),
        notes="iShares MSCI World (URTH) erst ab 2012. MSCI-World-Index "
              "existiert seit 1969 (Bloomberg).",
    ),

    # ============================================================
    # OBLIGATIONEN (4 Sub-Assets)
    # ============================================================
    "Obligationen_CH_IG": SubAssetClass(
        key="Obligationen_CH_IG",
        display_name="Obligationen CH Investment Grade",
        top_level="Obligationen",
        currency="CHF",
        index_start_year=2007,
        tr_start_year=2007,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            # D1-9 (H-328 P1-3): CSBGC.SW ist beim Anbieter nicht mehr gelistet
            # (Abruf 28.12.2026: «Quote not found»), entfernt. Freie Ersatz-
            # kandidaten verworfen (Beleg im PR): ETF auf Teilindizes
            # (Staatsanleihen 0-3/3-7/7-15 J., Unternehmensanleihen) bilden
            # nicht den Gesamtmarkt ab und fuehren ab 2020 doppelt erfasste
            # Ausschuettungen; der ESG-ETF wechselte den Index; der Indexfonds
            # hat Kurse erst ab 2022; die Indexreihe selbst liefert der Anbieter
            # nur fuer die letzten 5 Tage.
            # Frei belegt sind die amtlichen Jahreskennzahlen des
            # Indexanbieters (Jahresrendite der Gesamtrendite-Reihe, auf 0.1 %
            # gerundet) fuer 2014-2025 (d1chf2, H-354 P1-A): versioniertes
            # Referenzpaket config/reference_returns_sbi_aaa_bbb_tr.json,
            # kein Netzabruf.
            ProviderSymbol(PROVIDER_REFERENCE, "SBR14T", instrument_kind=KIND_INDEX, currency="CHF",
                           data_starts=2014, is_total_return=True, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "SBR14T Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=2007, is_total_return=True, trading_venue="XSWX"),
        ),
        notes="SBI AAA-BBB Total Return Index. Pre-2007 Daten waeren nur "
              "ueber synthetische Yield-zu-Return-Konversion verfuegbar.",
    ),
    "Obligationen_Welt_IG_HedgedCHF": SubAssetClass(
        key="Obligationen_Welt_IG_HedgedCHF",
        display_name="Obligationen Welt Investment Grade (CHF gehedgt)",
        top_level="Obligationen",
        currency="CHF",
        index_start_year=2009,
        tr_start_year=2009,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            # H-341 P1-2: AGGG.L (iShares Core Global Aggregate Bond, London)
            # notiert in USD, Kurse erst ab 2017 (erstes Renditejahr 2018) --
            # keine CHF-gehedgte Reihe, daher nie fuer diese Klasse gerechnet.
            # D1-9 (H-328 P1-3): die aufgezeichnete Anbieterantwort (28.12.2026)
            # nennt die Anteilsklasse «... ETF USD (Dist)» -- ungesichert in
            # USD (eine gesicherte Klasse traegt «Hedged» im Namen). Die Reihe
            # passt damit belegt nicht zu «in CHF abgesichert» und wird nie
            # gerechnet. Eine freie, CHF-abgesicherte Gesamtrendite-Reihe gibt
            # es nicht: ohne Bloomberg bleibt die Klasse gesperrt (keine
            # Gleichsetzung abgesichert = ungesichert).
            ProviderSymbol("yfinance", "AGGG.L", instrument_kind=KIND_ETF, data_starts=2017, is_total_return=True, trading_venue="XLON",
                           currency="USD", hedged_to=None),
            # Bloomberg-Index in CHF gehedgt; eigener Indexkalender nicht
            # belegt -> ohne Handelskalender kein Jahreswert (gesperrt).
            ProviderSymbol("bloomberg", "LEGATRCH Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=2009,
                           is_total_return=True, hedged_to="CHF"),
        ),
        notes="Bloomberg Global Aggregate CHF Hedged. Vorher Welt IG USD "
              "+ FX-Hedge synthetisch.",
        hedged_to="CHF",
    ),
    "Obligationen_Welt_HY": SubAssetClass(
        key="Obligationen_Welt_HY",
        display_name="Obligationen Welt High Yield",
        top_level="Obligationen",
        currency="USD",
        index_start_year=1995,
        tr_start_year=1995,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "HYG", instrument_kind=KIND_ETF, currency="USD", data_starts=2007, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "LF98TRUU Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1995, is_total_return=True),
        ),
    ),
    "Obligationen_EM": SubAssetClass(
        key="Obligationen_EM",
        display_name="Obligationen Emerging Markets (USD)",
        top_level="Obligationen",
        currency="USD",
        index_start_year=1993,
        tr_start_year=1993,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "EMB", instrument_kind=KIND_ETF, currency="USD", data_starts=2007, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "JPEIDIVR Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1993, is_total_return=True),
        ),
        notes="JPMorgan EMBI Diversified. Vor-2007 Bloomberg.",
    ),

    # ============================================================
    # IMMOBILIEN (2 Sub-Assets)
    # ============================================================
    "Immobilien_CH": SubAssetClass(
        key="Immobilien_CH",
        display_name="Immobilien Schweiz (Fonds + AG)",
        top_level="Immobilien",
        currency="CHF",
        index_start_year=1995,
        tr_start_year=1995,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            # d1chf2 (H-354 P2-E): Gesamtrendite-ETF in CHF (Ausschuettungs-
            # klasse, bereinigter Kurs). Aufgezeichnete Anbieterantwort
            # (29.12.2026): Kurse ab 3.11.2009, aber der 7:1-Split vom 1.9.2021
            # ist vor 2010 nicht nachgefuehrt (2010 «-85 %»), 2010-2012 fehlen
            # die Ausschuettungen ganz, 2013 und 2014 sind sie unvollstaendig
            # (0.039 bzw. 0.157 gegen 0.21-0.23 ab 2015). Belegt ist die Reihe
            # erst ab dem Renditejahr 2015: genau eine Ausschuettung je Jahr,
            # keine doppelt erfasste, und die Jahresrenditen 2019 (+20.65 %)
            # und 2022 (-15.42 %) stimmen nach Fondskosten mit einer
            # unabhaengigen Indexquelle (in EUR, mit den Jahresend-Kursen in
            # CHF umgerechnet: +20.85 % bzw. -15.37 %) ueberein (Beleg im Test
            # tests/test_d1chf2_reference_package.py, Fixture
            # d1chf2_srecha_2026-12-29.json). Davor: keine Jahresrendite.
            # data_starts = erstes Jahresende mit verwendbarem Kurs (2014); die
            # Rendite 2015 enthaelt nur die Ausschuettung 2015 (Bereinigung
            # beider Stichtage um spaetere Ausschuettungen gleich).
            ProviderSymbol("yfinance", "SRECHA.SW", instrument_kind=KIND_ETF, currency="CHF", data_starts=2014, is_total_return=True, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "REAL Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1995, is_total_return=True, trading_venue="XSWX"),
        ),
        notes="SXI Real Estate Funds TR. ETF (SRECHA) belegt ab Renditejahr 2015 — "
              "Bloomberg REAL Index seit 1995.",
    ),
    "Immobilien_Welt": SubAssetClass(
        key="Immobilien_Welt",
        display_name="Immobilien Welt (Listed REITs)",
        top_level="Immobilien",
        currency="USD",
        index_start_year=1990,
        tr_start_year=1990,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "VNQ", instrument_kind=KIND_ETF, currency="USD", data_starts=2004, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("yfinance", "IFGL", instrument_kind=KIND_ETF, currency="USD", data_starts=2007, is_total_return=True, trading_venue="XNYS"),
            ProviderSymbol("bloomberg", "FNERTR Index", instrument_kind=KIND_INDEX, currency="USD", data_starts=1990, is_total_return=True),
        ),
    ),

    # ============================================================
    # ALTERNATIVE (3 Sub-Assets)
    # ============================================================
    "Alternative_Gold": SubAssetClass(
        key="Alternative_Gold",
        display_name="Gold",
        top_level="Alternative",
        currency="USD",
        index_start_year=1968,  # LBMA Gold Fix
        tr_start_year=1968,  # Spot ist per Definition Total Return
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "GLD", instrument_kind=KIND_ETF, currency="USD", data_starts=2004, is_total_return=True, trading_venue="XNYS"),
            # H-328 P2-8 (Pruefer A1177): GC=F ist ein Future (Rollrendite und
            # Sicherheitenverzinsung nicht im Kurs), keine Gesamtrendite und
            # nicht auf der Positivliste -> Kursrendite, Backtest sperrt ehrlich.
            ProviderSymbol("yfinance", "GC=F", instrument_kind=KIND_FUTURE, currency="USD", data_starts=2000, is_total_return=False),
            # H-345 (Methodenwahl Gold): stooq «xauusd» und Bloomberg «XAU
            # Curncy» sind OTC-Kassakurse ohne belegte Schlusszeit (werktags
            # rund um die Uhr gehandelt) -- kein belegbarer Jahresendkurs, daher
            # nicht in der Folge. Mit freien Quellen gilt GLD, ausgewiesen als
            # «Gold (ETF, nach Fondskosten)». LBMA Gold Price PM mit eigenem
            # IBA-Kalender ist das Folgepaket D1-12c (Lizenz historischer
            # LBMA-Preise vorher klaeren).
        ),
    ),
    "Alternative_Krypto": SubAssetClass(
        key="Alternative_Krypto",
        display_name="Krypto (Bitcoin Proxy)",
        top_level="Alternative",
        currency="USD",
        index_start_year=2010,  # Erster Bitcoin-Preis 2010
        tr_start_year=2010,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "BTC-USD", instrument_kind=KIND_SPOT, currency="USD", data_starts=2014, is_total_return=True),
            ProviderSymbol("bloomberg", "XBT Curncy", instrument_kind=KIND_SPOT, currency="USD", data_starts=2014, is_total_return=True),
        ),
        notes="BTC-USD erst ab 2014 zuverlaessig. Pre-2014 Daten waeren "
              "rein historische Marker.",
    ),
    "Alternative_PrivateEquity": SubAssetClass(
        key="Alternative_PrivateEquity",
        display_name="Private Equity (Listed)",
        top_level="Alternative",
        currency="USD",
        index_start_year=1998,  # LPX 50 Launch
        tr_start_year=1998,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "PSP", instrument_kind=KIND_ETF, currency="USD", data_starts=2006, is_total_return=True, trading_venue="XNYS"),
            # H-341 P1-2: LPX 50 TR wird in EUR berechnet -> keine USD-Reihe.
            # H-345 N8: mit Bloomberg rechnet PE darum mit PSP (Jahresrenditen
            # ab 2007, wie ohne Bloomberg); 1999-2006 gibt es keine USD-Reihe.
            ProviderSymbol("bloomberg", "LPX50TR Index", instrument_kind=KIND_INDEX, currency="EUR", data_starts=1998, is_total_return=True),
        ),
        notes="Listed Private Equity als Proxy fuer echte PE. ETF (PSP) "
              "ab 2006, LPX-Index seit 1998 (Bloomberg).",
    ),

    # ============================================================
    # LIQUIDITAET (2 Sub-Assets)
    # ============================================================
    "Liquiditaet_CHF": SubAssetClass(
        key="Liquiditaet_CHF",
        display_name="Liquiditaet CHF (SARON / Money Market)",
        top_level="Liquiditaet",
        currency="CHF",
        index_start_year=1999,  # SAR-LIBOR Vorgaenger
        tr_start_year=1999,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            # d1chf2 (H-354 P1-B, Koordinator-Entscheid): EINE Reihe, SARON
            # ueber Nacht (Schlusssatz) aus dem SNB-Datenportal -- auch fuer
            # Firmen mit Bloomberg. Kalendertage aufgezinst, dieselbe Definition
            # und Funktion (sub_asset_backfill.money_market_period_return) wie
            # die Liquiditaet im Stresskatalog. Quotierung (C297-05):
            # Geldmarktsatz in Prozent p.a., ACT/360. Fixings ab 21.6.1999,
            # erstes volles Jahr 2000.
            # Entfernt: «SF0001M Index» (CHF-LIBOR 1 Monat, Ende 2021
            # eingestellt) -- eine andere Reihe; vor 2017 verkettet waere das ein
            # Methodenwechsel innerhalb der Reihe (LIBOR -> SARON). «SSARON
            # Index» ist zwar derselbe Satz, hat aber keinen belegten
            # Handelskalender und keine belegte Kalendertag-Aufzinsung; als
            # erste Zeile sperrte er jeden CHF-Backtest mit Liquiditaet
            # (RETURN_TRADING_CALENDAR_MISSING). Er faellt deshalb aus der
            # Bezugsreihenfolge, bis beides belegt ist.
            ProviderSymbol(PROVIDER_SNB, "zirepo/D0(H0)", instrument_kind=KIND_RATE, currency="CHF", data_starts=1999,
                           is_total_return=True, is_yield=True, yield_quote=YIELD_QUOTE_MONEY_MARKET_ACT360,
                           calendar_day_accrual=True),
        ),
        notes="SARON ueber Nacht (SNB-Datenportal) ab 1999, fuer alle Firmen; "
              "keine Verkettung mit CHF-LIBOR.",
    ),
    "Liquiditaet_USD": SubAssetClass(
        key="Liquiditaet_USD",
        display_name="Liquiditaet USD (T-Bill 1-3M)",
        top_level="Liquiditaet",
        currency="USD",
        index_start_year=1954,
        tr_start_year=1954,
        pre_tr_dividend_yield_bps=0,
        provider_symbols=(
            ProviderSymbol("yfinance", "BIL", instrument_kind=KIND_ETF, currency="USD", data_starts=2007, is_total_return=True, trading_venue="XNYS"),
            # Quotierung (C297-05): ^IRX ist der Diskontsatz der 13-Wochen-
            # T-Bill (Bankdiskont, ACT/360; vgl. FRED DTB3). Fuer USGG3M ist die
            # Quotierung hier nicht belegt -> kein Rechenfall, bis sie belegt ist.
            ProviderSymbol("yfinance", "^IRX", instrument_kind=KIND_RATE, currency="USD", data_starts=1960, is_total_return=False,
                           is_yield=True, yield_quote=YIELD_QUOTE_DISCOUNT_ACT360),
            ProviderSymbol("bloomberg", "USGG3M Index", instrument_kind=KIND_RATE, currency="USD", data_starts=1954, is_total_return=False,
                           is_yield=True, yield_quote=None),
        ),
    ),
}


# ---------- D1-8 / d1chf2 (H-354 P2-G): versioniertes Referenzpaket ----------
#
# Jahresrendite (Prozent, wie publiziert: eine Nachkommastelle) und
# Jahresendstand (eine Nachkommastelle) der Gesamtrendite-Reihe der
# Schweizer Anleihen (Investment Grade, Gesamtmarkt) aus den amtlichen
# Jahreskennzahlen des Indexanbieters. Die Werte stehen NICHT im Code, sondern
# im versionierten Referenzpaket ``config/reference_returns_sbi_aaa_bbb_tr.json``
# (je Jahr Wert, Stand, Fundstelle mit Dokumenttitel und Veroeffentlichungs-
# datum, Wortlaut, Abrufdatum; Paketversion). Jede Aenderung der Datei braucht
# eine Review (Hash-Pin im Test tests/test_d1chf2_reference_package.py). Die
# Links zu den Fundstellen stehen im Runbook
# (docs/HANDELSKALENDER_JAHRESPFLEGE.md, Abschnitt Referenzwerte).
# Massgebend ist die publizierte Jahresrendite (+-5 bp); der Stand ist mit
# 0.1 Punkten groeber (~7 bp) und dient nur der Konsistenzpruefung. Jahre ohne
# publizierte Zahl fehlen -> der Backfill schreibt nichts (typisiert), der
# CHF-Backtest sperrt diese Jahre ehrlich. Ist das Paket nicht ladbar oder
# unvollstaendig, ist die Tabelle leer (fail-closed, Grund in
# ``REFERENCE_PACKAGE_ERROR``).
REFERENCE_SOURCE_KIND = "amtliche Jahreskennzahl"
REFERENCE_RETURN_DECIMALS = 1
REFERENCE_PACKAGE_FILE = "reference_returns_sbi_aaa_bbb_tr.json"
REFERENCE_PACKAGE_SCHEMA_VERSION = 1
# d1chf3 (H-354 B-9): Hash-Pin der Paketdatei (Bytes), zur Laufzeit beim Laden
# geprueft -- ein abweichender Inhalt liefert keine Werte (fail-closed).
REFERENCE_PACKAGE_SHA256 = "13f34fc4343c6d438d162da5c5d9b2b725271aeae4e252eaa81f699ce9c6903a"
_REFERENCE_YEAR_FIELDS = ("return_pct", "level", "wording", "retrieved")
_REFERENCE_SOURCE_FIELDS = ("title", "published", "locator")


class ReferencePackageInvalid(ValueError):
    """Referenzpaket fehlt, ist kein gueltiges JSON oder eine Zeile ohne Beleg."""


def _reference_package_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / REFERENCE_PACKAGE_FILE


def _decimal_text_ok(text: Any, decimals: int) -> bool:
    if not isinstance(text, str):
        return False
    body = text[1:] if text.startswith("-") else text
    whole, sep, frac = body.partition(".")
    return whole.isdigit() and sep == "." and len(frac) == decimals and frac.isdigit()


def load_reference_package(path: Optional[Path] = None, *, expected_sha256: Optional[str] = None) -> dict:
    """Liest und prueft das Referenzpaket. Jede Jahreszeile braucht Rendite
    und Stand (Dezimaltext, eine Nachkommastelle), Wortlaut, Abrufdatum und
    eine Fundstelle (Dokumenttitel, Veroeffentlichungsdatum, Stelle) -- sonst
    ``ReferencePackageInvalid`` (nie eine Zeile ohne Beleg). Ohne ``path``
    gilt der Hash-Pin ``REFERENCE_PACKAGE_SHA256``."""
    target = path if path is not None else _reference_package_path()
    pin = REFERENCE_PACKAGE_SHA256 if path is None else expected_sha256
    try:
        raw = Path(target).read_bytes()
        if pin is not None and hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != pin:
            raise ReferencePackageInvalid("Referenzpaket weicht vom Hash-Pin ab")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        if isinstance(exc, ReferencePackageInvalid):
            raise
        raise ReferencePackageInvalid(f"Referenzpaket nicht ladbar: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != REFERENCE_PACKAGE_SCHEMA_VERSION:
        raise ReferencePackageInvalid("Referenzpaket: Schema-Version fehlt oder unbekannt")
    version, series, years = data.get("version"), data.get("series"), data.get("years")
    if not isinstance(version, str) or not version.strip():
        raise ReferencePackageInvalid("Referenzpaket ohne Version")
    if not isinstance(series, dict) or not series.get("provider") or not series.get("symbol"):
        raise ReferencePackageInvalid("Referenzpaket ohne Reihe (Anbieter, Symbol)")
    if not isinstance(years, dict) or not years:
        raise ReferencePackageInvalid("Referenzpaket ohne Jahreswerte")
    for year, row in years.items():
        if not (isinstance(year, str) and year.isdigit() and len(year) == 4 and isinstance(row, dict)):
            raise ReferencePackageInvalid(f"Referenzpaket: Jahr {year!r} ungueltig")
        missing = [f for f in _REFERENCE_YEAR_FIELDS if not str(row.get(f) or "").strip()]
        source = row.get("source") if isinstance(row.get("source"), dict) else {}
        missing += [f"source.{f}" for f in _REFERENCE_SOURCE_FIELDS if not str(source.get(f) or "").strip()]
        if missing:
            raise ReferencePackageInvalid(f"Referenzpaket {year}: ohne {', '.join(missing)}")
        if not (_decimal_text_ok(row["return_pct"], REFERENCE_RETURN_DECIMALS)
                and _decimal_text_ok(row["level"], 1)):
            raise ReferencePackageInvalid(f"Referenzpaket {year}: Rendite oder Stand kein Dezimaltext")
    return data


def _reference_tables(path: Optional[Path] = None) -> tuple[dict, Optional[str], Optional[str]]:
    try:
        data = load_reference_package(path)
    except ReferencePackageInvalid as exc:
        return {}, None, str(exc)
    key = (str(data["series"]["provider"]), str(data["series"]["symbol"]))
    table = {int(y): (row["return_pct"], row["level"]) for y, row in sorted(data["years"].items())}
    return {key: table}, str(data["version"]), None


REFERENCE_ANNUAL_RETURNS: Mapping[tuple[str, str], Mapping[int, tuple[str, str]]]
REFERENCE_PACKAGE_VERSION: Optional[str]
REFERENCE_PACKAGE_ERROR: Optional[str]
REFERENCE_ANNUAL_RETURNS, REFERENCE_PACKAGE_VERSION, REFERENCE_PACKAGE_ERROR = _reference_tables()


def reference_annual_return_bps(ps: ProviderSymbol, year: int) -> Optional[int]:
    """Publizierte Jahresrendite in bp (exakt: «7.4» -> 740), ``None`` ohne
    publizierte Zahl. Ganzzahlig aus dem Dezimaltext, nie ueber Gleitkomma."""
    row = REFERENCE_ANNUAL_RETURNS.get((ps.provider, ps.symbol), {}).get(int(year))
    if row is None:
        return None
    whole, _sep, frac = row[0].lstrip("-").partition(".")
    frac = (frac + "0" * REFERENCE_RETURN_DECIMALS)[:REFERENCE_RETURN_DECIMALS]
    bps = int(whole) * 100 + int(frac) * 10
    return -bps if row[0].startswith("-") else bps


# ---------- Helper-API ----------

def yield_series_symbols() -> frozenset[tuple[str, str]]:
    """(provider, symbol) aller Zinssatzreihen im Katalog (H-292 BT-18)."""
    return frozenset(
        (ps.provider, ps.symbol)
        for sub in SUB_ASSET_CATALOG.values()
        for ps in sub.provider_symbols
        if ps.is_yield
    )


def get_sub_asset(key: str) -> SubAssetClass:
    """Hebt SubAssetClass nach Schluessel heraus. KeyError wenn unbekannt."""
    try:
        return SUB_ASSET_CATALOG[key]
    except KeyError as exc:
        raise KeyError(
            f"Unbekannter Sub-Asset-Schluessel: {key!r}. "
            f"Bekannt: {sorted(SUB_ASSET_CATALOG.keys())}"
        ) from exc


def sub_assets_for_top_level(top_level: str) -> tuple[SubAssetClass, ...]:
    """Alle Sub-Assets eines Top-Level (in deterministischer Reihenfolge)."""
    return tuple(sorted(
        (sa for sa in SUB_ASSET_CATALOG.values() if sa.top_level == top_level),
        key=lambda sa: sa.key,
    ))


def all_sub_asset_keys() -> tuple[str, ...]:
    """Alle Sub-Asset-Schluessel in deterministischer Reihenfolge."""
    return tuple(sorted(SUB_ASSET_CATALOG.keys()))


def provider_cascade(key: str) -> tuple[ProviderSymbol, ...]:
    """Cascade-Order eines Sub-Assets (fruehester Daten-Start zuerst)."""
    return get_sub_asset(key).cascade()


def total_return_symbols(key: str) -> tuple[ProviderSymbol, ...]:
    """Nur die Total-Return-Symbole in Cascade-Order."""
    return tuple(s for s in provider_cascade(key) if s.is_total_return)


def price_only_symbols(key: str) -> tuple[ProviderSymbol, ...]:
    """Nur die Price-Index-Symbole (brauchen pre_tr_dividend_yield_bps)."""
    return tuple(s for s in provider_cascade(key) if not s.is_total_return)
