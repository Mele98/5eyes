"""Weiterleitung ans Asset Management -- Snapshot-Berechnung.

Berechnet den zu einer Weiterleitung gehoerenden Handelslisten-Snapshot NICHT
neu (kein zweiter, unabhaengiger Engine-Pfad -- Drift-Risiko), sondern liest
ihn aus ``services.portfolio_engine.build_recommendation_payload_from_run()``,
demselben Aufruf, den ``routers/review.py::get_recommendation_payload*`` nutzt.
HANDOFF-PREVIEW-PARITY-001: die Handelsliste im Monolithen zeigt nur noch die
serverseitige Vorschau (``snapshot_handoff`` ohne Persistieren), damit der
Snapshot exakt dem entspricht, was der Berater gesehen hat.
"""
from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from core.evidence import SCHEME_V1_STR_DEFAULT, evidence_hash
from models.mandates import Mandate
from models.review import Product, RecommendationRun
from models.wealth import WealthPosition
from services.portfolio_engine import _amount_from_weight_bps, build_recommendation_payload_from_run
from services.portfolio_engine_live_rebalancing import _build_live_position_drifts
from core.external_holdings_rule import ORIGIN_EXTERNAL
from services.portfolio_handoff_cash import (
    HOLDING_ORIGIN_ADVISORY_CASH,
    AdvisoryCashValuationError,
    advisory_cash_entries,
    external_handoff_entries,
    with_cash_actions,
    with_external_actions,
)

# Fields kept per trade in the immutable snapshot -- a curated subset of the
# live-rebalancing entry (see services/portfolio_engine_live_rebalancing.py),
# not the full internal engine record (which carries pricing-diagnostic
# fields irrelevant to an execution instruction).
_SNAPSHOT_TRADE_FIELDS = (
    "product_id",
    "product_name",
    "asset_class",
    "sub_asset_class",
    "product_currency",
    "rebalance_action",
    "rebalance_action_code",
    "current_market_value_rappen",
    "target_amount_rappen",
    "rebalance_amount_rappen",
    "current_weight_bps",
    "target_weight_bps",
    "holding_origin",
)

# HANDOFF-INSTRUCTION-001: ausfuehrungsrelevante Felder (Instrument, Konto,
# Menge, Preis-/FX-Anker, Ordertyp). Sie werden uebernommen, wenn die Quelle
# sie liefert -- nie erfunden oder mit Defaults aufgefuellt.
_SNAPSHOT_INSTRUCTION_FIELDS = (
    "isin",
    "custody_account_id",
    "holding_depot_bank",
    "current_units_milli",
    "valuation_basis",
    "reference_price_rappen",
    "reference_price_date",
    "latest_price_rappen",
    "latest_price_date",
    "fx_rate",
    "order_type",
    "wealth_position_id",
)

# Ohne diese Felder ist eine Zeile eine Rebalancing-Empfehlung, keine
# ausfuehrbare Handelsinstruktion -- pro Zeile ausgewiesen.
_REQUIRED_INSTRUCTION_FIELDS = ("isin", "custody_account_id", "current_units_milli", "reference_price_rappen")
INSTRUCTION_KIND_EXECUTABLE = "executable_instruction"
INSTRUCTION_KIND_RECOMMENDATION = "rebalancing_recommendation"

# Trades unter 0.5% der Gesamtsumme werden ausgeblendet (Rauschen/Rundungs-
# drift); Vorschau und Snapshot nutzen dieselbe Funktion und damit dieselbe Liste.
_MIN_TRADE_SHARE = 0.005


# HANDOFF-NEW-PRODUCT-001: Herkunft des IST je Tradezeile und Bestandsbasis
# der ganzen Weiterleitung (persistiert in portfolio_handoffs.holdings_basis,
# Wertemenge models/portfolio_handoff.py::HANDOFF_HOLDINGS_BASES).
HOLDING_ORIGIN_HELD = "held"
HOLDING_ORIGIN_NOT_HELD = "not_held"
HOLDINGS_BASIS_RECORDED_DEPOT = "recorded_depot"
HOLDINGS_BASIS_CONFIRMED_NO_HOLDINGS = "confirmed_no_holdings"


class NoTradeListAvailableError(ValueError):
    """Kein Rebalancing-Bedarf oder keine Live-Rebalancing-Daten fuer diesen Run."""


REASON_HOLDINGS_INCOMPLETE = "HOLDINGS_VALUATION_INCOMPLETE"
REASON_NO_HOLDINGS_CONFIRMATION_REQUIRED = "NO_HOLDINGS_CONFIRMATION_REQUIRED"
# CIO-Entscheid 2026-10-28 (a): Bestand nur in einem frueheren Lauf erfasst.
REASON_HOLDINGS_NOT_CARRIED_OVER = "HOLDINGS_NOT_CARRIED_OVER"


class HoldingsValuationIncompleteError(ValueError):
    """HANDOFF-VALUATION-001: die Live-Bewertung ist nicht vollstaendig durch
    echte Bestaende, Preise und FX belegt -- kein ausfuehrungsnaher Snapshot."""

    def __init__(self, message: str, reason_code: str = REASON_HOLDINGS_INCOMPLETE):
        super().__init__(message)
        self.reason_code = reason_code


# HANDOFF-VALUATION-001: Coverage-Aggregate aus
# services/portfolio_engine_live_rebalancing.py::build_live_rebalancing_payload.
# Fehlt ein Aggregat, ist die Abdeckung nicht belegt (fail-closed).
_PRICE_BLOCKERS = (
    ("missing_prices_count", "Position(en) ohne aktuellen Marktpreis"),
    ("stale_positions_count", "Position(en) mit veraltetem Marktpreis"),
    ("fx_conversion_failed_count", "Position(en) mit fehlgeschlagener Währungsumrechnung"),
)
_COVERAGE_KEYS = ("holding_positions_count", "implied_positions_count") + tuple(k for k, _ in _PRICE_BLOCKERS)


def _coverage_counts(live: dict) -> dict:
    def _count(key: str):
        try:
            return int(live[key])
        except (KeyError, TypeError, ValueError):
            return None

    return {key: _count(key) for key in _COVERAGE_KEYS}


def assert_holdings_valuation_complete(live: dict) -> None:
    """Strenge Vollstaendigkeitspruefung einer reinen Bestandsbewertung
    (DepotSnapshotV1 / IST-Stress): mindestens ein echter Bestand, alle
    Aggregate belegt, keine abgeleiteten, preislosen, veralteten oder
    FX-fehlerhaften Positionen. Wirft ``HoldingsValuationIncompleteError``.

    Die Handelsliste nutzt ``resolve_handoff_holdings_basis`` (IST = 0 fuer
    nicht gehaltene SOLL-Produkte); diese Funktion bleibt fuer Pfade, die
    ausschliesslich den gehaltenen Bestand bewerten."""
    counts = _coverage_counts(live)
    held_count = counts["holding_positions_count"]
    if held_count is not None and held_count <= 0:
        raise HoldingsValuationIncompleteError(
            "Kein erfasster Depotbestand. Bitte die Depotbestände erfassen."
        )
    if any(value is None for value in counts.values()):
        raise HoldingsValuationIncompleteError(
            "Die Bewertungsabdeckung ist nicht belegt (Bestands-/Preis-/FX-Nachweis fehlt)."
        )
    blockers = (("implied_positions_count", "Position(en) ohne erfassten Depotbestand (nur aus dem Zielbetrag abgeleitet)"),) + _PRICE_BLOCKERS
    problems = [f"{counts[key]} {label}" for key, label in blockers if counts[key] > 0]
    if problems:
        raise HoldingsValuationIncompleteError(
            "Die Bewertung ist nicht vollständig belegt: " + "; ".join(problems)
            + ". Bitte Bestände und Preise aktualisieren."
        )

def assert_holdings_carried_over(missing: list[dict]) -> None:
    """CIO-Entscheid 2026-10-28 (a): kein stilles Verschwinden von Bestaenden.

    ``missing`` aus ``holdings_not_carried_over``. Jeder Eintrag -> die
    IST-Bewertung ist unvollstaendig (``HOLDINGS_NOT_CARRIED_OVER``), bis der
    Bestand im aktuellen Lauf erfasst oder dort als verkauft (Menge 0)
    bestaetigt ist."""
    if not missing:
        return
    labels = ", ".join(
        f"{item.get('isin') or item.get('product_id')} ({item.get('product_name') or '-'})" for item in missing
    )
    raise HoldingsValuationIncompleteError(
        f"{len(missing)} Bestand/Bestände stehen nur in einem früheren Lauf: {labels}. "
        "Bitte im aktuellen Lauf erfassen oder dort als verkauft (Menge 0) bestätigen.",
        REASON_HOLDINGS_NOT_CARRIED_OVER,
    )


def resolve_handoff_holdings_basis(
    live: dict,
    *,
    confirm_no_existing_holdings: bool = False,
    advisory_depot_recorded: bool = False,
    investable_wealth_rappen: int | None = None,
    advisory_cash: list[dict] | None = None,
    external_holdings: list[dict] | None = None,
    reserve_rappen: int = 0,
    reserve_currency: str = "CHF",
) -> tuple[list[dict], int, str]:
    """Liefert (position_drifts, Basis-Total, holdings_basis) fuer den Snapshot.

    HANDOFF-VALUATION-001 bleibt fail-closed: fehlende Aggregate, fehlende/
    veraltete Preise oder FX-Fehler -> ``HoldingsValuationIncompleteError``.

    HANDOFF-NEW-PRODUCT-001 (CIO-Entscheid): ein SOLL-Produkt ohne erfassten
    Bestand hat IST = 0 (``holding_origin = not_held``), aber nur wenn

    * das erfasste Depot vollstaendig belegt ist (jede gehaltene Position
      bewertet und mit Bestands-Stichtag, Zaehler konsistent) -- Basis ist
      dann die Summe der echten Bestaende; oder
    * gar kein Bestand erfasst ist und der Berater ausdruecklich bestaetigt,
      dass keiner existiert (Neugeld) -- Basis ist dann das investierbare
      Beratungsvermoegen. Die Bestaetigung wird abgelehnt, wenn das
      Beratungsvermoegen ein Wertschriftendepot enthaelt oder Bestaende
      erfasst sind.

    SOLL, IST und Delta werden mit derselben Funktion wie die Live-Ansicht
    neu gerechnet (IST + Delta = SOLL auf einer Basis).

    HANDOFF-CASH-BASIS-001: bei erfasstem Depot zaehlen die bewerteten
    Liquiditaetspositionen des Beratungsvermoegens (``advisory_cash``, siehe
    services/portfolio_handoff_cash.py) als eigene Zeilen mit IST = Wert und
    SOLL = 0 in der Basis. Bei bestaetigtem Neugeld sind sie bereits im
    investierbaren Beratungsvermoegen enthalten und werden nicht addiert.

    K3 / N-915-06: bewerteter Fremdbestand (``external_holdings``, Titel
    ausserhalb der Empfehlung) ist erfasster Depotbestand -- auch ohne einen
    einzigen Titel der Empfehlung. Jede Zeile hat IST = Wert und SOLL = 0; die
    Aktion ist nur ein Vorschlag (``REVIEW``), nie ein Verkaufsauftrag.

    K-02 (H-282): bei erfasstem Depot bleibt die Liquiditaetsreserve der
    Strategie (``reserve_rappen`` = Beratungsvermoegen - investierbare Basis des
    Laufs) Liquiditaet. Die Produkte des Laufs beziehen ihr Gewicht auf die
    Basis OHNE Reserve; die Liquiditaetszeilen tragen die Reserve als SOLL
    (vorher 0 -- Depot 700'000, Konto 300'000, Reserve 250'000: Kaeufe 295'200
    statt rund 45'000). Ohne Liquiditaetsposition entsteht eine eigene Zeile
    "Liquiditaetsreserve" mit IST 0. Beim bestaetigten Neugeld ist die Basis
    bereits das investierbare Vermoegen."""
    external = list(external_holdings or [])
    reserve = max(0, int(reserve_rappen or 0))
    counts = _coverage_counts(live)
    held_count = counts["holding_positions_count"]
    if external and confirm_no_existing_holdings:
        raise HoldingsValuationIncompleteError(
            "Widerspruch: es sind Titel ausserhalb der Empfehlung erfasst, bestätigt wurde "
            "aber, dass kein Bestand existiert. Bitte die Angaben prüfen."
        )
    if held_count is not None and held_count <= 0 and not confirm_no_existing_holdings and not external:
        raise HoldingsValuationIncompleteError(
            "Kein erfasster Depotbestand: die Handelsliste beruht ausschliesslich "
            "auf aus dem Ziel abgeleiteten Positionen und ist keine Handelsinstruktion. "
            "Bitte die Depotbestände erfassen oder -- nur bei Neugeld ohne bestehendes "
            "Depot -- ausdrücklich bestätigen (confirm_no_existing_holdings).",
            REASON_NO_HOLDINGS_CONFIRMATION_REQUIRED,
        )
    if any(value is None for value in counts.values()):
        raise HoldingsValuationIncompleteError(
            "Die Bewertungsabdeckung der Live-Handelsliste ist nicht belegt "
            "(Bestands-/Preis-/FX-Nachweis fehlt). Keine Weiterleitung möglich."
        )
    problems = [f"{counts[key]} {label}" for key, label in _PRICE_BLOCKERS if counts[key] > 0]
    if problems:
        raise HoldingsValuationIncompleteError(
            "Die Live-Bewertung ist nicht vollständig belegt: " + "; ".join(problems)
            + ". Bitte Bestände und Preise aktualisieren, bevor die Handelsliste weitergeleitet wird."
        )

    drifts = live.get("position_drifts") or []
    if held_count > 0 or external:
        if confirm_no_existing_holdings:
            raise HoldingsValuationIncompleteError(
                "Widerspruch: es sind Depotbestände erfasst, bestätigt wurde aber, "
                "dass kein Bestand existiert. Bitte die Angaben prüfen."
            )
        basis = HOLDINGS_BASIS_RECORDED_DEPOT
    else:
        if advisory_depot_recorded:
            raise HoldingsValuationIncompleteError(
                "Das Beratungsvermögen enthält ein Wertschriftendepot, aber kein Bestand "
                "ist erfasst. Die Bestätigung 'kein Bestand' ist dafür nicht zulässig; "
                "bitte die Depotbestände erfassen."
            )
        if not investable_wealth_rappen or int(investable_wealth_rappen) <= 0:
            raise HoldingsValuationIncompleteError(
                "Ohne Depotbestand und ohne investierbares Beratungsvermögen gibt es "
                "keine belegte Basis für die Handelsliste."
            )
        basis = HOLDINGS_BASIS_CONFIRMED_NO_HOLDINGS

    cash = list(advisory_cash or []) if basis == HOLDINGS_BASIS_RECORDED_DEPOT else []
    if counts["implied_positions_count"] == 0 and basis == HOLDINGS_BASIS_RECORDED_DEPOT and not cash \
            and not external and not reserve:
        # Alles gehalten: unveraenderte Live-Zeilen, nur die Herkunft markiert.
        return (
            [{**entry, "holding_origin": HOLDING_ORIGIN_HELD} for entry in drifts],
            int(live.get("live_total_value_rappen") or 0),
            basis,
        )

    present = [entry.get("holding_present") for entry in drifts]
    held_rows = sum(1 for flag in present if flag is True)
    if (
        any(not isinstance(flag, bool) for flag in present)
        or held_rows != held_count
        or len(drifts) - held_rows != counts["implied_positions_count"]
    ):
        raise HoldingsValuationIncompleteError(
            "Die Zuordnung gehaltener und nicht gehaltener Positionen ist nicht "
            "belegt (Zähler und Zeilen stimmen nicht überein). Keine Weiterleitung möglich."
        )
    for entry in drifts:
        if entry["holding_present"] and (
            not str(entry.get("holding_as_of_date") or "").strip()
            or int(entry.get("current_market_value_rappen") or 0) <= 0
        ):
            raise HoldingsValuationIncompleteError(
                "Das erfasste Depot ist nicht vollständig belegt: "
                f"{entry.get('product_name') or entry.get('product_id')} hat keinen "
                "Bestands-Stichtag oder keinen Bestandswert. Ohne vollständiges Depot "
                "darf ein nicht erfasstes Produkt nicht als Nullbestand gelten."
            )

    if basis == HOLDINGS_BASIS_RECORDED_DEPOT:
        total = sum(int(entry["current_market_value_rappen"]) for entry in drifts if entry["holding_present"])
        total += sum(int(entry["current_market_value_rappen"]) for entry in cash)
        total += sum(int(entry["current_market_value_rappen"]) for entry in external)
    else:
        total = int(investable_wealth_rappen)
    entries = []
    for entry in drifts:
        row = dict(entry)
        # Quelle ist der Run-Betrag, nicht der Live-SOLL der bisherigen Basis.
        row["target_amount_rappen"] = entry.get("run_target_amount_rappen", entry.get("target_amount_rappen"))
        row.setdefault("latest_price_rappen", None)
        row.setdefault("reference_price_rappen", None)
        if entry["holding_present"]:
            row["holding_origin"] = HOLDING_ORIGIN_HELD
        else:
            row.update({
                "holding_origin": HOLDING_ORIGIN_NOT_HELD,
                "valuation_basis": HOLDING_ORIGIN_NOT_HELD,
                "current_market_value_rappen": 0,
                "current_units_milli": 0,
            })
        entries.append(row)
    entries.extend(dict(entry) for entry in cash)
    entries.extend(dict(entry) for entry in external)
    if basis == HOLDINGS_BASIS_RECORDED_DEPOT and reserve:
        entries = _with_reserve_targets(entries, total, reserve, reserve_currency)
    return with_external_actions(with_cash_actions(_build_live_position_drifts(entries, total))), total, basis


def _with_reserve_targets(entries: list[dict], total: int, reserve: int, currency: str) -> list[dict]:
    """K-02: feste SOLL-Betraege auf der Handoff-Basis -- Produkte
    Gewicht x (Basis - Reserve), Fremdtitel 0, Liquiditaet den Rest (= Reserve,
    nimmt die Rundung der Produktzeilen auf), verteilt nach IST-Anteil."""
    reserve = min(max(0, int(reserve)), max(0, int(total)))
    product_basis = int(total) - reserve
    cash_rows = [e for e in entries if e.get("holding_origin") == HOLDING_ORIGIN_ADVISORY_CASH]
    if not cash_rows:
        reserve_row = {
            "id": "cash-reserve", "wealth_position_id": None, "product_id": None,
            "product_name": f"Liquiditätsreserve {currency}", "asset_class": "Liquiditaet",
            "sub_asset_class": None, "product_currency": currency, "target_weight_bps": 0,
            "target_amount_rappen": 0, "latest_price_rappen": None, "reference_price_rappen": None,
            "holding_present": False, "holding_as_of_date": None, "valuation_basis": "strategy_reserve",
            "current_market_value_rappen": 0, "holding_origin": HOLDING_ORIGIN_ADVISORY_CASH,
        }
        entries = [*entries, reserve_row]
        cash_rows = [reserve_row]
    product_total = 0
    for entry in entries:
        origin = entry.get("holding_origin")
        if origin == HOLDING_ORIGIN_ADVISORY_CASH:
            continue
        if origin == ORIGIN_EXTERNAL:
            entry["basis_target_amount_rappen"] = 0
            continue
        amount = _amount_from_weight_bps(product_basis, int(entry.get("target_weight_bps") or 0))
        entry["basis_target_amount_rappen"] = amount
        product_total += amount
    cash_target = int(total) - product_total
    held = [max(0, int(e.get("current_market_value_rappen") or 0)) for e in cash_rows]
    held_sum = sum(held)
    shares = [(cash_target * h // held_sum) if held_sum else 0 for h in held]
    shares[0] += cash_target - sum(shares)
    for entry, share in zip(cash_rows, shares):
        entry["basis_target_amount_rappen"] = share
    return entries


def _advisory_depot_recorded(db: Session, mandate: Mandate) -> bool:
    """Enthaelt das Beratungsvermoegen des Kunden ein Wertschriftendepot mit
    Wert? Dann muss ein Bestand existieren (keine Neugeld-Bestaetigung)."""
    rows = db.query(WealthPosition.assignment, WealthPosition.is_active).filter(
        WealthPosition.client_id == mandate.client_id,
        WealthPosition.deleted_at.is_(None),
        WealthPosition.position_type == "Depot",
        WealthPosition.current_value_rappen > 0,
    ).all()
    return any(
        row.is_active != 0 and str(row.assignment or "").strip() in ("Beratungsvermögen", "Beratungsvermoegen")
        for row in rows
    )


def snapshot_handoff_trades(db: Session, mandate: Mandate, run: RecommendationRun, user_id: str) -> tuple[list[dict], int]:
    """Liefert (trades, live_total_value_rappen) -- siehe ``snapshot_handoff``."""
    trades, total_value_rappen, _basis = snapshot_handoff(db, mandate, run, user_id)
    return trades, total_value_rappen


def snapshot_handoff(
    db: Session, mandate: Mandate, run: RecommendationRun, user_id: str,
    *, confirm_no_existing_holdings: bool = False, saldo_out: dict | None = None,
) -> tuple[list[dict], int, str]:
    """Liefert (trades, Basis-Total, holdings_basis) fuer eine neue Weiterleitung.

    Wirft ``ValueError`` (z.B. fehlendes Risikoprofil/Soll-Allokation, aus
    ``build_recommendation_payload_from_run``), ``NoTradeListAvailableError``
    (Live-Rebalancing lieferte keine Trades oberhalb der Anzeige-Schwelle) oder
    ``HoldingsValuationIncompleteError`` (Bewertung nicht durch echte
    Bestaende/Preise/FX belegt) -- alle sind vom Router als 409 zu behandeln.
    """
    # CIO-Entscheid 2026-10-28 (a): vor jeder Bewertung, direkt aus der DB.
    from services.portfolio_engine_live_rebalancing import holdings_not_carried_over

    assert_holdings_carried_over(holdings_not_carried_over(db, mandate.id))
    payload = build_recommendation_payload_from_run(
        db=db, mandate=mandate, run=run, user_id=user_id, preferences=None,
    )
    live = payload.get("live_rebalancing") or {}
    # H-306 AUD-DC-15: das Live-Rebalancing traegt die Fremdtitel bereits; die
    # Handelsliste nimmt sie (fail-closed bewertet) unten selbst auf -- hier nur
    # die Zeilen der Empfehlung, sonst zaehlten sie doppelt.
    if live.get("external_positions_count"):
        live = {**live, "position_drifts": [
            e for e in live.get("position_drifts") or [] if e.get("holding_origin") != ORIGIN_EXTERNAL],
            "live_total_value_rappen": int(live.get("live_total_value_rappen") or 0)
            - int(live.get("external_total_value_rappen") or 0)}
    if not (live.get("position_drifts") or []) or int(live.get("live_total_value_rappen") or 0) <= 0:
        if payload.get("investable_advisory_wealth_rappen") == 0:
            # N-858-11: Basis 0 ist eine Aussage (Reserve beansprucht alles), nicht "Daten fehlen".
            raise NoTradeListAvailableError(
                "Keine investierbare Strategiebasis: Die Liquiditätsreserve beansprucht "
                "das gesamte Beratungsvermögen; es gibt nichts zu handeln."
            )
        raise NoTradeListAvailableError("Keine Live-Rebalancing-Daten für diesen Lauf verfügbar.")
    # HANDOFF-CASH-BASIS-001: nur bei erfasstem Depot (sonst Neugeld-Pfad).
    # K3 / N-915-06: Fremdbestand, bewertet mit derselben strikten FX-Basis wie die Liquiditaet.
    try:
        # N-937-07: ISINs des Laufs ueber den bestehenden Produkt-Lookup (die
        # Live-Zeilen tragen jede Position des Laufs) -- keine zweite Lauf-Abfrage.
        run_isins = set(_isin_by_product_id(db, [e.get("product_id") for e in live["position_drifts"]]).values())
        external = external_handoff_entries(db, mandate, run_isins)
    except AdvisoryCashValuationError as exc:
        raise HoldingsValuationIncompleteError(str(exc)) from exc
    advisory_cash = []
    if not confirm_no_existing_holdings and (
            (_coverage_counts(live)["holding_positions_count"] or 0) > 0 or external):
        try:
            advisory_cash = advisory_cash_entries(db, mandate)
        except AdvisoryCashValuationError as exc:
            raise HoldingsValuationIncompleteError(str(exc)) from exc
    drifts, total_value_rappen, holdings_basis = resolve_handoff_holdings_basis(
        live,
        confirm_no_existing_holdings=confirm_no_existing_holdings,
        advisory_depot_recorded=confirm_no_existing_holdings and _advisory_depot_recorded(db, mandate),
        investable_wealth_rappen=payload.get("investable_advisory_wealth_rappen"),
        advisory_cash=advisory_cash,
        external_holdings=external,
        reserve_rappen=_strategy_reserve_rappen(payload),
        reserve_currency=str(getattr(mandate, "base_currency", "") or "CHF").upper().strip(),
    )

    threshold_rappen = round(total_value_rappen * _MIN_TRADE_SHARE)
    # K3: Fremdtitel nie still ausblenden, auch unter der Anzeigeschwelle.
    selected = [
        entry for entry in drifts
        if abs(int(entry.get("rebalance_amount_rappen") or 0)) >= threshold_rappen
        or entry.get("holding_origin") == ORIGIN_EXTERNAL
    ]
    isin_by_product = _isin_by_product_id(db, [entry.get("product_id") for entry in selected])
    trades = [_snapshot_trade(entry, isin_by_product) for entry in selected]
    if not trades:
        raise NoTradeListAvailableError(
            "Live-Bewertung liegt aktuell innerhalb der strategischen Zielbandbreiten "
            "(keine Trades oberhalb der 0.5%-Anzeigeschwelle)."
        )
    trades.sort(key=lambda item: abs(int(item.get("rebalance_amount_rappen") or 0)), reverse=True)
    if saldo_out is not None:
        # H-310b (Pruefer B 4.4b): die Liste ist nur zusammen mit den Zeilen
        # unter der Anzeigeschwelle ausgeglichen -- Saldo ausweisen und erklaeren.
        saldo_out.update(trade_list_saldo(trades, [e for e in drifts if e not in selected],
                                          threshold_rappen, total_value_rappen))
        # Koordinator 24.12. Punkt 7: drei Sichten, drei Basen -- je Sicht
        # benannt und mit Zahlen uebergeleitet (Vereinheitlichung: Roadmap).
        saldo_out["basen"] = trade_list_bases(payload, total_value_rappen, advisory_cash, holdings_basis)
    return trades, total_value_rappen, holdings_basis


def trade_list_bases(payload: dict, total_value_rappen: int, advisory_cash: list, holdings_basis: str) -> dict:
    """Die drei Basen der Zielbetraege: Depotcheck (investierbares Vermoegen),
    Live-Rebalancing (Depotwert), Handelsliste (Depot + Festgeld/Konten,
    abzueglich Reserve in den Zielbetraegen). Nur Zahlen aus derselben
    Rechnung; Differenzen ausgewiesen."""
    live = payload.get("live_rebalancing") or {}
    invest = payload.get("investable_advisory_wealth_rappen")
    depot = live.get("live_total_value_rappen")
    cash = sum(int(e.get("current_market_value_rappen") or 0) for e in advisory_cash or [])
    try:
        reserve = _strategy_reserve_rappen(payload)
    except Exception:  # noqa: BLE001 -- nur Anzeige; die Liste selbst ist bereits geprueft
        reserve = None
    return {
        "investierbar_rappen": int(invest) if invest is not None else None,
        "depotwert_rappen": int(depot) if depot is not None else None,
        "konten_festgeld_rappen": cash,
        "reserve_rappen": reserve,
        "handelsliste_rappen": int(total_value_rappen),
        "holdings_basis": holdings_basis,
    }


def trade_list_saldo(trades: list[dict], omitted: list[dict], threshold_rappen: int,
                     total_value_rappen: int) -> dict:
    """H-310b: Saldo der Handelsliste (Summe der aufgefuehrten Umschichtungen)
    und dessen Gegenposten: die Umschichtungen unter der Anzeigeschwelle, je
    Position mit Betrag. Saldo + nicht aufgefuehrt = Rest (0 = ausgeglichen)."""
    saldo = sum(int(t.get("rebalance_amount_rappen") or 0) for t in trades)
    below = [{"product_name": e.get("product_name"), "rebalance_amount_rappen": int(e.get("rebalance_amount_rappen") or 0)}
             for e in omitted if int(e.get("rebalance_amount_rappen") or 0)]
    below_total = sum(item["rebalance_amount_rappen"] for item in below)
    return {"saldo_rappen": saldo, "unter_schwelle_rappen": below_total, "rest_rappen": saldo + below_total,
            "schwelle_rappen": int(threshold_rappen), "basis_total_rappen": int(total_value_rappen),
            "unter_schwelle": below}


REASON_RESERVE_BASIS_MISSING = "HANDOFF_RESERVE_BASIS_MISSING"
REASON_RESERVE_BASIS_INVALID = "HANDOFF_RESERVE_BASIS_INVALID"


class HandoffReserveBasisError(HoldingsValuationIncompleteError):
    """C-H283-K02-01: die Reserve des Laufs ist nicht belegt -- keine
    ausfuehrungsnahe Handelsliste (sonst wuerde die Liquiditaet investiert)."""


def _strategy_reserve_rappen(payload: dict) -> int:
    """K-02: Liquiditaetsreserve des Laufs = Beratungsvermoegen minus
    investierbare Strategiebasis (N-858-11).

    C-H283-K02-01 (Codex): fail-closed. Fehlt eine der beiden Angaben, ist die
    Reserve unbekannt -- frueher galt still 0, und die Handelsliste konnte die
    gesamte Liquiditaet wieder investieren. Es gibt keine versionierte
    Lauf-Semantik, die "keine Reserve" belegt; deshalb sperrt auch das Fehlen
    beider Angaben. Inkonsistente Werte (negativ, investierbar > Beratung)
    sperren ebenso. Ein neuer Lauf der Strategie traegt beide Angaben.

    S-01 (Codex H-284/H-287): Geldbetraege werden nicht ueber ``int()``
    repariert. ``int(True)`` ist 1 (100 - True ergab 99 Rappen Reserve),
    ``int(70.9)`` schneidet ab, ``int("70")`` liest Text. Beide Felder muessen
    exakt ``int`` sein (``bool`` ausgeschlossen) -- so schreibt sie
    ``build_recommendation_payload_from_run`` im selben Prozess; der Payload
    wird nie aus JSON gelesen, ein ganzzahliger Float ist dort kein
    Bestandsformat und sperrt deshalb ebenfalls typisiert.
    """
    advisory = payload.get("advisory_wealth_rappen")
    investable = payload.get("investable_advisory_wealth_rappen")
    if advisory is None or investable is None:
        raise HandoffReserveBasisError(
            f"{REASON_RESERVE_BASIS_MISSING}: Die Liquiditätsreserve dieses Laufs ist nicht belegt "
            "(Beratungsvermögen oder investierbare Basis fehlt). Bitte die Anlagestrategie neu "
            "berechnen und publizieren.",
            reason_code=REASON_RESERVE_BASIS_MISSING,
        )
    if (
        type(advisory) is not int or type(investable) is not int
        or advisory < 0 or investable < 0 or investable > advisory
    ):
        raise HandoffReserveBasisError(
            f"{REASON_RESERVE_BASIS_INVALID}: Die Angaben zur Liquiditätsreserve sind nicht verwertbar "
            "(kein ganzer, nicht negativer Rappenbetrag oder investierbare Basis grösser als das "
            "Beratungsvermögen). Bitte die Anlagestrategie neu berechnen und publizieren.",
            reason_code=REASON_RESERVE_BASIS_INVALID,
        )
    return advisory - investable


def snapshot_json_and_sha256(trades: list[dict]) -> tuple[str, str]:
    """HANDOFF-INTEGRITY-001: gespeicherte Bytes und ihr Hash -- dieselbe
    Serialisierung fuer Vorschau und Weiterleitung."""
    snapshot_json = json.dumps(trades, ensure_ascii=False)
    return snapshot_json, hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()


def _isin_by_product_id(db: Session, product_ids: list) -> dict:
    ids = sorted({str(pid) for pid in product_ids if pid})
    if not ids:
        return {}
    rows = db.query(Product.id, Product.isin).filter(Product.id.in_(ids)).all()
    return {row.id: str(row.isin).strip() for row in rows if row.isin and str(row.isin).strip()}


def _snapshot_trade(entry: dict, isin_by_product: dict) -> dict:
    """Kuratierte Tradezeile plus die vorhandenen Instruktionsfelder."""
    trade = {field: entry.get(field) for field in _SNAPSHOT_TRADE_FIELDS}
    source = dict(entry)
    # Quellfelder des Live-Rebalancings auf die Instruktionsnamen abbilden;
    # ein explizit geliefertes Feld hat Vorrang.
    if source.get("custody_account_id") is None and source.get("holding_custody_account_number"):
        source["custody_account_id"] = source.get("holding_custody_account_number")
    if source.get("isin") is None and isin_by_product.get(str(entry.get("product_id"))):
        source["isin"] = isin_by_product[str(entry.get("product_id"))]
    for field in _SNAPSHOT_INSTRUCTION_FIELDS:
        value = source.get(field)
        if value is not None and value != "":
            trade[field] = value
    missing = [field for field in _REQUIRED_INSTRUCTION_FIELDS if field not in trade]
    # K3 / N-937-07: ein Titel ausserhalb der Empfehlung ist nie ausfuehrbar --
    # ausdruecklich, nicht nur weil Instruktionsfelder fehlen.
    external = entry.get("holding_origin") == ORIGIN_EXTERNAL
    trade["instruction_kind"] = (
        INSTRUCTION_KIND_RECOMMENDATION if missing or external else INSTRUCTION_KIND_EXECUTABLE
    )
    trade["missing_instruction_fields"] = missing
    return trade


def _normalized_recipient(name: str | None) -> str:
    return " ".join(str(name or "").split()).casefold()


def handoff_business_key_hash(
    *, mandate_id: str, run_id: str, trades: list[dict], total_value_rappen: int, recipient_name: str,
) -> str:
    """HANDOFF-IDEMPOTENCY-001: SHA-256 der fachlichen Identitaet einer
    Weiterleitung -- Mandat, Run, kanonischer Trade-Snapshot, Live-Total und
    (normalisierter) Empfaenger. Ein identischer Retry ergibt denselben
    Schluessel; jede fachliche Aenderung einen neuen."""
    payload = {
        "schema": "PortfolioHandoffBusinessKeyV1",
        "mandate_id": str(mandate_id),
        "recommendation_run_id": str(run_id),
        "live_total_value_rappen": int(total_value_rappen),
        "recipient": _normalized_recipient(recipient_name),
        "trades": trades,
    }
    return evidence_hash(payload, scheme=SCHEME_V1_STR_DEFAULT)
