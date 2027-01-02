"""K1 / E2E-03: FX im Allokations-Pruefwert nur ueber die effektiven Kurse.

Vorher band ``canonical_model_signature`` die ``basis_id`` -- den
Fingerabdruck der GANZEN Kurstabelle -- in den ``input_snapshot_hash``. Jede
Kursaenderung, auch GBP/JPY bei einem reinen CHF-Mandat, machte alle
gespeicherten und publizierten Allokationen veraltet.

Ab Snapshot-Version ``INPUT_SNAPSHOT_VERSION_FX_EFFECTIVE`` wird der
Projektionskontext vor dem Hash auf die Freshness-Sicht reduziert:
Zielwaehrung, ``uses_versioned_defaults`` und ``effective_rates_x1e8`` der
tatsaechlich verwendeten Waehrungen. ``basis_id`` bleibt Provenienz in den
Signaturen/Snapshots, ist aber kein Rechen-Input: die Engine liest aus der
Kursquelle nur ``cross_rate(ccy, ziel)`` fuer genau diese Waehrungen.
Dasselbe gilt fuer die FX-Evidence des Vorsorge-Transfer-Snapshots in der
Foundation (dort zusaetzlich ohne die daraus abgeleiteten snapshot_hash/-id).

Stdlib-Blatt (architecture ratchets, FAN_OUT_EXEMPT_LEAVES).
"""
from __future__ import annotations

import json
from typing import Any

INPUT_SNAPSHOT_VERSION_FX_EFFECTIVE = "strategy_inputs_v5_fx_effective_rates"
PENSION_LEDGER_SNAPSHOT_KEY = "pension_transfer_ledger_snapshot"


def fx_signature_freshness_view(signature: Any) -> Any:
    if not isinstance(signature, dict):
        return signature
    return {key: value for key, value in signature.items() if key != "basis_id"}


def fx_freshness_projection_context(projection_context: Any) -> Any:
    """Projektionskontext ohne tabellenweite FX-Provenienz (Original bleibt)."""
    if not isinstance(projection_context, dict):
        return projection_context
    view = dict(projection_context)
    if "fx_basis" in view:
        view["fx_basis"] = fx_signature_freshness_view(view["fx_basis"])
    foundation = view.get("external_foundation_projection")
    key = PENSION_LEDGER_SNAPSHOT_KEY
    if isinstance(foundation, dict) and isinstance(foundation.get(key), dict):
        snapshot = {
            name: value for name, value in foundation[key].items()
            if name not in {"snapshot_hash", "snapshot_id"}
        }
        snapshot["fx_evidence"] = fx_signature_freshness_view(snapshot.get("fx_evidence"))
        view["external_foundation_projection"] = {**foundation, key: snapshot}
    return view


def used_foreign_currencies(projection_context: Any) -> list[str]:
    """Verwendete Nicht-CHF-Waehrungen laut gebundener FX-Signatur."""
    signature = (projection_context or {}).get("fx_basis") if isinstance(projection_context, dict) else None
    rates = signature.get("effective_rates_x1e8") if isinstance(signature, dict) else None
    return sorted({
        str(item[0]).upper() for item in rates or []
        if isinstance(item, (list, tuple)) and item
    } - {"CHF"})


STALE_INPUTS_MESSAGE = (
    "Die gespeicherte Soll-Allokation ist veraltet: Vermögen, Cashflows oder Ziele haben sich seit "
    "der Berechnung geändert. Bitte Strategie neu berechnen; alte Targets werden nicht mit einer "
    "aktuellen Analyse kombiniert."
)
STALE_BASIS_UPDATED_MESSAGE = (
    "Die gespeicherte Soll-Allokation ist veraltet: Berechnungsgrundlage aktualisiert (Wechselkurs-"
    "Bindung seit diesem Update nur noch über die verwendeten Kurse) -- bitte neu berechnen."
)


def predates_fx_effective_hash(effective_constraints_json: Any) -> bool:
    """N-913-02: vor K1 erzeugte Engine-Allokation (v4-Pruefwert inkl. tabellen-
    weiter basis_id)? Erkennbar an der gespeicherten Modellbasis ohne die mit K1
    eingefuehrte Property-Gate-Bindung. Ohne Modellbasis (manuell): unbekannt."""
    try:
        constraints = json.loads(effective_constraints_json or "")
    except (TypeError, ValueError):
        return False
    basis = constraints.get("optimization_model_basis") if isinstance(constraints, dict) else None
    return isinstance(basis, dict) and "property_advanced_features" not in basis


class StaleAllocationReason(str):
    """KN-B / E2E2-05: Veraltet-Meldung mit maschinenlesbarer Ursache --
    ``kind`` ("fx_rate", "calculation_basis", "inputs", "mortality_table",
    "household") und
    ``currencies``; beim Tafelgrund zusaetzlich ``cause_text``."""


def _stale_reason(text: str, kind: str, currencies: Any = ()) -> StaleAllocationReason:
    reason = StaleAllocationReason(text)
    reason.kind = kind
    reason.currencies = tuple(currencies)
    return reason


def stale_allocation_message(fx_changed: list[str], predates_v5: bool) -> StaleAllocationReason:
    """Wahre Ursache einer Veraltung: relevanter Kurs, einmaliger Uebergang
    v4 -> v5 oder Eingaben."""
    if fx_changed:
        return _stale_reason(
            f"Die gespeicherte Soll-Allokation ist veraltet: Wechselkurs {', '.join(fx_changed)} seit der "
            "Berechnung geändert. Bitte Strategie neu berechnen; alte Targets werden nicht mit einer "
            "aktuellen Analyse kombiniert.",
            "fx_rate", fx_changed,
        )
    if predates_v5:
        return _stale_reason(STALE_BASIS_UPDATED_MESSAGE, "calculation_basis")
    return _stale_reason(STALE_INPUTS_MESSAGE, "inputs")


def mortality_table_stale_message(cause_text: str | None) -> StaleAllocationReason | None:
    """H-310 «bfs»: Veraltung, weil die Sterbetafel seit der Berechnung
    aktualisiert wurde (Ursachentext aus services.mortality.horizon); None
    ohne Tafelgrund."""
    if not cause_text:
        return None
    reason = _stale_reason(
        f"Die gespeicherte Soll-Allokation ist veraltet: {cause_text}. Bitte Strategie neu "
        "berechnen; alte Targets werden nicht mit einer aktuellen Analyse kombiniert.",
        "mortality_table",
    )
    reason.cause_text = cause_text
    return reason


# H-318c P2-9: Schluessel des Zeilen-Pruefwerts (Vermoegen, Cashflows, Ziele,
# Zufluesse ohne Projektionskontext) in ``effective_constraints_json``. Damit
# nennt ein typisierter Horizontgrund (Tafel, Personen) gleichzeitig
# geaenderte Eingaben mit, statt sie zu verdecken.
INPUT_ROWS_SNAPSHOT_KEY = "input_rows_snapshot_hash"
OTHER_INPUTS_CHANGED_TEXT = "zudem Vermögen, Cashflows oder Ziele geändert"


def input_rows_changed(stored_constraints: Any, current_rows_hash: str | None) -> bool:
    """Weicht der gespeicherte Zeilen-Pruefwert vom heutigen ab? Ohne
    gespeicherten Wert (Allokation vor H-318c, manuell): keine Aussage (False)."""
    stored = stored_constraints.get(INPUT_ROWS_SNAPSHOT_KEY) if isinstance(stored_constraints, dict) else None
    return bool(stored) and bool(current_rows_hash) and stored != current_rows_hash


def typed_stale_message(causes: Any, *, other_inputs_changed: bool = False) -> StaleAllocationReason | None:
    """H-310/H-318c: Veraltung mit typisierten Gruenden ``[(kind, text)]``
    (Sterbetafel, Personen des Horizonts); alle Gruende werden genannt, die
    Art ist die des ersten. Geaenderte Eingaben daneben (P2-9) stehen als
    Zusatz. None ohne typisierten Grund."""
    causes = [(str(kind), str(text)) for kind, text in (causes or ()) if text]
    if not causes:
        return None
    texts = [text for _kind, text in causes]
    if other_inputs_changed:
        texts.append(OTHER_INPUTS_CHANGED_TEXT)
    cause_text = "; ".join(texts)
    reason = _stale_reason(
        f"Die gespeicherte Soll-Allokation ist veraltet: {cause_text}. Bitte Strategie neu "
        "berechnen; alte Targets werden nicht mit einer aktuellen Analyse kombiniert.",
        causes[0][0],
    )
    reason.cause_text = cause_text
    reason.kinds = tuple(kind for kind, _text in causes) + (("inputs",) if other_inputs_changed else ())
    return reason


# H-318c (unbestaetigter Befund «foundation/legacy»): ein Pruefwert der beiden
# aeltesten Varianten bindet weder Projektionskontext noch Tafel oder
# Personen -- nie still frisch, sondern mit diesem Grund veraltet.
UNBOUND_PROJECTION_CAUSE = (
    "Berechnungsgrundlage aktualisiert (diese ältere Berechnung band Planungshorizont, "
    "Sterbetafel und Wechselkurse nicht)"
)


def unbound_projection_stale_message() -> StaleAllocationReason:
    reason = _stale_reason(
        f"Die gespeicherte Soll-Allokation ist veraltet: {UNBOUND_PROJECTION_CAUSE} -- bitte neu berechnen.",
        "calculation_basis",
    )
    reason.cause_text = UNBOUND_PROJECTION_CAUSE
    return reason


# KN-B / E2E2-05: Ursachen einer Veraltung fuer die Status-APIs (Publikation,
# Envelope). Schluessel: Ursachenart der Allokationspruefung bzw. die
# Abhaengigkeitsart der Invalidierung (models/snapshots.DEPENDENCY_SOURCES).
FRESHNESS_CAUSE_TEXTS = {
    "fx_rate": "Wechselkurs geändert",
    "calculation_basis": "Berechnungsgrundlage aktualisiert",
    "inputs": "Vermögen, Cashflows oder Ziele geändert",
    "mortality_table": "Sterbetafel aktualisiert – Planungshorizont neu berechnen",
    "household": "Personen- oder Partnerdaten geändert – Planungshorizont neu berechnen",
    "longevity_quantile": "Planungsstandard der Lebensdauer geändert – Planungshorizont neu berechnen",
    "client": "Stammdaten des Kunden geändert",
    "mandate": "Mandatsdaten geändert",
    "planning": "Planungsannahmen geändert",
    "goals": "Ziele geändert",
    "goal_revisions": "Ziele geändert",
    "goal_transitions": "Ziele geändert",
    "cashflows": "Cashflows geändert",
    "wealth_inflows": "Vermögenszuflüsse geändert",
    "positions": "Vermögen geändert",
    "run_holdings": "Bestände der Empfehlung geändert",
    "risk": "Risikoprofil geändert",
    "risk_overrides": "Risikoprofil geändert",
    "risk_signoffs": "Risikoprofil geändert",
    "risk_plausibility": "Risikoprofil geändert",
    "coverage_attestations": "Deckungsnachweis geändert",
    "preference": "Nachhaltigkeitspräferenz geändert",
    "constraints": "Restriktionen oder Bandbreiten geändert",
    "cma": "Kapitalmarktannahmen geändert",
    "optimizer_policy": "Hausmeinung geändert",
    "cma_policy": "Hausmeinung geändert",
    "cma_policy_components": "Hausmeinung geändert",
    "cma_policy_approvals": "Hausmeinung geändert",
    "building_blocks": "Hausmeinung geändert",
    "benchmark": "Hausmeinung geändert",
    "product_evidence": "Produktnachweis abgelaufen, widerrufen oder ersetzt",
    # PK-33: services.mandate_fee_agreements.approve_agreement
    "fee_agreement": "Gebührenvereinbarung des Mandats freigegeben – Kosten neu berechnen",
    # PK-33c/d (A1197b P2-3, A1197c P2-2): die Fassung der Berechnung gilt am
    # Stichtag nicht mehr (Abloesung oder Ablauf; der konkrete Grund steht im
    # ``cause_text`` der Meldung, dies ist nur der Rueckfall der Statusanzeige).
    "fee_agreement_version": "Fassung der Gebührenvereinbarung der Berechnung gilt nicht mehr – Strategie neu berechnen",
}
# PK-33d (A1197c P2-2): der Grund ist der Verweistext der Fassung (EINE Quelle
# mit Kostenausweis und Backtest, ``core.customer_terms.
# fee_agreement_version_reference``): «andere Fassung» nur, wenn eine gilt;
# nach einem Ablauf ohne Nachfolgerin «seither gilt die Firmenvorgabe».
FEE_AGREEMENT_STALE_MESSAGE = "Die gespeicherte Soll-Allokation ist veraltet. {cause}. Bitte Strategie neu berechnen."
# PK-33e (A1197d P1-1): ohne Firmenvorgabe hilft eine Neuberechnung nicht -- die
# Meldung endet mit dem Grund (dieser nennt die einzige Anweisung).
FEE_AGREEMENT_STALE_NO_DEFAULT = "Die gespeicherte Soll-Allokation ist veraltet. {cause}."
FEE_AGREEMENT_STALE_CAUSE = "Seit der Berechnung gilt eine andere Fassung der Gebührenvereinbarung des Mandats"


def fee_agreement_stale_message(cause: str | None = None, *, recompute: bool = True,
                                customer_cause: str | None = None) -> StaleAllocationReason:
    """PK-33c/d (A1197b P2-3, A1197c P2-2): Veraltung durch einen Fassungswechsel
    oder das Ende der Gebuehrenvereinbarung (``core.fee_agreement.
    fee_agreement_drift_state``); ``cause`` = Verweistext ohne Schlusspunkt.
    ``cause_text`` traegt den Grund ohne Anweisung (Kundendokumente; ``customer_cause``,
    wenn der Grund selbst eine Anweisung an den Berater nennt). PK-33e: ohne
    Firmenvorgabe (``recompute`` False) keine Anweisung «neu berechnen»."""
    text = str(cause or FEE_AGREEMENT_STALE_CAUSE).strip().rstrip(".")
    template = FEE_AGREEMENT_STALE_MESSAGE if recompute else FEE_AGREEMENT_STALE_NO_DEFAULT
    reason = _stale_reason(template.format(cause=text), "fee_agreement_version")
    reason.cause_text = str(customer_cause).strip().rstrip(".") if customer_cause else text
    return reason


def freshness_cause(kind: str, currencies: Any = (), text: str | None = None) -> dict:
    """Eine Ursache als ``{kind, text, currencies}``; bei Kursen mit Waehrung
    ("Wechselkurs USD geändert"); ``text`` = konkreter Ursachentext (H-310:
    Sterbetafel mit Periode)."""
    codes = sorted({str(code).upper() for code in currencies or ()})
    if not text and kind == "fx_rate" and codes:
        text = f"Wechselkurs {', '.join(codes)} geändert"
    elif not text:
        text = FRESHNESS_CAUSE_TEXTS.get(kind, "Beratungsdaten geändert")
    return {"kind": kind, "text": text, "currencies": codes}


__all__ = [
    "FEE_AGREEMENT_STALE_CAUSE",
    "FEE_AGREEMENT_STALE_MESSAGE",
    "FRESHNESS_CAUSE_TEXTS",
    "StaleAllocationReason",
    "fee_agreement_stale_message",
    "freshness_cause",
    "mortality_table_stale_message",
    "INPUT_ROWS_SNAPSHOT_KEY",
    "input_rows_changed",
    "typed_stale_message",
    "unbound_projection_stale_message",
    "predates_fx_effective_hash",
    "stale_allocation_message",
    "INPUT_SNAPSHOT_VERSION_FX_EFFECTIVE",
    "fx_freshness_projection_context",
    "fx_signature_freshness_view",
    "used_foreign_currencies",
]
