"""ADR-014, Schritt 8 (letzter Schritt): House-Matrix/Tilt-Cluster, extrahiert
aus `services/portfolio_engine.py` (God-Modul-Split, Welle 3.2).

Reine Datei-Grenz-Verschiebung, 0 Zeilen Fachlogik-Aenderung: die 24
Funktionen unten sind Byte-fuer-Byte-Kopien ihrer vormaligen Definitionen in
`portfolio_engine.py`. Extraktion per Python-`ast`-Funktions-Span-Analyse
(nicht per Zeilennummer-Heuristik) durchgefuehrt -- diese Methode wurde
eingefuehrt, nachdem zwei fruehere Schritte (5 und 7) durch manuelle
Zeilennummer-Grenzen echte Fehler produzierten (Schritt 5: 2 unbeteiligte
Payload-Bau-Funktionen versehentlich mitgeloescht, weil Kontiguitaet
faelschlich angenommen wurde; Schritt 7: ein Kontiguitaets-Scan, der nur
`def`-Zeilen prueft, uebersah Import-Re-Export-Bloecke aus Schritten 3+5,
die mitten im geplanten Loeschbereich standen). Beide wurden vom
Golden-Snapshot-Test sofort gefangen, zurueckgesetzt und korrekt neu gemacht.

Dies ist laut ADR-014 der am staerksten verflochtene Cluster ("Hoch"-Risiko):
1. `_apply_goal_and_reserve_tilts` ruft direkt in den Reserve-Cluster
   (`_compute_reserve_for_inputs`, Schritt 4) -- die zentrale Cross-Bucket-
   Bruecke Reserve -> House-Matrix.
2. `_build_sub_allocations`/`_apply_illiquid_cap`/
   `_enrich_sub_allocations_with_risk` werden im Haupt-Orchestrator
   `generate_target_allocation` in einer 3-stufigen Risk-Budget-
   Eskalationskaskade mit unterschiedlichen Zwischenzustaenden aufgerufen
   (verifiziert: je 3 Call-Sites in der Kaskade + 1 weiterer in
   `build_target_payload_from_allocation`, insgesamt 4).
3. Zwei Namen (`_house_matrix_or_default`, `_baseline_target_bands`) werden
   extern importiert -- nicht nur von `services/backtest_ab.py` (ADR-014s
   eigene Liste), sondern auch von `routers/wealth.py`
   (`calculate_max_pension_spending`), das zusaetzlich `_build_sub_allocations`,
   `_enrich_sub_allocations_with_risk` und `_building_block_risky_map` direkt
   importiert -- ein Fund, der beim Draften dieses Schritts gemacht wurde,
   nicht im urspruenglichen ADR-014 gelistet.

Kontiguitaets-Scan (per `ast`, ueber den gesamten Bereich Zeile 613-2492 vor
dieser Extraktion): die 24 Zielfunktionen liegen NICHT als ein Block, sondern
mit mehreren bereits bekannten Interlopern/Re-Exports durchsetzt, die
bewusst UNVERAENDERT in `portfolio_engine.py` bleiben: `_resolve_jurisdiction_
context` (CORE), die Re-Export-Bloecke aus Schritt 3 (CMA) und Schritt 5
(MC-Simulation), diverse Payload-Bau/Goal-Metadaten-Funktionen (Schritt 7,
z.B. `_goal_hardness_key`, `_goal_projection_years`) sowie mehrere CORE-
Referenzdaten-Bootstrap-Funktionen (u.a. `_ensure_runtime_reference_data_ch`,
die zwei der von House-Matrix-bezogenen Text-Scan-Tests gepruefte
Literal-Bloecke enthaelt -- siehe unten). Die AST-Span-Methode extrahiert
exakt die 24 Ziel-`def`s unabhaengig davon, was dazwischen steht.

Text-Scan-Test-Pruefung (Lektion aus Schritt 5/6/7): 5 Testdateien wurden
identifiziert, die `portfolio_engine.py` als Roh-Text lesen und Muster mit
House-Matrix-Bezug pruefen (`test_bb_risky_fractions_audit.py`,
`test_house_matrix_risk_budget_consistency.py`,
`test_house_matrix_yaml_loader.py`, `test_liquidity_cascade_warning.py`,
`test_liquidity_hard_cap_in_fallback.py`). Alle 5 wurden verifiziert: ihre
geprueften String-Muster (`building_blocks = [`,
`_normalize_house_matrix_defaults([`, `_SAA_LIQUIDITY_HARD_CAP_BPS: int = 300`,
`hard_capped = max(`, etc.) liegen ausschliesslich in
`_ensure_runtime_reference_data_ch` (CORE, Referenzdaten-Bootstrap) oder im
Haupt-Orchestrator `generate_target_allocation` -- BEIDE bleiben unveraendert
in `portfolio_engine.py`. Keine dieser 5 Testdateien ist von dieser
Extraktion betroffen (false positives beim initialen breiten Grep).

Zirkular-Import-Haertung (identisches Muster zu den Schritten 1-7): CORE-
Namen aus `services.portfolio_engine` (`_norm_text`, `_bucket_key`,
`_coerce_band_bps`, `BUCKET_LABELS`, `BUCKET_FIELDS`,
`_normalize_preferences`,
`ALLOWED_HOUSE_MATRIX_PROFILES`, `_ILLIQUID_SUB_ASSET_CLASSES`,
`_SAA_LIQUIDITY_HARD_CAP_BPS`, `_bps`) sowie bereits extrahierte
Cross-Cluster-Namen (`_goal_hardness_key`/`_goal_projection_years` aus
Schritt 7, `_resolve_home_equity_label` aus Schritt 3,
`_compute_reserve_for_inputs` aus Schritt 4 -- alle ueber den bestehenden
Re-Export von `services.portfolio_engine` erreichbar) werden function-local
(lazy) importiert, NIE auf Modul-Ebene. `_ILLIQUID_SUB_ASSET_CLASSES` ist
zwar eine Cluster-exklusiv genutzte Konstante (der fruehere Bucket-Satz
`DEFAULT_ASSET_RISKY_WEIGHTS_BPS` ist seit CCX P5 entfernt), bleibt aber bewusst in `portfolio_engine.py` (statt mitzuziehen)
-- geringeres Risiko fuer den hoechst-riskanten Schritt, per Lazy-Import
zurueckgeholt statt dupliziert.

Modelle (`HouseMatrix`, `BuildingBlock`, `OptimizerPolicy`),
`services.jurisdiction.*`-Funktionen/Konstanten und `database.new_uuid`
haengen NICHT von `services.portfolio_engine` ab und werden daher normal
auf Modul-Ebene importiert (kein Zyklus moeglich). `Goal`/`Mandate`/
`HouseMatrix` in reinen Typ-Hinweisen laufen ueber `from __future__ import
annotations` + `TYPE_CHECKING`, wo kein echter Laufzeit-Gebrauch vorliegt.
"""
from __future__ import annotations
from core.bucket_apportionment import largest_remainder  # PK-27
from core.risk_parameter_set import BUCKETS, ReferenceDataPackageMissing, assert_weights_investable, bucket_of, canonical_bucket_coefficients

import re
from collections.abc import Collection
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from database import new_uuid
from services.allocation_messages import (
    CONFLICT_BAND_REASON_MISSING,
    INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED,
    WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED,
    WARN_BAND_OUTSIDE_HOUSE_MATRIX,
    WARN_TARGET_ADJUSTED,
    WARN_TARGET_FALLBACK_RESET,
    format_message,
)
from models.allocation import BuildingBlock, HouseMatrix, OptimizerPolicy
from services.jurisdiction.de_seed import (
    DE_DEFAULT_BONDS_DURATION,
    DE_DEFAULT_EQUITIES_GEO,
    DE_DEFAULT_REALESTATE_MARKET,
)
from services.jurisdiction.resolve import (
    resolve_building_blocks_for_jurisdiction,
    resolve_home_bias_defaults,
)

if TYPE_CHECKING:
    from models.wealth import Goal


def _building_block_risky_map(
    db: Session,
    policy_id: str,
    investment_universe: str | None = None,
    jurisdiction: str | None = "CH",
) -> dict[tuple[str, str], int]:
    """Sprint B4 (2026-05-07): respektiert mandate.investment_universe.

    Wenn ein Universum gewaehlt ist und BuildingBlocks fuer dieses Universum
    existieren, werden NUR diese geladen. Sonst Fallback auf alle aktiven BBs
    (backwards-compat fuer bestehende Mandate ohne explizite Universum-Wahl).

    WP-A (2026-08-01, Risky-Fraction-Gewichtung jurisdiktions-bewusst):
    jurisdiction wird 1:1 an _building_block_rows_for_policy() durchgereicht,
    siehe dort fuer die CH-vs-Nicht-CH-Semantik.
    """
    from services.portfolio_engine import _norm_text

    rows = _building_block_rows_for_policy(db, policy_id, investment_universe, jurisdiction)
    return {
        (_norm_text(row.asset_class), _norm_text(row.sub_asset_class)): int(row.risky_fraction_bps or 0)
        for row in rows
    }


def _building_block_rows_for_policy(
    db: Session,
    policy_id: str,
    investment_universe: str | None = None,
    jurisdiction: str | None = "CH",
) -> list[BuildingBlock]:
    """Laedt die aktiven BuildingBlock-Zeilen einer Policy fuer die
    Risky-Fraction-Gewichtung.

    WP-A (2026-08-01, Risky-Fraction-Gewichtung jurisdiktions-bewusst):
    - jurisdiction in (None, "CH") (Default, Constraint 1 der Welle):
      EXAKT die heutige Query/Fallback-Logik -- KEIN BuildingBlock.jurisdiction-
      Filter, byte-identisch zum Bestandsverhalten (Golden-Snapshot-Beweis).
    - andere jurisdiction: delegiert an
      services.jurisdiction.resolve.resolve_building_blocks_for_jurisdiction(),
      damit die dortige Fail-Fast-Semantik (leeres Ergebnis fuer diese
      Jurisdiktion+Policy -> JurisdictionReferenceDataMissingError statt
      stillschweigend 0 oder — schlimmer — CH+DE gemischte Gewichte) auch
      fuer die tatsaechliche Risky-Fraction-Berechnung gilt, nicht nur fuer
      die bisherige isolierte Validierung in ensure_runtime_reference_data().
    """
    if jurisdiction in (None, "CH"):
        return resolve_building_blocks_for_jurisdiction(
            db,
            policy_id,
            "CH",
            investment_universe=investment_universe,
        )
    return resolve_building_blocks_for_jurisdiction(
        db, policy_id, jurisdiction, investment_universe=investment_universe,
    )


def _apply_band_preferences(
    bands: dict | None,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    reasoning: list[str],
    *,
    warnings: list[dict] | None = None,
    house_profile: str | None = None,
    score_bucket: int | None = None,
    policy_bound_keys: Collection[tuple[str, str]] = frozenset(),
) -> None:
    """Applies a bands override, keeping hard Bounds and Target Intent
    orthogonal (CERT-ALLOCATION-INTENT-001 / BAND-PARTIAL-OVERRIDE-001).

    `min_bps`/`max_bps` are independent hard constraints: they are validated
    against each other (0 <= min <= max <= 10000), NEVER against a stale
    baseline `target_bps` the advisor did not even send in this request. A
    bucket without an EXPLICIT `target_bps` in `bands` has no Target Intent
    at all -- its pre-existing `targets[bucket]` value is treated purely as
    a technical feasible seed (clamped into the possibly-narrowed bounds),
    not as a published Soll/preference. Whether the resulting bounds can
    actually be rebalanced to exactly 10000 bps is `_rebalance_to_total()`'s
    job (called by every real caller right after this function, and already
    raising its own clear error for a genuinely infeasible envelope) -- this
    function only applies the delta and the per-bucket sanity that is
    independent of what the OTHER buckets' bounds happen to be.

    A bucket WITH an explicit `target_bps` is a genuine advisor-stated Soft
    Preference and must itself respect that bucket's own (possibly just-
    overridden) bounds -- violating that is a real, reported conflict, never
    silently clamped away.

    BAND-OVERRIDE-DISCLOSURE-001 (Audit 2026-10-14):
    - F-BAND-1: die Bounds beim Eintritt sind die (policy-bereinigte)
      Hausmatrix-Bandbreite des Risikoprofils -- der Eignungsrahmen. Ein
      Berater-Band, das diesen Rahmen verlaesst, bleibt erlaubt, wird aber
      wie ``policy_band_clamp_notes()`` im Reasoning und -- falls
      ``warnings`` uebergeben -- als ``WARN_BAND_OUTSIDE_HOUSE_MATRIX``
      ausgewiesen.
    - F-BAND-3: ist der Bounds-Satz unerfuellbar, nennt der Fehler auf
      Deutsch, WELCHE Grenze vom Berater und welche aus der Hausmatrix
      stammt. ``_rebalance_to_total()`` wuerde fuer diesen Fall (Summe der
      Minima > 100 %; nachfolgende Schritte heben Minima nur an) ohnehin
      werfen, aber nur mit einem internen englischen Text. Exception-Typ
      bleibt ValueError.
    """
    from services.portfolio_engine import BUCKET_FIELDS, BUCKET_LABELS, _bucket_key, _coerce_band_bps

    if not bands:
        return
    house_minimums = {key: int(minimums[key]) for key in BUCKET_FIELDS}
    house_maximums = {key: int(maximums[key]) for key in BUCKET_FIELDS}
    advisor_min_buckets: set[str] = set()
    advisor_max_buckets: set[str] = set()
    applied = []
    explicit_target_buckets: set[str] = set()
    for raw_key, override in bands.items():
        bucket = _bucket_key(raw_key)
        if not bucket or not isinstance(override, dict):
            continue
        minimum = _coerce_band_bps(override.get("min_bps"))
        target = _coerce_band_bps(override.get("target_bps"))
        maximum = _coerce_band_bps(override.get("max_bps"))
        if minimum is not None:
            minimums[bucket] = minimum
            advisor_min_buckets.add(bucket)
        if maximum is not None:
            maximums[bucket] = maximum
            advisor_max_buckets.add(bucket)
        if target is not None:
            targets[bucket] = target
            explicit_target_buckets.add(bucket)
        applied.append(BUCKET_LABELS[bucket])
    if not applied:
        return

    # Hard bounds are orthogonal to Target Intent: per-bucket sanity,
    # independent of any target value and of what other buckets' bounds are
    # (spec Sec. 6.2). Cross-bucket sum-to-10000 feasibility is enforced by
    # `_rebalance_to_total()` downstream, where it belongs: that is the step
    # that actually needs the full bounds set to produce a concrete 10000-bps
    # allocation, and it already fails loudly (no silent fallback) if none
    # exists.
    # H-859-4/-5 (Pruefrunde #859): jede Grenze nennt ihre Herkunft
    # (Berater-Vorgabe, Mandats-Policy, Hausmatrix); alle Eingabefehler sind
    # AllocationInputError (Generate-Router: 422).
    policy_keys = frozenset(policy_bound_keys or ())

    def _bound_source(key: str, side: str) -> str:
        if key in (advisor_min_buckets if side == "min" else advisor_max_buckets):
            return "advisor"
        if (key, side) in policy_keys:
            return "policy"
        return "house"

    profile_text = (
        f" des Risikoprofils (Score {score_bucket if score_bucket is not None else '?'}, "
        f"{house_profile or 'unbekannt'})"
    )

    def _bound_phrase(key: str, side: str) -> str:
        source = _bound_source(key, side)
        word = "Minimum" if side == "min" else "Maximum"
        if source == "advisor":
            return f"Berater-{word}"
        if source == "policy":
            return f"{word} der Mandats-Policy"
        return f"Hausmatrix-{word}"

    for key in BUCKET_FIELDS:
        minimum, maximum = minimums[key], maximums[key]
        if minimum < 0 or maximum > 10000:
            raise AllocationInputError(
                f"Bandbreiten fuer {BUCKET_LABELS[key]} sind ungueltig: "
                f"Minimum {_band_pct(minimum)} % / Maximum {_band_pct(maximum)} % "
                "(zulaessig 0 % bis 100 %)."
            )
        if minimum > maximum:
            # F-BAND-3: benennen, woher jede der beiden Grenzen stammt -- ein
            # "Min 500 / Max 0" fuer ein Minimum, das der Berater nie gesetzt
            # hat, ist nicht nachvollziehbar.
            min_source = {
                "advisor": "das Berater-Minimum",
                "policy": "das Minimum der Mandats-Policy",
                "house": "das Hausmatrix-Minimum des Risikoprofils",
            }[_bound_source(key, "min")]
            max_source = {
                "advisor": "dem Berater-Maximum",
                "policy": "dem Maximum der Mandats-Policy",
                "house": "dem Hausmatrix-Maximum des Risikoprofils",
            }[_bound_source(key, "max")]
            hint = ""
            if key not in advisor_min_buckets:
                hint = (
                    " Soll die Anlageklasse tiefer gewichtet oder ausgeschlossen "
                    "werden, ist auch das Minimum als Berater-Vorgabe zu setzen; "
                    "die Abweichung von der Hausmatrix wird dann offengelegt."
                )
            raise AllocationInputError(
                f"Bandbreiten fuer {BUCKET_LABELS[key]} sind nicht vereinbar: "
                f"{min_source} von {_band_pct(minimum)} % liegt ueber "
                f"{max_source} von {_band_pct(maximum)} %.{hint}"
            )

    # A bucket with an EXPLICIT Target Intent must itself respect that same
    # bucket's bounds -- a real advisor-stated conflict, reported as such.
    # H-859-4: vorher "Min 6000 / Ziel 8000 / Max 7500" (rohe bps, ohne
    # Herkunft, 409).
    for key in BUCKET_FIELDS:
        if key not in explicit_target_buckets:
            continue
        target = int(targets[key])
        if minimums[key] <= target <= maximums[key]:
            continue
        side = "max" if target > maximums[key] else "min"
        bound = maximums[key] if side == "max" else minimums[key]
        source = _bound_source(key, side)
        direction = "ueber dem" if side == "max" else "unter dem"
        word = "Maximum" if side == "max" else "Minimum"
        if source == "advisor":
            hint = f" Ziel und Berater-{word} widersprechen sich; bitte eines davon anpassen."
        else:
            hint = (
                f" Fuer eine bewusste Abweichung das {word} als Berater-Vorgabe "
                "mitsetzen; die Abweichung wird dann offengelegt."
            )
        raise AllocationInputError(
            f"Das Berater-Ziel fuer {BUCKET_LABELS[key]} von {_band_pct(target)} % "
            f"liegt {direction} {_bound_phrase(key, side)} von {_band_pct(bound)} %"
            f"{profile_text if source == 'house' else ''}.{hint}"
        )

    # F-BAND-3: cross-bucket envelope, explained in German with provenance
    # (same ValueError type; see docstring for why this is no new rule).
    _raise_if_band_envelope_infeasible(
        minimums,
        advisor_min_buckets=advisor_min_buckets,
        policy_min_buckets={key for key, side in policy_keys if side == "min"},
    )
    # H-859-2: fixierte Ziele + Minima der uebrigen Klassen ueber 100 %.
    raise_if_locked_targets_infeasible(
        targets, minimums, explicit_target_buckets,
        bucket_labels=BUCKET_LABELS,
        min_sources={key: _bound_phrase(key, "min") for key in BUCKET_FIELDS},
    )

    # Every OTHER bucket keeps no Target Intent at all: its carried-over
    # value is only a feasible seed for the deterministic rebalance every
    # caller runs afterwards, clamped into the (possibly narrowed) bounds so
    # it is itself a valid starting point -- never published as a Soll.
    for key in BUCKET_FIELDS:
        if key not in explicit_target_buckets:
            targets[key] = max(minimums[key], min(maximums[key], targets[key]))

    if explicit_target_buckets == set(BUCKET_FIELDS):
        # A FULL explicit Target Intent set is itself a complete allocation
        # and must sum to exactly 10000 bps (spec Sec. 6.3) -- unlike a
        # partial Soft Preference, which legitimately need not.
        total = sum(int(targets[key]) for key in BUCKET_FIELDS)
        if total != 10000:
            raise AllocationInputError(f"Mandatsspezifische Zielquoten muessen 100% ergeben (aktuell {total / 100:.2f}%).")
    reasoning.append("Mandatsspezifische Soll-Quoten und Bandbreiten werden als Simulations-Constraint beruecksichtigt.")

    # F-BAND-1: jede Mandatsbandbreite ausserhalb der Hausmatrix-Bandbreite
    # des Risikoprofils wird offengelegt (Muster policy_band_clamp_notes).
    deviations = advisor_band_house_deviations(bands, house_minimums, house_maximums)
    for deviation in deviations:
        reasoning.append(
            house_band_deviation_note(
                deviation, house_profile=house_profile, score_bucket=score_bucket,
            )
        )
        if warnings is not None:
            from services.allocation_messages import (
                WARN_BAND_OUTSIDE_HOUSE_MATRIX,
                format_message,
            )

            warnings.append(format_message(
                WARN_BAND_OUTSIDE_HOUSE_MATRIX,
                bucket_label=deviation["bucket_label"],
                mandate_min=_band_pct(deviation["mandate_min_bps"]),
                mandate_max=_band_pct(deviation["mandate_max_bps"]),
                house_min=_band_pct(deviation["house_min_bps"]),
                house_max=_band_pct(deviation["house_max_bps"]),
                profile_label=house_profile or "unbekannt",
                score_bucket=score_bucket if score_bucket is not None else "?",
            ))


def _band_pct(bps: int) -> str:
    return f"{int(bps) / 100:.2f}"


def _raise_if_band_envelope_infeasible(
    minimums: dict[str, int],
    *,
    advisor_min_buckets: set[str],
    policy_min_buckets: Collection[str] = (),
) -> None:
    """BAND-OVERRIDE-DISCLOSURE-001 (F-BAND-3): deutsche, bucket-genaue
    Erklaerung fuer einen unerfuellbaren Bounds-Satz.

    Eine Summe der Minima ueber 100 % laesst ``_rebalance_to_total()`` in
    jedem Fall scheitern -- alle nachfolgenden Schritte (Tilts, globale
    Caps/Floors, Reserve) heben Minima hoechstens an. Dort fehlt aber die
    Herkunft der Grenzen (Berater vs. Hausmatrix).

    Bewusst NICHT geprueft: Summe der Maxima unter 100 %. Die Liquiditaets-
    Obergrenze kann danach noch angehoben werden (Reserve-Normierung,
    Liquiditaets-Eskalation); eine Vorab-Pruefung wuerde heute erfolgreiche
    Allokationen ablehnen.
    """
    from services.portfolio_engine import BUCKET_FIELDS, BUCKET_LABELS

    total_min = sum(int(minimums[key]) for key in BUCKET_FIELDS)
    if total_min > 10000:
        parts = [
            f"{BUCKET_LABELS[key]} {_band_pct(minimums[key])} % "
            f"({'Berater-Vorgabe' if key in advisor_min_buckets else 'Mandats-Policy' if key in policy_min_buckets else 'Hausmatrix-Minimum'})"
            for key in BUCKET_FIELDS
            if int(minimums[key]) > 0
        ]
        raise BandEnvelopeInfeasibleError(
            f"Die Mindestquoten summieren sich auf {_band_pct(total_min)} % "
            f"({', '.join(parts)}) und uebersteigen 100 %. Bitte die "
            "Berater-Vorgaben so anpassen, dass die Mindestquoten zusammen "
            "hoechstens 100 % ergeben."
        )


def apply_house_mode_liquidity_floor(
    minimums: dict[str, int],
    maximums: dict[str, int],
    bands: dict | None,
    *,
    reserve_internal_rappen: int,
    investable_rappen: int,
    reserve_needed_rappen: int,
    model_floor_bps: int,
) -> tuple[int, str]:
    """Delta-Pruefung #859 E-1 (Entscheid Owner-Vertretung, AA-7.2): auch im
    Hausmatrix-Modus ist die Liquiditaets-Untergrenze
    max(Hausmatrix-/Berater-Minimum, Zielreserve, globale Mindestliquiditaet).

    Vorher hob die Reserve im Hausmatrix-Modus nur das Liquiditaets-ZIEL an;
    eine Einzelziel-Kappung konnte die Liquiditaet bis aufs Haus-Minimum
    (0 %) absenken. Die Reserve wird wie im stochastischen Pfad auf dem
    investierbaren Vermoegen normiert. Setzt minimums/maximums in place und
    liefert (Untergrenze, Herkunft). Ein Berater-Maximum unter der
    Untergrenze ist ein Eingabefehler (422).
    """
    reserve_floor_bps = 0
    if investable_rappen > 0 and reserve_needed_rappen > 0:
        reserve_floor_bps = min(
            10000, (int(reserve_internal_rappen) * 10000 + int(investable_rappen) - 1) // int(investable_rappen),
        )
    floor_bps, source = max(
        (int(minimums["liquidity"]), "Mindestquote"),
        (int(model_floor_bps), "globale Mindestliquiditaet des Modells"),
        (int(reserve_floor_bps), "zwingend vorzuhaltende Zielreserve"),
        key=lambda item: item[0],
    )
    if floor_bps <= int(minimums["liquidity"]):
        return int(minimums["liquidity"]), "Mindestquote"
    probe_min = {key: 0 for key in minimums}
    probe_max = {key: -1 for key in maximums}
    _apply_band_min_max_overrides(bands, probe_min, probe_max)
    advisor_max = probe_max["liquidity"]
    if advisor_max >= 0 and floor_bps > advisor_max:
        raise AllocationInputError(
            f"Die Berater-Obergrenze fuer Liquiditaet von {_band_pct(advisor_max)} % "
            f"liegt unter der Liquiditaets-Untergrenze von {_band_pct(floor_bps)} % ({source})."
        )
    minimums["liquidity"] = floor_bps
    maximums["liquidity"] = max(int(maximums["liquidity"]), floor_bps)
    return floor_bps, source


_SYSTEM_LIQUIDITY_FLOOR_SOURCES = {
    "zwingend vorzuhaltende Zielreserve": "Zielreserve",
    "globale Mindestliquiditaet des Modells": "Mindestliquidität des Modells",
    "globale Liquiditaets-Untergrenze des Modells": "Mindestliquidität des Modells",
}


def _raise_if_system_liquidity_floor_infeasible(
    minimums: dict[str, int],
    *,
    bucket_labels: dict[str, str],
    floor_source: str | None,
) -> None:
    """F-2 (Pruefrunde #859): ist die Liquiditaets-Untergrenze systembedingt
    (Zielreserve bzw. Mindestliquiditaet des Modells) und uebersteigen die
    Minima damit 100 %, nannte die 422 die Herkunft nicht und riet, "ein
    Berater-Minimum [zu] senken" -- obwohl die Reserve die Ursache ist.
    Jetzt: Herkunft und passender Hinweis; bei einer Reserve in der Hoehe des
    investierbaren Vermoegens bleibt keine Strategiebasis (gesonderter Fall).
    """
    label = _SYSTEM_LIQUIDITY_FLOOR_SOURCES.get(floor_source or "")
    total = sum(int(minimums[key]) for key in bucket_labels)
    if label is None or total <= 10000:
        return
    others = ", ".join(
        f"{bucket_labels[key]} min. {_band_pct(minimums[key])} %"
        for key in bucket_labels
        if key != "liquidity" and int(minimums[key]) > 0
    )
    if label == "Zielreserve":
        hint = (
            "Ursache ist die zwingend vorzuhaltende Zielreserve, nicht eine "
            "Berater-Vorgabe: bitte Reservebedarf (kurzfristige Ziele, Cashflows, "
            "Mindestreserve) und Vermoegensbasis pruefen. Deckt der Reservebedarf "
            "das investierbare Vermoegen ganz, bleibt keine Strategiebasis -- "
            "dieser Fall wird gesondert behandelt."
        )
    else:
        hint = (
            "Die Mindestliquiditaet des Modells ist fest; bitte die Mindestquoten "
            "der uebrigen Anlageklassen senken."
        )
    raise BandEnvelopeInfeasibleError(
        f"Die Liquiditaets-Untergrenze von {_band_pct(minimums['liquidity'])} % "
        f"({label}) und die Mindestquoten der uebrigen Anlageklassen "
        f"({others or 'keine'}) ergeben zusammen {_band_pct(total)} % und "
        f"uebersteigen 100 %. {hint}"
    )


def raise_if_locked_targets_infeasible(
    targets: dict[str, int],
    minimums: dict[str, int],
    locked: Collection[str],
    *,
    bucket_labels: dict[str, str],
    min_sources: dict[str, str] | None = None,
    maximums: dict[str, int] | None = None,
) -> None:
    """H-859-2 (Pruefrunde #859): MEHRERE fixierte Berater-Ziele plus die
    Mindestquoten der uebrigen Klassen ueber 100 % sind eine unerfuellbare
    Eingabe. Vorher kappte ``_rebalance_to_total`` dann die fixierte Klasse
    in fester Reihenfolge (Aktien zuerst) -- jetzt eine deutsche 422, die
    die kollidierenden Ziele und Mindestquoten nennt.

    ``min_sources`` beschreibt die Herkunft je Mindestquote (z. B.
    "Hausmatrix-Minimum", "globale Liquiditaets-Untergrenze").

    Ein EINZELNES fixiertes Ziel, das mit den Minima nicht aufgeht, liegt
    faktisch ueber seinem erreichbaren Bandrand und wird wie bisher sichtbar
    gekappt (WARN_TARGET_ADJUSTED). Mit ``maximums`` wird jedes Ziel zuerst
    auf seine wirksame Obergrenze geklemmt (z. B. globale Modell-Obergrenze
    Alternative 10 %) -- eine Kappung an einer Modellgrenze ist kein
    Eingabefehler, sondern wird offengelegt.
    """
    _raise_if_system_liquidity_floor_infeasible(
        minimums, bucket_labels=bucket_labels,
        floor_source=(min_sources or {}).get("liquidity"),
    )
    locked_set = [key for key in bucket_labels if key in set(locked)]
    if len(locked_set) < 2 or len(locked_set) == len(bucket_labels):
        return
    if maximums is not None:
        targets = {
            **targets,
            **{key: min(int(targets[key]), int(maximums[key])) for key in locked_set},
        }
    others = [key for key in bucket_labels if key not in locked_set]
    total = sum(int(targets[key]) for key in locked_set) + sum(int(minimums[key]) for key in others)
    if total <= 10000:
        return
    sources = min_sources or {}
    target_parts = ", ".join(
        f"{bucket_labels[key]} {_band_pct(targets[key])} %" for key in locked_set
    )
    min_parts = ", ".join(
        f"{bucket_labels[key]} {_band_pct(minimums[key])} % ({sources.get(key, 'Mindestquote')})"
        for key in others
        if int(minimums[key]) > 0
    )
    raise BandEnvelopeInfeasibleError(
        f"Die fixierten Berater-Ziele ({target_parts}) und die Mindestquoten der "
        f"uebrigen Anlageklassen ({min_parts or 'keine'}) ergeben zusammen "
        f"{_band_pct(total)} % und uebersteigen 100 %. Bitte ein Ziel senken oder "
        "eine Mindestquote anpassen."
    )


def _disclose_global_cap_clamp(
    bucket: str,
    requested_max_bps: int,
    cap_bps: int,
    reasoning: list[str],
    warnings: list,
) -> None:
    """BAND-OVERRIDE-DISCLOSURE-001 (F-BAND-2): Klemmung auf die globale
    Modell-Obergrenze offenlegen.

    Die Klemmung war lautlos -- ein Berater-Maximum/-Ziel von 30 % Alternative
    endete ohne Hinweis bei 10 %. Der Aufrufer ruft dies nur, wenn das Modell
    die aktive Allokation stellt; im Shadow-Modus betrifft die Klemmung nur
    den Vergleichskandidaten. Ohne Klemmung (``requested_max_bps <= cap_bps``)
    passiert nichts.
    """
    from services.allocation_messages import WARN_GLOBAL_CAP_CLAMP, format_message
    from services.portfolio_engine import BUCKET_LABELS

    if requested_max_bps <= cap_bps:
        return
    bucket_label = BUCKET_LABELS.get(bucket, bucket)
    reasoning.append(
        f"{bucket_label}: Die vorgegebene Obergrenze von "
        f"{requested_max_bps / 100:.2f} % wurde auf die globale "
        f"Modell-Obergrenze von {cap_bps / 100:.2f} % begrenzt."
    )
    warnings.append(format_message(
        WARN_GLOBAL_CAP_CLAMP,
        bucket_label=bucket_label,
        requested_max=f"{requested_max_bps / 100:.2f}",
        cap=f"{cap_bps / 100:.2f}",
    ))


def disclose_manual_target_deviations(
    preferred_bps: dict[str, int],
    anchor_bps: dict[str, int],
    final_bps: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    reasoning: list[str],
    warnings: list,
    *,
    bucket_labels: dict[str, str],
    optimizer_applied: bool = False,
    fallback_risk_budget_bps: int | None = None,
    liquidity_before_projection_bps: int | None = None,
    liquidity_floor_bps: int | None = None,
    liquidity_floor_source: str | None = None,
) -> None:
    """AUDIT-2026-11 A1: jedes explizite Berater-Ziel, das nicht exakt
    umgesetzt wird, im Reasoning und als ``WARN_TARGET_ADJUSTED`` ausweisen.

    ``anchor_bps`` ist die zulaessige Projektion VOR einem allfaelligen
    Optimierer-Lauf, ``minimums``/``maximums`` ihre wirksamen Grenzen. Weicht
    der Anker vom Ziel ab (Kappung an einer wirksamen Grenze), wird gewarnt.

    H-859-1 (Pruefrunde #859, Art. 8 FIDLEG): Warnung und Reasoning nennen
    die GESPEICHERTE Quote ``final_bps`` -- vorher den Anker, der im
    stochastischen Modus vom Optimierer noch verschoben wird (gemessen:
    Warnung 64.99 %, gespeichert 66.24 %). Weicht nur der Optimierer vom
    (am Anker exakt gehaltenen) Ziel ab (``optimizer_applied``), ist das
    keine Kappung; das Reasoning nennt dann die Abweichung der
    Soft-Preference. Jede andere Abweichung (nachgelagerte Regel) warnt.

    H-859-3: hat der Risikobudget-Fallback die Allokation auf die
    Bandbreiten-Mitte zurueckgesetzt (``fallback_risk_budget_bps`` gesetzt),
    wird jedes dadurch ersetzte Ziel eigens ausgewiesen (Ziel, alter und
    neuer Wert, Grund) -- ``WARN_TARGET_FALLBACK_RESET`` statt der
    Kappungs-Meldung, die eine falsche Ursache nennen wuerde.

    H-859-2: sinkt die (nicht fixierte) Liquiditaet wegen der fixierten
    Ziele unter ihren Wert vor der Projection (``liquidity_before_projection_bps``),
    wird das im Reasoning ausgewiesen statt still bis aufs Haus-Minimum
    abgesenkt.
    """
    if (
        preferred_bps
        and "liquidity" not in preferred_bps
        and liquidity_before_projection_bps is not None
        and fallback_risk_budget_bps is None
        and int(final_bps["liquidity"]) < int(liquidity_before_projection_bps)
    ):
        reasoning.append(
            f"{bucket_labels.get('liquidity', 'Liquiditaet')}: sinkt wegen der "
            f"fixierten Berater-Ziele von {_band_pct(liquidity_before_projection_bps)} % "
            f"auf {_band_pct(final_bps['liquidity'])} % (Ausgleich ueber die nicht "
            "fixierten Anlageklassen"
            + (
                ""
                if liquidity_floor_bps is None
                else (
                    f"; Untergrenze {_band_pct(liquidity_floor_bps)} % "
                    f"({liquidity_floor_source or 'Mindestquote'}) "
                    + ("eingehalten" if int(final_bps["liquidity"]) >= int(liquidity_floor_bps) else "NICHT eingehalten")
                )
            )
            + ")."
        )
    for bucket in final_bps:
        if bucket not in preferred_bps:
            continue
        requested = int(preferred_bps[bucket])
        anchor = int(anchor_bps[bucket])
        final = int(final_bps[bucket])
        if requested == final and requested == anchor:
            continue
        bucket_label = bucket_labels.get(bucket, bucket)
        if fallback_risk_budget_bps is not None and final != requested:
            reasoning.append(
                f"{bucket_label}: Risikobudget-Fallback -- das Berater-Ziel von "
                f"{_band_pct(requested)} % wird durch {_band_pct(final)} % "
                "(Bandbreiten-Mitte des Risikoprofils) ersetzt, weil die "
                "Allokation das Risikobudget von "
                f"{_band_pct(fallback_risk_budget_bps)} % ueberschritt."
            )
            warnings.append(format_message(
                WARN_TARGET_FALLBACK_RESET,
                bucket_label=bucket_label,
                requested=_band_pct(requested),
                effective=_band_pct(final),
                risk_budget=_band_pct(fallback_risk_budget_bps),
            ))
            continue
        if anchor == requested and optimizer_applied:
            reasoning.append(
                f"{bucket_label}: Der Optimierer setzt {_band_pct(final)} % statt "
                f"des Berater-Ziels von {_band_pct(requested)} % um "
                f"(Soft-Preference, Abweichung {final - requested:+d} bps)."
            )
            continue
        reasoning.append(
            f"{bucket_label}: Das Berater-Ziel von {_band_pct(requested)} % "
            f"wird mit {_band_pct(final)} % umgesetzt (wirksame Grenzen "
            f"{_band_pct(minimums[bucket])} % bis {_band_pct(maximums[bucket])} % "
            "und uebrige Vorgaben)."
        )
        warnings.append(format_message(
            WARN_TARGET_ADJUSTED,
            bucket_label=bucket_label,
            requested=_band_pct(requested),
            effective=_band_pct(final),
            effective_min=_band_pct(minimums[bucket]),
            effective_max=_band_pct(maximums[bucket]),
        ))


def advisor_band_house_deviations(
    bands: dict | None,
    house_minimums: dict[str, int],
    house_maximums: dict[str, int],
) -> list[dict]:
    """BAND-OVERRIDE-DISCLOSURE-001 (F-BAND-1): Buckets, deren vom Berater
    gesetzte Mandatsbandbreite die Hausmatrix-Bandbreite verlaesst.

    Reine Funktion, geteilt zwischen Generate (Reasoning + Warning) und dem
    Freigabe-Gate (``routers/review.py``), damit beide dieselbe Regel lesen.
    Eine Verengung INNERHALB des Hausbands ist keine Abweichung. Nicht
    gesetzte Grenzen eines Buckets erben die Hausmatrix-Grenze.
    """
    from services.portfolio_engine import BUCKET_FIELDS, BUCKET_LABELS, _bucket_key, _coerce_band_bps

    if not isinstance(bands, dict):
        return []
    requested: dict[str, dict[str, int]] = {}
    for raw_key, override in bands.items():
        bucket = _bucket_key(raw_key)
        if not bucket or not isinstance(override, dict):
            continue
        entry = requested.setdefault(bucket, {})
        minimum = _coerce_band_bps(override.get("min_bps"))
        maximum = _coerce_band_bps(override.get("max_bps"))
        if minimum is not None:
            entry["min"] = int(minimum)
        if maximum is not None:
            entry["max"] = int(maximum)
    deviations: list[dict] = []
    for bucket in BUCKET_FIELDS:
        entry = requested.get(bucket)
        if not entry:
            continue
        house_min = int(house_minimums[bucket])
        house_max = int(house_maximums[bucket])
        mandate_min = int(entry.get("min", house_min))
        mandate_max = int(entry.get("max", house_max))
        if house_min <= mandate_min and mandate_max <= house_max:
            continue
        deviations.append({
            "bucket": bucket,
            "bucket_label": BUCKET_LABELS[bucket],
            "house_min_bps": house_min,
            "house_max_bps": house_max,
            "mandate_min_bps": mandate_min,
            "mandate_max_bps": mandate_max,
        })
    return deviations


_SAA_LIQUIDITY_SENTENCE = re.compile(r"Die SAA-Liquiditaet bleibt auf (\d+\.\d)%\.")


def restate_saa_liquidity_sentence(reasoning: list[str], final_liquidity_bps: int) -> None:
    """Delta-Pruefung #859 D-1: der Satz "Die SAA-Liquiditaet bleibt auf x %"
    der Reserve-Berechnung entsteht VOR der Projektion. Weicht die
    gespeicherte Liquiditaet (auf eine Stelle gerundet) davon ab -- z. B.
    0 % nach einer Einzelziel-Kappung im Hausmatrix-Modus --, nennt der Satz
    die tatsaechliche Liquiditaet statt einer widerspruechlichen Aussage."""
    actual = f"{int(final_liquidity_bps) / 100:.1f}"
    for index, line in enumerate(reasoning):
        match = _SAA_LIQUIDITY_SENTENCE.search(line)
        if match and match.group(1) != actual:
            reasoning[index] = _SAA_LIQUIDITY_SENTENCE.sub(
                f"Die SAA-Liquiditaet betraegt {_band_pct(final_liquidity_bps)} % "
                "(nach Abgleich mit den Berater-Zielen).",
                line,
            )


# F-1 (Pruefrunde #859): Wesentlichkeitsschwelle fuer die Banner-Warnung.
# Eine Erweiterung des Liquiditaetsbands um weniger als 25 bps ueber das
# Hausmatrix-Maximum (typisch: 2.01 % statt 2.00 % durch die Normierung der
# Reserve) ist nur eine Info; ab 25 bps eine Warnung (ohne Aktion).
LIQUIDITY_BAND_EXTENSION_WARNING_THRESHOLD_BPS = 25


def disclose_system_liquidity_band_extension(
    system_liquidity_floor_bps: int,
    house_liquidity_max_bps: int,
    reasoning: list[str],
    messages: list,
    *,
    reserve_driven: bool,
    external_reserve: bool = False,
) -> None:
    """Delta-Pruefung #859 D-2 (zu M2/AA-7.2): erweitert Ares das
    Liquiditaetsband systembedingt ueber das Hausmatrix-Maximum, wird das
    als Reasoning-Satz und Meldung ausgewiesen.

    F-1: warning erst ab ``LIQUIDITY_BAND_EXTENSION_WARNING_THRESHOLD_BPS``
    (sonst Info, kein Banner); der Aufrufer reiht die Meldung HINTER die
    begruendungspflichtigen Meldungen ein. Quelle und Kundentext folgen der
    tatsaechlichen Ursache: Reserve-Normierung nach einer extern empfohlenen
    Reserve, intern vorzuhaltende Reserve oder Mindestliquiditaet des
    Modells."""
    if int(system_liquidity_floor_bps) <= int(house_liquidity_max_bps):
        return
    # ``reasoning_source`` ohne "Reserve"/"Liquiditaet" (ASCII): die Karte
    # "Leitplanken & Engine" filtert solche Saetze heraus (E-2).
    if reserve_driven and external_reserve:
        source = "Reserve, bezogen auf das Vermögen nach der extern empfohlenen Reserve"
        reasoning_source = "Liquiditätsbedarf im Mandat, bezogen auf das Vermögen ohne den extern empfohlenen Teil"
        client_reason = (
            "weil ein Teil der Reserve ausserhalb des Mandats empfohlen wird und die "
            "im Mandat gehaltene Reserve auf das verbleibende Vermögen bezogen ist"
        )
    elif reserve_driven:
        source = "im Mandat vorzuhaltende Reserve"
        reasoning_source = "im Mandat vorzuhaltender Liquiditätsbedarf"
        client_reason = "damit die im Mandat vorgesehene Reserve gedeckt ist"
    else:
        source = "Mindestliquidität des Modells"
        reasoning_source = source
        client_reason = "weil das Modell eine Mindestliquidität vorsieht"
    extension_bps = int(system_liquidity_floor_bps) - int(house_liquidity_max_bps)
    code = (
        WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED
        if extension_bps >= LIQUIDITY_BAND_EXTENSION_WARNING_THRESHOLD_BPS
        else INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED
    )
    # E-2: mit Umlaut (die Karte "Leitplanken & Engine" filtert ASCII-
    # "Liquiditaet") und weit oben eingeordnet (die Karte zeigt nur die
    # ersten zwei verbleibenden Saetze).
    sentence = (
        f"Liquiditätsband systembedingt auf {_band_pct(system_liquidity_floor_bps)} % "
        f"erweitert ({reasoning_source}; Hausmatrix-Maximum {_band_pct(house_liquidity_max_bps)} %)."
    )
    reasoning.insert(min(2, len(reasoning)), sentence)
    messages.append(format_message(
        code,
        extended=_band_pct(system_liquidity_floor_bps),
        source=source,
        house_max=_band_pct(house_liquidity_max_bps),
        client_reason=client_reason,
    ))


def band_deviation_messages(
    bands: dict | None,
    house_minimums: dict[str, int],
    house_maximums: dict[str, int],
    *,
    reason_is_valid: bool,
    house_profile: str | None,
    score_bucket: int | None,
) -> list[dict]:
    """Live-Test 04 / M3: Meldungen fuer ``messages`` (Banner der AA- und
    Review-Maske), dieselbe Regel wie das Freigabe-Gate.

    Vorher stand die Abweichung nur in ``warnings``; die Banner lesen aber
    ``messages`` -- Torte und Tabelle zeigten Baender ausserhalb der
    Hausmatrix ohne Hinweis. Je Abweichung WARN_BAND_OUTSIDE_HOUSE_MATRIX;
    ohne tragfaehige Begruendung zusaetzlich CONFLICT_BAND_REASON_MISSING
    (Konflikt -> Banner-Vorrang), das die Freigabesperre ankuendigt.
    ``reason_is_valid`` ist das Ergebnis von
    ``validate_override_reason_quality`` (wie im Freigabe-Gate) und wird vom
    Aufrufer bestimmt.
    """
    deviations = advisor_band_house_deviations(bands, house_minimums, house_maximums)
    if not deviations:
        return []
    profile = house_profile or "unbekannt"
    score = score_bucket if score_bucket is not None else "?"
    messages = [
        format_message(
            WARN_BAND_OUTSIDE_HOUSE_MATRIX,
            bucket_label=deviation["bucket_label"],
            mandate_min=_band_pct(deviation["mandate_min_bps"]),
            mandate_max=_band_pct(deviation["mandate_max_bps"]),
            house_min=_band_pct(deviation["house_min_bps"]),
            house_max=_band_pct(deviation["house_max_bps"]),
            profile_label=profile,
            score_bucket=score,
        )
        for deviation in deviations
    ]
    if not reason_is_valid:
        messages.append(format_message(
            CONFLICT_BAND_REASON_MISSING,
            bucket_labels=", ".join(d["bucket_label"] for d in deviations),
            profile_label=profile,
            score_bucket=score,
        ))
    return messages


def house_band_deviation_note(
    deviation: dict,
    *,
    house_profile: str | None,
    score_bucket: int | None,
) -> str:
    profile = house_profile or "unbekannt"
    score = score_bucket if score_bucket is not None else "?"
    return (
        f"{deviation['bucket_label']}: Mandatsbandbreite "
        f"{_band_pct(deviation['mandate_min_bps'])} % bis "
        f"{_band_pct(deviation['mandate_max_bps'])} % liegt ausserhalb der "
        f"Hausmatrix-Bandbreite {_band_pct(deviation['house_min_bps'])} % bis "
        f"{_band_pct(deviation['house_max_bps'])} % fuer Score {score} "
        f"({profile}); die Allokation kann damit den Eignungsrahmen des "
        "Risikoprofils verlassen."
    )


def house_band_deviation_disclosure_for_allocation(
    db: Session,
    allocation,
    assessment,
    policy: OptimizerPolicy,
) -> dict:
    """BAND-DEVIATION-REASON-REQUIRED-001: eine Quelle fuer Freigabe-Gate
    und Kundendokumente.

    Liest den persistierten Praeferenz-Snapshot der Soll-Allokation (nie die
    Live-Praeferenzen) und liefert:

    - ``deviations``: strukturierte Abweichungen je Bucket
      (``advisor_band_house_deviations``),
    - ``notes``: Berater-Hinweistexte (``house_band_deviation_note``),
    - ``profile`` / ``score_bucket``: Hausmatrix-Profil des Ankers,
    - ``reason``: die dokumentierte Begruendung (``bandDeviationReason``)
      oder ``None``.
    """
    from services.portfolio_engine import (
        _allocation_snapshot_preferences,
        _house_matrix_or_default,
        _risk_score_bucket,
    )

    prefs = _allocation_snapshot_preferences(allocation) or {}
    bands = prefs.get("bands") if isinstance(prefs, dict) else None
    raw_reason = prefs.get("bandDeviationReason") if isinstance(prefs, dict) else None
    reason = str(raw_reason).strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
    empty = {
        "deviations": [],
        "notes": [],
        "profile": None,
        "score_bucket": None,
        "reason": reason,
    }
    if not bands:
        return empty
    score_bucket = _risk_score_bucket(assessment)
    house_matrix = _house_matrix_or_default(db, policy, score_bucket)
    _targets, house_minimums, house_maximums = _baseline_target_bands(house_matrix, policy)
    deviations = advisor_band_house_deviations(bands, house_minimums, house_maximums)
    return {
        "deviations": deviations,
        "notes": [
            house_band_deviation_note(
                deviation,
                house_profile=house_matrix.profile_name,
                score_bucket=score_bucket,
            )
            for deviation in deviations
        ],
        "profile": house_matrix.profile_name,
        "score_bucket": score_bucket,
        "reason": reason,
    }


def house_matrix_bands_payload(
    house_matrix: HouseMatrix,
    policy: OptimizerPolicy,
    *,
    system_liquidity_floor_bps: int = 0,
) -> dict:
    """BAND-DEVIATION-REASON-REQUIRED-001: die (policy-bereinigte)
    Hausmatrix-Bandbreite je Bucket fuer den Bandbreiten-Editor. Die
    Bucket-Bandbreite im Payload ist nach einem Override bereits die
    Mandatsbandbreite und taugt daher nicht als Vergleichsbasis.

    Live-Test 04 / M2 (Entscheid AA-7.2): das Liquiditaets-Eignungsband ist
    [Hausmin; max(Hausmax; Floor + Reserve)]. ``system_liquidity_floor_bps``
    ist die vom Modell selbst gesetzte Untergrenze (globaler Floor und
    interne Zielreserve, ohne Berater-Vorgaben). Eine solche systembedingte
    Anhebung ist kein Austritt aus der Hausmatrix und loest keine
    Begruendungspflicht aus; vorher verlangte der Editor fuer das
    Engine-eigene Band (z. B. 201/201 bps bei Hausmax 200) eine Begruendung."""
    from services.portfolio_engine import BUCKET_FIELDS

    _targets, minimums, maximums = _baseline_target_bands(house_matrix, policy)
    maximums = {
        **maximums,
        "liquidity": max(int(maximums["liquidity"]), int(system_liquidity_floor_bps or 0)),
    }
    return {
        key: {"min_bps": int(minimums[key]), "max_bps": int(maximums[key])}
        for key in BUCKET_FIELDS
    }


def system_liquidity_floor_from_allocation(allocation, bands: dict | None) -> int:
    """M2: systembedingte Liquiditaets-Untergrenze einer gespeicherten
    Allokation. Das persistierte Band-Minimum ist systembedingt, wenn es
    ueber einem allfaelligen Berater-Minimum liegt (globaler Floor/Reserve);
    ein vom Berater gesetztes Minimum bleibt eine Berater-Vorgabe."""
    persisted_min = int(getattr(allocation, "band_liquidity_min_bps", 0) or 0)
    advisor_min = None
    for raw_key, override in (bands or {}).items():
        if str(raw_key).strip().lower() in ("liquidity", "liquiditaet", "liquidität") and isinstance(override, dict):
            value = override.get("min_bps")
            if value is not None:
                try:
                    advisor_min = int(value)
                except (TypeError, ValueError):
                    advisor_min = None
    if advisor_min is not None and persisted_min <= advisor_min:
        return 0
    return persisted_min


# --- #859-Verdrahtung fuer generate_target_allocation / Payload -------------
# I-01 (Integrationsprobe 2026-11-07): reine Verschiebung der von #859 in
# services/portfolio_engine.py eingefuegten Aufrufbloecke (Engine-Zeilenbudget).
# Reihenfolge der Aufrufe und Argumente sind unveraendert; die Engine reicht
# nur ihre lokalen Werte durch. Keine neuen Modulkanten (BUCKET_LABELS und der
# Begruendungs-Validator kommen als Argument).


def raise_if_locked_floor_infeasible(
    targets: dict[str, int],
    preferred_bps: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    locked: Collection[str],
    *,
    bucket_labels: dict[str, str],
    liquidity_source: str | None,
) -> None:
    """H-859-2: eine (globale bzw. reservebedingte) Liquiditaets-Untergrenze
    kann fixierte Berater-Ziele unerfuellbar machen -- dann 422 statt
    stiller Kappung. ``liquidity_source`` None = Untergrenze nicht angehoben."""
    raise_if_locked_targets_infeasible(
        {**targets, **preferred_bps}, minimums, locked, bucket_labels=bucket_labels,
        min_sources={"liquidity": liquidity_source} if liquidity_source is not None else None,
        maximums=maximums,
    )


def raise_liquidity_floor(
    targets: dict[str, int],
    preferred_bps: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    locked: Collection[str],
    *,
    floor_bps: int,
    source: str,
    name_source_always: bool,
    apply_stochastic: bool,
    system_floor_bps: int,
    bucket_labels: dict[str, str],
) -> int:
    """Stochastischer Pfad: hebt die Liquiditaets-Untergrenze auf
    ``floor_bps`` (globale Mindestliquiditaet bzw. Zielreserve). M2 / AA-7.2:
    nur im wirksamen stochastischen Pfad zaehlt sie als systembedingte
    Untergrenze (Rueckgabe). H-859-2: die Untergrenze kann fixierte Ziele
    unerfuellbar machen -- dann 422 statt stiller Kappung; die globale
    Untergrenze wird nur als Herkunft genannt, wenn sie das Minimum anhob."""
    raised = int(minimums["liquidity"]) < floor_bps
    if apply_stochastic:
        system_floor_bps = max(system_floor_bps, floor_bps)
    minimums["liquidity"] = max(int(minimums["liquidity"]), floor_bps)
    raise_if_locked_floor_infeasible(
        targets, preferred_bps, minimums, maximums, locked, bucket_labels=bucket_labels,
        liquidity_source=source if (name_source_always or raised) else None,
    )
    return system_floor_bps


def resolve_liquidity_floor(
    apply_stochastic: bool,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    bands: dict | None,
    preferred_bps: dict[str, int],
    locked: Collection[str],
    *,
    reserve_split,
    investable_rappen: int,
    reserve_needed_rappen: int,
    model_floor_bps: int,
    reserve_floor_bps: int,
    system_floor_bps: int,
    bucket_labels: dict[str, str],
) -> tuple[str, int]:
    """Delta-Pruefung #859 E-1 (Entscheid Owner-Vertretung, AA-7.2): auch im
    Hausmatrix-Modus ist die Liquiditaets-Untergrenze
    max(Hausmatrix-/Berater-Minimum, Zielreserve, globale Mindestliquiditaet).
    Vorher hob die Reserve nur das Ziel an; eine Einzelziel-Kappung konnte die
    Liquiditaet bis aufs Haus-Minimum (0 %) absenken. Liefert (Herkunft der
    Untergrenze, systembedingte Untergrenze M2); H-859-2 auch mit dieser
    Untergrenze."""
    if apply_stochastic:
        liquidity_floor_source = (
            "zwingend vorzuhaltende Zielreserve"
            if int(reserve_floor_bps) > int(model_floor_bps)
            else "globale Mindestliquiditaet des Modells"
        )
        return liquidity_floor_source, system_floor_bps
    house_floor_bps, liquidity_floor_source = apply_house_mode_liquidity_floor(
        minimums, maximums, bands,
        reserve_internal_rappen=int(reserve_split.internal_rappen),
        investable_rappen=int(investable_rappen),
        reserve_needed_rappen=int(reserve_needed_rappen),
        model_floor_bps=model_floor_bps,
    )
    if liquidity_floor_source != "Mindestquote":
        system_floor_bps = max(system_floor_bps, house_floor_bps)
    raise_if_locked_targets_infeasible(
        {**targets, **preferred_bps}, minimums, locked,
        bucket_labels=bucket_labels, min_sources={"liquidity": liquidity_floor_source},
        maximums=maximums,
    )
    return liquidity_floor_source, system_floor_bps


def disclose_final_allocation_deviations(
    preferred_bps: dict[str, int],
    anchor: tuple[dict, dict, dict],
    final_bps: dict[str, int],
    reasoning: list[str],
    warnings: list,
    *,
    bucket_labels: dict[str, str],
    optimizer_applied: bool,
    fallback_risk_budget_bps: int | None,
    liquidity_before_projection_bps: int,
    liquidity_floor_source: str,
    system_floor_bps: int,
    house_matrix: HouseMatrix,
    policy: OptimizerPolicy,
    external_reserve: bool,
) -> list[dict]:
    """AUDIT-2026-11 A1 / H-859-1: Offenlegung gegen die GESPEICHERTE Quote
    (``anchor`` = Ziele, Minima, Maxima vor der Projektion). D-1: der
    Reserve-Satz "Die SAA-Liquiditaet bleibt auf x %" entsteht VOR der
    Projektion und nennt die gespeicherte Liquiditaet, wenn sie abweicht.
    D-2: systembedingte Erweiterung des Liquiditaetsbands (M2) ausweisen;
    F-1: Quelle wie im Reasoning. Liefert die Zusatz-Meldungen (Banner)."""
    disclose_manual_target_deviations(
        preferred_bps, anchor[0], final_bps, anchor[1], anchor[2], reasoning, warnings,
        bucket_labels=bucket_labels,
        optimizer_applied=optimizer_applied,
        fallback_risk_budget_bps=fallback_risk_budget_bps,
        liquidity_before_projection_bps=liquidity_before_projection_bps,
        liquidity_floor_bps=int(anchor[1]["liquidity"]),
        liquidity_floor_source=liquidity_floor_source,
    )
    restate_saa_liquidity_sentence(reasoning, int(final_bps["liquidity"]))
    messages_extra: list[dict] = []
    disclose_system_liquidity_band_extension(
        system_floor_bps,
        int(_baseline_target_bands(house_matrix, policy)[2]["liquidity"]),
        reasoning, messages_extra,
        reserve_driven=liquidity_floor_source == "zwingend vorzuhaltende Zielreserve",
        external_reserve=external_reserve,
    )
    return messages_extra


def with_band_deviation_messages(
    messages: list,
    bands: dict | None,
    house_matrix: HouseMatrix,
    policy: OptimizerPolicy,
    *,
    reason,
    reason_validator,
    score_bucket: int | None,
    only_if_missing: bool = False,
    extra: list | tuple = (),
) -> list:
    """Live-Test 04 / M3: Abweichung vom Eignungsrahmen auch in ``messages``
    (Banner), ohne tragfaehige Begruendung als Konflikt. ``reason_validator``
    ist dieselbe Qualitaetsregel wie das Freigabe-Gate (routers/review.py)
    fuer ``bandDeviationReason``. ``only_if_missing``: Payload aus dem
    Snapshot, falls nicht schon persistiert (Hausmatrix-Modus, Altbestand).
    F-1: ``extra`` (D-2-Meldungen) dahinter."""
    if only_if_missing and any(
        isinstance(msg, dict) and msg.get("code") == "WARN_BAND_OUTSIDE_HOUSE_MATRIX"
        for msg in messages
    ):
        return messages
    _house_targets, house_minimums, house_maximums = _baseline_target_bands(house_matrix, policy)
    try:
        reason_validator(reason)
    except ValueError:
        reason_is_valid = False
    else:
        reason_is_valid = True
    return list(messages) + band_deviation_messages(
        bands, house_minimums, house_maximums,
        reason_is_valid=reason_is_valid,
        house_profile=house_matrix.profile_name, score_bucket=score_bucket,
    ) + list(extra)


def _apply_band_min_max_overrides(
    bands: dict | None,
    minimums: dict[str, int],
    maximums: dict[str, int],
) -> bool:
    """Wendet NUR die harten Mindest-/Maximalgrenzen (min_bps/max_bps) eines
    Bandbreiten-Overrides an, OHNE target_bps und OHNE die
    Summe-muss-10000-Validierung von `_apply_band_preferences`.

    Sicherheits-Fix (2026-08-03): wird verwendet, wenn der Risikobudget-
    Fallback `targets`/`minimums`/`maximums` per `_house_matrix_mid_targets`
    komplett auf die Haus-Matrix-Bandbreiten-Mitte zuruecksetzt. Vorher ging
    dabei eine bereits erfolgreich per `_apply_band_preferences` angewendete
    Mandats-Restriktion (z.B. "Aktien max. 20%") stillschweigend verloren --
    der Reset ersetzte minimums/maximums komplett durch die Haus-Matrix-
    Defaults, ohne den Override erneut anzuwenden (live reproduziert:
    Berater-Maximum 2000 bps, Endresultat 3500 bps, keine Warnung).

    Warum NICHT einfach `_apply_band_preferences` erneut aufrufen: dessen
    Summe-10000-Validierung bezieht sich auf `targets`, die bereits von der
    NEUEN Haus-Matrix-Mitte stammen -- ein `target_bps`-Override, der beim
    ERSTEN Aufruf (gegen die urspruengliche Baseline) exakt auf 10000 bps
    aufging, kann nach einem Baseline-Wechsel eine andere, dann invalide
    Summe ergeben und wuerde faelschlich einen ValueError werfen, selbst
    wenn der Override selbst unveraendert und weiterhin gueltig ist. Die
    harten Grenzen (min/max) sind dagegen baseline-unabhaengige Invarianten
    (eine vom Berater gesetzte Restriktion wie "nicht mehr als 20%" gilt
    unabhaengig davon, welche Baseline die anderen Buckets gerade haben) und
    werden hier separat, ohne Summen-Constraint, wiederhergestellt. Der
    nachfolgende `_rebalance_to_total()`-Aufruf bringt `targets` unter
    Beachtung dieser (wiederhergestellten) Grenzen wieder auf 10000 bps.

    Returns True, wenn mindestens eine Grenze wiederhergestellt wurde (fuer
    einen praezisen Reasoning-Hinweis beim Aufrufer).
    """
    from services.portfolio_engine import _bucket_key, _coerce_band_bps

    if not bands:
        return False
    restored = False
    for raw_key, override in (bands or {}).items():
        bucket = _bucket_key(raw_key)
        if not bucket or not isinstance(override, dict):
            continue
        minimum = _coerce_band_bps(override.get("min_bps"))
        maximum = _coerce_band_bps(override.get("max_bps"))
        if minimum is not None:
            minimums[bucket] = minimum
            restored = True
        if maximum is not None:
            maximums[bucket] = maximum
            restored = True
    return restored


def _explicit_target_bucket_keys(bands: dict | None) -> list[str | None]:
    """Bucket-Keys (``None`` bei unbekanntem Key) aller Overrides mit
    explizitem, gueltigem ``target_bps``."""
    from services.portfolio_engine import _bucket_key, _coerce_band_bps

    if not isinstance(bands, dict):
        return []
    return [
        _bucket_key(raw_key)
        for raw_key, override in bands.items()
        if isinstance(override, dict) and _coerce_band_bps(override.get("target_bps")) is not None
    ]


def _has_manual_target_overrides(bands: dict | None) -> bool:
    return bool(_explicit_target_bucket_keys(bands))


def _manual_target_buckets(bands: dict | None) -> frozenset[str]:
    """AUDIT-2026-11 A1: Buckets mit explizitem ``target_bps`` (gleiche
    Semantik wie ``allocation_intent.extract_soft_preference_bps``)."""
    return frozenset(key for key in _explicit_target_bucket_keys(bands) if key)


class AllocationInputError(ValueError):
    """H-859-5 (Pruefrunde #859): Bandbreiten-/Zielvorgaben, die als Eingabe
    nicht erfuellbar oder widerspruechlich sind (Ziel ausserhalb der
    Bandbreite, Min > Max, Minima ueber 100 %, unerfuellbare Maxima).
    Unterklasse von ValueError (alle bisherigen Aufrufer bleiben gueltig);
    der Generate-Router antwortet einheitlich 422."""


class BandEnvelopeInfeasibleError(AllocationInputError):
    """AUDIT-2026-11 A5: die wirksamen Bandbreiten lassen keine Allokation
    mit genau 100 % zu."""


def _envelope_infeasible_message(
    adjusted: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    bucket_fields,
    bucket_labels: dict[str, str],
) -> str:
    BUCKET_FIELDS, BUCKET_LABELS = bucket_fields, bucket_labels
    total = sum(int(adjusted[key]) for key in BUCKET_FIELDS)
    if total < 10000:
        parts = ", ".join(
            f"{BUCKET_LABELS[key]} max. {_band_pct(maximums[key])} %" for key in BUCKET_FIELDS
        )
        return (
            f"Die Hoechstquoten lassen zusammen nur {_band_pct(total)} % zu und "
            f"ergeben keine vollstaendige Allokation von 100 % ({parts}). Bitte "
            "mindestens eine dieser Obergrenzen anheben, z. B. ein im "
            "Bandbreiten-Editor gesetztes Berater-Maximum."
        )
    parts = ", ".join(
        f"{BUCKET_LABELS[key]} min. {_band_pct(minimums[key])} %"
        for key in BUCKET_FIELDS
        if int(minimums[key]) > 0
    )
    return (
        f"Die Mindestquoten verlangen zusammen {_band_pct(total)} % und "
        f"uebersteigen 100 % ({parts}). Bitte mindestens eine dieser "
        "Untergrenzen senken, z. B. ein im Bandbreiten-Editor gesetztes "
        "Berater-Minimum."
    )


def _distribute_proportionally(
    adjusted: dict[str, int],
    keys: tuple[str, ...],
    delta: int,
    room: dict[str, int],
) -> int:
    """Verteilt ``delta`` (vorzeichenbehaftet) anteilig zum aktuellen Gewicht
    auf ``keys``, jeweils begrenzt durch ``room`` (Raum in Richtung von
    ``delta``). Ganzzahlig per groesstem Rest, deterministisch (Tie-Break in
    der Reihenfolge von ``keys``). Liefert das nicht verteilbare Rest-Delta.
    """
    sign = 1 if delta > 0 else -1
    remaining = abs(int(delta))
    active = [key for key in keys if room[key] > 0]
    while remaining > 0 and active:
        weights = {key: max(1, int(adjusted[key])) for key in active}
        weight_total = sum(weights.values())
        shares = {key: remaining * weights[key] // weight_total for key in active}
        leftover = remaining - sum(shares.values())
        remainders = sorted(
            active,
            key=lambda key: (-(remaining * weights[key] % weight_total), keys.index(key)),
        )
        for key in remainders[:leftover]:
            shares[key] += 1
        moved = 0
        for key in active:
            step = min(shares[key], room[key])
            if step > 0:
                adjusted[key] += sign * step
                room[key] -= step
                moved += step
        remaining -= moved
        active = [key for key in active if room[key] > 0]
        if moved == 0:
            break
    return sign * remaining


def _rebalance_to_total(
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    *,
    locked: Collection[str] = (),
) -> dict[str, int]:
    """Deterministische zulaessige Projektion auf genau 10000 bps.

    AUDIT-2026-11 A1: ``locked`` sind Buckets mit einem EXPLIZITEN
    Berater-Ziel (``bands.<bucket>.target_bps``). Ein Ueber- oder
    Unterschuss wird dann zuerst anteilig aus den NICHT fixierten Buckets
    genommen (Liquiditaet zuletzt), nie still aus der fixierten Klasse.
    Vorher nahm die feste Reihenfolge einen Ueberschuss immer zuerst aus
    Aktien -- ein Aktien-Teilziel ueber der Hausquote wurde so lautlos auf
    die Hausquote zurueckgeschnitten. Nur wenn die nicht fixierten Buckets
    an ihren Grenzen anstehen, wird eine fixierte Klasse bewegt. Das
    Offenlegen jeder Abweichung vom Berater-Ziel (auch ein Kappen auf den
    Bandrand) ist Sache des Aufrufers (``manual_target_deviation_notes``).
    Ohne ``locked`` ist das Verhalten unveraendert.
    """
    from services.portfolio_engine import BUCKET_FIELDS, BUCKET_LABELS

    locked_set = {key for key in locked if key in BUCKET_FIELDS}
    adjusted = {key: int(targets[key]) for key in BUCKET_FIELDS}
    for key in BUCKET_FIELDS:
        adjusted[key] = max(minimums[key], min(maximums[key], adjusted[key]))

    def _room_up(name: str) -> int:
        return maximums[name] - adjusted[name]

    def _room_down(name: str) -> int:
        return adjusted[name] - minimums[name]

    current_total = sum(adjusted.values())
    delta = 10000 - current_total
    if locked_set and delta != 0:
        free_keys = tuple(
            key for key in ("bonds", "equities", "real_estate", "alternatives")
            if key not in locked_set
        )
        room_fn = _room_up if delta > 0 else _room_down
        room = {key: room_fn(key) for key in BUCKET_FIELDS}
        delta = _distribute_proportionally(adjusted, free_keys, delta, room)
        if delta != 0 and "liquidity" not in locked_set:
            delta = _distribute_proportionally(adjusted, ("liquidity",), delta, room)
    if delta > 0:
        for key in ("bonds", "liquidity", "equities", "real_estate", "alternatives"):
            if delta <= 0:
                break
            step = min(delta, _room_up(key))
            if step > 0:
                adjusted[key] += step
                delta -= step
    elif delta < 0:
        delta = abs(delta)
        for key in ("equities", "alternatives", "real_estate", "bonds", "liquidity"):
            if delta <= 0:
                break
            step = min(delta, _room_down(key))
            if step > 0:
                adjusted[key] -= step
                delta -= step
    final_total = sum(adjusted.values())
    if final_total != 10000:
        # AUDIT-2026-11 A5: vorher interner englischer Text ("cannot be
        # normalized ... targets={...}"); jetzt deutsch, mit den
        # kollidierenden Grenzen je Anlageklasse.
        raise BandEnvelopeInfeasibleError(
            _envelope_infeasible_message(adjusted, minimums, maximums, BUCKET_FIELDS, BUCKET_LABELS)
        )
    return adjusted


def _enrich_sub_allocations_with_risk(
    sub_allocations: list[dict],
    risky_map: dict[tuple[str, str], int],
) -> tuple[list[dict], dict[str, int], int]:
    from services.portfolio_engine import BUCKET_FIELDS, _bucket_key, _norm_text

    enriched: list[dict] = []
    weighted_totals = {key: 0 for key in BUCKET_FIELDS}
    weight_totals = {key: 0 for key in BUCKET_FIELDS}
    for sub in sub_allocations:
        bucket = _bucket_key(sub.get("asset_class"))
        if not bucket:
            continue
        stored_risky_fraction = sub.get("risky_fraction_bps")
        key = (
            _norm_text(sub.get("asset_class")),
            _norm_text(sub.get("sub_asset_class")),
        )
        raw_risky_fraction = (
            stored_risky_fraction
            if stored_risky_fraction is not None
            else risky_map.get(key)
        )
        if (
            isinstance(raw_risky_fraction, bool)
            or not isinstance(raw_risky_fraction, int)
            or not 0 <= raw_risky_fraction <= 10_000
        ):
            from services.optimizer.constraints import OptimizerInputError

            raise OptimizerInputError(
                "Fuer die verwendete Sub-Asset-Klasse fehlt eine gueltige "
                "BuildingBlock-Risikofraktion (0..10000 bps): "
                f"{key}."
            )
        risky_fraction_bps = raw_risky_fraction
        portfolio_weight = int(sub.get("target_weight_bps") or 0)
        mix_weight = int(
            sub.get("within_bucket_weight_bps")
            if sub.get("within_bucket_weight_bps") is not None
            else portfolio_weight
        )
        weighted_totals[bucket] += mix_weight * int(risky_fraction_bps)
        weight_totals[bucket] += mix_weight
        enriched.append({**sub, "risky_fraction_bps": int(risky_fraction_bps)})
    # CCX P5 / M-2 (core/risk_parameter_set.py): eine Quelle. Bucket-
    # Koeffizient = IC-Subklassenwerte x Mischgewicht; ein Bucket ohne Zeile ist
    # nicht investierbar (Koeffizient 0, inert) -- kein hart codierter Satz mehr.
    asset_risky_weights, coefficient_basis = canonical_bucket_coefficients(enriched)
    del weighted_totals, weight_totals
    portfolio_weights = {bucket: 0 for bucket in BUCKET_FIELDS}
    for row in enriched:
        bucket = _bucket_key(row.get("asset_class"))
        if bucket in portfolio_weights:
            portfolio_weights[bucket] += int(row.get("target_weight_bps") or 0)
    assert_weights_investable(portfolio_weights, coefficient_basis)
    # Round once from the exact integer bucket coefficients. This is the same
    # functional used for solver input, final audit and persistence; summing
    # separately rounded sleeve contributions can differ at a binding cap.
    total_risky_fraction_bps = _risk_budget_from_targets(
        portfolio_weights,
        asset_risky_weights,
    )
    return enriched, asset_risky_weights, total_risky_fraction_bps


def _risk_budget_from_targets(targets: dict[str, int], asset_risky_weights: dict[str, int]) -> int:
    from services.portfolio_engine import BUCKET_FIELDS

    return int(round(sum(int(targets[key]) * int(asset_risky_weights.get(key, 0)) for key in BUCKET_FIELDS) / 10000))


def risk_budget_disclosure(ta, sub_allocations) -> dict | None:
    """PK-27 (H-323 B4 / H-361): Risikobudget «genutzt gegenueber zulaessig»
    fuer das Anlagestrategie-PDF; None, wenn ein Wert fehlt.

    LB-A zeigt «Risikoprofil 80 %, empfohlen 70 %» ohne Herleitung. Ares zeigt
    dieselben zwei Groessen aus der gespeicherten Soll-Allokation -- zulaessig =
    ``risk_budget_bps_at_generation`` (Obergrenze beim Erzeugen, gegen die die
    Engine prueft), genutzt = ``risky_fraction_bps`` (nie neu gerechnet) -- und
    die Herleitung je Anlageklasse mit den Risikoanteilen der Bausteine
    (``canonical_bucket_coefficients``, dieselbe Funktion wie die Engine).
    """
    used = _disclosure_int(getattr(ta, "risky_fraction_bps", None)) if ta is not None else None
    allowed = _disclosure_int(getattr(ta, "risk_budget_bps_at_generation", None)) if ta is not None else None
    if used is None or allowed is None or not (0 <= used <= 10000) or not (0 <= allowed <= 10000):
        return None
    if used == allowed:
        state = "exhausted"
    elif used < allowed:
        state = "below"
    else:
        state = "above"
    return {
        "used_bps": used,
        "allowed_bps": allowed,
        "headroom_bps": allowed - used,
        "state": state,
        "rows": _risk_budget_derivation_rows(used, sub_allocations),
    }


def _disclosure_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _risk_budget_derivation_rows(used: int, sub_allocations) -> list[dict] | None:
    """Gewicht, Risikoanteil und Beitrag je Anlageklasse; die Beitraege sind
    nach dem groessten Rest auf den genutzten Wert verteilt. Ergibt die
    Engine-Formel (``_risk_budget_from_targets``) aus den gespeicherten
    Subklassen nicht exakt den gespeicherten Wert (Altbestand), entfaellt die
    Herleitung -- nie eine Tabelle, die nicht aufgeht."""
    rows = [dict(row) for row in (sub_allocations or ()) if isinstance(row, dict)]
    if not rows or any(row.get("risky_fraction_bps") is None for row in rows if bucket_of(row.get("asset_class"))):
        return None
    try:
        coefficients, _basis = canonical_bucket_coefficients(rows)
    except Exception:  # noqa: BLE001 -- ungueltige Altdaten: keine Herleitung statt einer falschen
        return None
    weights = {bucket: 0 for bucket in BUCKETS}
    for row in rows:
        bucket = bucket_of(row.get("asset_class"))
        if bucket is not None:
            weights[bucket] += int(row.get("target_weight_bps") or 0)
    if _risk_budget_from_targets(weights, coefficients) != used:
        return None
    keys = [bucket for bucket in BUCKETS if weights[bucket] > 0]
    products = {bucket: weights[bucket] * int(coefficients[bucket]) for bucket in keys}
    shares = largest_remainder(used, products, keys)
    return [
        {
            "bucket": bucket,
            "weight_bps": weights[bucket],
            "risky_fraction_bps": int(coefficients[bucket]),
            "contribution_bps": shares[bucket],
        }
        for bucket in keys
    ]


def _enforce_risk_budget(
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    asset_risky_weights: dict[str, int],
    risk_budget_bps: int,
    allow_best_effort: bool = False,
) -> tuple[dict[str, int], int]:
    from services.portfolio_engine import BUCKET_FIELDS

    adjusted = {key: int(targets[key]) for key in BUCKET_FIELDS}
    current_risk = _risk_budget_from_targets(adjusted, asset_risky_weights)
    loops = 0
    while current_risk > risk_budget_bps and loops < 400:
        loops += 1
        receiver = "bonds" if adjusted["bonds"] < maximums["bonds"] else ("liquidity" if adjusted["liquidity"] < maximums["liquidity"] else None)
        if not receiver:
            break
        receiver_room = maximums[receiver] - adjusted[receiver]
        if receiver_room <= 0:
            break
        donors = [
            key for key in ("equities", "alternatives", "real_estate", "bonds")
            if adjusted[key] > minimums[key] and asset_risky_weights.get(key, 0) > asset_risky_weights.get(receiver, 0)
        ]
        if not donors:
            break
        donor = sorted(
            donors,
            key=lambda key: (asset_risky_weights.get(key, 0), adjusted[key] - minimums[key]),
            reverse=True,
        )[0]
        step = min(100, adjusted[donor] - minimums[donor], receiver_room)
        if step <= 0:
            break
        adjusted[donor] -= step
        adjusted[receiver] += step
        current_risk = _risk_budget_from_targets(adjusted, asset_risky_weights)
    if current_risk > risk_budget_bps:
        if allow_best_effort:
            # Validierung 2026-06-11 (#AA-1): strukturell unerreichbares Budget
            # (Mindestquoten lassen die Risky-Fraction nicht unter den Cap). Statt
            # hart zu werfen die konservativste ERREICHBARE Allokation zurueckgeben;
            # der Aufrufer (letzte Eskalationsstufe) behandelt die Ueberschreitung
            # graceful (Compliance-Warnung) statt die SAA-Generierung abzubrechen.
            return adjusted, current_risk
        overshoot_bps = current_risk - risk_budget_bps
        raise ValueError(
            f"Risikobudget konnte nicht eingehalten werden: "
            f"Ist={current_risk} bps, Limit={risk_budget_bps} bps, "
            f"Überschreitung={overshoot_bps} bps. "
            f"Bitte Mindestquoten der Anlageklassen prüfen oder Kundenprofil korrigieren."
        )
    return adjusted, current_risk


def _growth_goals_for_equity_tilt(goals: list[Goal]) -> list[Goal]:
    from services.portfolio_engine import _goal_hardness_key, _norm_text

    has_hard_protection_goal = any(
        _goal_hardness_key(goal) == "hart"
        and _norm_text(goal.goal_type) in (
            "Kapitalerhalt",
            "Vermoegensziel",
            "Pensionsausgabe",
            "Wiederkehrende_Ausgabe",
        )
        for goal in goals
    )
    eligible = []
    for goal in goals:
        goal_type = _norm_text(goal.goal_type)
        hardness_key = _goal_hardness_key(goal)
        if hardness_key == "opportunistisch":
            continue
        if goal_type in ("Vermoegensziel", "Maximierung"):
            eligible.append(goal)
            continue
        if goal_type == "Renditeziel" and not has_hard_protection_goal:
            eligible.append(goal)
    return eligible


def _normalize_splits(
    splits: list[tuple[str, int, str]],
) -> list[tuple[str, int, str]]:
    """Skaliert Sub-Asset-Class-Splits proportional auf Summe 10000.

    C4: Vor dem Fix wurde nach Filterung (z.B. !bondsHighYield, !noEm)
    der Rest dem letzten Eintrag zugeschlagen ('letzter bekommt
    remainder'), was diesen unbeabsichtigt uebergewichtete. Hier
    skalieren wir proportional.

    SUB-SPLIT-ROUNDING-001: die Rundung folgt der einen kanonischen
    Aufteilungsregel ``apportion_bps`` (Largest Remainder, Tie-Break
    Gewicht/Label) -- dieselbe wie Builder, Kanonisierung und
    Materialisierung.
    """
    from services.sub_allocation_apportionment import apportion_bps

    if not splits:
        return []
    total = sum(int(bps) for _, bps, _ in splits)
    if total == 10000 or total <= 0:
        return list(splits)
    weights = apportion_bps(
        10000,
        [max(0, int(bps)) for _l, bps, _r in splits],
        [str(label) for label, _b, _r in splits],
    )
    return [
        (label, weight, rationale)
        for (label, _bps, rationale), weight in zip(splits, weights)
    ]


def _preference_choice(value, fallback: str) -> str:
    """Normalisiert UI- und Legacy-Werte auf die internen ASCII-Vergleiche."""
    from services.portfolio_engine import _norm_text

    raw = value if value not in (None, "") else fallback
    return _norm_text(raw).strip()


def _build_sub_allocations(
    targets: dict[str, int],
    preferences: dict,
    jurisdiction: str = "CH",
    db: Session | None = None,
) -> list[dict]:
    """Baut die Sub-Allokation (Sub-Asset-Class-Gewichte) aus Bucket-Targets +
    Anlagepraeferenzen.

    WP2 (Engine-Wiring Jurisdiktion, 2026-07-31): jurisdiction in (None, "CH")
    verwendet unveraendert die hartcodierten CH-Home-Bias-Splits (Constraint 1:
    CH-Pfad byte-identisch). Fuer andere jurisdiction kommen die Home-Bias-
    Splits stattdessen aus resolve_home_bias_defaults() (services/jurisdiction/
    resolve.py) -- dafuer wird zusaetzlich ein db-Parameter benoetigt (siehe
    ValueError unten, falls db fehlt).

    Die generischen Filter (geo_prefs.noEm, overweight_tilts, bondsHighYield/
    Emerging) operieren auf den literalen Sub-Asset-Class-Labels "Aktien
    Schwellenlaender" / "Aktien Global" / "Obligationen High Yield" /
    "Obligationen Emerging" -- diese Labels sind laut services/jurisdiction/
    de_seed.py bewusst IDENTISCH fuer CH und DE (nur die Heimmarkt-Labels
    "Aktien Schweiz"/"Obligationen CHF IG"/"Obligationen Global Hedged"/
    "Immobilien Schweiz" wurden fuer DE uebersetzt) -- die Filter bleiben also
    OHNE Aenderung generisch fuer beide Jurisdiktionen anwendbar. Die zwei
    Stellen, die tatsaechlich ein CH-spezifisches Heimmarkt-Label hartcodieren
    (equities_smid-Satellit "Aktien Schweiz", IG-Bond-Filter "Obligationen CHF
    IG"/"Obligationen Global Hedged") werden daher pro Jurisdiktion getrennt
    aufgebaut (siehe Kommentare unten).
    """
    from services.portfolio_engine import _normalize_preferences, _resolve_home_equity_label
    from services.sub_allocation_apportionment import apportion_bps

    prefs = _normalize_preferences(preferences)
    asset_prefs = prefs["assetClasses"]
    geo_prefs = prefs["geo"]
    tilts = prefs["tilts"]
    sub_allocations: list[dict] = []
    is_ch = jurisdiction in (None, "CH")
    if not is_ch and db is None:
        raise ValueError(
            "_build_sub_allocations() braucht fuer jurisdiction != 'CH' einen "
            "db-Parameter (fuer resolve_home_bias_defaults())."
        )

    def _flag_enabled(name: str, default: bool = False) -> bool:
        value = asset_prefs.get(name)
        if value is None:
            return default
        if type(value) is not bool:
            raise ValueError(
                f"Anlagepraeferenz {name} muss true oder false sein; "
                f"erhalten: {value!r}."
            )
        return value

    if "noEm" in geo_prefs and type(geo_prefs["noEm"]) is not bool:
        raise ValueError(
            "Anlagepraeferenz noEm muss true oder false sein."
        )

    def _append_split(asset_class: str, bucket_weight: int, splits: list[tuple[str, int, str]]):
        if bucket_weight <= 0 or not splits:
            return
        # C4: Splits auf Summe 10000 normalisieren bevor verteilt wird,
        # damit Filter (HY/EM raus etc.) keine Uebergewichtung des
        # letzten Eintrags erzeugen.
        normalized = _normalize_splits(splits)
        # SUB-SPLIT-ROUNDING-001: immer die eine kanonische Aufteilung
        # (Largest Remainder, Tie-Break Gewicht/Label) -- identisch zu
        # _materialize_sub_allocation_plan. Vorher: Einzelrundung mit Rest an
        # den letzten Sleeve (positionsabhaengig), Largest Remainder nur bei
        # negativem Rest.
        weights = apportion_bps(
            bucket_weight,
            [max(0, int(split_bps)) for _l, split_bps, _r in normalized],
            [str(label) for label, _s, _r in normalized],
        )
        for (label, split_bps, rationale), weight in zip(normalized, weights):
            if split_bps <= 0:
                continue
            # Zeilen mit Gewicht 0 bleiben als Kontextzeilen des Mix erhalten
            # (wie in _materialize_sub_allocation_plan); Positionen entstehen
            # nur aus Zeilen mit Gewicht > 0. ``within_bucket_weight_bps`` ist
            # der kanonische Mix (Summe 10'000 je Bucket) -- dieselbe Basis
            # fuer Sub-CMA und Risky Fraction wie im stochastischen Pfad.
            sub_allocations.append(
                {
                    "asset_class": asset_class,
                    "sub_asset_class": label,
                    "target_weight_bps": weight,
                    "within_bucket_weight_bps": int(split_bps),
                    "rationale": rationale,
                }
            )

    equities_large_cap = _flag_enabled("equitiesLargeCap", True)
    equities_smid = _flag_enabled("equitiesSmid", False)
    if targets["equities"] > 0 and not equities_large_cap:
        if equities_smid:
            raise ValueError(
                "Anlagepraeferenzen nicht umsetzbar: Aktien Large Cap ist ausgeschaltet, "
                "aber das aktuelle strategische Universum enthaelt nur einen Small-/Mid-Cap-Satelliten. "
                "Bitte Large Cap aktivieren oder ein vollstaendiges Small-/Mid-Cap-Universum hinterlegen."
            )
        raise ValueError(
            "Anlagepraeferenzen unvollstaendig: Bei Aktien muss mindestens ein Segment aktiv sein."
        )

    if is_ch:
        equities_geo = _preference_choice(asset_prefs.get("equitiesGeo"), "Schweiz Fokus")
        if equities_geo not in {
            "Schweiz Fokus", "Global", "Europa", "Schwellenlaender",
        }:
            raise ValueError(
                f"Unbekannte CH-Aktienpraeferenz {equities_geo!r}."
            )
        if geo_prefs.get("noEm") and equities_geo == "Schwellenlaender":
            raise ValueError(
                "Anlagepraeferenzen widerspruechlich: Schwellenlaender-Fokus ist gewaehlt, "
                "aber Kein EM-Exposure ist aktiv."
            )
        if equities_geo == "Global":
            eq_splits = [("Aktien Global", 6500, "Globaler Kernbaustein"), ("Aktien Schweiz", 1500, "Heimmarkt-Anker"), ("Aktien Europa", 1000, "Europa-Diversifikation"), ("Aktien Schwellenlaender", 1000, "Wachstumsbaustein")]
        elif equities_geo == "Europa":
            eq_splits = [("Aktien Europa", 4000, "Europa-Fokus gemaess Mandat"), ("Aktien Global", 2500, "Globaler Kernbaustein"), ("Aktien Schweiz", 2500, "Heimmarkt-Anker"), ("Aktien Schwellenlaender", 1000, "Wachstumsbaustein")]
        elif equities_geo == "Schwellenlaender":
            eq_splits = [("Aktien Global", 4000, "Globaler Kernbaustein"), ("Aktien Schweiz", 2000, "Heimmarkt-Anker"), ("Aktien Europa", 1500, "Europa-Diversifikation"), ("Aktien Schwellenlaender", 2500, "Mandatierter EM-Fokus")]
        else:
            eq_splits = [("Aktien Schweiz", 4500, "Mandatierter Schweiz-Fokus"), ("Aktien Global", 4000, "Globaler Kernbaustein"), ("Aktien Europa", 1000, "Europa-Diversifikation"), ("Aktien Schwellenlaender", 500, "Wachstumsbaustein")]
        if geo_prefs.get("noEm"):
            remainder = 0
            filtered = []
            for label, split_bps, rationale in eq_splits:
                if label == "Aktien Schwellenlaender":
                    remainder += split_bps
                else:
                    filtered.append((label, split_bps, rationale))
            if filtered and remainder:
                label, split_bps, rationale = filtered[0]
                filtered[0] = (label, split_bps + remainder, rationale + "; EM ausgeschlossen")
            eq_splits = filtered
        if equities_smid:
            for idx, item in enumerate(eq_splits):
                if item[0] == "Aktien Schweiz":
                    eq_splits[idx] = (item[0], max(0, item[1] - 1000), item[2])
                    eq_splits.append(("Aktien Schweiz Small/Mid", 1000, "Mandatierter Small-/Mid-Cap-Baustein"))
                    break
    else:
        # Nicht-CH (WP2, 2026-07-31): Home-Bias-Splits kommen 1:1 aus
        # resolve_home_bias_defaults() (services/jurisdiction/resolve.py) --
        # KEINE erfundenen Zahlen, siehe services/jurisdiction/de_seed.py fuer
        # die DE-Seed-Werte (mechanische CH-Spiegelung, is_provisional=1).
        equities_geo = _preference_choice(asset_prefs.get("equitiesGeo"), DE_DEFAULT_EQUITIES_GEO)
        if geo_prefs.get("noEm") and equities_geo == "Schwellenlaender":
            raise ValueError(
                "Anlagepraeferenzen widerspruechlich: Schwellenlaender-Fokus ist gewaehlt, "
                "aber Kein EM-Exposure ist aktiv."
            )
        eq_splits = list(resolve_home_bias_defaults(db, jurisdiction, "equitiesGeo", equities_geo))
        # Heimmarkt-Label fuer den Small/Mid-Satelliten unten: staerkstes Label
        # der equitiesGeo-DEFAULT-Variante (siehe _resolve_home_equity_label()
        # Docstring fuer die Begruendung dieser pragmatischen Wahl).
        home_equity_label = _resolve_home_equity_label(db, jurisdiction)
        if geo_prefs.get("noEm"):
            remainder = 0
            filtered = []
            for label, split_bps, rationale in eq_splits:
                if label == "Aktien Schwellenlaender":
                    remainder += split_bps
                else:
                    filtered.append((label, split_bps, rationale))
            if filtered and remainder:
                label, split_bps, rationale = filtered[0]
                filtered[0] = (label, split_bps + remainder, rationale + "; EM ausgeschlossen")
            eq_splits = filtered
        if equities_smid:
            for idx, item in enumerate(eq_splits):
                if item[0] == home_equity_label:
                    eq_splits[idx] = (item[0], max(0, item[1] - 1000), item[2])
                    eq_splits.append((f"{home_equity_label} Small/Mid", 1000, "Mandatierter Small-/Mid-Cap-Baustein"))
                    break

    overweight_tilts = [key for key, value in tilts.items() if value == "overweight"]
    if overweight_tilts and targets["equities"] > 0:
        theme_map = {
            "defense": "Thema Verteidigung",
            "fossil": "Thema Fossile Energie",
            "tobacco": "Thema Tabak",
            "alcohol": "Thema Alkohol",
            "gaming": "Thema Gluecksspiel",
            "nuclear": "Thema Kernenergie",
        }
        # #AA-7 Fix (2026-06-12): eq_splits leben im Per-Bucket-Raum (sie summieren
        # zu 10000 und werden in _append_split renormalisiert). Der Theme-Tilt muss
        # daher relativ zu 10000 statt zur Portfolio-Aktienquote targets["equities"]
        # definiert werden — sonst haengt die EFFEKTIVE Themen-Gewichtung von der
        # Aktienquote des Risikoprofils ab (eq=8000 -> ~12%, eq=2000 -> ~3%), statt
        # konsistent zu sein. Cap 1200 (= 12% des Aktien-Buckets) bleibt die Obergrenze.
        theme_total = min(int(round(10000 * 0.15)), 1200)
        if theme_total > 0:
            slice_per_theme = max(100, int(round(theme_total / len(overweight_tilts))))
            for idx, item in enumerate(eq_splits):
                if item[0] == "Aktien Global":
                    reduction = min(item[1], slice_per_theme * len(overweight_tilts))
                    eq_splits[idx] = (item[0], item[1] - reduction, item[2] + "; Kernbaustein zugunsten thematischer Tilts reduziert")
                    break
            for tilt in overweight_tilts:
                label = theme_map.get(tilt)
                if label:
                    eq_splits.append((label, slice_per_theme, "Positiver Tilt gemaess Mandatsvorgabe"))

    _append_split("Aktien", targets["equities"], eq_splits)

    if geo_prefs.get("noEm") and asset_prefs.get("bondsEmerging"):
        raise ValueError(
            "Anlagepraeferenzen widerspruechlich: Obligationen Emerging Markets ist aktiv, "
            "aber Kein EM-Exposure ist aktiv."
        )
    if is_ch:
        bonds_duration = _preference_choice(asset_prefs.get("bondsDuration"), "Langfristig")
        if bonds_duration not in {"Langfristig", "Kurzfristig", "Gemischt"}:
            raise ValueError(
                f"Unbekannte Obligationen-Laufzeitpraeferenz {bonds_duration!r}."
            )
        if bonds_duration == "Kurzfristig":
            bond_splits = [("Obligationen CHF IG", 7000, "Kurzfristige CHF-Qualitaet"), ("Obligationen Global Hedged", 2500, "Ergaenzende Diversifikation"), ("Obligationen High Yield", 300, "Renditebeimischung"), ("Obligationen Emerging", 200, "Diversifikation")]
        elif bonds_duration == "Gemischt":
            bond_splits = [("Obligationen CHF IG", 6000, "Gemischter CHF-Kern"), ("Obligationen Global Hedged", 3000, "Globale Diversifikation"), ("Obligationen High Yield", 500, "Renditebeimischung"), ("Obligationen Emerging", 500, "Diversifikation")]
        else:
            bond_splits = [("Obligationen CHF IG", 5500, "Langfristiger CHF-Kern"), ("Obligationen Global Hedged", 3500, "Globale Diversifikation"), ("Obligationen High Yield", 500, "Renditebeimischung"), ("Obligationen Emerging", 500, "Diversifikation")]
        if not _flag_enabled("bondsInvestmentGrade", True):
            bond_splits = [item for item in bond_splits if item[0] not in ("Obligationen CHF IG", "Obligationen Global Hedged")]
    else:
        # Nicht-CH (WP2, 2026-07-31): siehe eq_splits-Kommentar oben. Fuer den
        # bondsInvestmentGrade-Filter gibt es KEIN generisches, jurisdiktions-
        # unabhaengiges Home-IG-Label (die DE-Labels "Obligationen EUR IG"/
        # "Obligationen Global EUR-Hedged" unterscheiden sich bewusst von den
        # CH-Labels). Generalisierung (dokumentierte, pragmatische Wahl): die
        # beiden NICHT-Home-Sleeves "Obligationen High Yield"/"Obligationen
        # Emerging" sind laut de_seed.py IMMER identisch benannt -- daher wird
        # bondsInvestmentGrade=aus stattdessen als "behalte nur HY/EM-Sleeves"
        # ausgedrueckt (Komplement derselben Filterwirkung wie im CH-Zweig).
        bonds_duration = _preference_choice(asset_prefs.get("bondsDuration"), DE_DEFAULT_BONDS_DURATION)
        bond_splits = list(resolve_home_bias_defaults(db, jurisdiction, "bondsDuration", bonds_duration))
        if not _flag_enabled("bondsInvestmentGrade", True):
            bond_splits = [
                item for item in bond_splits
                if item[0] in ("Obligationen High Yield", "Obligationen Emerging")
            ]
    if not _flag_enabled("bondsHighYield", False):
        bond_splits = [item for item in bond_splits if item[0] != "Obligationen High Yield"]
    if not _flag_enabled("bondsEmerging", False) or geo_prefs.get("noEm"):
        bond_splits = [item for item in bond_splits if item[0] != "Obligationen Emerging"]
    if targets["bonds"] > 0 and not bond_splits:
        raise ValueError(
            "Anlagepraeferenzen unvollstaendig: Die Obligationen-Auswahl schliesst alle "
            "umsetzbaren Segmente aus. Bitte Investment Grade, High Yield oder Emerging Markets aktivieren."
        )
    _append_split("Obligationen", targets["bonds"], bond_splits)

    realestate_funds = _flag_enabled("realestateFunds", True)
    realestate_direct = _flag_enabled("realestateDirect", False)
    if targets["real_estate"] > 0:
        if not realestate_funds and not realestate_direct:
            raise ValueError(
                "Anlagepraeferenzen unvollstaendig: Bei Immobilien muss Fonds/REIT oder Direkt aktiv sein."
            )
        if realestate_direct and not realestate_funds:
            raise ValueError(
                "Anlagepraeferenzen nicht umsetzbar: Direktimmobilien-only kann im aktuellen "
                "produktiven Beratungsuniversum nicht als handelbare Zielallokation umgesetzt werden."
            )

    if is_ch:
        realestate_market = _preference_choice(asset_prefs.get("realestateMarket"), "Schweiz")
        if realestate_market not in {"Schweiz", "Ausland", "Gemischt"}:
            raise ValueError(
                f"Unbekannte CH-Immobilienpraeferenz {realestate_market!r}."
            )
        if realestate_market == "Ausland":
            re_splits = [("Immobilien Global", 7000, "Auslandsfokus fuer Immobilien"), ("Immobilien Schweiz", 3000, "Heimmarkt-Stabilisator")]
        elif realestate_market == "Gemischt":
            re_splits = [("Immobilien Schweiz", 5000, "Gemischter Immobilienbaustein"), ("Immobilien Global", 5000, "Gemischter Immobilienbaustein")]
        else:
            re_splits = [("Immobilien Schweiz", 8000, "Schweizer Immobilienfokus"), ("Immobilien Global", 2000, "Ergaenzende Diversifikation")]
    else:
        # Nicht-CH (WP2, 2026-07-31): siehe eq_splits-Kommentar oben.
        realestate_market = _preference_choice(asset_prefs.get("realestateMarket"), DE_DEFAULT_REALESTATE_MARKET)
        re_splits = list(resolve_home_bias_defaults(db, jurisdiction, "realestateMarket", realestate_market))
    if realestate_direct:
        re_splits = [
            (label, bps, rationale + "; Direktimmobilien werden ueber das Gesamtvermoegen beruecksichtigt")
            for label, bps, rationale in re_splits
        ]
    _append_split("Immobilien", targets["real_estate"], re_splits)

    alt_splits = []
    explicit_alt_keys = {"altsGold", "altsLiquidAlts", "altsHedge", "altsPe", "altsCrypto"}.intersection(asset_prefs.keys())
    if _flag_enabled("altsGold", False):
        alt_splits.append(("Gold / Rohstoffe", 4000, "Stabilisierender Sachwertbaustein"))
    if _flag_enabled("altsLiquidAlts", False):
        alt_splits.append(("Liquid Alternatives", 2000, "Diversifizierende Alternative"))
    if _flag_enabled("altsHedge", False):
        alt_splits.append(("Hedge Funds", 1500, "Alternative Renditequelle"))
    if _flag_enabled("altsPe", False):
        alt_splits.append(("Private Equity", 1500, "Illiquider Wachstumsbaustein"))
    if _flag_enabled("altsCrypto", False):
        alt_splits.append(("Krypto", 1000, "Satellit gemaess Mandatsvorgabe"))
    if not alt_splits:
        if targets["alternatives"] > 0 and explicit_alt_keys:
            raise ValueError(
                "Anlagepraeferenzen unvollstaendig: Bei Alternativen Anlagen muss mindestens "
                "ein Instrument aktiv sein."
            )
        alt_splits.append(("Gold / Rohstoffe", 10000, "Standardbaustein fuer Alternative Anlagen"))
    _append_split("Alternative", targets["alternatives"], alt_splits)

    liquidity_label = asset_prefs.get("liquidityInstrument") or "Geldmarktfonds"
    _append_split("Liquiditaet", targets["liquidity"], [(liquidity_label, 10000, "Liquiditaetsreserve gemaess Mandatsvorgabe")])
    return sub_allocations


def illiquid_limit_scope_note(max_illiquid_bps: int) -> str:
    """AUDIT-2026-11 C4: ``limits.maxIlliquid`` deckelt methodisch nur den
    Private-Equity-Baustein (Referenzmethodik: maxIlliquid = nur PE), nicht
    die ganze Alternative-Quote. Das Verhalten ist gewollt und bleibt; der
    Hinweis macht es fuer den Berater sichtbar ("illiquid 0 %" heisst nicht
    "keine Alternativen")."""
    return (
        f"Die Obergrenze fuer illiquide Anlagen ({_band_pct(max_illiquid_bps)} %) "
        "begrenzt nur Private Equity. Liquide Alternative (z. B. Gold, Liquid "
        "Alternatives) und Immobilien zaehlen nicht dazu; ein frei werdender "
        "PE-Anteil wird in liquide Alternative bzw. Liquiditaet umgeschichtet. "
        "Die Alternative-Quote insgesamt wird ueber die Bandbreiten gesteuert."
    )


def _apply_illiquid_cap(
    sub_allocations: list[dict],
    targets: dict[str, int],
    max_illiquid_bps: int | None,
    reasoning: list[str],
    maximums: dict[str, int] | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Deckelt den ECHT illiquiden Anteil (Private Equity) auf max_illiquid_bps.

    Methodik-konform (Referenzmethodik): nur der illiquide Baustein wird reduziert, nicht
    die ganze Alternatives-Quote. Der freiwerdende Anteil wird primaer innerhalb
    der Alternativen zu liquiden Sleeves (Gold, Liquid Alts, ...) verschoben — die
    Alternatives-Quote bleibt dann unveraendert, nur ihre Zusammensetzung wird
    liquider. Gibt es keinen liquiden Alt-Sleeve, wandert der Rest in die Liquiditaet.

    `maximums` (optional, Rueckwaerts-kompatibel None): Sicherheits-Fix
    (2026-08-03) -- ohne liquiden Alt-Sleeve floss der freiwerdende Anteil
    bisher UNGEPRUEFT in `targets["liquidity"]`, auch wenn eine vom Berater
    gesetzte Bandbreiten-Restriktion (`_apply_band_preferences`) die
    Liquiditaet bereits auf ein niedrigeres Maximum begrenzt hatte. Wird
    `maximums` mitgegeben, wird der Illiquid-Cap-Zielwert VORAB (vor dem
    Herunterskalieren der PE-Sub-Allokation) an die verfuegbare Liquiditaets-
    Kapazitaet angepasst, statt hinterher zu "reparieren" (das wuerde die
    bereits skalierte PE-Sub-Allokation inkonsistent machen). Konsequenz:
    der Mandats-Cap fuer illiquide Anlagen wird in diesem Randfall ggf. nicht
    zu 100% erreicht -- Prioritaet hat die explizite Bandbreiten-Restriktion.
    """
    from services.portfolio_engine import _ILLIQUID_SUB_ASSET_CLASSES, _norm_text

    if max_illiquid_bps is None:
        return sub_allocations, targets
    illiquid = [
        sub for sub in sub_allocations
        if _norm_text(sub.get("sub_asset_class")).strip().lower() in _ILLIQUID_SUB_ASSET_CLASSES
    ]
    illiquid_bps = sum(int(sub.get("target_weight_bps") or 0) for sub in illiquid)
    if illiquid_bps <= max_illiquid_bps or illiquid_bps <= 0:
        return sub_allocations, targets

    liquid_alts = [
        sub for sub in sub_allocations
        if _norm_text(sub.get("asset_class")) == _norm_text("Alternative")
        and _norm_text(sub.get("sub_asset_class")).strip().lower() not in _ILLIQUID_SUB_ASSET_CLASSES
    ]
    effective_max_illiquid_bps = max_illiquid_bps
    liquidity_capped = False
    if not liquid_alts and maximums is not None:
        liquidity_room = max(0, int(maximums.get("liquidity", 10000)) - int(targets["liquidity"]))
        adjusted = max(max_illiquid_bps, illiquid_bps - liquidity_room)
        if adjusted > max_illiquid_bps:
            liquidity_capped = True
        effective_max_illiquid_bps = adjusted

    freed = 0
    scale = effective_max_illiquid_bps / illiquid_bps
    for sub in illiquid:
        old = int(sub.get("target_weight_bps") or 0)
        new = int(round(old * scale))
        freed += old - new
        sub["target_weight_bps"] = new
    if freed <= 0:
        return sub_allocations, targets
    # SUB-SPLIT-ROUNDING-001: der Deckel aendert die Aufteilung von
    # Alternativen/Liquiditaet; deren Mix ist ab jetzt die gedeckelte
    # Aufteilung selbst, nicht mehr der urspruengliche Split.
    for sub in sub_allocations:
        if _norm_text(sub.get("asset_class")) in (_norm_text("Alternative"), _norm_text("Liquiditaet")):
            sub.pop("within_bucket_weight_bps", None)

    if liquidity_capped:
        reasoning.append(
            "Die Mandatsgrenze fuer illiquide Anlagen (Private Equity) konnte wegen der "
            "gesetzten Liquiditaets-Maximalgrenze nicht vollstaendig erreicht werden; "
            "die Bandbreiten-Restriktion hat Vorrang."
        )

    if liquid_alts:
        # Innerhalb der Alternativen umschichten: PE -> liquide Sleeves. Alternatives-Quote bleibt.
        receiver = max(liquid_alts, key=lambda s: int(s.get("target_weight_bps") or 0))
        receiver["target_weight_bps"] = int(receiver.get("target_weight_bps") or 0) + freed
        reasoning.append(
            "Mandatsgrenze fuer illiquide Anlagen: Private Equity gedeckelt, "
            "freiwerdender Anteil innerhalb der Alternativen zu liquiden Bausteinen verschoben."
        )
    else:
        # Kein liquider Alt-Sleeve vorhanden -> raus aus Alternativen in die Liquiditaet.
        targets["alternatives"] = max(0, int(targets["alternatives"]) - freed)
        targets["liquidity"] = int(targets["liquidity"]) + freed
        liq_sub = next(
            (s for s in sub_allocations if _norm_text(s.get("asset_class")) == _norm_text("Liquiditaet")),
            None,
        )
        if liq_sub is not None:
            liq_sub["target_weight_bps"] = int(liq_sub.get("target_weight_bps") or 0) + freed
        else:
            sub_allocations.append({
                "asset_class": "Liquiditaet",
                "sub_asset_class": "Geldmarktfonds",
                "target_weight_bps": freed,
                "rationale": "Liquiditaetsreserve nach Deckelung illiquider Anlagen",
            })
        reasoning.append(
            "Mandatsgrenze fuer illiquide Anlagen: Private Equity gedeckelt, "
            "freiwerdender Anteil in die Liquiditaet umgeschichtet (kein liquider Alternativ-Baustein aktiv)."
        )
    return sub_allocations, targets


def _canonicalize_sub_allocation_mix(
    sub_allocations: list[dict],
) -> list[dict]:
    """Return a deterministic, bucket-relative sub-allocation plan.

    ``_build_sub_allocations`` materialises portfolio weights.  The stochastic
    optimizer, however, needs a *fixed* composition per bucket: otherwise a
    later change of a bucket weight can silently change the CMA and risky-
    fraction inputs that were used to optimise it.  This helper normalises
    every populated bucket to exactly 10'000 bps while preserving labels,
    rationale and ordering.

    The returned ``target_weight_bps`` therefore means "bps within this
    bucket".  It must be materialised with
    ``_materialize_sub_allocation_plan`` before it is exposed or persisted.
    ``scenario_inputs_from_cma`` and the risky-fraction aggregation both
    normalise within buckets already, so this canonical representation is
    also their safest input format.
    """
    from services.portfolio_engine import _bucket_key
    from services.sub_allocation_apportionment import apportion_bps

    by_bucket: dict[str, list[dict]] = {}
    bucket_order: list[str] = []
    for item in sub_allocations or []:
        bucket = _bucket_key(item.get("asset_class"))
        raw_weight = (
            item.get("within_bucket_weight_bps")
            if item.get("within_bucket_weight_bps") is not None
            else item.get("target_weight_bps")
        )
        weight = max(0, int(raw_weight or 0))
        if not bucket or weight <= 0:
            continue
        if bucket not in by_bucket:
            by_bucket[bucket] = []
            bucket_order.append(bucket)
        by_bucket[bucket].append(dict(item))

    canonical: list[dict] = []
    for bucket in bucket_order:
        rows = by_bucket[bucket]
        source_weights = [
            max(
                0,
                int(
                    row.get("within_bucket_weight_bps")
                    if row.get("within_bucket_weight_bps") is not None
                    else row.get("target_weight_bps")
                    or 0
                ),
            )
            for row in rows
        ]
        total = sum(source_weights)
        if total <= 0:
            continue
        # SUB-SPLIT-ROUNDING-001: dieselbe Aufteilungsregel wie Builder und
        # Materialisierung.
        weights = apportion_bps(
            10000,
            source_weights,
            [str(row.get("sub_asset_class") or "") for row in rows],
        )
        canonical.extend(
            {**row, "target_weight_bps": weight, "within_bucket_weight_bps": weight}
            for row, weight in zip(rows, weights)
        )
    return canonical


def _materialize_sub_allocation_plan(
    plan: list[dict],
    targets: dict[str, int],
) -> list[dict]:
    """Scale a canonical per-bucket plan to final portfolio target weights.

    Rounding is resolved inside every bucket, so the sub-weights reproduce
    each final bucket target exactly.  This is the key invariant that keeps
    solver CMA/risk inputs and all downstream metrics on the same sub-mix.
    """
    from services.portfolio_engine import BUCKET_FIELDS, _bucket_key
    from services.sub_allocation_apportionment import apportion_bps

    by_bucket: dict[str, list[dict]] = {bucket: [] for bucket in BUCKET_FIELDS}
    for item in plan or []:
        bucket = _bucket_key(item.get("asset_class"))
        if bucket in by_bucket:
            by_bucket[bucket].append(dict(item))

    materialized: list[dict] = []
    for bucket in BUCKET_FIELDS:
        bucket_target = max(0, int(targets.get(bucket, 0) or 0))
        rows = by_bucket[bucket]
        if not rows:
            continue
        mix_weights = [
            max(
                0,
                int(
                    row.get("within_bucket_weight_bps")
                    if row.get("within_bucket_weight_bps") is not None
                    else row.get("target_weight_bps")
                    or 0
                ),
            )
            for row in rows
        ]
        plan_total = sum(mix_weights)
        if plan_total <= 0:
            continue
        if bucket_target == 0:
            # Preserve the exact sleeve blueprint for a currently empty
            # bucket. Its maximum may still be positive, so sensitivity/replay
            # must not fall back to generic CMA/risk assumptions later.
            materialized.extend({
                **row,
                "target_weight_bps": 0,
                "within_bucket_weight_bps": mix_weight,
            } for row, mix_weight in zip(rows, mix_weights))
            continue
        # SUB-SPLIT-ROUNDING-001: dieselbe Aufteilungsregel wie der direkte
        # Builder (_build_sub_allocations) -- gleiche Quote, gleicher Mix,
        # gleiche Sub-Allokation.
        weights = apportion_bps(
            bucket_target,
            mix_weights,
            [str(row.get("sub_asset_class") or "") for row in rows],
        )
        scaled = [
            {**row, "target_weight_bps": weight, "within_bucket_weight_bps": mix_weight}
            for row, weight, mix_weight in zip(rows, weights, mix_weights)
        ]
        # Keep zero-weight sleeves as immutable context rows. They contribute
        # nothing to the active portfolio but retain the accepted model mix.
        materialized.extend(scaled)
    return materialized


def _build_stochastic_sub_allocation_plan(
    *,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
    preferences: dict,
    max_illiquid_bps: int | None,
    reasoning: list[str],
    jurisdiction: str = "CH",
    db: Session | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Build the immutable sub-allocation plan used by the stochastic model.

    The plan is calibrated at the largest simultaneously reachable bucket
    weights.  Consequently an absolute ``maxIlliquid`` limit remains valid
    for *every* allocation inside the effective bounds, while the sub-mix is
    constant during optimisation and downstream reporting.

    If the alternatives universe is entirely illiquid (for example PE-only),
    composition cannot absorb the cap.  In that case the alternatives upper
    bound itself is tightened.  A conflicting minimum is a domain error: it
    must not be hidden by a House-Matrix fallback that would violate the same
    hard mandate rule.
    """
    from services.portfolio_engine import (
        BUCKET_FIELDS,
        _ILLIQUID_SUB_ASSET_CLASSES,
        _norm_text,
    )
    from services.optimizer.constraints import OptimizerInputError

    effective_maximums = {
        bucket: int(maximums[bucket]) for bucket in BUCKET_FIELDS
    }
    minimum_total = sum(int(minimums[bucket]) for bucket in BUCKET_FIELDS)
    if minimum_total > 10000:
        raise OptimizerInputError(
            "Mandatsspezifische Mindestquoten sind unloesbar: ihre Summe "
            f"betraegt {minimum_total / 100:.2f}% statt hoechstens 100%."
        )

    reference_targets: dict[str, int] = {}
    for bucket in BUCKET_FIELDS:
        other_minimums = sum(
            int(minimums[other]) for other in BUCKET_FIELDS if other != bucket
        )
        simultaneously_reachable = max(0, 10000 - other_minimums)
        reference_targets[bucket] = min(
            int(effective_maximums[bucket]), simultaneously_reachable
        )

    raw = _build_sub_allocations(
        reference_targets,
        preferences,
        jurisdiction=jurisdiction,
        db=db,
    )

    if max_illiquid_bps is not None:
        alternatives_reference = max(0, int(reference_targets["alternatives"]))
        alt_rows = [
            row for row in raw
            if _norm_text(row.get("asset_class")) == _norm_text("Alternative")
        ]
        illiquid_rows = [
            row for row in alt_rows
            if _norm_text(row.get("sub_asset_class")).strip().lower()
            in _ILLIQUID_SUB_ASSET_CLASSES
        ]
        liquid_rows = [row for row in alt_rows if row not in illiquid_rows]
        illiquid_at_reference = sum(
            max(0, int(row.get("target_weight_bps") or 0)) for row in illiquid_rows
        )

        if (
            alternatives_reference > 0
            and illiquid_at_reference > max_illiquid_bps
            and illiquid_rows
            and not liquid_rows
        ):
            # General formula L/q_illiquid, evaluated without floats:
            # max_alt = floor(L * alt_reference / illiquid_at_reference).
            cap_for_alternatives = max(
                0,
                int(max_illiquid_bps) * alternatives_reference // illiquid_at_reference,
            )
            effective_maximums["alternatives"] = min(
                effective_maximums["alternatives"], cap_for_alternatives
            )
            if int(minimums["alternatives"]) > effective_maximums["alternatives"]:
                raise OptimizerInputError(
                    "Mandatsvorgaben sind unloesbar: Das Mindestgewicht fuer "
                    "Alternative Anlagen ist mit der maximal erlaubten "
                    "Illiquiditaet nicht vereinbar."
                )
            reference_targets["alternatives"] = min(
                reference_targets["alternatives"],
                effective_maximums["alternatives"],
            )
            raw = _build_sub_allocations(
                reference_targets,
                preferences,
                jurisdiction=jurisdiction,
                db=db,
            )
            reasoning.append(
                "Die Obergrenze fuer Alternative Anlagen wurde so reduziert, "
                "dass das PE-only-Universum die Illiquiditaetsgrenze in jeder "
                "zulaessigen Solver-Allokation einhaelt."
            )

        # Mixed alternatives: reduce PE at the worst-case reachable alternatives
        # weight and redistribute within the bucket.  The canonicalised mix is
        # then safe at all lower weights as well.
        before_cap = (
            [(row.get("sub_asset_class"), int(row.get("target_weight_bps") or 0)) for row in raw],
            dict(reference_targets),
        )
        raw, reference_targets = _apply_illiquid_cap(
            raw,
            reference_targets,
            max_illiquid_bps,
            reasoning,
            maximums=effective_maximums,
        )
        mix_capped = before_cap != (
            [(row.get("sub_asset_class"), int(row.get("target_weight_bps") or 0)) for row in raw],
            dict(reference_targets),
        )
    else:
        mix_capped = False

    if not mix_capped:
        # SUB-SPLIT-ROUNDING-001: der kanonische Mix ist der normalisierte
        # Split selbst (Bucket = 10'000), nicht die bei der Referenzquote
        # gerundete und danach reskalierte Aufteilung. Damit liefert die
        # Materialisierung bei jeder Quote exakt dieselbe Sub-Allokation wie
        # der direkte Builder. Ein durch den Illiquiditaets-Deckel geaenderter
        # Mix bleibt sein eigener kanonischer Mix.
        raw = _build_sub_allocations(
            {
                bucket: (10000 if int(reference_targets[bucket]) > 0 else 0)
                for bucket in BUCKET_FIELDS
            },
            preferences,
            jurisdiction=jurisdiction,
            db=db,
        )

    if sum(int(effective_maximums[bucket]) for bucket in BUCKET_FIELDS) < 10000:
        raise OptimizerInputError(
            "Mandatsspezifische Maximalquoten sind unloesbar: ihre Summe "
            "reicht nicht fuer eine voll investierte Allokation von 100%."
        )

    return _canonicalize_sub_allocation_mix(raw), effective_maximums


def _house_matrix_or_default(db: Session, policy: OptimizerPolicy, score_bucket: int) -> HouseMatrix:
    candidates = db.query(HouseMatrix).filter(
        HouseMatrix.policy_id == policy.id,
        HouseMatrix.score_from <= score_bucket,
        HouseMatrix.score_to >= score_bucket,
        HouseMatrix.is_active == 1,
    ).all()
    if len(candidates) > 1:
        raise ValueError(
            f"HouseMatrix ist fuer Score {score_bucket} mehrdeutig; "
            "aktive Score-Bereiche ueberlappen sich."
        )
    if candidates:
        return candidates[0]
    raise ValueError(f"HouseMatrix unvollstaendig fuer Score {score_bucket}")


# ---------------------------------------------------------------------------
# EXE-P (H-187): Laufzeit-Seeding der Vorlagewerte (Hausannahmen)
# ---------------------------------------------------------------------------
# Kein Gebuehren-Default: die Vorlage-Policy traegt KEIN Gebuehrenmodell (frueher
# ``{"default_advisory_fee_bps": 75}`` -> erfundener Satz im Kostenausweis).
# Tests setzen hier ein ausdrueckliches TEST-Gebuehrenmodell (tests/conftest.py).
RUNTIME_SEED_FEE_MODEL_JSON: str | None = None


def runtime_seed_fee_model_json() -> str | None:
    return RUNTIME_SEED_FEE_MODEL_JSON


def reference_template_sha256(defaults: list[tuple], building_blocks: list[tuple], cma_values: dict) -> str:
    """Pruefwert der Vorlagewerte (House-Matrix, Bausteine, CMA) -- bindet ein
    TEST-Referenzpaket an genau diese Werte."""
    import hashlib
    import json

    body = {"house_matrix": [list(row) for row in defaults],
            "building_blocks": [list(row) for row in building_blocks], "cma": cma_values}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(b"Ares\x00ares/reference-template/1\x00" + canonical.encode("utf-8")).hexdigest()


def assert_runtime_reference_seed_allowed(
    *, seed_allowed: bool, production_mode: bool, package: dict | None,
    defaults: list[tuple], building_blocks: list[tuple], cma_values: dict, what: str,
) -> None:
    """In Produktion bzw. der gepackten EXE keine Hausannahmen zur Laufzeit
    (``REFERENCE_DATA_PACKAGE_MISSING``). Einzige Ausnahme: das TEST-Paket des
    Strategie-Selbsttests (--self-test-strategy), nur mit dem Pruefwert dieser Vorlagewerte."""
    if not production_mode:
        return
    if not seed_allowed or package is None:
        raise ReferenceDataPackageMissing(
            f"Es fehlen freigegebene Referenzdaten ({what}). Die installierte Version legt keine "
            "Hausannahmen automatisch an; Referenzdaten kommen nur aus einem freigegebenen Paket."
        )
    expected = reference_template_sha256(defaults, building_blocks, cma_values)
    if str((package.get("reference_data") or {}).get("sha256") or "") != expected:
        raise ReferenceDataPackageMissing(
            f"Das TEST-Referenzpaket passt nicht zu den Vorlagewerten dieser Version ({what})."
        )


def _validate_house_matrix_defaults(defaults: list[tuple]) -> None:
    from services.portfolio_engine import ALLOWED_HOUSE_MATRIX_PROFILES

    covered_scores: list[int] = []
    for entry in defaults:
        (
            score_from,
            score_to,
            profile_name,
            liq_min,
            liq_target,
            liq_max,
            bonds_min,
            bonds_target,
            bonds_max,
            eq_min,
            eq_target,
            eq_max,
            re_min,
            re_target,
            re_max,
            alt_min,
            alt_target,
            alt_max,
            risky,
            equity_floor,
        ) = entry
        if profile_name not in ALLOWED_HOUSE_MATRIX_PROFILES:
            raise ValueError(f"Unzulaessiger House-Matrix-Profilname: {profile_name}.")
        if score_from > score_to:
            raise ValueError(f"Ungueltige Score-Range fuer {profile_name}: {score_from}-{score_to}.")
        covered_scores.extend(range(score_from, score_to + 1))
        target_total = liq_target + bonds_target + eq_target + re_target + alt_target
        if target_total != 10000:
            raise ValueError(f"House-Matrix-Targets fuer {profile_name} ({score_from}-{score_to}) summieren sich auf {target_total} statt 10000 Bps.")
        if not 0 <= risky <= 10000:
            raise ValueError(
                f"House-Matrix-Risky-Fraction fuer {profile_name} ({score_from}-{score_to}) liegt ausserhalb von 0-10000 Bps."
            )
        bounds = (
            ("Liquiditaet", liq_min, liq_target, liq_max),
            ("Obligationen", bonds_min, bonds_target, bonds_max),
            ("Aktien", eq_min, eq_target, eq_max),
            ("Immobilien", re_min, re_target, re_max),
            ("Alternative", alt_min, alt_target, alt_max),
        )
        for label, minimum, target, maximum in bounds:
            if not minimum <= target <= maximum:
                raise ValueError(
                    f"House-Matrix-Band verletzt fuer {profile_name} ({score_from}-{score_to}) in {label}: {minimum}/{target}/{maximum}."
                )
        if equity_floor and not (eq_min <= equity_floor <= eq_max):
            raise ValueError(
                f"House-Matrix-Aktienminimum fuer {profile_name} ({score_from}-{score_to}) ist ausserhalb des Bandes: {equity_floor}."
            )
    if sorted(covered_scores) != list(range(1, 11)):
        raise ValueError("House-Matrix-Defaults muessen jeden Score von 1 bis 10 genau einmal abdecken.")


def _normalize_house_matrix_defaults(defaults: list[tuple]) -> list[tuple]:
    normalized: list[tuple] = []
    for entry in defaults:
        values = list(entry)
        target_indexes = {
            "liquidity": 4,
            "bonds": 7,
            "equities": 10,
            "real_estate": 13,
            "alternatives": 16,
        }
        max_indexes = {
            "liquidity": 5,
            "bonds": 8,
            "equities": 11,
            "real_estate": 14,
            "alternatives": 17,
        }
        total = sum(int(values[index]) for index in target_indexes.values())
        delta = 10000 - total
        if delta != 0:
            # Fachtabellen koennen gerundete Prozentsaetze enthalten; die Runtime braucht dennoch exakt 100%.
            for bucket in ("liquidity", "bonds", "alternatives", "real_estate", "equities"):
                target_idx = target_indexes[bucket]
                max_idx = max_indexes[bucket]
                room = int(values[max_idx]) - int(values[target_idx])
                if delta > 0 and room <= 0:
                    continue
                if delta < 0 and int(values[target_idx]) <= 0:
                    continue
                step = delta
                if delta > 0:
                    step = min(delta, room)
                else:
                    step = max(delta, -int(values[target_idx]))
                if step == 0:
                    continue
                values[target_idx] = int(values[target_idx]) + int(step)
                delta -= int(step)
                if delta == 0:
                    break
        if delta != 0:
            raise ValueError(
                f"House-Matrix-Defaults fuer {values[2]} ({values[0]}-{values[1]}) koennen nicht auf 10000 Bps normalisiert werden."
            )
        normalized.append(tuple(values))
    return normalized


def _seed_house_matrix_rows(db: Session, policy_id: str, defaults: list[tuple], now: str) -> None:
    for (
        score_from,
        score_to,
        profile_name,
        liq_min,
        liq_target,
        liq_max,
        bonds_min,
        bonds_target,
        bonds_max,
        eq_min,
        eq_target,
        eq_max,
        re_min,
        re_target,
        re_max,
        alt_min,
        alt_target,
        alt_max,
        risky,
        equity_floor,
    ) in defaults:
        db.add(
            HouseMatrix(
                id=new_uuid(),
                policy_id=policy_id,
                score_from=score_from,
                score_to=score_to,
                profile_name=profile_name,
                liq_min_bps=liq_min,
                liq_target_bps=liq_target,
                liq_max_bps=liq_max,
                bonds_min_bps=bonds_min,
                bonds_target_bps=bonds_target,
                bonds_max_bps=bonds_max,
                equity_min_bps=eq_min,
                equity_target_bps=eq_target,
                equity_max_bps=eq_max,
                real_estate_min_bps=re_min,
                real_estate_target_bps=re_target,
                real_estate_max_bps=re_max,
                alt_min_bps=alt_min,
                alt_target_bps=alt_target,
                alt_max_bps=alt_max,
                equity_minimum_bps=equity_floor,
                max_risky_fraction_bps=risky,
                is_active=1,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_building_blocks(db: Session, policy_id: str, building_blocks: list[tuple], now: str) -> None:
    for asset_class, sub_asset_class, risky_fraction in building_blocks:
        db.add(
            BuildingBlock(
                id=new_uuid(),
                policy_id=policy_id,
                asset_class=asset_class,
                sub_asset_class=sub_asset_class,
                universe="Standard",
                advisory=1,
                risky_fraction_bps=risky_fraction,
                contribution_standard_bps=risky_fraction,
                contribution_alternative_bps=risky_fraction,
                is_active=1,
                created_at=now,
                updated_at=now,
            )
        )


_POLICY_CAP_UNSET_BPS = 10000
"""Ersatzwert fuer eine NICHT GESETZTE Policy-Obergrenze (= kein Cap)."""


def _policy_value_or_unset(value, *, unset_default: int) -> int:
    """Nur NULL heisst "nicht gesetzt" -- eine explizite 0 ist ein echter Wert.

    ZERO-CONSTRAINT-SEMANTICS-001: hier stand ``policy.max_real_estate_bps or
    10000``. Python behandelt die Zahl 0 als falsy, also wurde ein
    ausdruecklich gesetztes Cap von 0 bps ("diese Anlageklasse ganz
    ausschliessen") wie "kein Cap gesetzt" behandelt und durch 10000 (= 100 %,
    also gar keine Begrenzung) ersetzt. Der Berater, der "0 % Alternative"
    festlegt, bekam das Hausmatrix-Maximum.

    Besonders eindeutig wird der Befund am Datenmodell:
    ``max_real_estate_bps``, ``max_alternatives_bps`` und
    ``min_liquidity_bps`` sind alle ``nullable=False`` **mit Default**. Der
    Wert ist in der Datenbank also NIE NULL -- der ``or``-Zweig konnte
    ueberhaupt nur fuer die 0 greifen. Er existierte nicht, um einen fehlenden
    Wert abzufangen, sondern ausschliesslich, um explizite Nullen zu
    zerstoeren.

    Dieselbe Semantik wie ``_cma_value_or_default()`` im CMA-Cluster
    ("Preserve an explicit 0 bps CMA; only NULL means 'use fallback'").
    """
    return int(unset_default if value is None else value)


def policy_band_bound_keys(
    house_matrix: HouseMatrix, policy: OptimizerPolicy
) -> frozenset[tuple[str, str]]:
    """H-859-4: welche Bandgrenzen von ``_baseline_target_bands()`` stammen
    aus der Mandats-Policy statt aus der Hausmatrix-Zeile -- als
    (bucket, "min"|"max"), fuer die Herkunftsangabe in Fehlermeldungen."""
    _targets, minimums, maximums = _baseline_target_bands(house_matrix, policy)
    raw = {
        ("equities", "min"): max(int(house_matrix.equity_min_bps), int(house_matrix.equity_minimum_bps or 0)),
        ("equities", "max"): int(house_matrix.equity_max_bps),
        ("bonds", "min"): int(house_matrix.bonds_min_bps),
        ("bonds", "max"): int(house_matrix.bonds_max_bps),
        ("real_estate", "min"): int(house_matrix.real_estate_min_bps),
        ("real_estate", "max"): int(house_matrix.real_estate_max_bps),
        ("alternatives", "min"): int(house_matrix.alt_min_bps),
        ("alternatives", "max"): int(house_matrix.alt_max_bps),
        ("liquidity", "min"): int(house_matrix.liq_min_bps),
        ("liquidity", "max"): int(house_matrix.liq_max_bps),
    }
    effective = {
        **{(key, "min"): int(value) for key, value in minimums.items()},
        **{(key, "max"): int(value) for key, value in maximums.items()},
    }
    return frozenset(key for key, value in raw.items() if effective[key] != value)


def policy_band_clamp_notes(
    house_matrix: HouseMatrix, policy: OptimizerPolicy
) -> list[str]:
    """Beschreibt jede Bandgrenze, die eine Policy gegen die Hausmatrix verschiebt.

    Die Aufloesung in ``_baseline_target_bands()`` ist deterministisch, aber
    sie veraendert eine firmenweite Vorgabe fuer ein einzelnes Mandat. Das darf
    nicht still geschehen: wer ein Hausmatrix-Minimum von 5 % auf 0 %
    herunterzieht, weil das Mandat die Anlageklasse ausschliesst, soll das im
    Nachweis lesen koennen.

    Reine Funktion ohne Seiteneffekte, bewusst getrennt von
    ``_baseline_target_bands()`` -- dessen Signatur hat fuenf Aufrufstellen und
    eine dokumentierte Drei-Tupel-Konvention (AB-MODEL-001).
    """
    notes: list[str] = []
    for bucket_label, house_min_attr, house_max_attr, cap_attr in (
        ("Immobilien", "real_estate_min_bps", "real_estate_max_bps", "max_real_estate_bps"),
        ("Alternative", "alt_min_bps", "alt_max_bps", "max_alternatives_bps"),
    ):
        cap = _policy_value_or_unset(
            getattr(policy, cap_attr, None), unset_default=_POLICY_CAP_UNSET_BPS
        )
        house_max = int(getattr(house_matrix, house_max_attr))
        house_min = int(getattr(house_matrix, house_min_attr))
        effective_max = min(house_max, cap)
        if cap < house_max:
            notes.append(
                f"{bucket_label}: Mandats-Policy begrenzt auf "
                f"{cap / 100:.2f} % (Hausmatrix-Maximum "
                f"{house_max / 100:.2f} %)."
            )
        if house_min > effective_max:
            notes.append(
                f"{bucket_label}: Hausmatrix-Minimum "
                f"{house_min / 100:.2f} % wurde auf die Policy-Obergrenze "
                f"{effective_max / 100:.2f} % herabgesetzt, damit die "
                "Bandbreite nicht invertiert."
            )
    policy_liq_min = _policy_value_or_unset(
        getattr(policy, "min_liquidity_bps", None), unset_default=0
    )
    house_liq_max = int(house_matrix.liq_max_bps)
    if policy_liq_min > house_liq_max:
        notes.append(
            f"Liquiditaet: Policy-Mindestquote {policy_liq_min / 100:.2f} % "
            f"liegt ueber dem Hausmatrix-Maximum {house_liq_max / 100:.2f} %; "
            "das Maximum wurde angehoben, damit die Bandbreite nicht "
            "invertiert."
        )
    return notes


def _baseline_target_bands(house_matrix: HouseMatrix, policy: OptimizerPolicy) -> tuple[dict, dict, dict]:
    """House-Matrix-Bands, durch die Mandats-Policy verschaerft.

    Targets bleiben bewusst die ROHEN Hausmatrix-Werte -- sie koennen ihre
    eigenen Bands verletzen. Jeder Konsument projiziert mit
    ``_rebalance_to_total()`` (dokumentierte Konvention AB-MODEL-001); hier zu
    klemmen wuerde diese Trennung aufweichen.

    Auflösungsregel bei Konflikt zwischen Policy und Hausmatrix
    -----------------------------------------------------------
    POLICY-ACTIVATION-COMPLETENESS-001: eine Policy-Obergrenze UNTER dem
    Hausmatrix-Minimum erzeugte eine invertierte Bandbreite (min > max). Das
    Dict wurde so zurueckgegeben, und ``_rebalance_to_total()`` klemmt mit
    ``max(min, min(max, wert))`` -- bei invertiertem Band gewinnt damit immer
    das (hoehere) Minimum. Ergebnis: die Policy-Obergrenze wurde praktisch
    ignoriert, und zwar lautlos.

    Aufgeloest wird zugunsten der POLICY: sie ist die mandatsspezifische
    Anweisung, die Hausmatrix die firmenweite Standard-Bandbreite. Ein
    "dieser Kunde haelt keine Immobilien" ist eine legitime Weisung und kein
    Konfigurationsfehler, also wird das Minimum auf die Obergrenze
    herabgezogen.

    Das ist hier unbedenklich, weil die ``OptimizerPolicy`` genau drei
    Band-Felder hat -- ``max_real_estate_bps``, ``max_alternatives_bps``,
    ``min_liquidity_bps``. Sie kann also ausschliesslich SATELLITEN
    verschieben; die Aktien- und Obligationen-Untergrenzen, in denen die
    Eignung sitzt, erreicht sie nicht, und das Risikobudget
    (``max_risky_fraction_bps``) wird separat erzwungen.

    Jede so verschobene Grenze ist ueber ``policy_band_clamp_notes()``
    nachlesbar -- eine firmenweite Vorgabe fuer ein Mandat zu aendern darf
    nicht still geschehen.

    Eine hausmatrix-INTERNE Inversion (min > max in der Zeile selbst, ohne
    Policy-Beteiligung) ist dagegen korrupte Referenzdaten und wird
    abgelehnt, nicht geklemmt.
    """
    targets = {
        "equities": int(house_matrix.equity_target_bps),
        "bonds": int(house_matrix.bonds_target_bps),
        "real_estate": int(house_matrix.real_estate_target_bps),
        "alternatives": int(house_matrix.alt_target_bps),
        "liquidity": int(house_matrix.liq_target_bps),
    }
    real_estate_max = min(
        int(house_matrix.real_estate_max_bps),
        _policy_value_or_unset(
            policy.max_real_estate_bps, unset_default=_POLICY_CAP_UNSET_BPS
        ),
    )
    alternatives_max = min(
        int(house_matrix.alt_max_bps),
        _policy_value_or_unset(
            policy.max_alternatives_bps, unset_default=_POLICY_CAP_UNSET_BPS
        ),
    )
    policy_liquidity_min = _policy_value_or_unset(
        policy.min_liquidity_bps, unset_default=0
    )
    liquidity_min = max(int(house_matrix.liq_min_bps), policy_liquidity_min)
    minimums = {
        "equities": max(int(house_matrix.equity_min_bps), int(house_matrix.equity_minimum_bps or 0)),
        "bonds": int(house_matrix.bonds_min_bps),
        # Policy gewinnt: das Minimum folgt der Obergrenze nach unten.
        "real_estate": min(int(house_matrix.real_estate_min_bps), real_estate_max),
        "alternatives": min(int(house_matrix.alt_min_bps), alternatives_max),
        "liquidity": liquidity_min,
    }
    maximums = {
        "equities": int(house_matrix.equity_max_bps),
        "bonds": int(house_matrix.bonds_max_bps),
        "real_estate": real_estate_max,
        "alternatives": alternatives_max,
        # Symmetrisch zur Regel oben: eine Policy-Mindestquote ueber dem
        # Hausmatrix-Maximum hebt das Maximum an, statt zu invertieren. Fuer
        # Liquiditaet ist die hoehere Quote die konservativere Richtung.
        "liquidity": max(int(house_matrix.liq_max_bps), liquidity_min),
    }
    _reject_house_matrix_internal_band_inversion(house_matrix)
    return targets, minimums, maximums


def _reject_house_matrix_internal_band_inversion(house_matrix: HouseMatrix) -> None:
    """Weist eine Hausmatrix-Zeile ab, deren Band schon ohne Policy invertiert ist.

    Die Policy-Konflikte oben sind legitime Konfigurationen und werden nach
    einer dokumentierten Regel aufgeloest. Ein ``min > max`` in der Zeile
    selbst ist dagegen kein Konflikt, sondern korrupte Referenzdaten -- dafuer
    gibt es keine sinnvolle Aufloesung, und still zu klemmen hiesse, eine
    kaputte Bandbreite in eine Allokation zu uebersetzen.

    Das Eingabe-Schema prueft das bereits (``schemas/allocation.py``: "min_bps
    darf max_bps nicht ueberschreiten"); diese Pruefung faengt Zeilen, die
    nicht ueber die API kamen -- YAML-Defaults, Migrationen, Altbestand.
    """
    for bucket_label, min_attr, max_attr in (
        ("Aktien", "equity_min_bps", "equity_max_bps"),
        ("Obligationen", "bonds_min_bps", "bonds_max_bps"),
        ("Immobilien", "real_estate_min_bps", "real_estate_max_bps"),
        ("Alternative", "alt_min_bps", "alt_max_bps"),
        ("Liquiditaet", "liq_min_bps", "liq_max_bps"),
    ):
        lower = int(getattr(house_matrix, min_attr))
        upper = int(getattr(house_matrix, max_attr))
        if lower > upper:
            raise ValueError(
                f"Hausmatrix-Zeile hat eine invertierte Bandbreite fuer "
                f"{bucket_label}: {min_attr}={lower} > {max_attr}={upper}. "
                "Das sind korrupte Referenzdaten und keine "
                "Policy-Verschaerfung -- die Zeile muss korrigiert werden."
            )


APPROVED_ALLOCATION_BASIS = "approved_target_allocation"
HOUSE_MATRIX_BASELINE_BASIS = "house_matrix_baseline_projected"


def approved_or_baseline_targets(
    allocation,
    house_matrix: HouseMatrix,
    policy: OptimizerPolicy,
) -> tuple[dict[str, int], str]:
    """Die Allokation, die tatsaechlich gilt -- plus woher sie kommt.

    RETIREMENT-ALLOCATION-BASIS-001: mehrere Verbraucher leiteten ihre
    Kennzahlen aus ``_baseline_target_bands()`` ab, also aus der ROHEN
    Hausmatrix-Bandbreite des Risiko-Buckets, und haben die tatsaechlich
    genehmigte ``TargetAllocation`` des Mandats nie geladen. Weicht die
    freigegebene Strategie von der Baseline ab -- etwa weil eine
    Aktien-Untergrenze gegriffen hat und Immobilien/Alternative gedeckelt
    wurden --, rechnet der Verbraucher auf einer Allokation, die so nie
    beschlossen wurde.

    Zweiter, dabei auffallender Punkt: die rohen ``*_target_bps`` der
    Hausmatrix koennen ihre EIGENEN Bandbreiten verletzen (dokumentiert als
    AB-MODEL-001). Der Fallback projiziert sie deshalb mit
    ``_rebalance_to_total()``, wie es der echte Allokations-Pfad immer tut.
    Die rohen Werte ungeklemmt weiterzugeben hiesse, mit einer Allokation zu
    rechnen, die das System in der Generierung nie zulassen wuerde.

    Bewusst eine reine Funktion ohne DB-Zugriff: die eindeutige Auflösung des
    aktuellen Strategieentscheids ist Sache von
    ``_current_target_allocation_or_none()`` (das bei mehreren aktuellen
    Zeilen abbricht statt eine zu waehlen). Hier wird nur entschieden, WELCHE
    Zahlen gelten.

    Liefert ``(targets_bps, basis_id)``.
    """
    if allocation is not None:
        return (
            {
                "equities": int(allocation.target_equities_bps or 0),
                "bonds": int(allocation.target_bonds_bps or 0),
                "real_estate": int(allocation.target_real_estate_bps or 0),
                "alternatives": int(allocation.target_alternatives_bps or 0),
                "liquidity": int(allocation.target_liquidity_bps or 0),
            },
            APPROVED_ALLOCATION_BASIS,
        )
    raw_targets, minimums, maximums = _baseline_target_bands(house_matrix, policy)
    return (
        _rebalance_to_total(raw_targets, minimums, maximums),
        HOUSE_MATRIX_BASELINE_BASIS,
    )


def allocation_basis_note(basis_id: str) -> str:
    """Beraterlesbare Begruendung, auf welcher Allokation eine Zahl steht."""
    if basis_id == APPROVED_ALLOCATION_BASIS:
        return (
            "Berechnungsbasis: die aktuell genehmigte Soll-Allokation dieses "
            "Mandats."
        )
    return (
        "Berechnungsbasis: die Hausmatrix-Bandbreite des Risikoprofils (in "
        "die eigenen Bandbreiten projiziert) -- fuer dieses Mandat ist noch "
        "keine Soll-Allokation freigegeben."
    )


def _house_matrix_mid_targets(house_matrix: HouseMatrix, policy: OptimizerPolicy) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    from services.portfolio_engine import BUCKET_FIELDS

    _targets, minimums, maximums = _baseline_target_bands(house_matrix, policy)
    midpoint_targets = {
        bucket: int(round((int(minimums[bucket]) + int(maximums[bucket])) / 2))
        for bucket in BUCKET_FIELDS
    }
    return _rebalance_to_total(midpoint_targets, minimums, maximums), minimums, maximums


def _apply_external_exposure_tilts(
    targets: dict,
    minimums: dict,
    maximums: dict,
    total_summary,
    house_matrix: HouseMatrix,
    manual_target_override: bool,
    reasoning: list[str],
) -> None:
    from services.portfolio_engine import _bps

    # VORSORGE-PROJECTION-001 (2026-10-18): Vorsorge-Fortschreibung offenlegen
    # -- auch bei manuellen Soll-Quoten, sie praegt die Gesamtvermoegens-Sicht.
    for note in getattr(total_summary, "assumption_notes", ()) or ():
        if note not in reasoning:
            reasoning.append(note)

    if manual_target_override:
        return

    # VORSORGE-PROJECTION-001: externe Vorsorge (nicht verwaltet, eigene
    # Kategorie) fliesst weder in Zaehler noch Nenner der Exposure-Quoten ein
    # -- ausser der Berater hat bewusst eine Aufteilung erfasst.
    pension_exposure = getattr(total_summary, "pension_exposure_amounts_rappen", None) or {}
    exposure_amounts = {
        key: int(total_summary.amounts_rappen.get(key, 0)) + int(pension_exposure.get(key, 0))
        for key in total_summary.amounts_rappen
    }
    exposure_base = (
        int(total_summary.total_rappen)
        - int(getattr(total_summary, "pension_bound_rappen", 0) or 0)
        + sum(int(value) for value in pension_exposure.values())
    )
    external_real_estate_bps = _bps(exposure_amounts["real_estate"], max(1, exposure_base))
    if external_real_estate_bps > 3000:
        reduction = min(500, int(round((external_real_estate_bps - 3000) * 0.25)))
        targets["real_estate"] = max(minimums["real_estate"], targets["real_estate"] - reduction)
        reasoning.append("Das hohe Immobilien-Exposure im Gesamtvermoegen reduziert den Immobilienanteil im Beratungsvermoegen.")

    external_equity_bps = _bps(exposure_amounts["equities"], max(1, exposure_base))
    if external_equity_bps > 5000:
        reduction = min(400, int(round((external_equity_bps - 5000) * 0.2)))
        # Sicherheits-Fix (2026-08-03): Boden UND Decke muessen die AKTUELLEN
        # minimums/maximums respektieren (die ggf. per Bandbreiten-Override
        # verschaerft wurden), nicht die statischen House-Matrix-Werte.
        # Diese Funktion laeuft weiterhin, wenn NUR min_bps/max_bps (kein
        # target_bps) gesetzt wurde, da _has_manual_target_overrides()
        # (siehe manual_target_override oben) reine Min/Max-Overrides ohne
        # Zielquote nicht erfasst -- vorher konnte eine Bonds-Maximal-
        # Restriktion hier unbemerkt ueberschritten werden (live
        # reproduziert). Boden = das STRENGERE (hoehere) von House-Matrix-
        # Absolutfloor und aktuellem minimums["equities"], damit ein per
        # Override angehobenes Minimum nicht durch den statischen, ggf.
        # niedrigeren House-Matrix-Floor unterlaufen wird.
        equity_floor = max(int(house_matrix.equity_minimum_bps or 0), int(minimums["equities"]))
        targets["equities"] = max(equity_floor, targets["equities"] - reduction)
        targets["bonds"] = min(int(maximums["bonds"]), targets["bonds"] + reduction)
        reasoning.append("Bereits bestehende Aktienexposures im Gesamtvermoegen werden auf die Advisory-Strategie angerechnet.")


def _renditeziel_equity_tilt_bps(
    *,
    target_return_bps: int,
    current_equity_bps: int,
    min_equity_bps: int,
    max_equity_bps: int,
) -> int:
    """Sprint 2026-06-08 Option C: Equity-Tilt fuer Renditeziel-Goals.

    Returns signed delta in bps:
    - positiv = Equity-Erhoehung (Wachstums-Tilt fuer hohes Target)
    - negativ = Equity-Reduktion (Defensiv-Tilt fuer niedriges Target)
    - 0 = kein Tilt

    Logik (target in bps):
    - target < 250 bps (< 2.5% p.a.): Defensiv-Tilt von max 150 bps
    - target 250-400: kein Tilt (Standard-Bereich)
    - target 400-600: Wachstums-Tilt von max 150 bps
    - target > 600: Wachstums-Tilt von max 200 bps

    Resultat wird automatisch an die House-Matrix-Bandbreiten geclippt:
    - Equity-Erhoehung max = max_equity_bps - current_equity_bps (room nach oben)
    - Equity-Reduktion max = current_equity_bps - min_equity_bps (room nach unten)

    Strategietreue gewahrt: Tilt verlaesst NIE die Bandbreiten des Risikoprofils.
    """
    if target_return_bps <= 0:
        return 0

    # Raw Tilt-Magnitude basierend auf Target
    if target_return_bps < 250:
        raw_tilt = -150  # defensiver Tilt
    elif target_return_bps < 400:
        raw_tilt = 0  # Standard-Bereich, kein Tilt
    elif target_return_bps < 600:
        raw_tilt = 150  # leichter Wachstums-Tilt
    else:
        raw_tilt = 200  # staerkerer Wachstums-Tilt

    if raw_tilt == 0:
        return 0

    if raw_tilt > 0:
        # Wachstums-Tilt: clippen auf room nach oben
        room_up = max(0, int(max_equity_bps) - int(current_equity_bps))
        return min(raw_tilt, room_up)
    # Defensiv-Tilt: clippen auf room nach unten
    room_down = max(0, int(current_equity_bps) - int(min_equity_bps))
    return -min(abs(raw_tilt), room_down)


def _apply_goal_and_reserve_tilts(
    targets: dict,
    minimums: dict,
    maximums: dict,
    goals: list[Goal],
    limits_prefs: dict,
    asset_class_prefs: dict,
    recurring_net_cashflow_rappen: int,
    recurring_cashflow_projection_series_rappen: list[int],
    advisory_wealth_rappen: int,
    reasoning: list[str],
    unlocked_other_assets_rappen: int = 0,
    inflow_projection_series_rappen: list[int] | None = None,
    goal_inflation_series_bps: list[int] | None = None,
    locked_buckets: Collection[str] = (),
) -> tuple[int, int]:
    """Ziel-Tilts (Kurzfrist-Vermoegensziel, Renditeziel) und Reserve.

    AUDIT-2026-11 A1: ``locked_buckets`` sind Buckets mit explizitem
    Berater-Ziel. Die automatischen Ziel-Tilts veraendern sie nicht
    (analog zu den Exposure-Tilts, die bei manuellem Ziel ganz entfallen);
    die Reserve finanziert sich zuerst aus den nicht fixierten Klassen.
    """
    from services.portfolio_engine import (
        _bps,
        _compute_reserve_for_inputs,
        _goal_projection_years,
        _norm_text,
        _saa_liquidity_ceiling_bps,
    )

    # C7: Reserve-Berechnung wird zentral in _compute_reserve_for_inputs gehandelt
    # (StrategyContext-Konsolidierung), Goal-Tilts auf Bandbreiten passieren hier.
    saa_liq_ceiling_bps: int = _saa_liquidity_ceiling_bps(maximums["liquidity"])
    reserve_needed_rappen, external_reserve_rappen = _compute_reserve_for_inputs(
        goals=goals,
        limits_prefs=limits_prefs,
        asset_class_prefs=asset_class_prefs,
        recurring_net_cashflow_rappen=recurring_net_cashflow_rappen,
        recurring_cashflow_projection_series_rappen=recurring_cashflow_projection_series_rappen,
        advisory_wealth_rappen=advisory_wealth_rappen,
        saa_liquidity_ceiling_bps=saa_liq_ceiling_bps,
        reasoning=reasoning,
        unlocked_other_assets_rappen=unlocked_other_assets_rappen,
        inflow_projection_series_rappen=inflow_projection_series_rappen,
        goal_inflation_series_bps=goal_inflation_series_bps,
    )
    locked = frozenset(locked_buckets)
    # Goal-spezifische Bandbreiten-Tilts (Reduktion Aktien fuer kurze Vermoegensziele)
    for goal in goals:
        years = _goal_projection_years(goal)
        goal_type = _norm_text(goal.goal_type)
        if goal_type in ("Kapitalerhalt", "Vermoegensziel") and years <= 5 and "equities" in locked:
            # H-859-6: der Wegfall des Tilts wird ausgewiesen.
            reasoning.append(
                f"Das Vermoegensziel '{goal.label}' mit kurzem Horizont wuerde den "
                "Aktienanteil leicht reduzieren; die Aktienquote ist als Berater-Ziel "
                "fixiert, der Tilt entfaellt."
            )
            continue
        if goal_type in ("Kapitalerhalt", "Vermoegensziel") and years <= 5:
            eq_reduction = min(200, max(0, targets["equities"] - minimums["equities"]))
            if eq_reduction > 0:
                # Sicherheits-Fix (2026-08-03): die Empfaenger-Seite (bonds/
                # liquidity) war bisher NICHT gegen die aktuellen Maximal-
                # grenzen geclippt -- im Unterschied zum Renditeziel-Tilt
                # direkt unterhalb, der das fuer seine bonds-Empfaenger-Seite
                # bereits korrekt tut (bonds_available-Berechnung). Eine vom
                # Berater gesetzte Bandbreiten-Restriktion auf bonds/liquidity
                # (_apply_band_preferences, laeuft VOR diesem Tilt) konnte
                # dadurch hier verletzt werden -- das nachgelagerte
                # _rebalance_to_total()-Sicherheitsnetz haelt zwar am Ende
                # die Grenzen ein, aber durch eine vom Tilt nicht beabsich-
                # tigte, im Reasoning-Text nicht sichtbare Umverteilung in
                # ANDERE Buckets. Hier bereits an der Quelle korrekt clippen,
                # symmetrisch zum Spender (equities via minimums).
                liquidity_room = 0 if "liquidity" in locked else max(0, int(maximums.get("liquidity", 10000)) - int(targets["liquidity"]))
                bonds_room = 0 if "bonds" in locked else max(0, int(maximums.get("bonds", 10000)) - int(targets["bonds"]))
                # AUDIT-2026-11 A3: vorher min(eq_reduction, 2*liquidity_room,
                # 2*bonds_room) -- in den Zeilen ab Score 7 ist das
                # Liquiditaets-Ziel gleich dem Liquiditaets-Max, der Tilt
                # wurde dort still auf 0 begrenzt. Den Anteil, den ein
                # Empfaenger nicht aufnehmen kann, nimmt jetzt der andere
                # (innerhalb seiner Grenze); die Grenzen bleiben unverletzt.
                eq_reduction = min(eq_reduction, liquidity_room + bonds_room)
                if eq_reduction <= 0:
                    # H-859-6: je Empfaenger der tatsaechliche Grund.
                    reasons = [
                        f"{label} {'als Berater-Ziel fixiert' if bucket in locked else 'an der Obergrenze'}"
                        for bucket, label in (("bonds", "Obligationen"), ("liquidity", "Liquiditaet"))
                    ]
                    reasoning.append(
                        f"Das Vermoegensziel '{goal.label}' mit kurzem Horizont wuerde den "
                        "Aktienanteil leicht reduzieren; aufnehmen koennte den Anteil "
                        f"keine Klasse ({', '.join(reasons)}), der Tilt entfaellt."
                    )
            if eq_reduction > 0:
                to_liquidity = min(eq_reduction // 2, liquidity_room)
                to_bonds = min(eq_reduction - to_liquidity, bonds_room)
                to_liquidity = eq_reduction - to_bonds
                targets["equities"] -= eq_reduction
                targets["liquidity"] += to_liquidity
                targets["bonds"] += to_bonds
                reasoning.append(f"Das Vermoegensziel '{goal.label}' mit kurzem Horizont reduziert den Aktienanteil leicht.")

    # Sprint 2026-06-08 Option C: Goal-Tilt fuer Renditeziele.
    # SAA bleibt Risikoprofil-bound (FINMA/Strategietreue), aber innerhalb der
    # House-Matrix-Bandbreiten reagiert sie auf das Renditeziel-Target:
    # - Niedriges Target (<2.5%): leichte Aktien-Reduktion (Kapitalerhalt-Tilt)
    # - Mittleres Target (2.5-4%): kein Tilt (Standard)
    # - Hohes Target (>4%): leichte Aktien-Erhoehung (Wachstums-Tilt)
    # Max ±200 bps pro Goal, immer geclippt an den Bandbreiten (min/max).
    # Opportunistische Renditeziele tilten NICHT (Hardness-Filter, ADR-konform).
    for goal in goals:
        goal_type = _norm_text(goal.goal_type)
        if goal_type != "Renditeziel":
            continue
        hardness = _norm_text(goal.hardness).lower()
        # ADR: nur Primaer-Renditeziele tilten (Hart wird im Frontend geblockt;
        # Opportunistisch ist nicht-tilt-wuerdig per Anlagephilosophie).
        if hardness not in ("primaer", "primary"):
            continue
        target_bps = int(getattr(goal, "target_return_bps", None) or 0)
        if target_bps <= 0:
            continue
        fixed = [label for bucket, label in (("equities", "Aktien"), ("bonds", "Obligationen")) if bucket in locked]
        if fixed:
            # H-859-6: Wegfall des Renditeziel-Tilts ausweisen (nur wenn er
            # ohne Fixierung ueberhaupt gewirkt haette).
            if _renditeziel_equity_tilt_bps(
                target_return_bps=target_bps,
                current_equity_bps=int(targets.get("equities", 0)),
                min_equity_bps=int(minimums.get("equities", 0)),
                max_equity_bps=int(maximums.get("equities", 10000)),
            ) != 0:
                reasoning.append(
                    f"Renditeziel '{goal.label}' ({target_bps/100:.2f}% p.a.) wuerde den "
                    "Aktienanteil verschieben; "
                    f"{' und '.join(fixed)} {'ist' if len(fixed) == 1 else 'sind'} als "
                    "Berater-Ziel fixiert, der Tilt entfaellt."
                )
            continue
        eq_shift = _renditeziel_equity_tilt_bps(
            target_return_bps=target_bps,
            current_equity_bps=int(targets.get("equities", 0)),
            min_equity_bps=int(minimums.get("equities", 0)),
            max_equity_bps=int(maximums.get("equities", 10000)),
        )
        if eq_shift == 0:
            continue
        if eq_shift > 0:
            # Wachstums-Tilt: Equity hoch, Bonds runter
            bonds_floor = int(minimums.get("bonds", 0))
            bonds_available = max(0, int(targets.get("bonds", 0)) - bonds_floor)
            eq_shift_capped = min(eq_shift, bonds_available)
            if eq_shift_capped > 0:
                targets["equities"] += eq_shift_capped
                targets["bonds"] -= eq_shift_capped
                reasoning.append(
                    f"Renditeziel '{goal.label}' ({target_bps/100:.2f}% p.a.) "
                    f"hebt den Aktienanteil um {eq_shift_capped} bps an (innerhalb der "
                    f"Bandbreiten, Strategietreue gewahrt)."
                )
        else:
            # Defensiver Tilt: Equity runter, Bonds hoch
            shift_abs = abs(eq_shift)
            bonds_ceiling = int(maximums.get("bonds", 10000))
            bonds_room = max(0, bonds_ceiling - int(targets.get("bonds", 0)))
            shift_capped = min(shift_abs, bonds_room)
            if shift_capped > 0:
                targets["equities"] -= shift_capped
                targets["bonds"] += shift_capped
                reasoning.append(
                    f"Renditeziel '{goal.label}' ({target_bps/100:.2f}% p.a.) "
                    f"senkt den Aktienanteil um {shift_capped} bps zugunsten Bonds "
                    f"(innerhalb der Bandbreiten)."
                )

    if advisory_wealth_rappen <= 0 or reserve_needed_rappen <= 0:
        return reserve_needed_rappen, 0

    # Auch fuer Tilt-Logik: capped_bps berechnen
    uncapped_required_liquidity_bps = _bps(reserve_needed_rappen, advisory_wealth_rappen)
    saa_required_bps = min(uncapped_required_liquidity_bps, saa_liq_ceiling_bps)

    if saa_required_bps <= targets["liquidity"]:
        return reserve_needed_rappen, external_reserve_rappen

    shift = saa_required_bps - targets["liquidity"]
    remaining = max(0, shift)
    donor_order = ("bonds", "equities", "alternatives", "real_estate")
    donor_order = tuple(d for d in donor_order if d not in locked) + tuple(d for d in donor_order if d in locked)
    for donor in donor_order:
        if remaining <= 0:
            break
        donor_floor = minimums[donor]
        available = max(0, targets[donor] - donor_floor)
        step = min(remaining, available)
        if step <= 0:
            continue
        targets[donor] -= step
        remaining -= step

    funded = shift - remaining
    if funded > 0:
        targets["liquidity"] += funded
        reasoning.append("Die strategische Liquiditaetsquote wird aus der Zielallokation finanziert.")
    return reserve_needed_rappen, external_reserve_rappen
