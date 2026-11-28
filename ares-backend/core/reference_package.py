"""H-206 S2: Format und Pruefwert der Referenzpakete (Stdlib-Blatt).

Format ``ares-reference-package/1`` (``ARES_REFERENCE_PACKAGE_FORMAT``): ein
JSON-Objekt mit genau den Schluesseln ``TOP_LEVEL_KEYS`` --

* ``format``, ``package_id`` (Paketlinie), ``package_version`` (>= 1),
  ``created_at`` (ISO-Datum), ``model_contract_version`` (=
  ``core.risk_parameter_set.PARAMETER_CONTRACT_VERSION``),
  ``rounding_policy_version`` (= ``core.presentation_rounding.
  ROUNDING_POLICY_VERSION``);
* ``policy``: Name, Engine und Obergrenzen (``POLICY_KEYS``);
* ``house_matrix``: Zeilen nach ``score_from`` aufsteigend, je Zeile alle
  Felder aus ``core.risk_parameter_set.RELEASE_HOUSE_MATRIX_FIELDS``;
* ``building_blocks``: nach (asset_class, sub_asset_class, jurisdiction)
  aufsteigend, je Zeile alle Felder aus ``RELEASE_BUILDING_BLOCK_FIELDS``;
* ``source_evidence``: mindestens eine dokumentierte Quelle
  (``title``, ``reference``, ``date``) ohne lokale Pfade;
* ``payload_sha256``: Pruefwert ueber die kanonische Payload ohne dieses Feld.

Kanonisch = ``json.dumps(sort_keys=True, separators=(",", ":"),
ensure_ascii=True)`` mit eigener Domain-Separation. Dieselbe Funktion nutzen
Import, Freigabe, Bindung und Pruefung der Entscheidungskette
(services/optimizer_policy_lifecycle.py). Die Kapitalmarktannahmen sind NICHT
Teil des Pakets (eigener Vier-Augen-Weg CMA_POLICY).

Ein Inhalts-Hash schuetzt die Integritaet, beweist aber keine Herkunft; die
Herkunft belegen ``source_evidence`` und die Vier-Augen-Freigabe.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

ARES_REFERENCE_PACKAGE_FORMAT = "ares-reference-package/1"
PACKAGE_HASH_DOMAIN = b"Ares\x00ares/reference-package/1\x00"
DECISION_HASH_DOMAIN = b"Ares\x00ares/reference-package-decision/1\x00"
MAX_PACKAGE_BYTES = 1_000_000
MIN_REASON_LENGTH = 10

TOP_LEVEL_KEYS = frozenset({
    "format", "package_id", "package_version", "created_at", "model_contract_version",
    "rounding_policy_version", "policy", "house_matrix", "building_blocks",
    "source_evidence", "payload_sha256",
})
POLICY_KEYS = frozenset({
    "policy_name", "optimizer_engine", "max_real_estate_bps", "max_alternatives_bps", "min_liquidity_bps",
})
EVIDENCE_KEYS = frozenset({"title", "reference", "date"})
ALLOWED_OPTIMIZER_ENGINES = frozenset({"goal_based_v1"})

STATUS_DRAFT = "DRAFT"
STATUS_SUBMITTED = "SUBMITTED"
STATUS_RELEASED = "RELEASED"
STATUS_REJECTED = "REJECTED"
STATUS_REVOKED = "REVOKED"
STATUS_SUPERSEDED = "SUPERSEDED"
VALID_RELEASE_STATUSES = frozenset({STATUS_RELEASED, STATUS_SUPERSEDED})

TEMPLATE_EVIDENCE_TITLE = "Vorlagewerte dieser Ares-Version – vom Anlagekomitee zu prüfen, nicht freigegeben"


class ReferencePackageInvalid(ValueError):
    """``REFERENCE_DATA_PACKAGE_INVALID``: Format oder Inhalt ungueltig."""

    reason_code = "REFERENCE_DATA_PACKAGE_INVALID"

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        super().__init__(message)
        self.problems = list(problems or [message])


class ReferencePackageHashMismatch(ValueError):
    """``REFERENCE_PACKAGE_HASH_MISMATCH``: Pruefwert passt nicht zum Inhalt."""

    reason_code = "REFERENCE_PACKAGE_HASH_MISMATCH"


def canonical_payload_json(payload: Mapping[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "payload_sha256"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def content_sha256(payload: Mapping[str, Any]) -> str:
    """Inhalts-Hash der kanonischen Payload (ohne ``payload_sha256``)."""
    return hashlib.sha256(PACKAGE_HASH_DOMAIN + canonical_payload_json(payload).encode("utf-8")).hexdigest()


def decision_hash(fields: Mapping[str, Any]) -> str:
    """Hash eines Kettenglieds der Entscheidungskette (inkl. Vorgaenger-Hash)."""
    canonical = json.dumps(dict(fields), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(DECISION_HASH_DOMAIN + canonical.encode("utf-8")).hexdigest()


def build_template_payload(
    *, house_matrix: list[dict[str, Any]], building_blocks: list[dict[str, Any]], template_sha256: str,
    contract_version: str, rounding_version: str, created_at: str,
) -> dict[str, Any]:
    """Vorlagewerte im Paketformat -- als zu pruefende, NICHT freigegebene
    Vorlage gekennzeichnet. Speichert und aktiviert nichts."""
    payload: dict[str, Any] = {
        "format": ARES_REFERENCE_PACKAGE_FORMAT,
        "package_id": "ares-vorlage",
        "package_version": 1,
        "created_at": created_at,
        "model_contract_version": contract_version,
        "rounding_policy_version": rounding_version,
        "policy": {
            "policy_name": "Hauspolitik (Vorlage)", "optimizer_engine": "goal_based_v1",
            "max_real_estate_bps": 2000, "max_alternatives_bps": 1000, "min_liquidity_bps": 0,
        },
        "house_matrix": house_matrix,
        "building_blocks": building_blocks,
        "source_evidence": [{
            "title": TEMPLATE_EVIDENCE_TITLE,
            "reference": "ares-reference-template/1:" + template_sha256,
            "date": None,
        }],
    }
    payload["payload_sha256"] = content_sha256(payload)
    return payload


__all__ = [
    "ALLOWED_OPTIMIZER_ENGINES",
    "ARES_REFERENCE_PACKAGE_FORMAT",
    "EVIDENCE_KEYS",
    "MAX_PACKAGE_BYTES",
    "MIN_REASON_LENGTH",
    "POLICY_KEYS",
    "ReferencePackageHashMismatch",
    "ReferencePackageInvalid",
    "STATUS_DRAFT",
    "STATUS_REJECTED",
    "STATUS_RELEASED",
    "STATUS_REVOKED",
    "STATUS_SUBMITTED",
    "STATUS_SUPERSEDED",
    "TEMPLATE_EVIDENCE_TITLE",
    "TOP_LEVEL_KEYS",
    "VALID_RELEASE_STATUSES",
    "build_template_payload",
    "canonical_payload_json",
    "content_sha256",
    "decision_hash",
]
