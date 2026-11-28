"""H-206: duenne Test-Fassade ueber die produktiven Bausteine.

Die Tests sprechen ``svc.<schritt>`` an; jeder Schritt ruft genau den
produktiven Code (core/reference_package.py, core/risk_parameter_set.py,
services/optimizer_policy_lifecycle.py, routers/allocation.py) mit denselben
Parametern, die auch der Router uebergibt (zulaessige Profile, Engine-Pruefung).
"""
from __future__ import annotations

from types import SimpleNamespace

import services.optimizer_policy_lifecycle as lc
from core.reference_package import content_sha256
from core.risk_parameter_set import assert_release_still_valid
from routers import allocation as alloc_router
from services.portfolio_engine import ALLOWED_HOUSE_MATRIX_PROFILES


def template_package() -> dict:
    return alloc_router.download_reference_package_template(current_user=None)


def validate_package_text(raw_text: str) -> SimpleNamespace:
    payload, canonical, digest = lc.validate_reference_package_text(
        raw_text, allowed_profiles=ALLOWED_HOUSE_MATRIX_PROFILES,
        feasibility=alloc_router._policy_engine_violations,
    )
    return SimpleNamespace(payload=payload, canonical_json=canonical, content_sha256=digest)


def import_draft(db, *, raw_text, filename, actor):
    return lc.import_reference_package(
        db, raw_text=raw_text, filename=filename, actor=actor,
        allowed_profiles=ALLOWED_HOUSE_MATRIX_PROFILES, feasibility=alloc_router._policy_engine_violations,
    )


def assert_release_not_revoked(db, record) -> None:
    """Dieselbe Pruefung wie services/advisory_decision_envelope.p5_decision_hashes."""
    ref = record.get("ic_release_ref") if isinstance(record, dict) else None
    assert_release_still_valid(record, lc.release_package_status(db, ref))


svc = SimpleNamespace(
    ReferencePackageError=lc.ReferencePackageError,
    content_sha256=content_sha256,
    template_package=template_package,
    validate_package_text=validate_package_text,
    import_draft=import_draft,
    submit=lc.submit_reference_package,
    approve=lc.approve_reference_package,
    reject=lc.reject_reference_package,
    revoke=lc.revoke_reference_package,
    assert_policy_activatable=lc.assert_policy_activatable,
    assert_release_not_revoked=assert_release_not_revoked,
    verify_decision_chain=lc.verify_reference_decision_chain,
)
