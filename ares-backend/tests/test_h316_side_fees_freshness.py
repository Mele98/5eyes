"""H-316 Freshness-Querschnitt (Regel «irrelevante Aenderung bleibt FRESH»).

* Gebuehr des heutigen Anbieters an einem Depot (``provider_fee_json``) ist ein
  Input der Prognose (IST-Linie): Strategie -> STALE, Eingabe-Hash aendert sich.
* Benchmark-Gebuehr am Mandat (``benchmark_fee_json``) wirkt nur auf Backtest
  und den eigenen Depotcheck-Snapshot: Strategie bleibt FRESH.
* Notiz an der Position (K-21) bleibt FRESH -- auch neben einer Gebuehr.
"""
from __future__ import annotations

import json

from models.mandates import Mandate
from models.wealth import WealthPosition
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _published
from tests.test_k21_position_note_stays_fresh import _edit_position, _freshness

FEE = json.dumps({"annual_bps": 110, "as_of": "2026-11-30", "fee_origin": "client_statement",
                  "vat_rate_bps": 810, "vat_status": "plus_vat"}, sort_keys=True, separators=(",", ":"))
BENCH = json.dumps({"annual_bps": 40, "fee_origin": "assumed_user_input", "vat_status": "no_vat"},
                   sort_keys=True, separators=(",", ":"))


def test_benchmark_fee_column_is_marked_not_advisory():
    from models.clients import ADVISORY_HASH_EXEMPT_INFO_KEY
    from models.snapshots import HASH_EXEMPT_INFO_KEY
    from services.effective_input_manifest import _columns

    assert ADVISORY_HASH_EXEMPT_INFO_KEY == HASH_EXEMPT_INFO_KEY
    assert Mandate.__table__.c.benchmark_fee_json.info.get(HASH_EXEMPT_INFO_KEY) is True
    assert "benchmark_fee_json" not in _columns(Mandate)
    assert "provider_fee_json" in _columns(WealthPosition)


def test_provider_fee_makes_strategy_stale(session_factory):  # noqa: F811
    _advisor, _approver, mid, *_rest = _published(session_factory, "h316-fee")
    assert _freshness(session_factory, mid)["freshness_status"] == "FRESH"
    _edit_position(session_factory, mid, provider_fee_json=FEE)
    fresh = _freshness(session_factory, mid)
    assert fresh["freshness_status"] != "FRESH", fresh


def test_benchmark_fee_keeps_strategy_fresh(session_factory):  # noqa: F811
    _advisor, _approver, mid, *_rest = _published(session_factory, "h316-bench")
    with session_factory() as db:
        db.get(Mandate, mid).benchmark_fee_json = BENCH
        db.commit()
    assert _freshness(session_factory, mid)["freshness_status"] == "FRESH"


def test_note_next_to_a_fee_stays_fresh(session_factory):  # noqa: F811
    _advisor, _approver, mid, *_rest = _published(session_factory, "h316-note")
    _edit_position(session_factory, mid, notes="Gebühr laut Kundenunterlagen geprüft")
    assert _freshness(session_factory, mid)["freshness_status"] == "FRESH"
