"""H-292 BT-07 / Entscheid D5: Pflichthinweise des Strategie-Backtests.

Owner-/Rechtsfreigabe ausstehend: der Wortlaut ALLER Texte in diesem Modul
ist ein Vorschlag (H-292, 21.12.2026) und muss von Owner und Recht/Compliance
freigegeben werden. Liste und Status: ``docs/compliance/backtest-hinweise.md``.
Texte nur hier aendern (eine Quelle fuer PDF, JSON und App).

Die Hinweise haengen vom Backtest-Ergebnis ab:

* simuliert / hypothetisch und «frühere Wertentwicklung» -- immer;
* vor/nach Gebühren (D2): «nach Gebühren gemäss Vereinbarung» nur, wenn das
  Ergebnis die Kosten aus der Gebührenvereinbarung des Mandats traegt
  (``fee_basis == "fee_agreement"``); ohne Vereinbarung kein «Netto»;
* Waehrung (D1): «in <Währung> umgerechnet, Währungsrisiko ungesichert», wenn
  das Ergebnis die Umrechnung belegt (``return_currency`` und
  ``fx_conversion.converted_currencies``); ohne Beleg wird die fehlende
  Umrechnung offen genannt;
* Aufloesung (jaehrlich/taeglich) und Basis des maximalen Verlusts.
"""
from __future__ import annotations

from typing import Any, Mapping

from core.presentation_rounding import format_bps_as_pct

# --- Owner-/Rechtsfreigabe ausstehend (D5) ----------------------------------
NOTICE_SIMULATED = (
    "Simulierte, hypothetische Wertentwicklung auf Basis historischer "
    "Indexdaten – keine tatsächlich erzielte Rendite."
)
NOTICE_PAST_PERFORMANCE = (
    "Frühere Wertentwicklung ist kein verlässlicher Indikator für künftige Ergebnisse."
)
NOTICE_GROSS = "Wertentwicklung vor Gebühren (brutto)."
NOTICE_NET_AGREEMENT = (
    "Wertentwicklung nach Gebühren gemäss Vereinbarung ({fee} p.a.); "
    "die Wertentwicklung vor Gebühren steht im Kostenvergleich."
)
# Nur App/JSON (Beraterwerkzeug): das Kunden-PDF zeigt ohne Vereinbarung
# ausschliesslich Brutto-Werte (Owner-Entscheid 21.12. zu D2, strikt).
NOTICE_ASSUMED_COSTS = (
    "Wertentwicklung nach angenommenen Kosten von {fee} p.a.; eine "
    "Gebührenvereinbarung ist nicht hinterlegt (Kunden-PDF: vor Gebühren)."
)
NOTICE_CURRENCY_CONVERTED = "Renditen in {ccy} umgerechnet, Währungsrisiko ungesichert."
NOTICE_CURRENCY_NATIVE = "Renditen in {ccy}, keine Währungsumrechnung erforderlich."
NOTICE_CURRENCY_UNCONVERTED = (
    "Renditen der Indexdaten ohne Umrechnung in {ccy}; Währungseffekte sind nicht berücksichtigt."
)
NOTICE_RESOLUTION_ANNUAL = "Auflösung: Jahresrenditen je Kalenderjahr."
NOTICE_RESOLUTION_DAILY = "Auflösung: tägliche Schlusskurse."
NOTICE_DRAWDOWN_ANNUAL = (
    "Maximaler Verlust auf Jahresendwerten berechnet; Verluste innerhalb eines "
    "Jahres sind nicht erfasst und können grösser sein."
)
NOTICE_DRAWDOWN_DAILY = "Maximaler Verlust auf Tageswerten berechnet."
# --- Ende Owner-/Rechtsfreigabe ausstehend ----------------------------------

FEE_BASIS_AGREEMENT = "fee_agreement"

NOTICE_KEYS = ("simulated", "past_performance", "costs", "currency", "resolution", "drawdown_basis")


def required_notices(
    *,
    currency: str,
    resolution_used: str | None,
    strategy_fee_bps: int | None = 0,
    fee_basis: str | None = None,
    return_currency: str | None = None,
    converted_currencies: list | tuple | None = None,
) -> list[dict[str, str]]:
    """Pflichthinweise in fester Reihenfolge (``NOTICE_KEYS``) als
    ``[{"key", "text"}]``."""
    ccy = str(currency or "CHF").upper()
    fee = max(0, int(strategy_fee_bps or 0))
    if fee > 0 and fee_basis == FEE_BASIS_AGREEMENT:
        costs = NOTICE_NET_AGREEMENT.format(fee=format_bps_as_pct(fee, decimals=2))
    elif fee > 0:
        costs = NOTICE_ASSUMED_COSTS.format(fee=format_bps_as_pct(fee, decimals=2))
    else:
        costs = NOTICE_GROSS
    if return_currency and str(return_currency).upper() == ccy:
        currency_text = (
            NOTICE_CURRENCY_CONVERTED if converted_currencies else NOTICE_CURRENCY_NATIVE
        ).format(ccy=ccy)
    else:
        currency_text = NOTICE_CURRENCY_UNCONVERTED.format(ccy=ccy)
    daily = str(resolution_used or "annual") == "daily"
    return [
        {"key": "simulated", "text": NOTICE_SIMULATED},
        {"key": "past_performance", "text": NOTICE_PAST_PERFORMANCE},
        {"key": "costs", "text": costs},
        {"key": "currency", "text": currency_text},
        {"key": "resolution", "text": NOTICE_RESOLUTION_DAILY if daily else NOTICE_RESOLUTION_ANNUAL},
        {"key": "drawdown_basis", "text": NOTICE_DRAWDOWN_DAILY if daily else NOTICE_DRAWDOWN_ANNUAL},
    ]


def required_notices_for_result(result: Mapping[str, Any], *, currency: str) -> list[dict[str, str]]:
    """Pflichthinweise zu einem ``run_strategy_backtest``-Ergebnis."""
    fx = result.get("fx_conversion") or {}
    return required_notices(
        currency=currency,
        resolution_used=result.get("resolution_used"),
        strategy_fee_bps=result.get("strategy_fee_bps"),
        fee_basis=result.get("fee_basis"),
        return_currency=result.get("return_currency"),
        converted_currencies=fx.get("converted_currencies") if isinstance(fx, Mapping) else None,
    )
