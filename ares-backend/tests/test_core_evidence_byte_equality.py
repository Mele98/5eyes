"""K-1 (A2 M4): Byte-Gleichheit der Bestands-Kanonisierungen mit core.evidence.

Jede im Backend vorkommende Kanonisierung fuer Evidence-/Integritaets-Hashes
ist hier inventarisiert und einem benannten Schema aus ``core.evidence``
zugeordnet -- oder ausdruecklich als abweichend ("bespoke") gefuehrt.

Nachweise (K-1 und K-1b):

1. Laufzeit: fuer jede aufrufbare Bestands-Variante wird die Ausgabe der
   heutigen Produktionsfunktion mit ``core.evidence`` auf einem breiten
   Eingabe-Set verglichen (Unicode/Umlaute/Emoji/Steuerzeichen, Floats inkl.
   -0.0/NaN/Inf/Subnormal, grosse Ints, None, Bool, leere und tief
   verschachtelte Strukturen, Datums-Strings, Tupel, Decimal/datetime) plus
   ein deterministischer Zufallskorpus. Gleich muessen Bytes UND
   Ausnahmetyp sein. Seit K-1b (Delegation) zusaetzlich: eingefrorene
   Kopie des Codes vor der Delegation gegen die heutige Produktion.
2. Quelltext: fuer jede inventarisierte Stelle (auch funktionsinterne)
   wird per AST die Folge der Serialisierungsaufrufe gelesen -- delegierte
   ``core.evidence``-Aufrufe mit Funktion (``canonical_json`` /
   ``evidence_hash`` / ``sha256_hex``) und Schema, verbliebene
   ``json.dumps`` mit ihren Argumenten. Importe aus ``core.evidence``
   werden per AST aufgeloest (auch ``... as _eh``, ``import core.evidence
   as _ev``, ``from core import evidence``); ``**kwargs`` an
   ``core.evidence`` sind nicht inventarisierbar und schlagen fehl. Keine
   Stelle aendert still ihre Kanonisierung.
3. Optional ``hypothesis`` (nicht in den Requirements; wird nur genutzt,
   wenn installiert).
"""
from __future__ import annotations

import ast
import datetime as dt
import hashlib
import json
import math
import random
from decimal import Decimal
from pathlib import Path

import pytest

from core import evidence
from core.evidence import (
    SCHEME_LEGACY_SPACED,
    SCHEME_LEGACY_SPACED_STR_DEFAULT,
    SCHEME_LEGACY_UNSORTED_UTF8,
    SCHEME_V1,
    SCHEME_V1_ASCII,
    SCHEME_V1_ASCII_STR_DEFAULT,
    SCHEME_V1_STR_DEFAULT,
    canonical_json,
    evidence_hash,
    scheme_dumps_kwargs,
)

BACKEND = Path(__file__).resolve().parents[1]

_STR_DEFAULT_SCHEMES = {
    SCHEME_V1_STR_DEFAULT,
    SCHEME_V1_ASCII_STR_DEFAULT,
    SCHEME_LEGACY_SPACED_STR_DEFAULT,
}


# ---------------------------------------------------------------------------
# Eingabe-Korpus
# ---------------------------------------------------------------------------

_STRINGS = [
    "", " ", "a", "Zürich", "Genève", "Graubünden", "Straße", "ÄÖÜäöüéèàç",
    "CHF 1'250'000.50", "💶 Vermögen", "日本語", "  ", "\x00\x1f\x7f",
    "tab\tnew\nline\rret", 'quote " backslash \\ slash /', "</script>",
    "2026-10-31", "2026-10-31T12:34:56.789Z", "2026-10-31T12:34:56+02:00",
    "퟿￿", "NaN", "null", "0", "-0", "1e309",
]

_FLOATS = [
    0.0, -0.0, 1.0, -1.5, 0.1, 0.1 + 0.2, 1 / 3, 2.5e-308, 5e-324, 1.7976931348623157e308,
    1e16, 1e-7, 123456789.123456789, 0.5, 100.0, float("nan"), float("inf"), float("-inf"),
]

_INTS = [0, 1, -1, 2**31, -(2**53) - 1, 2**70, 10**30]

_EDGE_PAYLOADS = [
    None, True, False, {}, [], "", 0, 0.0,
    {"": None}, {"a": {}}, {"a": []}, [[]], [{}], [[[[[]]]]],
    {"z": 1, "a": 2, "Ä": 3, "a ": 4, "A": 5, "10": 6, "9": 7, "ä": 8, "é": 9},
    {"nested": {"deep": {"deeper": {"deepest": ["Zürich", 1.5, None, True]}}}},
    (1, 2, (3, "vier")),
    {"tuple": ("x", 1.25, None), "list": [None, False, -0.0]},
    {"dates": ["2026-01-01", "2026-12-31T23:59:59.999Z"]},
    {"amount_rappen": 125000050, "weight_bps": 10000, "ratio": 0.6667},
    {k: v for k, v in zip(_STRINGS, _FLOATS + _INTS)},
    list(_STRINGS), list(_FLOATS), list(_INTS),
    {"mixed": [1, "1", 1.0, True, None, [], {}]},
]

# Werte, die json ohne ``default`` nicht serialisieren kann.
_NON_JSON_PAYLOADS = [
    {"amount": Decimal("1250000.50")},
    {"exact": Decimal("0.1"), "neg": Decimal("-0"), "big": Decimal("1E+30")},
    {"at": dt.date(2026, 10, 31)},
    {"ts": dt.datetime(2026, 10, 31, 12, 0, 0, 123000, tzinfo=dt.timezone.utc)},
    {"nested": [{"d": Decimal("3.14159")}, {"t": dt.time(8, 30)}]},
    {"set_like": frozenset({1})},
    [Decimal("1"), dt.date(2000, 1, 1)],
]


def _random_scalar(rng: random.Random, *, allow_non_json: bool):
    kind = rng.randrange(9 if allow_non_json else 7)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice([True, False])
    if kind == 2:
        return rng.choice(_INTS + [rng.randint(-(10**12), 10**12)])
    if kind == 3:
        return rng.choice(_FLOATS + [rng.uniform(-1e6, 1e6), rng.random()])
    if kind in (4, 5):
        base = rng.choice(_STRINGS)
        extra = "".join(chr(rng.choice([rng.randint(32, 126), rng.randint(0xA0, 0x24F),
                                         rng.randint(0x1F300, 0x1F64F)]))
                        for _ in range(rng.randint(0, 6)))
        return base + extra
    if kind == 6:
        return f"{rng.randint(1900, 2100):04d}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    if kind == 7:
        return Decimal(f"{rng.randint(-10**8, 10**8)}.{rng.randint(0, 99):02d}")
    return dt.date(rng.randint(1950, 2080), rng.randint(1, 12), rng.randint(1, 28))


def _random_payload(rng: random.Random, depth: int = 0, *, allow_non_json: bool = False):
    roll = rng.random()
    if depth >= 4 or roll < 0.35:
        return _random_scalar(rng, allow_non_json=allow_non_json)
    if roll < 0.7:
        return {
            str(_random_scalar(rng, allow_non_json=False)): _random_payload(
                rng, depth + 1, allow_non_json=allow_non_json
            )
            for _ in range(rng.randint(0, 6))
        }
    seq = [_random_payload(rng, depth + 1, allow_non_json=allow_non_json)
           for _ in range(rng.randint(0, 6))]
    return tuple(seq) if rng.random() < 0.2 else seq


def _corpus(seed: int, n: int, *, allow_non_json: bool = False) -> list:
    rng = random.Random(seed)
    return [_random_payload(rng, allow_non_json=allow_non_json) for _ in range(n)]


JSON_CORPUS = _EDGE_PAYLOADS + _corpus(20261031, 1500)
MIXED_CORPUS = _NON_JSON_PAYLOADS + _corpus(4711, 400, allow_non_json=True)


def _outcome(fn, payload):
    """(\"ok\", Ergebnis) oder (\"err\", Ausnahmetyp) -- beides muss gleich sein."""
    try:
        return ("ok", fn(payload))
    except (TypeError, ValueError) as exc:
        return ("err", type(exc))


def _same(a, b) -> bool:
    if a[0] != b[0]:
        return False
    if a[0] == "err":
        return a[1] is b[1]
    return a[1] == b[1]


# ---------------------------------------------------------------------------
# 1. Laufzeit-Vergleich je aufrufbarer Bestands-Variante
# ---------------------------------------------------------------------------


def _dict_only(payload):
    return payload if isinstance(payload, dict) else {"value": payload}


def _variants():
    """(Name, alte Implementierung, neue Implementierung, nur-Dict-Eingabe)."""
    from services import (
        allocation_evidence_replay,
        backtest_stress,
        cost_disclosure,
        depot_snapshot,
        financial_coverage_attestation,
        goal_analysis_snapshot,
        goal_revision_decision,
        pension_transfer_ledger_snapshot,
        portfolio_data_policy,
        portfolio_handoff,
        portfolio_reconciliation,
        preference_snapshot,
        privacy_erasure,
        product_eligibility,
        reserve_funding_ledger,
        reserve_funding_ledger_snapshot,
        risk_capacity_evaluation_snapshot,
        risk_override_decision,
        risk_profile_signoff,
    )
    from services.currency import fx_rates
    from services.onsite_signature import service as onsite_service

    def canon(scheme):
        return lambda p: canonical_json(p, scheme=scheme)

    def digest(scheme):
        return lambda p: evidence_hash(p, scheme=scheme)

    def without_contract_hash(scheme):
        return lambda p: evidence_hash(
            {k: v for k, v in p.items() if k != "contract_hash"}, scheme=scheme
        )

    def shadow_new(p):
        return canonical_json(p, scheme=SCHEME_V1) if p else None

    def shadow_old(p):
        out = goal_analysis_snapshot.serialize_shadow_optimization(p)
        if out is None and p:
            # Bestand faengt TypeError/ValueError ab und liefert None.
            raise TypeError("serialize_shadow_optimization -> None")
        return out

    def handoff_snapshot_new(p):
        text = canonical_json(p, scheme=SCHEME_LEGACY_UNSORTED_UTF8)
        return text, evidence.sha256_hex(text)

    return [
        # SCHEME_V1
        ("risk_profile_signoff._sha256", risk_profile_signoff._sha256, digest(SCHEME_V1), False),
        ("goal_revision_decision._sha256", goal_revision_decision._sha256, digest(SCHEME_V1), False),
        ("risk_override_decision.compute_decision_hash",
         lambda p: risk_override_decision.compute_decision_hash(
             {n: p for n in risk_override_decision.HASHED_FIELDS}),
         lambda p: evidence_hash({n: p for n in risk_override_decision.HASHED_FIELDS}),
         False),
        ("financial_coverage_attestation._canonical",
         financial_coverage_attestation._canonical, canon(SCHEME_V1), False),
        ("risk_capacity_evaluation_snapshot._canonical",
         risk_capacity_evaluation_snapshot._canonical, canon(SCHEME_V1), False),
        ("reserve_funding_ledger_snapshot._canonical",
         reserve_funding_ledger_snapshot._canonical, canon(SCHEME_V1), False),
        ("allocation_evidence_replay._canonical_json",
         allocation_evidence_replay._canonical_json, canon(SCHEME_V1), False),
        ("onsite_signature.service._canonical", onsite_service._canonical, canon(SCHEME_V1), True),
        ("goal_analysis_snapshot.serialize_shadow_optimization", shadow_old, shadow_new, False),
        # SCHEME_V1_ASCII
        ("depot_snapshot._canonical", depot_snapshot._canonical, canon(SCHEME_V1_ASCII), False),
        ("depot_snapshot._sha256", depot_snapshot._sha256, digest(SCHEME_V1_ASCII), False),
        ("pension_transfer_ledger_snapshot._canonical",
         pension_transfer_ledger_snapshot._canonical, canon(SCHEME_V1_ASCII), False),
        ("pension_transfer_ledger_snapshot._sha256",
         pension_transfer_ledger_snapshot._sha256, digest(SCHEME_V1_ASCII), False),
        ("portfolio_reconciliation._canonical",
         portfolio_reconciliation._canonical, canon(SCHEME_V1_ASCII), False),
        ("portfolio_reconciliation._sha256",
         portfolio_reconciliation._sha256, digest(SCHEME_V1_ASCII), False),
        ("portfolio_data_policy._canonical",
         portfolio_data_policy._canonical, canon(SCHEME_V1_ASCII), False),
        ("privacy_erasure._canonical", privacy_erasure._canonical, canon(SCHEME_V1_ASCII), False),
        ("reserve_funding_ledger._hash_payload",
         reserve_funding_ledger._hash_payload, without_contract_hash(SCHEME_V1_ASCII), True),
        # SCHEME_V1_STR_DEFAULT
        ("portfolio_handoff.handoff_business_key_hash",
         lambda p: portfolio_handoff.handoff_business_key_hash(
             mandate_id="M-1", run_id="R-1", trades=[p], total_value_rappen=125000050,
             recipient_name="  Bank  Zürich "),
         lambda p: evidence_hash({
             "schema": "PortfolioHandoffBusinessKeyV1", "mandate_id": "M-1",
             "recommendation_run_id": "R-1", "live_total_value_rappen": 125000050,
             "recipient": "bank zürich", "trades": [p]}, scheme=SCHEME_V1_STR_DEFAULT),
         False),
        # SCHEME_V1_ASCII_STR_DEFAULT
        ("currency.fx_rates._fingerprint", fx_rates._fingerprint,
         digest(SCHEME_V1_ASCII_STR_DEFAULT), False),
        # SCHEME_LEGACY_SPACED_STR_DEFAULT
        ("cost_disclosure.cost_disclosure_content_hash",
         cost_disclosure.cost_disclosure_content_hash,
         digest(SCHEME_LEGACY_SPACED_STR_DEFAULT), True),
        ("product_eligibility.canonical_hash", product_eligibility.canonical_hash,
         digest(SCHEME_LEGACY_SPACED_STR_DEFAULT), False),
        ("preference_snapshot._canonical", preference_snapshot._canonical,
         canon(SCHEME_LEGACY_SPACED_STR_DEFAULT), False),
        # SCHEME_LEGACY_UNSORTED_UTF8
        ("portfolio_handoff.snapshot_json_and_sha256",
         portfolio_handoff.snapshot_json_and_sha256, handoff_snapshot_new, False),
        # Konstante: der Stress-Katalog
        ("backtest_stress.stress_catalog_hash",
         lambda _p: backtest_stress.stress_catalog_hash(),
         lambda _p: evidence_hash(backtest_stress._SCENARIOS, scheme=SCHEME_V1_ASCII),
         False),
    ]


_VARIANTS = _variants()


@pytest.mark.parametrize(
    "name,old,new,dict_only", _VARIANTS, ids=[v[0] for v in _VARIANTS]
)
def test_runtime_variant_is_byte_identical_to_core_evidence(name, old, new, dict_only):
    checked = 0
    for corpus in (JSON_CORPUS, MIXED_CORPUS):
        for payload in corpus:
            if dict_only:
                payload = _dict_only(payload)
            a, b = _outcome(old, payload), _outcome(new, payload)
            assert _same(a, b), f"{name}: Abweichung fuer {payload!r}: alt={a!r} neu={b!r}"
            checked += 1
    assert checked > 1800


# ---------------------------------------------------------------------------
# 1b. Alt gegen neu: eingefrorene Kopie des Codes VOR K-1b gegen heute
# ---------------------------------------------------------------------------
# Die Lambdas sind woertliche Kopien der json.dumps/sha256-Zeilen von
# origin/develop 9e6b7dd9 (vor der Delegation an core.evidence). Damit ist
# die Byte-Gleichheit der delegierten Produktionsfunktionen gegen den
# Altbestand belegt -- nicht nur gegen core.evidence.


def _legacy_implementations():
    from services import backtest_stress, risk_override_decision

    def h(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def v1(p):
        return json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def ascii_(p):
        return json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    def shadow(p):
        if not p:
            return None
        return json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def reserve(p):
        payload = {key: value for key, value in p.items() if key != "contract_hash"}
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def handoff_key(p):
        payload = {
            "schema": "PortfolioHandoffBusinessKeyV1", "mandate_id": "M-1",
            "recommendation_run_id": "R-1", "live_total_value_rappen": 125000050,
            "recipient": "bank zürich", "trades": [p],
        }
        return h(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                            default=str))

    def fx(p):
        return hashlib.sha256(
            json.dumps(p, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()

    def handoff_snapshot(p):
        text = json.dumps(p, ensure_ascii=False)
        return text, h(text)

    return {
        "risk_profile_signoff._sha256": lambda p: h(v1(p)),
        "goal_revision_decision._sha256": lambda p: h(v1(p)),
        "risk_override_decision.compute_decision_hash":
            lambda p: h(v1({n: p for n in risk_override_decision.HASHED_FIELDS})),
        "financial_coverage_attestation._canonical": v1,
        "risk_capacity_evaluation_snapshot._canonical": v1,
        "reserve_funding_ledger_snapshot._canonical": v1,
        "allocation_evidence_replay._canonical_json": v1,
        "onsite_signature.service._canonical": v1,
        "goal_analysis_snapshot.serialize_shadow_optimization": shadow,
        "depot_snapshot._canonical": ascii_,
        "depot_snapshot._sha256": lambda p: h(ascii_(p)),
        "pension_transfer_ledger_snapshot._canonical": ascii_,
        "pension_transfer_ledger_snapshot._sha256": lambda p: h(ascii_(p)),
        "portfolio_reconciliation._canonical": ascii_,
        "portfolio_reconciliation._sha256": lambda p: h(ascii_(p)),
        "portfolio_data_policy._canonical": ascii_,
        "privacy_erasure._canonical": ascii_,
        "reserve_funding_ledger._hash_payload": reserve,
        "portfolio_handoff.handoff_business_key_hash": handoff_key,
        "currency.fx_rates._fingerprint": fx,
        "cost_disclosure.cost_disclosure_content_hash":
            lambda p: h(json.dumps(dict(p), sort_keys=True, default=str)),
        "product_eligibility.canonical_hash": lambda p: h(json.dumps(p, sort_keys=True, default=str)),
        "preference_snapshot._canonical": lambda p: json.dumps(p, sort_keys=True, default=str),
        "portfolio_handoff.snapshot_json_and_sha256": handoff_snapshot,
        "backtest_stress.stress_catalog_hash": lambda _p: h(json.dumps(
            backtest_stress._SCENARIOS, sort_keys=True, separators=(",", ":"), ensure_ascii=True)),
    }


_LEGACY = _legacy_implementations()


def test_every_runtime_variant_has_a_frozen_legacy_copy():
    assert sorted(_LEGACY) == sorted(v[0] for v in _VARIANTS)


@pytest.mark.parametrize(
    "name,production,_core,dict_only", _VARIANTS, ids=[v[0] for v in _VARIANTS]
)
def test_production_is_byte_identical_to_frozen_pre_delegation_code(name, production, _core, dict_only):
    legacy = _LEGACY[name]
    for corpus in (JSON_CORPUS, MIXED_CORPUS):
        for payload in corpus:
            if dict_only:
                payload = _dict_only(payload)
            a, b = _outcome(legacy, payload), _outcome(production, payload)
            if name == "goal_analysis_snapshot.serialize_shadow_optimization" and a[0] == "err":
                # Bestand faengt TypeError/ValueError ab und liefert None (Wrapper -> TypeError).
                a = ("err", TypeError)
            assert _same(a, b), f"{name}: Abweichung fuer {payload!r}: alt={a!r} neu={b!r}"


# ---------------------------------------------------------------------------
# Eigenschaften der Schemata selbst
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", evidence.SCHEMES)
def test_scheme_equals_literal_json_dumps(scheme):
    """Schema == die frozen json.dumps-Argumente (Bytes), auch fuer Non-JSON."""
    kwargs = scheme_dumps_kwargs(scheme)
    for payload in JSON_CORPUS + MIXED_CORPUS:
        a = _outcome(lambda p: json.dumps(p, **kwargs), payload)
        b = _outcome(lambda p: canonical_json(p, scheme=scheme), payload)
        assert _same(a, b)


def test_scheme_kwargs_are_frozen():
    """Die Bytes der Schemata sind ein Vertrag: Argumente nie umdefinieren."""
    compact = (",", ":")
    assert {s: scheme_dumps_kwargs(s) for s in evidence.SCHEMES} == {
        SCHEME_V1: {"sort_keys": True, "separators": compact, "ensure_ascii": False},
        SCHEME_V1_ASCII: {"sort_keys": True, "separators": compact, "ensure_ascii": True},
        SCHEME_V1_STR_DEFAULT: {"sort_keys": True, "separators": compact,
                                "ensure_ascii": False, "default": str},
        SCHEME_V1_ASCII_STR_DEFAULT: {"sort_keys": True, "separators": compact,
                                      "ensure_ascii": True, "default": str},
        SCHEME_LEGACY_SPACED: {"sort_keys": True, "ensure_ascii": True},
        SCHEME_LEGACY_SPACED_STR_DEFAULT: {"sort_keys": True, "ensure_ascii": True,
                                           "default": str},
        SCHEME_LEGACY_UNSORTED_UTF8: {"sort_keys": False, "ensure_ascii": False},
    }


def test_known_answers():
    payload = {"b": [1, 2.5, None], "a": "Zürich 💶", "c": {"y": True, "x": -0.0}}
    assert canonical_json(payload) == '{"a":"Zürich 💶","b":[1,2.5,null],"c":{"x":-0.0,"y":true}}'
    assert canonical_json(payload, scheme=SCHEME_V1_ASCII) == (
        '{"a":"Z\\u00fcrich \\ud83d\\udcb6","b":[1,2.5,null],"c":{"x":-0.0,"y":true}}'
    )
    assert canonical_json(payload, scheme=SCHEME_LEGACY_SPACED) == (
        '{"a": "Z\\u00fcrich \\ud83d\\udcb6", "b": [1, 2.5, null], "c": {"x": -0.0, "y": true}}'
    )
    assert evidence_hash({}) == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    assert evidence_hash(payload) == evidence.sha256_hex(canonical_json(payload))


def test_non_json_values_raise_without_str_default_and_stringify_with_it():
    for scheme in evidence.SCHEMES:
        if scheme in _STR_DEFAULT_SCHEMES:
            assert canonical_json({"d": Decimal("1.10")}, scheme=scheme).replace(" ", "") == '{"d":"1.10"}'
        else:
            with pytest.raises(TypeError):
                canonical_json({"d": Decimal("1.10")}, scheme=scheme)


def test_nan_is_kept_as_in_the_legacy_serialisation():
    assert canonical_json([math.nan, math.inf, -math.inf]) == "[NaN,Infinity,-Infinity]"


def test_unknown_scheme_is_rejected():
    with pytest.raises(ValueError):
        canonical_json({}, scheme="v2")


# ---------------------------------------------------------------------------
# 2. Quelltext-Inventar: jede Evidence-Stelle -> Schema (oder bespoke)
# ---------------------------------------------------------------------------
#
# Je (Datei, Funktions-Qualname) die Folge der Serialisierungsaufrufe in
# Quelltext-Reihenfolge:
#   (CJ|EH, SCHEMA)  -- an core.evidence delegiert (K-1b): canonical_json bzw.
#                       evidence_hash (Funktion wird mitgefuehrt), genau dieses Schema
#   (SH, None)       -- core.evidence.sha256_hex (ohne Schema)
#   ("json", SCHEMA) -- eigene json.dumps-Zeile, deren Argumente exakt SCHEMA sind
#   ("json", None)   -- eigene json.dumps-Zeile, die KEINEM Schema entspricht (bespoke)
# Delegiert wurden nur v1/v1-ascii/v1-str-default/v1-ascii-str-default;
# legacy-*, bespoke und Nicht-JSON-Hashes sind unangetastet.

CJ = "canonical_json"  # core.evidence.canonical_json(obj, scheme=...)
EH = "evidence_hash"   # core.evidence.evidence_hash(payload, scheme=...)
SH = "sha256_hex"      # core.evidence.sha256_hex(text) -- ohne Schema
J = "json"

SITES: dict[tuple[str, str], tuple[tuple[str, str | None], ...]] = {
    # --- delegiert: SCHEME_V1 ---
    ("services/allocation_evidence_replay.py", "_canonical_json"): ((CJ, SCHEME_V1),),
    ("services/cma_policy.py", "compute_content_hash"): ((EH, SCHEME_V1),),
    # H-310b A1: Inputs-Hash der Umschlagsbasis (Basisart inklusive).
    ("services/depot_check.py", "_turnover_inputs_hash"): ((EH, SCHEME_V1),),
    # H-314 W4-6: Hash des versionierten Bonitaets-Katalogs (Hinweisschwelle).
    ("services/depot_check.py", "<module>"): ((EH, SCHEME_V1),),
    ("services/financial_coverage_attestation.py", "_canonical"): ((CJ, SCHEME_V1),),
    ("services/financial_coverage_attestation.py", "compute_attestation_hash"): ((EH, SCHEME_V1),),
    ("services/financial_coverage_attestation.py", "fingerprint_cashflows"): ((EH, SCHEME_V1),),
    ("services/goal_analysis_snapshot.py", "serialize_shadow_optimization"): ((CJ, SCHEME_V1),),
    # R-00d (H-307 Q4): Fehlbetrags-Snapshot je Ziel, kanonisch SCHEME_V1 (Default)
    ("services/goal_analysis_snapshot.py", "goal_shortfall_snapshot_json"): ((CJ, SCHEME_V1),),
    ("services/goal_revision_decision.py", "_sha256"): ((EH, SCHEME_V1),),
    ("services/goal_revision_decision.py", "record_goal_revision_decision"): ((CJ, SCHEME_V1),),
    ("services/onsite_signature/service.py", "_canonical"): ((CJ, SCHEME_V1),),
    ("services/portfolio_engine.py", "evaluate_goal_sensitivity._model_input_hash"): ((EH, SCHEME_V1),),
    ("services/reserve_funding_ledger_snapshot.py", "_canonical"): ((CJ, SCHEME_V1),),
    ("services/risk_capacity_evaluation_snapshot.py", "_canonical"): ((CJ, SCHEME_V1),),
    ("services/risk_override_decision.py", "compute_decision_hash"): ((EH, SCHEME_V1),),
    # H10 Nachtrag 1: Hash-Kette der Datenschutz-Fallereignisse.
    ("services/privacy_case_events.py", "_event_hash"): ((EH, SCHEME_V1),),
    # H10 Nachtrag 2: Manifest-Hash und Schema-Hash blockierter Payloads.
    ("services/egress_manifest.py", "manifest_hash"): ((EH, SCHEME_V1),),
    ("services/egress_manifest.py", "payload_schema_hash"): ((EH, SCHEME_V1),),
    # A1201c-01 (H-380) / H-389: Siegel der Installation des Fondsreihen-Records
    # (Domaene ares/fund-series-record/2, v1 kanonisch, ohne die Siegelfelder).
    ("services/backtest_data.py", "_record_seal_text"): ((CJ, SCHEME_V1),),
    # H-226 B5a: Bindung des Idempotency-Keys an den kanonischen Body und ETag
    # lesender Ressourcen (v1, keine versiegelten Altbelege).
    ("services/integration_kernel.py", "canonical_body_sha256"): ((EH, SCHEME_V1),),
    ("services/integration_kernel.py", "resource_etag"): ((EH, SCHEME_V1),),
    # C-H272-02: HMAC je Zeile des Loeschjournals ueber die kanonische v1-Form.
    ("services/client_erasure.py", "_mac"): ((CJ, SCHEME_V1),),


    # C-H260-01/03: Pruefwert der Vier-Augen-Antraege und Befehls-Fingerabdruck
    # konditionaler Schreibbefehle (Body-Hash + If-Match), v1.
    ("services/dual_control.py", "payload_digest"): ((EH, SCHEME_V1),),
    # D1-6 (H-328 P0-2a): Pruefwert einer NAV-Reihe (Zustand vor/nach einem
    # Import, an die Vier-Augen-Freigabe gebunden) und Inhalts-Hash des Auftrags.
    ("services/nav_history_import.py", "series_state_sha256"): ((EH, SCHEME_V1),),
    ("services/nav_history_import.py", "_content_sha256"): ((EH, SCHEME_V1),),
    # PK-36 (H-361 Paket 7): Pruefwert der im Backtest gelesenen NAV-Werte einer
    # Fassung (Bindung im Ergebnis), v1.
    ("services/fund_nav_series.py", "FundSeriesSnapshot.points_sha256"): ((EH, SCHEME_V1),),
    ("services/integration_kernel.py", "command_sha256"): ((EH, SCHEME_V1),),
    ("services/security_incident_register.py", "_artifact_seal"): ((EH, SCHEME_V1),),
    # H8 N-890-10: Siegel der append-only Nachweise (KYC, Abgabe) und
    # Inhalts-Hash der rechtlichen Angaben -- Router schreiben, Gate rechnet nach.
    ("routers/clients.py", "_row_seal"): ((EH, SCHEME_V1),),
    # H-193 (N-939-02): Hash der gesehenen Eignungsregeln im Audit.
    ("services/product_eligibility_governance.py", "seen_rules_sha256"): ((EH, SCHEME_V1_ASCII),),
    ("services/recommendation_release_gate.py", "legal_profile_hash"): ((EH, SCHEME_V1),),
    # H-179 L2/L3: Vorlagen-Hash der Vertragsvorlage und Hash des Datenschutzabschnitts.
    ("services/recommendation_release_gate.py", "contract_template_state"): ((EH, SCHEME_V1),),
    ("services/recommendation_release_gate.py", "privacy_section_state"): ((EH, SCHEME_V1),),
    ("services/recommendation_release_gate.py", "row_seal"): ((EH, SCHEME_V1),),
    # H-179 N-927S-01: eingefrorene Postfach-Identitaet (an die Freigabe-ID gebunden).
    ("services/recommendation_release_gate.py", "owner_mailbox_digest"): ((EH, SCHEME_V1),),
    ("services/risk_profile_signoff.py", "_sha256"): ((EH, SCHEME_V1),),
    # --- delegiert: SCHEME_V1_ASCII ---
    ("services/backtest_stress.py", "stress_catalog_hash"): ((EH, SCHEME_V1_ASCII),),
    # H-314 W4-1: Fenster der CHF-Ereignisse E1/E2 und Katalog der Faktorschocks
    # (Bindung im DepotCheckAnalysisV3), gleiches Schema wie der Stress-Katalog.
    ("services/backtest_stress.py", "chf_event_windows_hash"): ((EH, SCHEME_V1_ASCII),),
    ("services/depot_check.py", "hypothetical_stress_catalog_hash"): ((EH, SCHEME_V1_ASCII),),
    ("services/depot_snapshot.py", "_canonical"): ((CJ, SCHEME_V1_ASCII),),
    ("services/depot_snapshot.py", "_sha256"): ((EH, SCHEME_V1_ASCII),),
    ("services/market_data/cache.py", "_hash_args"): ((EH, SCHEME_V1_ASCII),),
    ("services/optimizer/solver.py", "goal_economic_fingerprint"): ((CJ, SCHEME_V1_ASCII),),
    ("services/pension_transfer_ledger_snapshot.py", "_canonical"): ((CJ, SCHEME_V1_ASCII),),
    ("services/pension_transfer_ledger_snapshot.py", "_sha256"): ((EH, SCHEME_V1_ASCII),),
    ("services/portfolio_data_policy.py", "_canonical"): ((CJ, SCHEME_V1_ASCII),),
    ("services/portfolio_data_policy.py", "parse_portfolio_data_policy"): ((EH, SCHEME_V1_ASCII),),
    ("services/portfolio_engine_cma.py", "_sub_asset_class_code_default_evidence"): ((EH, SCHEME_V1_ASCII),),
    # H-314 W4-5: Inhalts-Bindung der CMA-Zeile samt Korrelationsdigest (V3-Input cma_hash).
    ("services/portfolio_engine_cma.py", "cma_content_binding"): ((EH, SCHEME_V1_ASCII),),
    ("services/portfolio_engine_gesamtvermoegen.py", "total_wealth_projection_basis"): ((EH, SCHEME_V1_ASCII),),
    ("services/portfolio_reconciliation.py", "_canonical"): ((CJ, SCHEME_V1_ASCII),),
    ("services/portfolio_reconciliation.py", "_sha256"): ((EH, SCHEME_V1_ASCII),),
    ("services/privacy_erasure.py", "_canonical"): ((CJ, SCHEME_V1_ASCII),),
    ("services/reserve_funding_ledger.py", "_hash_payload"): ((EH, SCHEME_V1_ASCII),),
    ("services/reserve_split_snapshot.py", "split_contract_hash"): ((EH, SCHEME_V1_ASCII),),
    # --- delegiert: SCHEME_V1_STR_DEFAULT / SCHEME_V1_ASCII_STR_DEFAULT ---
    ("services/portfolio_handoff.py", "handoff_business_key_hash"): ((EH, SCHEME_V1_STR_DEFAULT),),
    ("services/risk_capacity_plausibility.py", "_evaluation_hash"): ((EH, SCHEME_V1_STR_DEFAULT),),
    # H-292 BT-16 (D10): Fingerabdruck der Backtest-Eingaben (Zeitstempel als str).
    ("services/backtest_strategy.py", "backtest_input_evidence"): (
        (EH, SCHEME_V1_STR_DEFAULT), (EH, SCHEME_V1_STR_DEFAULT),
    ),
    ("services/currency/fx_rates.py", "_fingerprint"): ((EH, SCHEME_V1_ASCII_STR_DEFAULT),),
    ("services/portfolio_engine_allocation_integrity.py", "allocation_context_hash_for"):
        ((EH, SCHEME_V1_ASCII_STR_DEFAULT),),
    # --- gemischt (Quelltext-Reihenfolge) ---
    # E2a Nachhaltigkeitspraeferenzen (Dok. 106): Ausschlussliste, Decision-
    # Hash (v1) und Audit-Payload (sortierte Keys, Standardtrenner).
    ("routers/profiling.py", "create_sustainability_preference"): (
        (J, None),                    # exclusions_json
        (EH, SCHEME_V1),              # decision_hash
        (J, SCHEME_LEGACY_SPACED),    # Audit-new_value
    ),
    # Definitions-Hash des Fragebogens: sortiert, kompakt, UTF-8 = v1 (eigene
    # json.dumps-Zeile, weil das Blatt core.evidence nicht importieren darf).
    ("core/sustainability_preference.py", "definition_hash"): ((J, SCHEME_V1),),
    # EXE-P (H-187): Pruefwert der Vorlagewerte fuer das TEST-Referenzpaket des
    # Packaging-Smokes (sortiert, kompakt, ASCII = v1-ascii; eigene json.dumps-
    # Zeile, keine neue Modulkante zu core.evidence).
    ("services/portfolio_engine_house_matrix.py", "reference_template_sha256"): ((J, SCHEME_V1_ASCII),),
    ("services/manual_target_allocation.py", "build_manual_target_allocation"): (
        (CJ, SCHEME_V1),                         # sub_allocations_json
        (CJ, SCHEME_V1),                         # effective_constraints_json
        (J, SCHEME_LEGACY_SPACED_STR_DEFAULT),  # preferences_json-Snapshot
        (J, None),                              # optimizer_reasoning_json (unsortiert)
        (CJ, SCHEME_V1),                         # effective_constraints_json nach Ledger-Bindung
    ),
    ("services/portfolio_engine.py", "generate_target_allocation"): (
        (J, SCHEME_LEGACY_SPACED_STR_DEFAULT),  # preferences_json-Snapshot
        (CJ, SCHEME_V1_ASCII),                   # stress_evaluations_json
        (J, None),                              # goal_achievability_json (unsortiert)
        (CJ, SCHEME_V1),                         # sub_allocations_json
        (CJ, SCHEME_V1),                         # effective_constraints_json
    ),
    ("services/portfolio_engine.py", "_compute_input_snapshot_hash"): (
        (J, SCHEME_LEGACY_SPACED),  # Sortierschluessel der Ziel-Items (kein Hash-Text)
        (J, SCHEME_LEGACY_SPACED),  # C8 input_snapshot_hash
    ),
    # --- unangetastet: legacy-* ---
    ("routers/pdf_reports.py", "_audit_hash_for_mandate"): ((J, SCHEME_LEGACY_SPACED),),
    ("services/pension_transfer_ledger.py", "PensionTransferLedgerV1.build"): ((J, SCHEME_LEGACY_SPACED),),
    ("services/portfolio_engine_mc_simulation.py", "_run_allocation_monte_carlo"):
        ((J, SCHEME_LEGACY_SPACED), (J, SCHEME_LEGACY_SPACED)),
    ("schemas/allocation.py", "preferences_json_without_ignored_keys"):
        ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT),),
    ("services/cost_disclosure.py", "cost_disclosure_content_hash"): ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT),),
    ("services/document_archive.py", "content_hash_for"): ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT),),
    ("services/preference_snapshot.py", "_canonical"): ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT),),
    ("services/product_eligibility.py", "canonical_hash"): ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT),),
    ("services/portfolio_engine.py", "build_target_payload_from_allocation"):
        ((J, SCHEME_LEGACY_SPACED_STR_DEFAULT), (J, SCHEME_LEGACY_SPACED_STR_DEFAULT)),
    ("services/portfolio_handoff.py", "snapshot_json_and_sha256"): ((J, SCHEME_LEGACY_UNSORTED_UTF8),),
    # --- unangetastet: bespoke (kein Schema) ---
    # unsortiert, kompakt, UTF-8: der Hash bindet die gespeicherten Bytes
    ("services/goal_analysis_snapshot.py", "serialize_goal_achievability"): ((J, None),),
    # unsortiert, kompakt, ASCII, Digest auf 16 Hex gekuerzt
    ("services/cma_correlation_provenance.py", "correlation_matrix_digest"): ((J, None),),
    # allow_nan=False (NaN wirft), Digest auf 12 Hex gekuerzt (Cache-Schluessel)
    ("services/optimizer/solver.py", "build_optimizer_context"): ((J, None),),
    # unsortiert, kompakt, ASCII (Seed-Material)
    ("services/optimizer/solver.py", "optimizer_content_seed"): ((J, None),),
    # Bestandssiegel (#869): je Altzeile ein JSON-Array der Spalten in fester
    # Reihenfolge (keine Schluessel), kompakt, UTF-8, zeilenweise mit
    # Zeilenumbruch in einen sha256 eingespeist; Zeilen nach id sortiert
    ("services/audit.py", "_legacy_seal_digest"): ((J, None),),
    # CCX-P2: Projektions-Hash eines Quellobjekts (old_hash/new_hash eines
    # Invalidationsereignisses) -- byte-gleich SCHEME_V1 (sortiert, kompakt,
    # UTF-8), Werte vorher typisiert (Float als repr-Text, Decimal/Datum als
    # Text), domaenensepariert ueber
    # ``Ares<NUL>ares/advisory-invalidation/1/<tabelle><NUL>``.
    ("models/snapshots.py", "projection_hash"): ((J, SCHEME_V1),),
    # CCX-P4: validation_hash/approval_hash der Allocation-Publikation --
    # canonical_json SCHEME_V1 (sortiert, kompakt, UTF-8), nur Integer/Strings
    # (Float verboten), domaenensepariert ueber
    # ``Ares<NUL>ares/advisory-envelope/1/allocation-publication-{validation,approval}<NUL>``.
    ("services/allocation_publication_gate.py", "_hash"): ((CJ, SCHEME_V1),),
    # CCX-P4 Nachtrag 1 (N-910-05): approval_hash als HMAC-SHA256 (Schluessel aus
    # dem Tenant-DEK) ueber dieselbe kanonische Form (SCHEME_V1, Domaene
    # ``.../allocation-publication-approval``).
    ("services/allocation_publication_approval.py", "approval_hash_for"): ((CJ, SCHEME_V1),),
}

_DELEGATABLE = {SCHEME_V1, SCHEME_V1_ASCII, SCHEME_V1_STR_DEFAULT, SCHEME_V1_ASCII_STR_DEFAULT}


def _normalize_kwargs(call: ast.Call) -> dict:
    out = {"sort_keys": False, "separators": None, "ensure_ascii": True, "default": None,
           "allow_nan": True, "indent": None}
    for kw in call.keywords:
        assert kw.arg is not None, "**kwargs an json.dumps ist nicht inventarisierbar"
        if kw.arg == "default":
            assert isinstance(kw.value, ast.Name)
            out["default"] = kw.value.id
        else:
            out[kw.arg] = ast.literal_eval(kw.value)
    if out["separators"] is not None:
        out["separators"] = tuple(out["separators"])
    if out["separators"] == (", ", ": ") and out["indent"] is None:
        out["separators"] = None
    return out


def _scheme_normalized(scheme: str) -> dict:
    kwargs = scheme_dumps_kwargs(scheme)
    out = {"sort_keys": False, "separators": None, "ensure_ascii": True, "default": None,
           "allow_nan": True, "indent": None}
    for key, value in kwargs.items():
        out[key] = value.__name__ if key == "default" else value
    return out


def _scheme_of(call: ast.Call) -> str | None:
    norm = _normalize_kwargs(call)
    matches = [s for s in evidence.SCHEMES if _scheme_normalized(s) == norm]
    return matches[0] if matches else None


CORE_KINDS = frozenset({CJ, EH, SH})


class _EvidenceImports:
    """Per AST aufgeloeste Importe aus ``core.evidence`` einer Datei.

    ``names``: lokaler Name -> Originalname (``from core.evidence import
    evidence_hash as _eh``); ``modules``: lokale Namen des Moduls selbst
    (``import core.evidence as _ev``, ``from core import evidence``,
    ``import core.evidence`` -> ``core.evidence``).
    """

    def __init__(self, tree: ast.Module):
        self.names: dict[str, str] = {}
        self.modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and not node.level:
                for a in node.names:
                    if node.module == "core.evidence":
                        self.names[a.asname or a.name] = a.name
                    elif node.module == "core" and a.name == "evidence":
                        self.modules.add(a.asname or "evidence")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "core.evidence":
                        self.modules.add(a.asname or "core.evidence")

    def resolve(self, node: ast.AST) -> str | None:
        """Originalname in core.evidence fuer ``name`` / ``alias.name``, sonst None."""
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            base = node.value
            dotted = (
                base.id if isinstance(base, ast.Name)
                else f"{base.value.id}.{base.attr}"
                if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name)
                else None
            )
            if dotted in self.modules:
                return node.attr
        return None


def _core_scheme(call: ast.Call, imports: _EvidenceImports) -> str | None:
    """Schema eines canonical_json/evidence_hash-Aufrufs (Standard v1).

    ``**kwargs`` sind nicht inventarisierbar (das Schema waere unsichtbar)
    und schlagen fehl; ``scheme`` muss eine (ggf. aliasierte)
    core.evidence-Konstante sein.
    """
    for kw in call.keywords:
        assert kw.arg is not None, (
            f"Zeile {call.lineno}: **kwargs an core.evidence ist nicht inventarisierbar"
        )
        if kw.arg == "scheme":
            name = imports.resolve(kw.value)
            assert name is not None and name.startswith("SCHEME_"), (
                f"Zeile {call.lineno}: scheme muss eine core.evidence-Konstante sein"
            )
            return getattr(evidence, name)
    assert len(call.args) <= 1, f"Zeile {call.lineno}: scheme nur als Keyword erlaubt"
    return SCHEME_V1


def _serialisations_by_function(
    rel: str, root: Path = BACKEND
) -> dict[str, list[tuple[str, str | None, int]]]:
    tree = ast.parse((root / rel).read_text(encoding="utf-8"))
    imports = _EvidenceImports(tree)
    found: dict[str, list[tuple[str, str | None, int, int]]] = {}
    stack: list[str] = []

    class Visitor(ast.NodeVisitor):
        def _scoped(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

        def visit_Call(self, node):
            f = node.func
            key = ".".join(stack) or "<module>"
            if (isinstance(f, ast.Attribute) and f.attr == "dumps"
                    and isinstance(f.value, ast.Name) and f.value.id in {"json", "_json"}):
                found.setdefault(key, []).append((J, _scheme_of(node), node.lineno, node.col_offset))
            elif (kind := imports.resolve(f)) in {CJ, EH}:
                found.setdefault(key, []).append(
                    (kind, _core_scheme(node, imports), node.lineno, node.col_offset)
                )
            elif kind == SH:
                assert not any(kw.arg is None for kw in node.keywords), node.lineno
                found.setdefault(key, []).append((SH, None, node.lineno, node.col_offset))
            self.generic_visit(node)

    Visitor().visit(tree)
    return {k: [(kind, s, ln) for kind, s, ln, _ in sorted(v, key=lambda e: (e[2], e[3]))]
            for k, v in found.items()}


@pytest.mark.parametrize("site", sorted(SITES), ids=lambda s: f"{s[0]}::{s[1]}")
def test_inventoried_site_serialises_exactly_as_inventoried(site):
    rel, qualname = site
    actual = _serialisations_by_function(rel).get(qualname, [])
    assert [(k, s) for k, s, _ in actual] == list(SITES[site]), (
        f"{rel}::{qualname} weicht vom Inventar ab: {actual}"
    )


def test_only_byte_proven_schemes_are_delegated():
    for site, entries in SITES.items():
        for kind, scheme in entries:
            if kind in (CJ, EH):
                assert scheme in _DELEGATABLE, (site, scheme)


def test_every_core_evidence_call_in_the_backend_is_inventoried():
    """Kein Aufruf an core.evidence ausserhalb des Inventars (sonst Inventar nachfuehren)."""
    inventoried = {
        site for site, entries in SITES.items() if any(k in CORE_KINDS for k, _ in entries)
    }
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.split("/")[0] in {"tests", "scripts", "alembic", "migrations"} or rel == "core/evidence.py":
            continue
        text = path.read_text(encoding="utf-8")
        # auch ``from core import evidence`` / Aliase; Aufloesung per AST
        if "core.evidence" not in text and "core import evidence" not in text:
            continue
        for qualname, entries in _serialisations_by_function(rel).items():
            if any(k in CORE_KINDS for k, _, _ in entries):
                assert (rel, qualname) in inventoried, f"{rel}::{qualname} ruft core.evidence auf"


# Negativkontrollen fuer das Inventar-Gate (Review N3, Experimente E3c/E7/E7b/E8):
# eine Kopie von services/risk_override_decision.py (Inventar: evidence_hash, v1)
# wird veraendert; das Gate muss die Abweichung melden.
_N3_REL = "services/risk_override_decision.py"
_N3_SITE = (_N3_REL, "compute_decision_hash")
_N3_CALL = "evidence_hash(decision_payload(decision))"


def _n3_copy(tmp_path: Path, transform) -> Path:
    src = (BACKEND / _N3_REL).read_text(encoding="utf-8")
    assert _N3_CALL in src and "from core.evidence import evidence_hash\n" in src
    target = tmp_path / _N3_REL
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(transform(src), encoding="utf-8")
    return tmp_path


def _n3_entries(root: Path):
    return [(k, s) for k, s, _ in _serialisations_by_function(_N3_REL, root).get(_N3_SITE[1], [])]


def test_n3_unchanged_copy_matches_inventory(tmp_path):
    assert _n3_entries(_n3_copy(tmp_path, lambda s: s)) == list(SITES[_N3_SITE])


def test_n3_scheme_via_double_star_kwargs_is_red(tmp_path):
    """E3c: ``**{"scheme": ...}`` darf nicht still als v1 gelesen werden."""
    root = _n3_copy(tmp_path, lambda s: s.replace(
        _N3_CALL, 'evidence_hash(decision_payload(decision), **{"scheme": "v1-ascii"})'))
    with pytest.raises(AssertionError, match="kwargs an core.evidence"):
        _n3_entries(root)


def test_n3_switch_evidence_hash_to_canonical_json_is_red(tmp_path):
    """E8: Wechsel der Funktion bei gleichem Schema faellt auf."""
    root = _n3_copy(tmp_path, lambda s: s.replace(
        "from core.evidence import evidence_hash\n",
        "from core.evidence import canonical_json, evidence_hash\n",
    ).replace(_N3_CALL, "canonical_json(decision_payload(decision))"))
    assert _n3_entries(root) == [(CJ, SCHEME_V1)] != list(SITES[_N3_SITE])


@pytest.mark.parametrize(
    "imp,call",
    [
        ("from core.evidence import evidence_hash as _eh\n",
         "_eh(decision_payload(decision), scheme=_A)"),
        ("import core.evidence as _ev\n",
         "_ev.evidence_hash(decision_payload(decision), scheme=_ev.SCHEME_V1_ASCII)"),
        ("from core import evidence\n",
         "evidence.evidence_hash(decision_payload(decision), scheme=evidence.SCHEME_V1_ASCII)"),
    ],
    ids=["E7_function_alias", "E7b_module_alias", "from_core_import_evidence"],
)
def test_n3_aliased_imports_are_resolved(tmp_path, imp, call):
    """E7/E7b: Aliase werden aufgeloest -- Schemawechsel auf v1-ascii ist rot."""
    imp_full = imp + ("from core.evidence import SCHEME_V1_ASCII as _A\n" if "_A)" in call else "")
    root = _n3_copy(tmp_path, lambda s: s.replace(
        "from core.evidence import evidence_hash\n", imp_full).replace(_N3_CALL, call))
    assert _n3_entries(root) == [(EH, SCHEME_V1_ASCII)] != list(SITES[_N3_SITE])


def test_core_evidence_is_a_stdlib_leaf():
    """Blatt im Import-Graph: kein interner Import, also kein Zyklus moeglich."""
    tree = ast.parse((BACKEND / "core" / "evidence.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "hashlib", "json", "types", "typing"}


# ---------------------------------------------------------------------------
# 3. Optional: Property-Test mit hypothesis (nur wenn installiert)
# ---------------------------------------------------------------------------


def test_hypothesis_property_v1_and_ascii_match_legacy_helpers():
    hypothesis = pytest.importorskip("hypothesis")
    st = pytest.importorskip("hypothesis.strategies")
    from services import depot_snapshot, risk_profile_signoff

    scalars = (st.none() | st.booleans() | st.integers() | st.floats(allow_nan=True)
               | st.text())
    payloads = st.recursive(
        scalars,
        lambda children: st.lists(children, max_size=5)
        | st.dictionaries(st.text(max_size=8), children, max_size=5),
        max_leaves=30,
    )

    @hypothesis.settings(max_examples=400, deadline=None)
    @hypothesis.given(payloads)
    def check(payload):
        assert risk_profile_signoff._sha256(payload) == evidence_hash(payload)
        assert depot_snapshot._canonical(payload) == canonical_json(payload, scheme=SCHEME_V1_ASCII)

    check()


def test_corpus_is_broad():
    """Selbstkontrolle des Korpus (sonst waere die Gleichheit wenig wert)."""
    flat = json.dumps(JSON_CORPUS[:40], ensure_ascii=False, default=str)
    for needle in ("Zürich", "💶", "NaN", "Infinity", "-0.0", "null", "2026-10-31T"):
        assert needle in flat
    assert any(isinstance(p, tuple) for p in JSON_CORPUS)
    assert any(isinstance(p, dict) and not p for p in JSON_CORPUS)
    assert any(isinstance(p, dict) and any(isinstance(v, Decimal) for v in p.values())
               for p in MIXED_CORPUS)
