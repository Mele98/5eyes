"""Sprint U-P19 (2026-05-22): Daily-Price-Backfill je Asset-Klasse.

Füllt `asset_class_price_history` mit täglichen EOD-Kursen aus dem
Marktdaten-Aggregator (yfinance / stooq als Fallback). Datenquelle für den
Daily-Strategie-Backtest (U-P17 → U-P19). Der Backtest liest danach NUR aus
der DB — kein Live-Netz auf dem Request-Pfad (offline-fähig).

Methodik:
- Pro Asset-Klasse ein Proxy-Symbol (siehe DEFAULT_SYMBOL_MAP aus dem
  Annual-Backfill — dieselben USD-Total-Return-ETFs).
- Aggregator liefert das History-Fenster [from_year-01-01, to_year-12-31].
- Pro Handelstag wird adjusted_close (Total Return) bevorzugt, sonst close;
  gespeichert als close_rappen = market_units(price, 2) (OR-1: Dezimaltext, exakt
  half-up, nie float), dazu der Rohkurs.
- H-328 P0-1a: jede Zeile traegt Anbieter, Ticker, Basis (TR mit
  adjusted_close, sonst PR), Stand der Bereinigung und Abrufzeit.

Nahtstellen (H-328 P0-1b, siehe ``plan_series_write``): eine Reihe wird nur
verlaengert, wenn der neue Abruf die gespeicherten Tage bestaetigt; sonst mit
overwrite=True als Ganzes atomar ersetzt (Abruf deckt das Fenster ab) bzw.
typisiert abgelehnt. Unveraenderte Zeilen behalten ihren Zeitstempel.

Read-only auf Marktdaten, write-only auf asset_class_price_history.
"""
from __future__ import annotations

import logging
from datetime import date as Date
from datetime import datetime, timedelta
from typing import Mapping
from uuid import uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.customer_terms import STRESS_FX_SNB_MONTHLY_LABEL
from core.evidence import SCHEME_V1_ASCII, evidence_hash
from core.reason_codes import ReasonCode
from core.stress_catalog import stress_event_dates
from core.stress_chf_events import chf_event_dates
from core.snb_fx_reference import (
    SNB_DEVKUM_AS_OF,
    SNB_DEVKUM_M1,
    SNB_DEVKUM_SHA256,
    SNB_DEVKUM_URL,
    SNB_FX_FIXING,
    SNB_FX_SOURCE,
)
from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory, MarketObservationEvidence
from services.market_data.aggregator import MarketDataAggregator
from services.market_data.aggregator import (  # noqa: F401 - A1209-01: Identitaetsweg (Re-Export)
    FX_DECIMALS,
    PRICE_DECIMALS,
    SYMBOL_ALIAS_VERSION,
    SYMBOL_ALIASES,
    SYMBOL_MISMATCH_REASON,
    SYMBOL_SOURCE_PROVIDER_RESPONSE,
    SYMBOL_SOURCE_REQUEST_ECHO,
    SymbolIdentityRefused,
    bar_symbol_source,
    confirm_identity,
    identity_error,
    identity_refusal,
    market_units,
    symbol_identity,
)
from services.market_data.annual_returns_backfill import (  # noqa: F401 - RETURN_BASIS_* Re-Export
    DEFAULT_SYMBOL_MAP,
    RETURN_BASIS_PR,
    RETURN_BASIS_TR,
    catalog_series_terms,
    is_trading_day,
    series_source_symbol,
    source_symbol_conflict,
    symbol_trading_venue,
    zurich_day,  # H-398 Zuercher Tag (Tagesabruf)
)
from services.market_data.exceptions import MarketDataError

# Basis-Währung des Backtests (Ares-Standard). Assets in dieser Währung brauchen
# keine FX-Konvertierung.
BASE_CURRENCY = "CHF"

# Explizite Notierungswaehrung je Asset-Klasse-Proxy. Die gespeicherte currency
# steuert im Backtest die FX-Ueberlagerung (backtest_strategy._fx_at), darf also
# NICHT aus dem Symbol-Suffix geraten werden: stooq_currency() liefert fuer nicht-US-
# Symbole (z.B. '.SW'/'^SSMI' = SIX/CHF, '^STOXX' = EUR) faelschlich USD. Die
# DEFAULT_SYMBOL_MAP-Proxies sind bewusst durchweg USD-Total-Return-ETFs; wird ein
# Proxy je durch ein nicht-USD-Symbol ersetzt, MUSS hier die korrekte Waehrung
# gesetzt werden. Unbekannte Asset-Klassen fallen auf die Provider-Angabe zurueck.
DEFAULT_CURRENCY_MAP: dict[str, str] = {
    "Aktien": "USD",
    "Obligationen": "USD",
    "Immobilien": "USD",
    "Alternative": "USD",
    "Liquiditaet": "USD",
}


def _resolve_currency(asset_class: str, bar_currency: str | None, symbol: str | None = None) -> str | None:
    """Belegte Waehrung bevorzugen, sonst die Provider-Angabe.

    Codex C-H351-05: die explizite Klassenwaehrung gilt nur fuer das
    Standard-Proxy der Klasse (ohne ``symbol``: Altaufruf, das Proxy), ein
    Katalogsymbol traegt seine eigene Katalogwaehrung; ein anderes Symbol
    erhaelt nie still die Klassenwaehrung (``SYN`` in CHF bleibt CHF)."""
    terms = series_terms(asset_class, symbol if symbol is not None else DEFAULT_SYMBOL_MAP.get(asset_class))
    if terms is not None and terms["currency"]:
        return terms["currency"]
    return (str(bar_currency or "").upper() or None)


#: w41b (C-H351-04): Beobachtungsstatus je Kurszeile (``observation``).
OBSERVATION_OBSERVED = "observed"
OBSERVATION_CARRIED = "carried"
OBSERVATION_VALUES = (OBSERVATION_OBSERVED, OBSERVATION_CARRIED)


def series_terms(asset_class: str, symbol: str | None, provider: str | None = None) -> dict | None:
    """Codex C-H351-05: belegte Waehrung, Renditebasis und Handelsplatz eines
    Symbols. Quelle: Sub-Asset-Katalog (Anbieter und Symbol, sonst Symbol mit
    eindeutigen Angaben), fuer das Standard-Proxy der Klasse zusaetzlich die
    explizite Klassenwaehrung. ``basis`` nur, wenn der Katalog sie belegt
    (``PR`` = Kursindex ohne Ausschuettungen). ``None`` = kein Beleg."""
    text = str(symbol or "").strip()
    if not text:
        return None
    found = catalog_series_terms(text, provider)
    currency, basis = found if found is not None else (None, None)
    if DEFAULT_SYMBOL_MAP.get(asset_class) == text:
        explicit = DEFAULT_CURRENCY_MAP.get(asset_class)
        if currency is not None and explicit is not None and currency != explicit:
            currency = None  # Katalog und Klassenangabe widersprechen sich: kein Beleg
        else:
            currency = currency or explicit
    elif found is None:
        return None
    if currency is None and basis is None:
        return None
    return {"currency": currency, "basis": basis, "venue": symbol_trading_venue(text)}


#: w41b3 (A1190-05): ohne Interbanken-Fixing (Neujahr, Weihnachten) -- ein
#: Anbieterbalken an diesen Tagen ist fortgeschrieben, nie beobachtet.
FX_NO_FIXING_DAYS = ((1, 1), (12, 25))


def is_fx_fixing_day(day) -> bool:
    """Handelskalender der Wechselkurse (EINE Quelle fuer ``bar_observation`` und
    den Katalogwaechter A1199-03): Werktag ohne Neujahr/Weihnachten."""
    return day.weekday() < 5 and (day.month, day.day) not in FX_NO_FIXING_DAYS


def bar_observation(bar, venue: str | None = None, *, fx: bool = False) -> str | None:
    """w41b (C-H351-04): Status eines Anbieterbalkens an seinem Datum.

    ``observed`` heisst genau: ein Balken des Anbieters an einem Tag, an dem
    gehandelt wurde, und nicht als gefuellt erkennbar -- bei Kursen belegt
    der Kalender des Handelsplatzes den Handelstag, bei Wechselkursen ein
    Werktag mit Fixing und eine belegte Quelle des Balkens.
    ``carried`` (fortgeschrieben/gefuellt): Handelsplatz laut Kalender
    geschlossen, Umsatz 0, Wochenende (Kurse ohne Handelsplatz und
    Wechselkurse) bzw. Wechselkurs an Neujahr/Weihnachten. ``None`` (Herkunft
    unbekannt): kein Handelsplatz bekannt, der Kalender belegt den Tag nicht
    (etwa ausserhalb seiner Pflege) oder die Quelle des Wechselkurses fehlt.
    Ein gleicher Schlusskurs wie am Vortag ist fuer sich kein Beleg einer
    Fortschreibung (und kein Feiertag)."""
    day = bar.date
    weekend = day.weekday() >= 5
    if fx:
        if not is_fx_fixing_day(day):
            return OBSERVATION_CARRIED
        return OBSERVATION_OBSERVED if str(getattr(bar, "source", None) or "").strip() else None
    if getattr(bar, "volume", None) == 0:
        return OBSERVATION_CARRIED
    if not venue:  # A1190-05 (a): ohne Handelsplatz nie «observed»
        return OBSERVATION_CARRIED if weekend else None
    session = is_trading_day(venue, day)
    if session is False:
        return OBSERVATION_CARRIED
    return OBSERVATION_OBSERVED if session else None


def _fx_symbol_for(currency: str) -> str:
    """Yahoo-FX-Symbol für <currency>→CHF. USD ist auf Yahoo implizite Basis
    ('CHF=X' == USD/CHF); andere Währungen via '<CCY>CHF=X'."""
    ccy = str(currency or "").upper()
    if ccy == "USD":
        return "CHF=X"
    return f"{ccy}CHF=X"

logger = logging.getLogger(__name__)


#: C-H357-02/03: Regel, nach der ein Abruf eine gespeicherte Zeile als
#: beobachtet bestaetigt -- Symbol des Abrufs gleich dem angefragten und Wert
#: im Speichermass gleich. Ob das Symbol vom Anbieter stammt oder nur das Echo
#: der Anfrage ist, haelt ``symbol_source`` der Evidenz fest (A1209-02); nur
#: ``provider_response`` belegt das Instrument.
OBSERVATION_CONFIRM_RULE = "observation-confirm.v1:symbol-identity+exact-storage-unit"


def _bar_close_value(bar):
    """adjusted_close (Total Return) bevorzugt, sonst close (Anbieterwert)."""
    return bar.adjusted_close if getattr(bar, "adjusted_close", None) is not None else getattr(bar, "close", None)


def _bar_close_rappen(bar) -> int | None:
    """adjusted_close (Total Return) bevorzugt, sonst close → Rappen-Integer
    (OR-1: die eine Rappen-Regel ``market_units``, exakt half-up)."""
    return market_units(_bar_close_value(bar), PRICE_DECIMALS)


def _bar_raw_close_rappen(bar) -> int | None:
    """H-328 P0-1a: unbereinigter Schlusskurs (``close``) → Rappen-Integer."""
    return market_units(getattr(bar, "close", None), PRICE_DECIMALS)


def _bar_rate_x10000(bar) -> int | None:
    """FX-Balken → Kurs x10000 (OR-1: dieselbe Regel ``market_units``);
    Backfill UND Tagesjob."""
    return market_units(_bar_close_value(bar), FX_DECIMALS)


def bar_return_basis(bar) -> str:
    """H-328 P0-1a: ``TR``, wenn der Anbieter einen ausschuettungsbereinigten
    Schlusskurs liefert, sonst ``PR`` (Schlusskurs ohne Ausschuettungen)."""
    return RETURN_BASIS_TR if getattr(bar, "adjusted_close", None) is not None else RETURN_BASIS_PR


def _bind_row_key(kind: str, key: str, expected: str | None, source: str, price_date: str) -> str:
    """C-H398-02: bindet den Zeilenschluessel (Waehrung bzw. Anlageklasse) an
    sein autorisiertes Symbol. Die Systemquelle der Zeile (``daily:<Symbol>``,
    ``backfill:<Symbol>``) muss genau dieses Symbol nennen (``symbol_identity``),
    sonst ``SymbolIdentityRefused`` -- VOR jeder Aenderung, auch an einer
    vorhandenen Zeile. Liefert das erwartete Symbol fuer ``confirm_identity``
    (Rueckgabesymbol des Balkens)."""
    named = series_source_symbol(source)
    if not expected or not symbol_identity(expected, named):
        raise SymbolIdentityRefused({
            "cause": SymbolIdentityRefused.cause, "expected": expected, "returned": named,
            "symbol_source": None, "date": price_date, "binding": kind, "key": key,
        })
    return expected


def _upsert_price(
    db: Session,
    *,
    asset_class: str,
    price_date: str,
    close_rappen: int,
    currency: str | None,
    source: str,
    overwrite: bool,
    bar,
    provider: str | None = None,
    return_basis: str | None = None,
    adjustment_as_of: str | None = None,
    fetched_at: str | None = None,
    raw_close_rappen: int | None = None,
    observation: str | None = None,
    authorized_symbols: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Schreibt einen Daily-Price-Eintrag. Returns (was_written, action)
    mit action ∈ {'created', 'updated', 'unchanged', 'skipped_exists'}.

    H-328 P2-1: ein unveraenderter Wert (gleicher Kurs, gleiche Herkunft)
    wird nicht neu gestempelt (``updated_at`` bleibt), damit ein identisches
    Nachladen den Eingangs-Fingerabdruck nicht aendert.

    H-343 (C-H343-04) / A1209b-01: die Schreibseite prueft die Identitaet je
    Zeile (``confirm_identity``): der Anbieterbalken (``bar``) muss das Symbol
    tragen, das die Systemquelle vorgibt (``backfill:<Symbol>``,
    ``daily:<Symbol>``); sonst ``SymbolIdentityRefused``, nichts geschrieben.
    A1209c-01: Symbol und Herkunft kommen aus dem Balken der Provider-Schicht,
    nie aus Argumenten des Aufrufers.

    C-H398-02: die Anlageklasse ist an ihr autorisiertes Symbol gebunden
    (Serienkatalog ``DEFAULT_SYMBOL_MAP`` bzw. die Symboltabelle des laufenden
    Backfills, ``authorized_symbols``); Quelle UND Rueckgabesymbol werden
    dagegen geprueft."""
    catalog = DEFAULT_SYMBOL_MAP if authorized_symbols is None else authorized_symbols
    expected = _bind_row_key("asset_class", asset_class, catalog.get(asset_class), source, price_date)
    symbol, _symbol_source = confirm_identity(expected, bar, day=price_date)
    now = datetime.utcnow().isoformat()
    existing = (
        db.query(AssetClassPriceHistory)
        .filter_by(asset_class=asset_class, price_date=price_date, source=source)
        .filter(AssetClassPriceHistory.sub_asset_class.is_(None))
        .first()
    )
    values = {
        "close_rappen": close_rappen, "currency": currency, "provider": provider, "symbol": symbol,
        "return_basis": return_basis, "adjustment_as_of": adjustment_as_of,
        "raw_close_rappen": raw_close_rappen, "observation": observation,
    }
    if existing:
        if not overwrite:
            return (False, "skipped_exists")
        if all(getattr(existing, k) == v for k, v in values.items()):
            return (False, "unchanged")
        for k, v in values.items():
            setattr(existing, k, v)
        existing.fetched_at = fetched_at
        existing.updated_at = now
        return (True, "updated")
    db.add(AssetClassPriceHistory(
        id=str(uuid4()),
        asset_class=asset_class,
        price_date=price_date,
        source=source,
        fetched_at=fetched_at,
        created_at=now,
        updated_at=now,
        **values,
    ))
    return (True, "created")


def _fx_bars_by_date(bars, expected_symbol: str) -> tuple[dict, dict | None]:
    """{Datum: (Kurs x10000, Beobachtung, Anbieter, Symbol, Symbolherkunft, Balken)} eines FX-Abrufs.

    C-H357-02: jeder Balken muss das angefragte FX-Symbol belegen
    (``identity_refusal``), sonst ``symbol_mismatch``; zwei verschiedene
    Kurse am selben Tag: ``bar_duplicate``. Beides fuer den ganzen Abruf."""
    by_date: dict[str, tuple[int, str | None, str, str, str]] = {}
    refusal = identity_refusal(expected_symbol, bars)
    if refusal is not None:
        return {}, refusal
    for bar in bars or []:
        rate_x = _bar_rate_x10000(bar)
        if rate_x is None:
            continue
        day = bar.date.isoformat()
        entry = (rate_x, bar_observation(bar, fx=True), str(getattr(bar, "source", None) or "unknown"), bar.symbol,
                 bar_symbol_source(bar))
        if day in by_date and by_date[day][:5] != entry:
            return {}, {"cause": "bar_duplicate", "date": day}
        by_date[day] = (*entry, bar)  # A1209c-01: der Balken geht an die Schreibseite
    return by_date, None


def _upsert_fx(
    db: Session,
    *,
    currency: str,
    price_date: str,
    rate_to_chf_x10000: int,
    source: str,
    overwrite: bool,
    bar,
    provider: str | None,
    fetched_at: str,
    observation: str | None = None,
) -> bool:
    """Schreibt einen FX→CHF-Tageseintrag. Returns was_written.

    w41b: ``observation`` (Beobachtungsstatus) wird auch bei gleichem Kurs
    nachgetragen, wenn er fehlt oder abweicht (Altbestand ohne Status).

    A1209b-01 / A1209c-01: die Schreibseite prueft die Identitaet
    (``confirm_identity``): der Anbieterbalken ``bar`` muss das Symbol der
    Systemquelle tragen; sonst ``SymbolIdentityRefused``. Symbol und Herkunft
    kommen aus dem Balken der Provider-Schicht.

    A1209-04: ``bar``, ``provider`` und ``fetched_at``
    des Abrufs sind Pflicht -- aendert der Abruf eine bestehende Zeile
    (``overwrite``), steht die Nachmessung in ``market_observation_evidence``:
    gleicher Kurs und fehlender Status = ``confirmed``, sonst ``replaced``
    (bewusstes Ueberschreiben). Wechselkurszeilen haben keine eigenen
    Herkunftsspalten.

    C-H398-02: die Zielwaehrung ist an ihr Symbol gebunden (``_fx_symbol_for``);
    Quelle UND Rueckgabesymbol werden dagegen geprueft, vor jeder Aenderung."""
    ccy = str(currency or "")
    # leere/fremde Schluessel (z. B. "" -> "CHF=X" = USD) binden an kein Symbol
    fx_symbol = _fx_symbol_for(ccy) if len(ccy) == 3 and ccy.isascii() and ccy.isalpha() and ccy.isupper() \
        and ccy != "CHF" else None
    expected_symbol = _bind_row_key("currency", ccy, fx_symbol, source, price_date)
    symbol, symbol_source = confirm_identity(expected_symbol, bar, day=price_date)  # A1209c-01
    now = datetime.utcnow().isoformat()
    existing = (
        db.query(AssetClassFxHistory)
        .filter_by(currency=currency, price_date=price_date, source=source)
        .first()
    )
    if existing:
        same_rate = int(existing.rate_to_chf_x10000) == int(rate_to_chf_x10000)
        same_status = observation is None or getattr(existing, "observation", None) == observation
        if not overwrite or (same_rate and same_status):
            return False  # H-328 P2-1: gleicher Kurs -> kein neuer Zeitstempel
        old_status = getattr(existing, "observation", None)
        _record_evidence(
            db, series_kind="fx", series_key=currency, source=source, price_date=price_date,
            outcome="confirmed" if same_rate and old_status is None else "replaced",
            expected_symbol=str(expected_symbol), returned_symbol=symbol,
            symbol_source=symbol_source, provider=provider, return_basis=None,
            currency=currency, value_unit="rate_x10000", stored_value=int(existing.rate_to_chf_x10000),
            fetched_value=int(rate_to_chf_x10000), observation=observation, fetched_at=fetched_at)
        existing.rate_to_chf_x10000 = rate_to_chf_x10000
        if observation is not None:
            existing.observation = observation
        existing.updated_at = now
        return True
    db.add(AssetClassFxHistory(
        id=str(uuid4()),
        currency=currency,
        price_date=price_date,
        rate_to_chf_x10000=rate_to_chf_x10000,
        source=source,
        created_at=now,
        updated_at=now,
        observation=observation,
    ))
    return True


def _backfill_fx_series(
    db: Session,
    aggregator: MarketDataAggregator,
    *,
    currencies: set[str],
    fetch_start: Date,
    fetch_end: Date,
    overwrite: bool,
    errors: list[dict],
) -> dict:
    """Holt pro Nicht-CHF-Währung eine tägliche FX→CHF-Reihe. Graceful: ein
    Fehler je Währung wird gesammelt, bricht den Backfill nicht ab."""
    fx_coverage: dict[str, dict] = {}
    fx_rows_written = 0
    for ccy in sorted(c for c in currencies if c and c.upper() != BASE_CURRENCY):
        symbol = _fx_symbol_for(ccy)
        try:
            bars = aggregator.get_history(symbol, fetch_start, fetch_end)
        except Exception as exc:  # noqa: BLE001
            errors.append({"currency": ccy, "symbol": symbol,
                           "reason": f"FX-history-Fehler: {exc}"})
            continue
        if not bars:
            errors.append({"currency": ccy, "symbol": symbol,
                           "reason": "Provider lieferte keine FX-Bars."})
            continue
        by_date, refusal = _fx_bars_by_date(bars, symbol)
        if refusal is not None:  # C-H357-02: fremdes Instrument -> nichts geschrieben
            errors.append({"currency": ccy, **_refusal_error("FX", symbol, refusal)})
            continue
        dates: list[str] = []
        fetched_at = datetime.utcnow().isoformat()
        for day, (rate_x, observation, src, _sym, _sym_source, bar) in sorted(by_date.items()):
            if rate_x <= 0:
                continue
            if _upsert_fx(db, currency=ccy.upper(), price_date=day,
                          rate_to_chf_x10000=rate_x, source=f"backfill:{symbol}", overwrite=overwrite,
                          observation=observation, bar=bar, provider=src, fetched_at=fetched_at):
                fx_rows_written += 1
            dates.append(day)
        if dates:
            fx_coverage[ccy.upper()] = {"symbol": symbol, "first": min(dates),
                                        "last": max(dates), "points": len(dates)}
    return {"fx_coverage": fx_coverage, "fx_rows_written": fx_rows_written}


# ---------------------------------------------------------------------------
# H-328 P0-1b: Nahtstellen. Eine Tagesreihe (Klasse + Quelle) ist nur dann
# verkettbar, wenn alle Zeilen denselben Anbieter, dieselbe Basis und -- bei
# TR -- denselben Bereinigungsstand haben. Der Backfill laedt deshalb immer das
# ganze Fenster der gespeicherten Reihe mit und vergleicht die gemeinsamen Tage:
#   * gleich (je Tag hoechstens max(1 Rp., 1 bp des Kurses) Abweichung, Rundung
#     des Rappen-Speichers, UND in der Summe ueber alle gemeinsamen Tage
#     hoechstens max(1 Rp., 1 bp der Summe) -- eine rueckwirkende Umskalierung
#     verschiebt alle Tage gleichsinnig und faellt so auch bei einem Kurs von
#     5 USD auf, wo 1 Rp. je Tag 20 bp waere; Pruefer A1177 P2-2): verlaengern -- neue Tage erben den Bereinigungsstand,
#     bestehende Zeilen bleiben unveraendert (kein neuer Zeitstempel);
#   * verschieden (neue Ausschuettung skaliert die bereinigte Reihe rueckwirkend
#     um, anderer Anbieter, andere Basis, Altbestand ohne Herkunft): mit
#     «ueberschreiben» die ganze Reihe atomar ersetzen, sofern der neue Abruf
#     das gespeicherte Fenster abdeckt; «nur Luecken fuellen» lehnt ab.
#   * eine bereinigte Reihe (TR) wird nie durch Kurse ohne Ausschuettungen (PR)
#     ersetzt oder ergaenzt (Ersatzanbieter ohne Bereinigung).
# Abgelehnt wird typisiert (MARKET_DATA_DAILY_SERIES_REFUSED + cause), ohne
# eine Zeile zu schreiben.
# ---------------------------------------------------------------------------
SEAM_TOLERANCE_RAPPEN = 1
SEAM_TOLERANCE_BPS = 1
SERIES_COVERAGE_SLACK_DAYS = 7  # wie backtest_data.DAILY_MAX_GAP_DAYS (Feiertagsbloecke)
REFUSAL_CAUSES = ("provider_mixed", "adjustment_partial", "basis_downgrade",
                  "gap_fill_incompatible", "reload_incomplete", "symbol_mismatch",
                  "currency_unproven", "currency_mixed", "currency_switch", "bar_duplicate")
_REFUSAL_TEXTS = {
    "provider_mixed": "Der Abruf enthält Kurse mehrerer Anbieter; eine Reihe stammt aus genau einem Anbieter.",
    "adjustment_partial": "Der Abruf enthält bereinigte und unbereinigte Kurse gemischt.",
    "basis_downgrade": (
        "Die gespeicherte Reihe ist ausschüttungsbereinigt (Gesamtrendite); der Anbieter liefert nur "
        "Schlusskurse ohne Ausschüttungen. Eine Gesamtrenditereihe wird damit weder ergänzt noch ersetzt."
    ),
    "gap_fill_incompatible": (
        "«Nur Lücken füllen» würde Kurse verschiedener Basis, Anbieter oder Bereinigungsstände "
        "verketten. Die ganze Reihe mit «überschreiben» neu laden."
    ),
    "currency_unproven": (
        "Für das Symbol ist weder im Katalog noch beim Anbieter eine Notierungswährung belegt. "
        "Nichts geschrieben."
    ),
    "currency_mixed": (
        "Der Abruf enthält Kurse in mehreren Währungen; eine Reihe notiert in genau einer Währung. "
        "Nichts geschrieben."
    ),
    "currency_switch": (
        "Die gespeicherte Reihe notiert in einer anderen Währung als der neue Abruf. Ohne Beleg der "
        "neuen Währung im Katalog wird weder verlängert noch ersetzt. Nichts geschrieben. Ist der "
        "Wechsel gewollt: per Vier-Augen-Antrag «Gespeicherte Tagesreihe verwerfen» verwerfen und danach "
        "neu laden."
    ),
    "symbol_mismatch": SYMBOL_MISMATCH_REASON,
    "bar_duplicate": (
        "Der Abruf enthält für denselben Tag zwei verschiedene Kurse; die Reihe ist nicht eindeutig. "
        "Nichts geschrieben."
    ),
    "reload_incomplete": (
        "Der neue Abruf deckt das gespeicherte Fenster nicht ab; die Reihe kann nicht einheitlich "
        "ersetzt werden. Nichts geschrieben. Soll die Reihe bewusst gekürzt werden: per Vier-Augen-Antrag "
        "«Gespeicherte Tagesreihe verwerfen» verwerfen und danach neu laden."
    ),
}


def _existing_series(db: Session, asset_class: str, source: str) -> list:
    return (
        db.query(AssetClassPriceHistory)
        .filter(AssetClassPriceHistory.asset_class == asset_class,
                AssetClassPriceHistory.source == source,
                AssetClassPriceHistory.sub_asset_class.is_(None))
        .order_by(AssetClassPriceHistory.price_date)
        .all()
    )


def _fresh_series(asset_class: str, bars, *, expected_symbol: str | None,
                  ) -> tuple[dict, str | None, str | None, str | None, dict | None]:
    """{Datum: (Kurs, Rohkurs, Waehrung, Beobachtung, Symbol des Balkens, Symbolherkunft, Balken)},
    Anbieter, Basis, Waehrung, Ablehnung.

    Codex C-H351-05: Waehrung und Basis je Balken (Symbol, Datum, Quelle)
    gegen den Katalog abgeglichen (``series_terms``). Belegt der Katalog
    eine Waehrung, gilt sie (Anbieter raten fuer Nicht-US-Symbole oft USD);
    ohne Beleg gilt die Anbieterangabe, nie still die Klassenwaehrung. Fehlt
    beides oder wechselt die Waehrung innerhalb der Reihe: abgelehnt. Belegt
    der Katalog einen Kursindex (``PR``), wird der Rohkurs als PR gespeichert,
    auch wenn der Anbieter einen «bereinigten» Kurs liefert.

    C-H357-02 (h357a): mit ``expected_symbol`` (jeder Produktaufrufer) muss
    jeder Balken das angefragte Symbol tragen (``identity_refusal``);
    fehlend oder fremd: ``symbol_mismatch``. Zwei verschiedene Balken am
    selben Tag: ``bar_duplicate``. Beides vor jeder Aenderung, ``fresh`` leer.
    A1209-03: ``expected_symbol`` ist Pflicht; ``None`` nur ausdruecklich
    (Pruefung der Balken ohne Schreibweg, z. B. Katalogtests)."""
    fresh: dict[str, tuple[int, int | None, str | None, str]] = {}
    providers: set[str] = set()
    bases: set[str] = set()
    currencies: set[str] = set()
    currency: str | None = None
    if expected_symbol is not None:
        refusal = identity_refusal(expected_symbol, bars)
        if refusal is not None:
            return {}, None, None, None, refusal
    for bar in bars:
        provider = str(getattr(bar, "source", None) or "unknown")
        # gepruefte Identitaet: Katalogangaben des angefragten (kanonischen) Symbols
        terms = series_terms(asset_class, expected_symbol if expected_symbol is not None
                             else getattr(bar, "symbol", None), provider)
        price_only = terms is not None and terms["basis"] == RETURN_BASIS_PR
        close_rappen = _bar_raw_close_rappen(bar) if price_only else _bar_close_rappen(bar)
        if close_rappen is None or close_rappen <= 0:
            continue
        stated = str(getattr(bar, "currency", None) or "").upper() or None
        ccy = terms["currency"] if terms is not None and terms["currency"] else stated
        if ccy is None:
            return fresh, None, None, None, {"cause": "currency_unproven", "date": bar.date.isoformat(),
                                              "symbol": getattr(bar, "symbol", None)}
        currencies.add(ccy)
        currency = ccy
        providers.add(provider)
        bases.add(RETURN_BASIS_PR if price_only else bar_return_basis(bar))
        entry = (close_rappen, _bar_raw_close_rappen(bar), ccy, bar_observation(bar, terms["venue"] if terms else None),
                 getattr(bar, "symbol", None), bar_symbol_source(bar))
        day = bar.date.isoformat()
        if day in fresh and fresh[day][:6] != entry:
            return {}, None, None, None, {"cause": "bar_duplicate", "date": day}
        fresh[day] = (*entry, bar)  # A1209c-01: der Balken geht an die Schreibseite
    if len(currencies) > 1:
        return fresh, None, None, None, {"cause": "currency_mixed", "currencies": sorted(currencies)}
    if len(providers) > 1:
        return fresh, None, None, currency, {"cause": "provider_mixed", "providers": sorted(providers)}
    if len(bases) > 1:
        return fresh, None, None, currency, {"cause": "adjustment_partial"}
    return fresh, next(iter(providers), None), next(iter(bases), None), currency, None


def _seam_tolerance(stored_rappen: int) -> float:
    """max(1 Rp., 1 bp des gespeicherten Kurses bzw. der Summe)."""
    return max(SEAM_TOLERANCE_RAPPEN, abs(stored_rappen) * SEAM_TOLERANCE_BPS / 10_000)


def plan_series_write(existing, fresh: Mapping[str, tuple], *, provider: str | None, basis: str | None,
                      overwrite: bool, symbol: str | None = None,
                      source: str | None = None, currency_proven: bool = False) -> tuple[str | None, dict | None]:
    """H-328 P0-1b: ``("inserted" | "extended" | "replaced", None)`` oder
    ``(None, {"cause": ..., ...})``. ``existing`` = Zeilen der Reihe (Datum
    aufsteigend), ``fresh`` = {Datum: (Kurs, Rohkurs, Waehrung)} des Abrufs.

    H-343 (C-H343-04): mit ``symbol``/``source`` je Zeile abgeglichen. Gibt die
    Quelle ein anderes Symbol vor als der Abruf: ``symbol_mismatch``. Eine
    gespeicherte Zeile mit anderem oder fehlendem Symbol wird nie verlaengert
    (nur als Ganzes ersetzt, sonst abgelehnt).

    w41b3 (A1190-01): Waehrung je Zeile gegen den Abruf. Weicht sie ab, wird
    nie verlaengert; ersetzt (als Ganzes, mit «ueberschreiben») nur, wenn der
    Katalog die neue Waehrung belegt (``currency_proven``), sonst
    ``currency_switch``. Die Basis gilt wie bisher je Zeile (``same_kind``)."""
    if source is not None and symbol is not None and source_symbol_conflict(source, symbol):
        return None, {"cause": "symbol_mismatch", "source": source, "symbol": symbol}
    if not existing:
        return "inserted", None
    fresh_ccys = {str(v[2]).upper() for v in fresh.values() if len(v) > 2 and v[2]}
    stored_ccys = {str(getattr(r, "currency", None)).upper() for r in existing if getattr(r, "currency", None)}
    if fresh_ccys and stored_ccys and stored_ccys != fresh_ccys and (not currency_proven or not overwrite):
        return None, {"cause": "currency_switch", "stored": sorted(stored_ccys), "fetched": sorted(fresh_ccys)}
    currency_switch = bool(fresh_ccys) and bool(stored_ccys) and stored_ccys != fresh_ccys
    legacy = any(r.provider is None or r.return_basis is None for r in existing)
    kinds = {(r.provider, r.return_basis) for r in existing}
    epochs = {r.adjustment_as_of for r in existing}
    same_symbol = symbol is None or all(getattr(r, "symbol", None) == symbol for r in existing)
    same_kind = (not legacy and same_symbol and not currency_switch and kinds == {(provider, basis)}
                 and (basis != RETURN_BASIS_TR or len(epochs) == 1))
    overlap = [r for r in existing if r.price_date in fresh]
    deviations = [r for r in overlap
                  if abs(int(r.close_rappen) - int(fresh[r.price_date][0])) > _seam_tolerance(int(r.close_rappen))]
    drift = sum(int(fresh[r.price_date][0]) - int(r.close_rappen) for r in overlap)
    if overlap and not deviations and abs(drift) > _seam_tolerance(sum(int(r.close_rappen) for r in overlap)):
        # gleichsinnige Verschiebung aller Tage (Umskalierung) -> erster Tag als Beleg
        deviations = [next(r for r in overlap if int(fresh[r.price_date][0]) != int(r.close_rappen))]
    if same_kind and overlap and not deviations:
        return "extended", None
    detail = {"legacy_rows": sum(1 for r in existing if r.return_basis is None),
              "overlap_days": len(overlap), "deviating_days": len(deviations)}
    if not same_symbol:
        detail["symbol_rows"] = sum(1 for r in existing if getattr(r, "symbol", None) != symbol)
    if deviations:
        r = deviations[0]
        detail["first_deviation"] = {"date": r.price_date, "stored_rappen": int(r.close_rappen),
                                     "fetched_rappen": int(fresh[r.price_date][0])}
    stored_bases = {r.return_basis for r in existing if r.return_basis is not None}
    if basis == RETURN_BASIS_PR and RETURN_BASIS_TR in stored_bases:
        return None, {"cause": "basis_downgrade", **detail}
    if not overwrite:
        return None, {"cause": "gap_fill_incompatible", **detail}
    dates = sorted(fresh)
    slack = SERIES_COVERAGE_SLACK_DAYS
    if not dates or (
        (Date.fromisoformat(dates[0]) - Date.fromisoformat(existing[0].price_date)).days > slack
        or (Date.fromisoformat(existing[-1].price_date) - Date.fromisoformat(dates[-1])).days > slack
    ):
        return None, {"cause": "reload_incomplete", "stored_first": existing[0].price_date,
                      "stored_last": existing[-1].price_date,
                      "fetched_first": dates[0] if dates else None,
                      "fetched_last": dates[-1] if dates else None, **detail}
    return "replaced", None


def _refusal_error(asset_class: str, symbol: str, refusal: Mapping) -> dict:
    cause = str(refusal["cause"])
    return {"asset_class": asset_class, "symbol": symbol,
            "reason_code": ReasonCode.MARKET_DATA_DAILY_SERIES_REFUSED.value,
            "cause": cause, "reason": _REFUSAL_TEXTS[cause],
            "detail": {k: v for k, v in refusal.items() if k != "cause"}}


def _write_series(db: Session, plan: str, *, asset_class: str, source: str, symbol: str,
                  provider: str | None, basis: str | None, fresh: Mapping[str, tuple], existing,
                  fetched_at: str) -> tuple[int, int, str | None]:
    """Schreibt nach Plan; atomar je Reihe (SAVEPOINT). Returns
    (geschriebene Zeilen, unveraenderte Zeilen, Bereinigungsstand)."""
    if plan == "extended":
        epoch = existing[0].adjustment_as_of
    else:
        epoch = fetched_at if basis == RETURN_BASIS_TR else None
    known = {r.price_date for r in existing} if plan == "extended" else set()
    written = 0
    with db.begin_nested():
        if plan == "replaced":
            for row in existing:
                db.delete(row)
            db.flush()
        for price_date in sorted(fresh):
            if price_date in known:
                continue
            entry = fresh[price_date]
            close_rappen, raw_close_rappen, ccy, observation, _bar_symbol, _bar_source, bar = entry
            ok, _action = _upsert_price(
                db, asset_class=asset_class, price_date=price_date, close_rappen=close_rappen,
                currency=ccy, source=source, overwrite=True, provider=provider, bar=bar,
                return_basis=basis, adjustment_as_of=epoch, fetched_at=fetched_at,
                raw_close_rappen=raw_close_rappen, observation=observation,
                authorized_symbols={asset_class: symbol},  # C-H398-02: Symboltabelle des Laufs
            )
            written += int(ok)
        if plan == "extended":
            # w41b: bestaetigte Tage ohne Status (Stand vor w41b) erhalten den
            # Status des bestaetigenden Abrufs; Kurse bleiben unveraendert.
            # C-H357-03: nur bei Gleichheit im Speichermass (die Nahttoleranz
            # erlaubt das Verlaengern, belegt aber keinen beobachteten Kurs).
            for row in existing:
                entry = fresh.get(row.price_date)
                if entry is not None and len(entry) > 3 and getattr(row, "observation", None) is None:
                    _confirm_price_row(db, row, entry, asset_class=asset_class, symbol=symbol,
                                       provider=provider, basis=basis, fetched_at=fetched_at)
    skipped = sum(1 for r in existing if r.price_date in fresh) if plan == "extended" else 0
    return written, skipped, epoch


def backfill_asset_class_prices(
    db: Session,
    aggregator: MarketDataAggregator,
    *,
    from_year: int,
    to_year: int,
    symbol_map: Mapping[str, str] | None = None,
    overwrite: bool = True,
) -> dict:
    """Backfillt asset_class_price_history für [from_year, to_year] täglich.

    Args:
        db: SQLAlchemy-Session (Transaktion bleibt offen, commit beim Aufrufer)
        aggregator: konfigurierter MarketDataAggregator
        from_year, to_year: Jahre inklusive
        symbol_map: optional, sonst DEFAULT_SYMBOL_MAP
        overwrite: True = bestehende Rows überschreiben

    Returns:
        {from_year, to_year, symbols_used, summary{rows_written, rows_skipped,
         error_count}, coverage{asset_class: {first, last, points}}, errors,
         started_at, finished_at, note}
    """
    if from_year > to_year:
        raise ValueError("from_year > to_year")
    if from_year < 1900 or to_year > 2100:
        raise ValueError("Unrealistischer Zeitraum (erwarte 1900-2100).")

    smap = dict(symbol_map or DEFAULT_SYMBOL_MAP)
    started_at = datetime.utcnow().isoformat()
    fetch_start = Date(from_year, 1, 1)
    fetch_end = Date(to_year, 12, 31)

    rows_written = 0
    rows_skipped = 0
    errors: list[dict] = []
    coverage: dict[str, dict] = {}
    currencies_seen: set[str] = set()

    series_report: dict[str, dict] = {}
    for asset_class, symbol in smap.items():
        source_label = f"backfill:{symbol}"
        existing = _existing_series(db, asset_class, source_label)
        # H-328 P0-1b: immer das GANZE Fenster der gespeicherten Reihe mitladen
        # (Vereinigung mit dem angefragten Zeitraum). Nur so ist die Nahtstelle
        # pruefbar: dieselben Tage aus beiden Abrufen muessen uebereinstimmen.
        series_start, series_end = fetch_start, fetch_end
        if existing:
            series_start = min(series_start, Date.fromisoformat(existing[0].price_date))
            series_end = max(series_end, Date.fromisoformat(existing[-1].price_date))
        try:
            bars = aggregator.get_history(symbol, series_start, series_end)
        except MarketDataError as exc:
            errors.append({"asset_class": asset_class, "symbol": symbol,
                           "reason": f"history-Fehler: {exc}"})
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({"asset_class": asset_class, "symbol": symbol,
                           "reason": f"unerwarteter Fehler: {exc}"})
            continue

        if not bars:
            errors.append({"asset_class": asset_class, "symbol": symbol,
                           "reason": "Provider lieferte keine Bars für den Zeitraum."})
            continue

        fetched_at = datetime.utcnow().isoformat()
        fresh, provider, basis, asset_currency, refusal = _fresh_series(asset_class, bars, expected_symbol=symbol)
        if refusal is None:
            terms = series_terms(asset_class, symbol, provider)
            plan, refusal = plan_series_write(
                existing, fresh, provider=provider, basis=basis, overwrite=overwrite, symbol=symbol,
                source=source_label,
                currency_proven=bool(terms and terms["currency"] and terms["currency"] == asset_currency))
        if refusal is not None:
            errors.append(_refusal_error(asset_class, symbol, refusal))
            series_report[asset_class] = {"action": "refused", "cause": refusal["cause"]}
            continue
        if asset_currency:
            currencies_seen.add(asset_currency)
        written, skipped, epoch = _write_series(
            db, plan, asset_class=asset_class, source=source_label, symbol=symbol,
            provider=provider, basis=basis, fresh=fresh, existing=existing, fetched_at=fetched_at,
        )
        rows_written += written
        rows_skipped += skipped
        series_report[asset_class] = {
            "action": plan, "provider": provider, "return_basis": basis,
            "adjustment_as_of": epoch, "rows_replaced": len(existing) if plan == "replaced" else 0,
        }
        dates_written = sorted(set(fresh) | ({r.price_date for r in existing} if plan == "extended" else set()))
        if dates_written:
            coverage[asset_class] = {
                "symbol": symbol,
                "currency": asset_currency,
                "first": dates_written[0],
                "last": dates_written[-1],
                "points": len(dates_written),
                "provider": provider,
                "return_basis": basis,
                "adjustment_as_of": epoch,
            }

    # U-P19b: FX→CHF-Reihen für alle Nicht-CHF-Notierungswährungen holen.
    fx_result = _backfill_fx_series(
        db, aggregator, currencies=currencies_seen,
        fetch_start=fetch_start, fetch_end=fetch_end,
        overwrite=overwrite, errors=errors,
    )

    finished_at = datetime.utcnow().isoformat()
    return {
        "from_year": from_year,
        "to_year": to_year,
        "symbols_used": smap,
        "summary": {
            "rows_written": rows_written,
            "rows_skipped": rows_skipped,
            "fx_rows_written": fx_result["fx_rows_written"],
            "error_count": len(errors),
        },
        "coverage": coverage,
        "series": series_report,
        "fx_coverage": fx_result["fx_coverage"],
        "errors": errors,
        "started_at": started_at,
        "finished_at": finished_at,
        "note": (
            "Proxy-ETF-Kurse in Notierungswährung mit Herkunft je Reihe (Anbieter, Basis, "
            "Stand der Bereinigung); eine Reihe wird nur als Ganzes ersetzt oder verlängert, "
            "wenn die Nahtstelle übereinstimmt. Der Daily-Backtest rechnet "
            "sie währungskorrekt nach CHF um (asset_class_fx_history). Datenquelle für "
            "resolution=daily im Strategie-Backtest."
        ),
    }


# ---------------------------------------------------------------------------
# w41b2/w41b3: Nachlauf fuer Altbestand ohne Beobachtungsstatus. Die Franken-
# Ereignisse rechnen nur mit beobachteten Kursen; Zeilen aus der Zeit vor dem
# Status (``observation`` NULL) sperren E1/E2 und (A1199-01) die Wechselkurse
# der Katalogszenarien am unterjaehrigen Ereignistag. Der Nachlauf traegt NUR den
# Status nach (A1190-03): er ruft die Reihe um die Stichtage ab und setzt den
# Status des Abrufs genau dort, wo der Abruf den gespeicherten Wert bestaetigt
# (C-H357-02/03: Symbol je Balken und Bestandssymbol geprueft; Wechselkurs
# und Kurs exakt im Speichermass, gleiche Waehrung, gleicher
# Anbieter und gleiche Basis; fehlende Herkunftsangaben des Altbestands aus
# dem bestaetigenden Abruf, vorhandene nie). Kein gespeicherter Wert wird geaendert, auch
# nicht ausserhalb der Stichtage; eine Abweichung wird protokolliert
# (``conflicts``) und die Ereignissperre bleibt. Ganze Reihen ersetzt nur der
# bewusste Admin-Weg (Backfill «ueberschreiben»). Ohne Netz oder bei einem
# Fehler bleibt die Sperre; idempotent (ohne offene Zeilen kein Abruf).
# ---------------------------------------------------------------------------
_BACKFILL_SOURCE_PREFIX = "backfill:"


def event_price_dates() -> list[str]:
    """Stichtage mit Statuspflicht fuer Kurse: die Franken-Ereignisse E1/E2."""
    return sorted(chf_event_dates())


def event_fx_dates() -> list[str]:
    """A1199-01: Stichtage mit Statuspflicht fuer Wechselkurse -- E1/E2 und die
    unterjaehrigen Ereignistage des Stresskatalogs (aus dem Katalog abgeleitet,
    ``stress_event_dates``; die Katalogszenarien rechnen Kurse aus dem Katalog
    und nur die Wechselkurse aus dem Speicher)."""
    return sorted(set(chf_event_dates()) | set(stress_event_dates()))


def pending_event_observation(db: Session) -> dict:
    """Offene Altzeilen an den Stichtagen der Ereignisse, die der Nachlauf neu
    laden kann (Quelle ``backfill:<Symbol>``); andere Quellen zaehlen nur."""
    dates = event_price_dates()
    fx_dates = event_fx_dates()
    prices: set[tuple[str, str]] = set()
    fx: set[str] = set()
    other = 0
    p = AssetClassPriceHistory
    for asset_class, source in db.query(p.asset_class, p.source).filter(
            p.price_date.in_(dates), p.observation.is_(None)).distinct().all():
        source = str(source or "")
        if source.startswith(_BACKFILL_SOURCE_PREFIX) and len(source) > len(_BACKFILL_SOURCE_PREFIX):
            prices.add((str(asset_class), source[len(_BACKFILL_SOURCE_PREFIX):]))
        else:
            other += 1
    f = AssetClassFxHistory
    for currency, source in db.query(f.currency, f.source).filter(
            f.price_date.in_(fx_dates), f.observation.is_(None)).distinct().all():
        ccy = str(currency or "").upper()
        if ccy and ccy != BASE_CURRENCY and str(source or "") == f"{_BACKFILL_SOURCE_PREFIX}{_fx_symbol_for(ccy)}":
            fx.add(ccy)
        else:
            other += 1
    return {"prices": sorted(prices), "fx": sorted(fx), "not_reloadable": other}


def _event_window(dates) -> tuple[Date, Date]:
    days = sorted(Date.fromisoformat(d) for d in dates)
    return days[0] - timedelta(days=SERIES_COVERAGE_SLACK_DAYS), days[-1] + timedelta(days=SERIES_COVERAGE_SLACK_DAYS)


#: Ablehnungen, die das Instrument selbst betreffen (Konflikt, nicht Abruffehler).
_IDENTITY_CAUSES = ("symbol_mismatch", "bar_duplicate")


EVIDENCE_OUTCOMES = ("confirmed", "deviation", "replaced")


def deviation_dedupe_key(*, series_kind: str, series_key: str, source: str, price_date: str,
                         returned_symbol: str, symbol_source: str, provider: str | None, fetched_value: int,
                         fetched_raw_value: int | None) -> str:
    """A1209-06: Kennung einer abweichenden Nachmessung (kanonisch, typisiert:
    ``None`` und ``""`` verschieden)."""
    return evidence_hash({
        "kind": series_kind, "key": series_key, "source": source, "date": price_date,
        "returned_symbol": returned_symbol, "symbol_source": symbol_source, "provider": provider,
        "fetched_value": int(fetched_value),
        "fetched_raw_value": None if fetched_raw_value is None else int(fetched_raw_value),
    }, scheme=SCHEME_V1_ASCII)


def _record_evidence(db: Session, *, series_kind: str, series_key: str, source: str, price_date: str,
                     outcome: str, expected_symbol: str, returned_symbol: str, symbol_source: str,
                     provider: str | None, return_basis: str | None, currency: str | None, value_unit: str,
                     stored_value: int, fetched_value: int, observation: str | None, fetched_at: str,
                     stored_raw_value: int | None = None, fetched_raw_value: int | None = None) -> None:
    """C-H357-03: Nachmessung getrennt von der Herkunft der Zeile speichern.
    A1209-02: ``symbol_source`` = ``provider_response`` (``returned_symbol``
    vom Anbieter gemeldet, Instrument belegt) oder ``request_echo`` (Symbol
    der Anfrage, kein Anbieterbeleg).
    A1209-06: eine gleiche abweichende Nachmessung genau einmal -- der
    Unique-Index ueber ``dedupe_key`` haelt das auch bei zwei gleichzeitigen
    Nachlaeufen (die zweite Einfuegung wird im Savepoint verworfen)."""
    if outcome not in EVIDENCE_OUTCOMES:
        raise ValueError(f"unbekanntes Ergebnis einer Nachmessung: {outcome!r}")
    if symbol_source not in (SYMBOL_SOURCE_PROVIDER_RESPONSE, SYMBOL_SOURCE_REQUEST_ECHO):
        raise ValueError(f"unbekannte Herkunft des Symbols: {symbol_source!r}")
    key = None
    if outcome == "deviation":
        key = deviation_dedupe_key(series_kind=series_kind, series_key=series_key, source=source,
                                   price_date=price_date, returned_symbol=returned_symbol,
                                   symbol_source=symbol_source, provider=provider, fetched_value=fetched_value,
                                   fetched_raw_value=fetched_raw_value)
        if db.query(MarketObservationEvidence.id).filter_by(dedupe_key=key).first() is not None:
            return
    row = MarketObservationEvidence(
        id=str(uuid4()), series_kind=series_kind, series_key=series_key, source=source,
        price_date=price_date, outcome=outcome, expected_symbol=expected_symbol,
        returned_symbol=returned_symbol, symbol_source=symbol_source, provider=provider,
        return_basis=return_basis, currency=currency,
        value_unit=value_unit, stored_value=stored_value, fetched_value=fetched_value,
        stored_raw_value=stored_raw_value, fetched_raw_value=fetched_raw_value, observation=observation,
        rule=OBSERVATION_CONFIRM_RULE, alias_version=SYMBOL_ALIAS_VERSION, fetched_at=fetched_at,
        created_at=datetime.utcnow().isoformat(), dedupe_key=key,
    )
    if key is None:
        db.add(row)
        return
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        # A1209b-05: nur der Unique-Index ``uq_moe_dedupe_key`` ist ein
        # Duplikat (ein gleichzeitiger Nachlauf hat dieselbe Abweichung schon
        # gespeichert). Jeder andere Integritaetsfehler -- CHECK, NOT NULL,
        # ein anderer Unique-Index -- geht unveraendert an den Aufrufer.
        if _is_dedupe_key_violation(exc):
            logger.info("Abweichung %s/%s %s bereits gespeichert", series_kind, series_key, price_date)
            return
        raise


def _is_dedupe_key_violation(exc: IntegrityError) -> bool:
    """Verletzung von ``uq_moe_dedupe_key`` laut Treibermeldung: PostgreSQL
    nennt den Index, SQLite die Spalte."""
    message = str(getattr(exc, "orig", None) or exc)
    return "uq_moe_dedupe_key" in message or "market_observation_evidence.dedupe_key" in message


def _confirm_price_row(db: Session, row, entry, *, asset_class: str, symbol: str, provider: str | None,
                       basis: str | None, fetched_at: str) -> str:
    """EIN Bestaetigungsweg fuer den Status einer gespeicherten Kurszeile
    (Nachlauf und Verlaengern). Voraussetzung beim Aufrufer: Symbol des
    Abrufs geprueft (``_fresh_series(..., expected_symbol=symbol)``) und
    Bestandssymbol leer oder gleich. C-H357-03: Status nur bei Gleichheit im
    Speichermass (Rappen; Rohkurs, wo beide vorhanden); sonst nur der
    Vergleich als Datenqualitaetsereignis, die Zeile bleibt unveraendert.
    Fehlende Herkunftsangaben werden mit dem angefragten Symbol ergaenzt,
    vorhandene nie ueberschrieben. Returns ``confirmed`` | ``deviation`` |
    ``terms`` (Waehrung, Anbieter oder Basis verschieden: kein Vergleich)."""
    if (str(row.currency or "").upper() != str(entry[2] or "").upper()
            or (row.provider is not None and row.provider != provider)
            or (row.return_basis is not None and row.return_basis != basis)):
        return "terms"
    stored, fetched = int(row.close_rappen), int(entry[0])
    stored_raw = getattr(row, "raw_close_rappen", None)
    fetched_raw = entry[1]
    exact = stored == fetched and (stored_raw is None or fetched_raw is None or int(stored_raw) == int(fetched_raw))
    _record_evidence(db, series_kind="price", series_key=asset_class, source=str(row.source),
                     price_date=row.price_date, outcome="confirmed" if exact else "deviation",
                     expected_symbol=symbol, returned_symbol=str(entry[4]),
                     symbol_source=str(entry[5]), provider=provider, return_basis=basis,
                     currency=entry[2], value_unit="rappen", stored_value=stored, fetched_value=fetched,
                     stored_raw_value=None if stored_raw is None else int(stored_raw),
                     fetched_raw_value=fetched_raw, observation=entry[3], fetched_at=fetched_at)
    if not exact:
        return "deviation"
    row.observation = entry[3]
    row.provider = row.provider or provider
    row.return_basis = row.return_basis or basis
    row.symbol = row.symbol or symbol
    row.updated_at = datetime.utcnow().isoformat()
    return "confirmed"


def _identity_conflict(conflicts: list[dict], base: dict, refusal: Mapping) -> None:
    conflicts.append({**base, "cause": refusal["cause"],
                      "reason": _REFUSAL_TEXTS[str(refusal["cause"])],
                      "detail": {k: v for k, v in refusal.items() if k != "cause"}})


def _confirm_price_status(db: Session, aggregator: MarketDataAggregator, asset_class: str, symbol: str,
                          dates, errors: list[dict], conflicts: list[dict]) -> int:
    rows = (db.query(AssetClassPriceHistory)
            .filter(AssetClassPriceHistory.asset_class == asset_class,
                    AssetClassPriceHistory.source == f"{_BACKFILL_SOURCE_PREFIX}{symbol}",
                    AssetClassPriceHistory.price_date.in_(dates),
                    AssetClassPriceHistory.observation.is_(None)).all())
    if not rows:
        return 0
    series = {"asset_class": asset_class, "symbol": symbol}
    # C-H357-02: ein gesetztes Bestandssymbol muss das Instrument der Quelle
    # sein; sonst Konflikt fuer die Reihe, vor jedem Abruf und jeder Aenderung.
    foreign = sorted({str(r.symbol) for r in rows if r.symbol is not None and r.symbol != symbol})
    if foreign:
        _identity_conflict(conflicts, series, {"cause": "symbol_mismatch", "expected": symbol, "stored": foreign})
        return 0
    start, end = _event_window(r.price_date for r in rows)
    try:
        bars = aggregator.get_history(symbol, start, end)
    except Exception as exc:  # noqa: BLE001 - Sperre bleibt
        errors.append({"asset_class": asset_class, "symbol": symbol, "reason": f"history-Fehler: {exc}"})
        return 0
    fetched_at = datetime.utcnow().isoformat()
    fresh, provider, basis, _ccy, refusal = _fresh_series(asset_class, bars or [], expected_symbol=symbol)
    if refusal is not None:
        if refusal["cause"] in _IDENTITY_CAUSES:
            _identity_conflict(conflicts, series, refusal)
        else:
            errors.append(_refusal_error(asset_class, symbol, refusal))
        return 0
    confirmed = 0
    for row in rows:
        entry = fresh.get(row.price_date)
        base = {**series, "date": row.price_date}
        if entry is None or entry[3] is None:
            conflicts.append({**base, "reason": "kein beobachteter Kurs im Abruf"})
            continue
        if _confirm_price_row(db, row, entry, asset_class=asset_class, symbol=symbol,
                              provider=provider, basis=basis, fetched_at=fetched_at) != "confirmed":
            conflicts.append({**base, "reason": "Abruf bestaetigt den gespeicherten Kurs nicht",
                              "stored_rappen": int(row.close_rappen), "fetched_rappen": int(entry[0]),
                              "stored_currency": row.currency, "fetched_currency": entry[2]})
            continue
        confirmed += 1
    return confirmed


def _confirm_fx_status(db: Session, aggregator: MarketDataAggregator, currency: str, dates,
                       errors: list[dict], conflicts: list[dict]) -> int:
    symbol = _fx_symbol_for(currency)
    rows = (db.query(AssetClassFxHistory)
            .filter(AssetClassFxHistory.currency == currency,
                    AssetClassFxHistory.source == f"{_BACKFILL_SOURCE_PREFIX}{symbol}",
                    AssetClassFxHistory.price_date.in_(dates),
                    AssetClassFxHistory.observation.is_(None)).all())
    if not rows:
        return 0
    start, end = _event_window(r.price_date for r in rows)
    try:
        bars = aggregator.get_history(symbol, start, end)
    except Exception as exc:  # noqa: BLE001 - Sperre bleibt
        errors.append({"currency": currency, "symbol": symbol, "reason": f"FX-history-Fehler: {exc}"})
        return 0
    fetched_at = datetime.utcnow().isoformat()
    by_date, refusal = _fx_bars_by_date(bars, symbol)
    if refusal is not None:  # C-H357-02: Konflikt vor jeder Aenderung
        _identity_conflict(conflicts, {"currency": currency, "symbol": symbol}, refusal)
        return 0
    confirmed = 0
    for row in rows:
        got = by_date.get(row.price_date)
        base = {"currency": currency, "symbol": symbol, "date": row.price_date}
        if got is None or got[1] is None:
            conflicts.append({**base, "reason": "kein beobachteter Wechselkurs im Abruf"})
            continue
        exact = int(row.rate_to_chf_x10000) == got[0]
        _record_evidence(db, series_kind="fx", series_key=currency, source=str(row.source),
                         price_date=row.price_date, outcome="confirmed" if exact else "deviation",
                         expected_symbol=symbol, returned_symbol=got[3], symbol_source=got[4],
                         provider=got[2], return_basis=None,
                         currency=currency, value_unit="rate_x10000", stored_value=int(row.rate_to_chf_x10000),
                         fetched_value=got[0], observation=got[1], fetched_at=fetched_at)
        if not exact:
            conflicts.append({**base, "reason": "Abruf bestaetigt den gespeicherten Wechselkurs nicht",
                              "stored_x10000": int(row.rate_to_chf_x10000), "fetched_x10000": got[0]})
            continue
        row.observation = got[1]  # nur der Status; der Kurs bleibt unveraendert
        row.updated_at = datetime.utcnow().isoformat()
        confirmed += 1
    return confirmed


def backfill_event_observation(db: Session, aggregator: MarketDataAggregator) -> dict:
    """Traegt den Beobachtungsstatus offener Altzeilen nach (Transaktion beim
    Aufrufer; je Reihe ein SAVEPOINT -- ein DB-Fehler laesst nur diese Reihe
    offen). Returns ``{status, pending_before, pending_after, confirmed,
    conflicts, errors}``; ``status`` ``nothing_pending`` | ``done`` |
    ``blocked`` (offen nach dem Lauf)."""
    before = pending_event_observation(db)
    if not before["prices"] and not before["fx"]:
        return {"status": "nothing_pending", "pending_before": before, "pending_after": before,
                "confirmed": 0, "conflicts": [], "errors": []}
    errors: list[dict] = []
    conflicts: list[dict] = []
    confirmed = 0
    jobs = ([(_confirm_price_status, (asset_class, symbol), event_price_dates())
             for asset_class, symbol in before["prices"]]
            + [(_confirm_fx_status, (ccy,), event_fx_dates()) for ccy in before["fx"]])
    for fn, args, dates in jobs:
        try:
            with db.begin_nested():
                confirmed += fn(db, aggregator, *args, dates, errors, conflicts)
        except Exception as exc:  # noqa: BLE001 - nur diese Reihe bleibt offen
            errors.append({"series": list(args), "reason": f"DB-Fehler: {exc}"})
    db.flush()
    after = pending_event_observation(db)
    for conflict in conflicts:
        logger.warning("event_observation_followup: %s", conflict)
    return {"status": "blocked" if (after["prices"] or after["fx"]) else "done", "pending_before": before,
            "pending_after": after, "confirmed": confirmed, "conflicts": conflicts, "errors": errors}


# ---------------------------------------------------------------------------
# H-317b: amtliche SNB-Monatsendkurse (core.snb_fx_reference) im Kursspeicher
# ---------------------------------------------------------------------------
# Eigene Quelle ``reference:snb-devkum-m1@<Ausgabe>`` (Fixing Monatsende); die
# Tagesreihe des Kursabgleichs bleibt massgebend. Gelesen wird die Reihe nur
# fuer Stress-Szenarien vor dem ersten Tageskurs (services.backtest_data
# ``_load_fx_to_chf(..., monthly_reference=True)``), nie vom Backtest.


def snb_rate_x10000(value: str) -> int:
    """SNB-Wert (CHF je 1 Einheit) -> Speicherwert x10000, kaufmaennisch
    gerundet («0.96825» -> 9683, wie die Referenzrechnung); OR-1: die eine
    Regel ``market_units``. Ein eingebetteter Wert ohne Dezimaltext ist ein
    Paketfehler (ValueError)."""
    rate = market_units(value, FX_DECIMALS)
    if rate is None:
        raise ValueError(f"SNB-Referenzkurs ist kein Dezimaltext: {value!r}")
    return rate


def import_snb_reference_fx(db: Session, *, currencies=None) -> dict:
    """Schreibt die eingebetteten SNB-Monatsendkurse idempotent nach
    ``asset_class_fx_history`` (kein Netz). Abweichende Werte derselben Quelle
    und Ausgabe werden auf den eingebetteten Stand gesetzt; andere Quellen
    bleiben unberuehrt. Rueckgabe: Provenienz und Abdeckung je Waehrung."""
    wanted = {str(c).upper() for c in currencies} if currencies is not None else None
    now = datetime.utcnow().isoformat()
    written = 0
    coverage: dict[str, dict] = {}
    for ccy, rows in SNB_DEVKUM_M1.items():
        if wanted is not None and ccy not in wanted:
            continue
        existing = {
            r.price_date: r
            for r in db.query(AssetClassFxHistory).filter(
                AssetClassFxHistory.currency == ccy, AssetClassFxHistory.source == SNB_FX_SOURCE)
        }
        for price_date, value in rows:
            rate = snb_rate_x10000(value)
            row = existing.get(price_date)
            if row is None:
                db.add(AssetClassFxHistory(
                    id=str(uuid4()), currency=ccy, price_date=price_date, rate_to_chf_x10000=rate,
                    source=SNB_FX_SOURCE, created_at=now, updated_at=now,
                ))
                written += 1
            elif int(row.rate_to_chf_x10000) != rate:
                row.rate_to_chf_x10000 = rate
                row.updated_at = now
                written += 1
        coverage[ccy] = {"first": rows[0][0], "last": rows[-1][0], "points": len(rows)}
    db.flush()
    return {
        "source": SNB_FX_SOURCE,
        "label": STRESS_FX_SNB_MONTHLY_LABEL,
        "fixing": SNB_FX_FIXING,
        "as_of": SNB_DEVKUM_AS_OF,
        "url": SNB_DEVKUM_URL,
        "sha256": SNB_DEVKUM_SHA256,
        "rows_written": written,
        "coverage": coverage,
    }
