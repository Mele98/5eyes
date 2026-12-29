"""Sub-Asset-Catalog (Phase 1 von SMI-1988 + Sub-Anlageklassen-Sprint).

Mappt 18 Berater-relevante Sub-Anlageklassen auf konkrete Index-/ETF-Symbole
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

from dataclasses import dataclass, field
from typing import Mapping, Optional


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
    "Aktien_CH_SmallMid": SubAssetClass(
        key="Aktien_CH_SmallMid",
        display_name="Aktien CH Small/Mid Cap",
        top_level="Aktien",
        currency="CHF",
        index_start_year=2004,  # SPI Extra Launch
        tr_start_year=2004,
        pre_tr_dividend_yield_bps=200,
        provider_symbols=(
            ProviderSymbol("yfinance", "^SPIEX", instrument_kind=KIND_INDEX, currency="CHF", data_starts=2004, is_total_return=True, trading_venue="XSWX"),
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
            ProviderSymbol("yfinance", "^STOXX", instrument_kind=KIND_INDEX, currency="EUR", data_starts=2000, is_total_return=False),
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
            ProviderSymbol("yfinance", "CSBGC.SW", instrument_kind=KIND_ETF, currency="CHF", data_starts=2007, is_total_return=True, trading_venue="XSWX"),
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
            # H-345 N9: welche Anteilsklasse (USD ungesichert oder USD
            # gesichert) Yahoo unter AGGG.L fuehrt, ist nicht belegt -> die
            # Absicherung gilt als unbelegt, die Reihe passt nie.
            ProviderSymbol("yfinance", "AGGG.L", instrument_kind=KIND_ETF, data_starts=2017, is_total_return=True, trading_venue="XLON",
                           currency="USD", hedged_to=HEDGE_UNPROVEN),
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
            ProviderSymbol("yfinance", "SRECHA.SW", instrument_kind=KIND_ETF, currency="CHF", data_starts=2010, is_total_return=True, trading_venue="XSWX"),
            ProviderSymbol("bloomberg", "REAL Index", instrument_kind=KIND_INDEX, currency="CHF", data_starts=1995, is_total_return=True, trading_venue="XSWX"),
        ),
        notes="SXI Real Estate Funds TR. ETF (SRECHA) erst ab 2010 — "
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
            # Quotierung (C297-05): SARON und CHF-LIBOR sind Geldmarktsaetze
            # in Prozent p.a., Zinsberechnung ACT/360.
            ProviderSymbol("bloomberg", "SSARON Index", instrument_kind=KIND_RATE, currency="CHF", data_starts=2017, is_total_return=True,
                           is_yield=True, yield_quote=YIELD_QUOTE_MONEY_MARKET_ACT360),
            ProviderSymbol("bloomberg", "SF0001M Index", instrument_kind=KIND_RATE, currency="CHF", data_starts=1989, is_total_return=True,
                           is_yield=True, yield_quote=YIELD_QUOTE_MONEY_MARKET_ACT360),
        ),
        notes="SARON ab 2017. Vor-2017 SAR-LIBOR (Bloomberg SF0001M). "
              "yfinance hat keine direkte CHF-Money-Market-Serie.",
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
