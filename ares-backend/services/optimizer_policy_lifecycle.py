"""Lebenszyklus einer OptimizerPolicy als versioniertes Aggregat.

POLICY-VERSION-IDENTITY-001: Eine Policy-Zeile, die aktiv ist oder von einer
TargetAllocation bzw. einem RecommendationRun referenziert wird, ist unter
ihrer ID unveraenderlich. Eine fachliche Aenderung erzeugt eine neue
Entwurfsversion mit neuer ID; House Matrix und Building Blocks werden
mitkopiert, damit jede Version ein vollstaendiges Aggregat ist.

POLICY-ACTIVATION-COMPLETENESS-001: Aktiv werden darf eine Policy nur mit
lueckenloser, ueberlappungsfreier House-Matrix-Abdeckung der Scores 1..10.

H-206 S1/S2: IC-Freigabe der Risikoparameter ueber Referenzpakete
(Format und Pruefwert: core/reference_package.py). Import -> DRAFT (nur
Pruefung, kein Seed, keine Aktivierung); Einreichen friert den Hash ein; eine
ANDERE berechtigte Person gibt exakt diesen Hash frei. Die Freigabe legt eine
neue, nicht aktive Policy-Version mit genau diesen Werten an und bindet sie
ueber ``ic_release_ref`` (``<Paket-Zeilen-ID>:<Fingerabdruck>``,
core/risk_parameter_set.py). Aktiv wird sie erst ueber die bestehende
Aktivierung (``assert_policy_activatable``). Ein Widerruf loest jede Bindung;
Kundenkanaele und Siegel pruefen die Freigabe ueber
``core.risk_parameter_set.assert_release_still_valid``.

H-206 S3: die Aktivierung verlangt eine lesbare Gebuehrenvereinbarung, in
Produktion eine vollstaendige (core/fee_agreement.py).
"""
from __future__ import annotations

import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import person_identity
from core.db_integrity import raise_if_check_violation
from core.fee_agreement import FeeAgreementInvalid, fee_agreement_gaps, parse_fee_model_json
from core.presentation_rounding import ROUNDING_POLICY_VERSION
from core.reason_codes import DomainError, ReasonCode
from core.reference_package import (
    ALLOWED_OPTIMIZER_ENGINES,
    ARES_REFERENCE_PACKAGE_FORMAT,
    DECISION_ROLES,
    DECISION_SEQUENCE_LOCK_KEY,
    EFFECTIVE_STATUS_COMPROMISED,
    EVIDENCE_KEYS,
    EVIDENCE_REFERENCE_SCHEMES,
    MAX_PACKAGE_BYTES,
    MIN_REASON_LENGTH,
    POLICY_KEYS,
    RELEASE_COMPROMISE_SQL,
    STATUS_DRAFT,
    STATUS_REJECTED,
    STATUS_RELEASED,
    STATUS_REVOKED,
    STATUS_SUBMITTED,
    STATUS_SUPERSEDED,
    TOP_LEVEL_KEYS,
    canonical_payload_json,
    content_sha256,
    decision_hash,
    is_placeholder_evidence,
)
from core.risk_parameter_set import (
    PARAMETER_CONTRACT_VERSION,
    RELEASE_BUILDING_BLOCK_FIELDS,
    RELEASE_HOUSE_MATRIX_FIELDS,
    bucket_of,
    format_release_ref,
    parse_release_ref,
    policy_release_fingerprint,
)
from database import new_uuid
from models.allocation import (
    BuildingBlock,
    HouseMatrix,
    OptimizerPolicy,
    ReferencePackage,
    ReferencePackageDecision,
    TargetAllocation,
)
from models.review import RecommendationRun

REASON_CODE_HOUSE_MATRIX_INCOMPLETE = "POLICY_HOUSE_MATRIX_INCOMPLETE"
SCORE_MIN = 1
SCORE_MAX = 10

# Spalten der Kindzeilen, die beim Kopieren neu vergeben werden.
_CHILD_IDENTITY_COLUMNS = frozenset({"id", "policy_id", "created_at", "updated_at"})


def policy_is_referenced(db: Session, policy_id: str) -> bool:
    """True, wenn eine TargetAllocation oder ein RecommendationRun auf die ID zeigt."""
    if db.query(TargetAllocation.id).filter(TargetAllocation.policy_id == policy_id).first():
        return True
    return bool(
        db.query(RecommendationRun.id).filter(RecommendationRun.policy_id == policy_id).first()
    )


def policy_is_frozen(db: Session, policy: OptimizerPolicy) -> bool:
    """Aktive oder referenzierte Versionen duerfen nicht in-place geaendert werden."""
    return int(policy.is_current or 0) == 1 or policy_is_referenced(db, policy.id)


def next_policy_version(db: Session, policy_name: str) -> int:
    latest = db.query(OptimizerPolicy).filter(
        OptimizerPolicy.policy_name == policy_name,
    ).order_by(OptimizerPolicy.version.desc()).first()
    return (int(latest.version) if latest else 0) + 1


def copy_policy_children(db: Session, *, source_id: str, target_id: str, now: str) -> None:
    """Kopiert alle aktiven House-Matrix- und Building-Block-Zeilen spaltengetreu."""
    for model, order_col in ((HouseMatrix, HouseMatrix.score_from), (BuildingBlock, BuildingBlock.id)):
        rows = db.query(model).filter(
            model.policy_id == source_id,
            model.is_active == 1,
        ).order_by(order_col.asc()).all()
        for src in rows:
            values = {
                col.name: getattr(src, col.name)
                for col in model.__table__.columns
                if col.name not in _CHILD_IDENTITY_COLUMNS
            }
            db.add(model(
                id=new_uuid(), policy_id=target_id,
                created_at=now, updated_at=now, **values,
            ))
    db.flush()


def new_draft_version(
    db: Session, source: OptimizerPolicy, *, now: str, created_by: str,
    overrides: dict | None = None,
) -> OptimizerPolicy:
    """Neue Entwurfsversion (neue ID, is_current=0) als vollstaendige Kopie."""
    values = {
        col.name: getattr(source, col.name)
        for col in OptimizerPolicy.__table__.columns
        if col.name not in {
            "id", "version", "is_current", "valid_from", "valid_to",
            "created_by", "created_at", "updated_at",
        }
    }
    values.update(overrides or {})
    # C-H207-02: ein Kindentwurf bleibt auf der Linie seiner Quelle (eine
    # IC-Freigabe ueberlebt so Gebuehren-/Notizaenderungen); ein neuer Name
    # oder eine Quelle ohne Linie beginnt eine neue Linie ohne Freigabe.
    if not values.get("policy_line_id") or values["policy_name"] != source.policy_name:
        values["policy_line_id"] = new_uuid()
    draft = OptimizerPolicy(
        id=new_uuid(),
        version=next_policy_version(db, values["policy_name"]),
        is_current=0,
        valid_from=now,
        valid_to=None,
        created_by=created_by,
        created_at=now,
        updated_at=now,
        **values,
    )
    db.add(draft)
    db.flush()
    copy_policy_children(db, source_id=source.id, target_id=draft.id, now=now)
    return draft


def house_matrix_coverage_problems(rows: Iterable) -> list[str]:
    """Luecken, Ueberlappungen oder fehlende Abdeckung der Scores 1..10."""
    bands = sorted(
        ((int(r.score_from), int(r.score_to)) for r in rows),
        key=lambda b: (b[0], b[1]),
    )
    if not bands:
        return ["keine aktive House-Matrix-Zeile"]
    problems: list[str] = []
    expected = SCORE_MIN
    for start, end in bands:
        if end < start:
            problems.append(f"Band {start}-{end}: score_to < score_from")
            continue
        if start > expected:
            problems.append(f"Score {expected}-{start - 1} nicht abgedeckt")
        elif start < expected:
            problems.append(f"Band {start}-{end} ueberlappt bis Score {expected - 1}")
        expected = max(expected, end + 1)
    if expected <= SCORE_MAX:
        problems.append(f"Score {expected}-{SCORE_MAX} nicht abgedeckt")
    if bands[0][0] < SCORE_MIN or max(b[1] for b in bands) > SCORE_MAX:
        problems.append(f"Band ausserhalb {SCORE_MIN}-{SCORE_MAX}")
    return problems


# ===========================================================================
# H-206 S1/S2: Referenzpakete und ihre IC-Freigabe
# ===========================================================================
_PACKAGE_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_EVIDENCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
_EVIDENCE_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?)+")
_BUCKET_BY_PREFIX = {"liq": "liquidity", "bonds": "bonds", "equity": "equities",
                     "real_estate": "real_estate", "alt": "alternatives"}
_BB_STRING_FIELDS = ("asset_class", "sub_asset_class", "universe")
_BB_OPTIONAL_STRING_FIELDS = ("jurisdiction", "role")
_BB_OPTIONAL_BPS_FIELDS = ("contribution_standard_bps", "contribution_alternative_bps")
_BB_FLAG_FIELDS = ("advisory", "is_provisional")

FeasibilityCheck = Callable[[list, Any], list]


class ReferencePackageError(DomainError):
    """Typisierter Block des Referenzpaket-Workflows (422 Format, 409 Zustand)."""


def _invalid(message: str, problems: list[str] | None = None) -> ReferencePackageError:
    return ReferencePackageError(
        ReasonCode.REFERENCE_DATA_PACKAGE_INVALID, message, http_status=422,
        extra={"problems": problems or [message]},
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _reject_float(_value: str) -> Any:
    raise ValueError("Fliesskommazahlen sind im Referenzpaket nicht zulaessig (ganze Basispunkte).")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """C-H207-04: doppelte Schluessel brechen ab, bevor Inhalt geprueft wird
    (``json.loads`` behielte still den letzten Wert)."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"doppelter Schluessel «{key}»")
        result[key] = value
    return result


def _int_in(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _iso_date(value: Any) -> bool:
    if not isinstance(value, str) or len(value) < 10:
        return False
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return False
    return len(value) == 10 or value[10] == "T"


def _exact_keys(obj: Any, expected: Iterable[str], where: str, problems: list[str]) -> bool:
    expected = frozenset(expected)
    if not isinstance(obj, Mapping):
        problems.append(f"{where}: muss ein Objekt sein")
        return False
    missing = sorted(expected - set(obj))
    unknown = sorted(set(obj) - expected)
    if missing:
        problems.append(f"{where}: fehlende Felder {', '.join(missing)}")
    if unknown:
        problems.append(f"{where}: unbekannte Felder {', '.join(unknown)}")
    return not missing and not unknown


def _walk_values(node: Any, path: str, problems: list[str]) -> None:
    """Nur ganze Zahlen, Texte (NFC), null, Listen und Objekte."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            if unicodedata.normalize("NFC", str(key)) != key:
                problems.append(f"{path}: Schluessel nicht NFC-normalisiert")
            _walk_values(value, f"{path}.{key}", problems)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _walk_values(value, f"{path}[{index}]", problems)
    elif isinstance(node, str):
        if unicodedata.normalize("NFC", node) != node:
            problems.append(f"{path}: Text nicht NFC-normalisiert")
    elif node is None or isinstance(node, (bool, int)):
        return
    else:
        problems.append(f"{path}: unzulaessiger Werttyp {type(node).__name__}")


def _validate_policy_block(policy: Any, problems: list[str]) -> None:
    if not _exact_keys(policy, POLICY_KEYS, "policy", problems):
        return
    name = policy["policy_name"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        problems.append("policy.policy_name: 1 bis 120 Zeichen")
    if policy["optimizer_engine"] not in ALLOWED_OPTIMIZER_ENGINES:
        problems.append("policy.optimizer_engine: unbekannte Engine")
    for key in ("max_real_estate_bps", "max_alternatives_bps", "min_liquidity_bps"):
        if not _int_in(policy[key], 0, 10_000):
            problems.append(f"policy.{key}: ganze Zahl 0..10000 bps")


def _validate_house_matrix_block(rows: Any, policy: Any, allowed_profiles: Iterable[str],
                                 feasibility: FeasibilityCheck | None, problems: list[str]) -> None:
    if not isinstance(rows, list) or not rows:
        problems.append("house_matrix: mindestens eine Zeile")
        return
    profiles = frozenset(allowed_profiles)
    clean = True
    for index, row in enumerate(rows):
        where = f"house_matrix[{index}]"
        if not _exact_keys(row, RELEASE_HOUSE_MATRIX_FIELDS, where, problems):
            clean = False
            continue
        row_ok = True
        for field in RELEASE_HOUSE_MATRIX_FIELDS:
            value = row[field]
            if field == "profile_name":
                if value not in profiles:
                    problems.append(f"{where}.{field}: unzulaessiges Profil")
                    row_ok = False
            elif field in ("score_from", "score_to"):
                if not _int_in(value, 1, 10):
                    problems.append(f"{where}.{field}: ganze Zahl 1..10")
                    row_ok = False
            elif not _int_in(value, 0, 10_000):
                problems.append(f"{where}.{field}: ganze Zahl 0..10000 bps")
                row_ok = False
        if not row_ok:
            clean = False
            continue
        for prefix in _BUCKET_BY_PREFIX:
            low, mid, high = (row[f"{prefix}_{part}_bps"] for part in ("min", "target", "max"))
            if not low <= mid <= high:
                problems.append(f"{where}: {prefix} verletzt Minimum <= Ziel <= Maximum")
        total = sum(row[f"{prefix}_target_bps"] for prefix in _BUCKET_BY_PREFIX)
        if total != 10_000:
            problems.append(f"{where}: Zielgewichte summieren sich auf {total} statt 10000 bps")
        floor = row["equity_minimum_bps"]
        if floor and not row["equity_min_bps"] <= floor <= row["equity_max_bps"]:
            problems.append(f"{where}: Aktien-Mindestquote ausserhalb des Aktienbands")
        if row["score_from"] > row["score_to"]:
            problems.append(f"{where}: score_from > score_to")
    if not clean:
        return
    starts = [row["score_from"] for row in rows]
    if starts != sorted(starts):
        problems.append("house_matrix: Zeilen muessen nach score_from aufsteigend sortiert sein")
    namespaces = [SimpleNamespace(**row) for row in rows]
    problems.extend(f"house_matrix: {problem}" for problem in house_matrix_coverage_problems(namespaces))
    policy_ok = isinstance(policy, Mapping) and all(
        _int_in(policy.get(key), 0, 10_000)
        for key in ("max_real_estate_bps", "max_alternatives_bps", "min_liquidity_bps")
    )
    if feasibility is not None and policy_ok:
        for violation in feasibility(namespaces, SimpleNamespace(**policy)):
            problems.append(
                f"house_matrix {violation['score_from']}-{violation['score_to']}: keine zulaessige "
                "Allokation moeglich (" + "; ".join(map(str, violation.get("reasons") or [])) + ")"
            )


def _validate_building_blocks_block(blocks: Any, rows: Any, problems: list[str]) -> None:
    if not isinstance(blocks, list) or not blocks:
        problems.append("building_blocks: mindestens ein Baustein")
        return
    seen: set[tuple[str, str, str]] = set()
    keys: list[tuple[str, str, str]] = []
    buckets: set[str] = set()
    for index, block in enumerate(blocks):
        where = f"building_blocks[{index}]"
        if not _exact_keys(block, RELEASE_BUILDING_BLOCK_FIELDS, where, problems):
            continue
        ok = True
        for field in _BB_STRING_FIELDS:
            if not isinstance(block[field], str) or not block[field].strip():
                problems.append(f"{where}.{field}: Text erforderlich")
                ok = False
        for field in _BB_OPTIONAL_STRING_FIELDS:
            if block[field] is not None and (not isinstance(block[field], str) or not block[field].strip()):
                problems.append(f"{where}.{field}: Text oder null")
                ok = False
        if not _int_in(block["risky_fraction_bps"], 0, 10_000):
            problems.append(f"{where}.risky_fraction_bps: ganze Zahl 0..10000 bps")
            ok = False
        for field in _BB_OPTIONAL_BPS_FIELDS:
            if block[field] is not None and not _int_in(block[field], 0, 10_000):
                problems.append(f"{where}.{field}: ganze Zahl 0..10000 bps oder null")
                ok = False
        for field in _BB_FLAG_FIELDS:
            if not _int_in(block[field], 0, 1):
                problems.append(f"{where}.{field}: 0 oder 1")
                ok = False
        if block.get("is_provisional") == 1:
            problems.append(f"{where}: ein provisorischer Baustein kann nicht IC-freigegeben werden")
            ok = False
        if not ok:
            continue
        bucket = bucket_of(block["asset_class"])
        if bucket is None:
            problems.append(f"{where}.asset_class: unbekannte Anlageklasse")
            continue
        if block["jurisdiction"] is not None:
            # NULL bedeutet die Heim-Jurisdiktion der Policy (models/allocation.py
            # BuildingBlock.jurisdiction); Fremd-Jurisdiktionen folgen spaeter.
            problems.append(f"{where}.jurisdiction: in dieser Version nur null (Heim-Jurisdiktion)")
            continue
        key = (block["asset_class"], block["sub_asset_class"], block["jurisdiction"] or "")
        if key in seen:
            problems.append(f"{where}: doppelter Baustein {key[0]} / {key[1]}")
        seen.add(key)
        keys.append(key)
        buckets.add(bucket)
    if keys != sorted(keys):
        problems.append("building_blocks: Zeilen muessen nach (asset_class, sub_asset_class, jurisdiction) sortiert sein")
    if isinstance(rows, list):
        needed = {
            bucket for row in rows if isinstance(row, Mapping)
            for prefix, bucket in _BUCKET_BY_PREFIX.items()
            if _int_in(row.get(f"{prefix}_max_bps"), 1, 10_000)
        }
        for bucket in sorted(needed - buckets):
            problems.append(f"building_blocks: kein Baustein fuer investierbare Anlageklasse «{bucket}»")


def _validate_evidence_block(evidence: Any, problems: list[str]) -> None:
    if not isinstance(evidence, list) or not evidence:
        problems.append("source_evidence: mindestens eine dokumentierte Quelle")
        return
    for index, item in enumerate(evidence):
        where = f"source_evidence[{index}]"
        if not _exact_keys(item, EVIDENCE_KEYS, where, problems):
            continue
        title = item["title"]
        if not isinstance(title, str) or not 3 <= len(title.strip()) <= 500:
            problems.append(f"{where}.title: Text mit 3 bis 500 Zeichen")
        if not is_placeholder_evidence(item) and not _structured_evidence_reference(item["reference"]):
            problems.append(
                f"{where}.reference: strukturierte Quelle «https://…», «ic-protokoll:<Kennung>» oder "
                "«dokument:<Kennung>» -- keine Datei-, Laufwerks-, Home- oder Netzwerkpfade"
            )
        if item["date"] is not None and not _iso_date(item["date"]):
            problems.append(f"{where}.date: ISO-Datum oder null")


def _structured_evidence_reference(value: Any) -> bool:
    """C-H207-04: Positivliste statt Pfad-Blacklist. Erlaubt sind nur
    ``https://<host>/<pfad>`` (Host mit Punkt, ohne Anmeldedaten, Standardport)
    und interne Kennungen ``ic-protokoll:<id>`` / ``dokument:<id>``."""
    if not isinstance(value, str) or not 3 <= len(value) <= 500 or value != value.strip():
        return False
    if any(ch.isspace() or ch == "\\" or not ch.isprintable() for ch in value):
        return False
    scheme, sep, rest = value.partition(":")
    if not sep or scheme not in EVIDENCE_REFERENCE_SCHEMES:
        return False
    if scheme != "https":
        return bool(_EVIDENCE_ID_RE.fullmatch(rest)) and ".." not in rest
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname or ""
    return (
        parts.scheme == "https" and rest.startswith("//") and not parts.username and not parts.password
        and "@" not in parts.netloc and port in (None, 443) and parts.netloc.lower() in (host, f"{host}:443")
        and bool(_EVIDENCE_HOST_RE.fullmatch(host)) and ".." not in parts.path
    )


def validate_reference_package_text(
    raw_text: str, *, allowed_profiles: Iterable[str], feasibility: FeasibilityCheck | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Vollstaendige Pruefung eines Paket-Texts ohne Speicherung.
    Liefert ``(payload, kanonisches JSON, content_sha256)`` oder wirft
    ``ReferencePackageError`` mit allen gefundenen Problemen."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise _invalid("Die Paketdatei ist leer.")
    if len(raw_text.encode("utf-8")) > MAX_PACKAGE_BYTES:
        raise _invalid(f"Die Paketdatei ist groesser als {MAX_PACKAGE_BYTES // 1000} kB.")
    try:
        payload = json.loads(
            raw_text, parse_float=_reject_float, parse_constant=_reject_float,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ValueError as exc:
        raise _invalid(f"Die Paketdatei ist kein gueltiges JSON-Referenzpaket: {exc}") from None
    problems: list[str] = []
    if not _exact_keys(payload, TOP_LEVEL_KEYS, "Paket", problems):
        raise _invalid("Das Referenzpaket hat nicht das erwartete Format.", problems)
    _walk_values(payload, "Paket", problems)
    if payload["format"] != ARES_REFERENCE_PACKAGE_FORMAT:
        problems.append(f"format: erwartet {ARES_REFERENCE_PACKAGE_FORMAT}")
    package_id = payload["package_id"]
    if (not isinstance(package_id, str) or not 1 <= len(package_id) <= 80
            or not set(package_id) <= _PACKAGE_ID_CHARS or not package_id[0].isalnum()):
        problems.append("package_id: 1-80 Zeichen aus Buchstaben, Ziffern, Punkt, Bindestrich, Unterstrich")
    if not _int_in(payload["package_version"], 1, 1_000_000):
        problems.append("package_version: ganze Zahl ab 1")
    if not _iso_date(payload["created_at"]):
        problems.append("created_at: ISO-Datum")
    if payload["model_contract_version"] != PARAMETER_CONTRACT_VERSION:
        problems.append(f"model_contract_version: erwartet {PARAMETER_CONTRACT_VERSION}")
    if payload["rounding_policy_version"] != ROUNDING_POLICY_VERSION:
        problems.append(f"rounding_policy_version: erwartet {ROUNDING_POLICY_VERSION}")
    _validate_policy_block(payload["policy"], problems)
    _validate_house_matrix_block(payload["house_matrix"], payload["policy"], allowed_profiles, feasibility, problems)
    _validate_building_blocks_block(payload["building_blocks"], payload["house_matrix"], problems)
    _validate_evidence_block(payload["source_evidence"], problems)
    if problems:
        raise _invalid("Das Referenzpaket ist ungueltig.", problems)
    digest = content_sha256(payload)
    if payload["payload_sha256"] != digest:
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_HASH_MISMATCH,
            "Der Pruefwert (payload_sha256) passt nicht zum Inhalt der Paketdatei.",
            http_status=422,
        )
    return payload, canonical_payload_json(payload), digest


def reference_package_summary(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Vorschau fuer die Pruefung vor dem Einreichen/Freigeben."""
    return {
        "policy": dict(payload.get("policy") or {}),
        "house_matrix_rows": len(payload.get("house_matrix") or []),
        "building_blocks": len(payload.get("building_blocks") or []),
        "profiles": [
            f"{row.get('score_from')}-{row.get('score_to')} {row.get('profile_name')}"
            for row in payload.get("house_matrix") or []
        ],
        "source_evidence": list(payload.get("source_evidence") or []),
    }


def _record_decision(db: Session, package: ReferencePackage, decision: str, actor: Any,
                     reason: str | None, decided_at: str) -> ReferencePackageDecision:
    # C-H207-05: die globale Entscheidungs-Sequenz wird pro Transaktion
    # serialisiert. PostgreSQL: Advisory-Sperre bis Transaktionsende
    # (pg_advisory_xact_lock). SQLite: der vorangehende Schreibzugriff auf die
    # Paketzeile (flush) haelt bereits die Schreibsperre der Datenbank -- ein
    # zweiter Schreiber wartet, bis die erste Transaktion abgeschlossen ist.
    db.flush()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": DECISION_SEQUENCE_LOCK_KEY})
    previous = db.query(ReferencePackageDecision).order_by(ReferencePackageDecision.seq.desc()).first()
    fields = {
        "seq": (int(previous.seq) + 1) if previous else 1,
        "package_row_id": package.id,
        "decision": decision,
        "actor_id": actor.id,
        "actor_role_snapshot": str(actor.role or ""),
        "decided_at": decided_at,
        "reason": reason,
        "package_hash": package.content_sha256,
        "previous_event_hash": previous.event_hash if previous else None,
    }
    row = ReferencePackageDecision(id=new_uuid(), event_hash=decision_hash(fields), **fields)
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_CONFLICT,
            "Gleichzeitig wurde eine andere Entscheidung zu einem Referenzpaket gespeichert. Bitte neu laden.",
            http_status=409,
        ) from exc
    return row


def verify_reference_decision_chain(db: Session) -> list[str]:
    """Leere Liste = Entscheidungskette lueckenlos und unveraendert."""
    problems: list[str] = []
    previous_hash = None
    expected_seq = 1
    for row in db.query(ReferencePackageDecision).order_by(ReferencePackageDecision.seq.asc()).all():
        fields = {
            "seq": row.seq, "package_row_id": row.package_row_id, "decision": row.decision,
            "actor_id": row.actor_id, "actor_role_snapshot": row.actor_role_snapshot,
            "decided_at": row.decided_at, "reason": row.reason, "package_hash": row.package_hash,
            "previous_event_hash": row.previous_event_hash,
        }
        if row.seq != expected_seq:
            problems.append(f"Entscheidung {row.seq}: Luecke (erwartet {expected_seq})")
        if row.previous_event_hash != previous_hash:
            problems.append(f"Entscheidung {row.seq}: Verkettung gebrochen")
        if decision_hash(fields) != row.event_hash:
            problems.append(f"Entscheidung {row.seq}: Hash passt nicht")
        previous_hash = row.event_hash
        expected_seq = int(row.seq) + 1
    return problems


def _state_error(message: str) -> ReferencePackageError:
    return ReferencePackageError(ReasonCode.REFERENCE_PACKAGE_STATE_INVALID, message, http_status=409)


def _require_reason(reason: Any, what: str) -> str:
    cleaned = str(reason or "").strip()
    if len(cleaned) < MIN_REASON_LENGTH:
        raise _invalid(f"{what} braucht eine Begruendung mit mindestens {MIN_REASON_LENGTH} Zeichen.")
    return cleaned


def _stored_payload(package: ReferencePackage) -> dict[str, Any]:
    payload = json.loads(package.canonical_payload_json)
    if (content_sha256(payload) != package.content_sha256
            or canonical_payload_json(payload) != package.canonical_payload_json):
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_HASH_MISMATCH,
            "Der gespeicherte Paketinhalt passt nicht mehr zu seinem Pruefwert.",
            http_status=409,
        )
    return payload


def _clean_filename(name: Any) -> str | None:
    base = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = "".join(ch for ch in base if ch.isprintable())[:120]
    return base or None


def import_reference_package(
    db: Session, *, raw_text: str, filename: Any, actor: Any, allowed_profiles: Iterable[str],
    feasibility: FeasibilityCheck | None = None,
) -> tuple[ReferencePackage, bool]:
    """Import als Entwurf. ``(Paket, neu)`` -- gleicher Inhalt ist idempotent,
    gleiche Paketlinie/Version mit anderem Inhalt wird abgelehnt."""
    payload, canonical, digest = validate_reference_package_text(
        raw_text, allowed_profiles=allowed_profiles, feasibility=feasibility,
    )
    actor = decision_actor(db, actor)
    existing = db.query(ReferencePackage).filter(ReferencePackage.content_sha256 == digest).first()
    if existing is not None:
        return existing, False
    clash = db.query(ReferencePackage).filter(
        ReferencePackage.package_id == payload["package_id"],
        ReferencePackage.package_version == payload["package_version"],
    ).first()
    if clash is not None:
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_CONFLICT,
            "Diese Paketlinie und Version existiert bereits mit anderem Inhalt. "
            "Eine Korrektur braucht eine neue Versionsnummer.",
            http_status=409,
        )
    now = _utc_now()
    package = ReferencePackage(
        id=new_uuid(), package_id=payload["package_id"], package_version=payload["package_version"],
        format_version=ARES_REFERENCE_PACKAGE_FORMAT, canonical_payload_json=canonical,
        content_sha256=digest, source_filename=_clean_filename(filename), status=STATUS_DRAFT,
        prepared_by=actor.id, prepared_at=now, created_at=now, updated_at=now,
    )
    db.add(package)
    db.flush()
    _record_decision(db, package, "IMPORT", actor, None, now)
    return package, True


def submit_reference_package(db: Session, package: ReferencePackage, actor: Any) -> ReferencePackage:
    if package.status != STATUS_DRAFT:
        raise _state_error("Nur ein Entwurf kann zur Freigabe eingereicht werden.")
    if actor.id != package.prepared_by:
        raise _state_error("Einreichen darf nur, wer das Paket vorbereitet hat.")
    actor = decision_actor(db, actor)
    _assert_no_placeholder_evidence(_stored_payload(package))
    now = _utc_now()
    package.status = STATUS_SUBMITTED
    package.submitted_by = actor.id
    package.submitted_at = now
    package.updated_at = now
    _record_decision(db, package, "SUBMIT", actor, None, now)
    return package


_DECISION_ROLE_DENIED = (
    "Dieses Konto hat keine Berechtigung fuer Referenzpakete (Portfolio Management oder Administration)."
)


def decision_actor(db: Session, actor: Any, *, role_allowed: Callable[[Any], bool] | None = None,
                   role_denied: str = _DECISION_ROLE_DENIED, account_model: Any = None) -> Any:
    """C-H207-01: wer ein Referenzpaket erfasst, einreicht, freigibt, ablehnt
    oder widerruft, muss im Moment des Entscheids ein aktives, nicht als
    kompromittiert gemeldetes Konto mit Freigaberolle sein (aus der Datenbank
    gelesen, nicht aus dem Anfrageobjekt).

    H-389 (A1210b-01): derselbe Baustein fuer jede Gremiumsfreigabe globaler
    Referenzdaten (auch die Stress-Modellreihe); ``role_allowed`` ersetzt nur
    die Rollenregel (Standard: ``DECISION_ROLES``); ``account_model`` die
    Kontotabelle, wenn ``actor`` kein ORM-Objekt ist."""
    row = db.get(account_model or type(actor), getattr(actor, "id", None))
    if row is None or getattr(row, "deleted_at", None) is not None or int(getattr(row, "is_active", 0) or 0) != 1:
        raise ReferencePackageError(
            ReasonCode.IC_FOUR_EYES_REQUIRED, "Die Freigabe braucht ein aktives Konto.", http_status=403,
        )
    allowed = role_allowed(row) if role_allowed is not None else str(getattr(row, "role", "") or "") in DECISION_ROLES
    if not allowed:
        raise ReferencePackageError(ReasonCode.IC_FOUR_EYES_REQUIRED, role_denied, http_status=403)
    if person_identity.is_compromised_at(getattr(row, "compromised_since", None), None):
        raise ReferencePackageError(
            ReasonCode.IC_FOUR_EYES_REQUIRED,
            "Dieses Konto ist als kompromittiert gemeldet und kann nicht entscheiden.",
            http_status=403,
        )
    return row


# H-210 Pflichtfix 2: Referenzpakete und Policies sind global, ``users`` ist je
# Firma durch FORCE RLS getrennt. Die Personenpruefung muss deshalb auch das
# Konto einer anderen Firma sehen -- eng begrenzt auf die einzelne Abfrage,
# danach exakt der vorherige Zustand. Gleicher Name wie
# services/tenant_context.BYPASS_GUC (Test; hier eingefroren, damit das Modul
# keine neue Abhaengigkeit bekommt).
_RLS_BYPASS_GUC = "app.rls_bypass"


@contextmanager
def _cross_tenant_identity_scope(db: Session) -> Iterator[None]:
    try:
        dialect = db.get_bind().dialect.name
    except Exception:  # noqa: BLE001 -- Test-Session ohne Bindung
        dialect = ""
    if dialect != "postgresql":
        yield
        return
    previous = db.execute(text("SELECT current_setting(:n, true)"), {"n": _RLS_BYPASS_GUC}).scalar()

    def restore() -> None:
        db.execute(text("SELECT set_config(:n, :v, true)"), {"n": _RLS_BYPASS_GUC, "v": previous or ""})

    db.execute(text("SELECT set_config(:n, 'on', true)"), {"n": _RLS_BYPASS_GUC})
    try:
        yield
    except BaseException:
        try:
            restore()
        except Exception:  # noqa: BLE001 -- abgebrochene Transaktion: PG setzt die Einstellung selbst zurueck
            pass
        raise
    restore()


def identity_select(db: Session, sql: str, params: Mapping[str, Any]) -> list:
    """H-212 C-H212-955-01: genau EINE parametrisierte SELECT-Abfrage im
    Bypass-Fenster -- sonst nichts.

    1. Offene ORM-Aenderungen werden VOR dem Fenster unter normaler RLS
       geschrieben (``flush``); bleibt danach etwas offen, wird fail-closed
       abgelehnt.
    2. Im Fenster kein Autoflush (``no_autoflush``) und kein ORM: reine
       Core-Abfrage, Zeilen sofort materialisiert -- keine Lazy Loads,
       keine Relationship-Zugriffe mit Bypass.
    3. Das Fenster selbst ist transaktionslokal und stellt den vorherigen Wert
       wieder her (``_cross_tenant_identity_scope``)."""
    if not sql.lstrip().upper().startswith("SELECT"):
        raise ValueError("Im Identitaetsfenster ist nur eine SELECT-Abfrage erlaubt.")
    db.flush()
    with db.no_autoflush:
        if db.new or db.dirty or db.deleted:
            raise RuntimeError("Offene ORM-Aenderungen: Identitaetsabfrage mit Bypass verweigert.")
        with _cross_tenant_identity_scope(db):
            return list(db.execute(text(sql), dict(params)).all())


def _release_compromised(db: Session, package: ReferencePackage) -> bool:
    """Ein beteiligtes Konto (auch einer anderen Firma) wurde fuer einen
    Zeitpunkt vor seiner Handlung als kompromittiert gemeldet."""
    with db.no_autoflush:
        return bool(identity_select(db, RELEASE_COMPROMISE_SQL, {"package_row_id": package.id}))


def _same_person_as_earlier_actor(db: Session, approver: Any, package: ReferencePackage) -> bool:
    """C-H207-01: Vier Augen gegen Vorbereitung und Einreichung des Pakets."""
    return same_person_as_earlier_actors(db, approver, (package.prepared_by, package.submitted_by))


def same_person_as_earlier_actors(db: Session, approver: Any, earlier: Iterable[Any]) -> bool:
    """C-H207-01: Vier Augen gegen die natuerliche Person, nicht nur die
    Konto-ID -- ein zweites Konto derselben Person (gleiche normalisierte
    E-Mail-Adresse, auch mit ``+alias``) zaehlt als dieselbe Person, auch in
    einer anderen Firma. Laesst sich ein frueheres Konto nicht lesen, gilt das
    als nicht belegte zweite Person (fail-closed). ``earlier``: hoechstens
    zwei Konto-IDs (H-389: auch der Antrag der Stress-Modellfreigabe)."""
    earlier_ids = [str(uid) for uid in earlier if uid]
    if len(earlier_ids) > 2:
        raise ValueError("Hoechstens zwei fruehere Konten je Pruefung")
    approver_email = getattr(approver, "email", None)  # eigenes Konto: vor dem Fenster gelesen
    rows = []
    if earlier_ids:
        with db.no_autoflush:
            rows = identity_select(
                db, "SELECT id, email FROM users WHERE id = :a OR id = :b",
                {"a": earlier_ids[0], "b": earlier_ids[-1]},
            )
    emails = {str(row[0]): row[1] for row in rows}
    if any(str(uid) not in emails for uid in earlier_ids):
        return True
    return person_identity.any_same_person(
        (approver.id, approver_email),
        [(uid, emails.get(str(uid))) for uid in earlier_ids],
    )


def _assert_no_placeholder_evidence(payload: Mapping[str, Any]) -> None:
    """Die exportierte Vorlage traegt einen Quellen-Platzhalter; einreichen
    oder freigeben laesst sich erst eine echte, strukturierte Quelle."""
    if any(is_placeholder_evidence(item) for item in payload.get("source_evidence") or []):
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_EVIDENCE_PLACEHOLDER,
            "Das Paket nennt als Quelle noch den Platzhalter der Vorlage. Bitte die Quelle des "
            "Anlagekomitees eintragen (z. B. «ic-protokoll:<Kennung>») und als neue Version importieren.",
            http_status=409,
        )


def _package_lineage_line(db: Session, package: ReferencePackage) -> str:
    """H-210 Pflichtfix 3 (C-H207-02): die Policy-Linie folgt der Paket-
    Abstammung, nie dem aenderbaren Policy-Namen. Die erste freigegebene Fassung
    eines ``package_id`` beginnt eine Linie; jede spaetere Fassung desselben
    ``package_id`` setzt genau diese Linie fort. Ein anderes Paket (auch mit
    gleichem Policy-Namen) beginnt immer eine eigene Linie."""
    earlier = (
        db.query(OptimizerPolicy.policy_line_id)
        .join(ReferencePackage, ReferencePackage.materialized_policy_id == OptimizerPolicy.id)
        .filter(
            ReferencePackage.package_id == package.package_id,
            ReferencePackage.id != package.id,
            ReferencePackage.package_version < package.package_version,
            OptimizerPolicy.policy_line_id.isnot(None),
        )
        .order_by(ReferencePackage.package_version.desc())
        .first()
    )
    return earlier[0] if earlier else new_uuid()


def _materialize_policy(db: Session, payload: Mapping[str, Any], package: ReferencePackage,
                        actor: Any, now: str) -> OptimizerPolicy:
    values = payload["policy"]
    current = db.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).first()
    policy = OptimizerPolicy(
        id=new_uuid(),
        policy_line_id=_package_lineage_line(db, package),
        policy_name=values["policy_name"],
        version=next_policy_version(db, values["policy_name"]),
        is_current=0,
        valid_from=now,
        optimizer_engine=values["optimizer_engine"],
        max_real_estate_bps=values["max_real_estate_bps"],
        max_alternatives_bps=values["max_alternatives_bps"],
        min_liquidity_bps=values["min_liquidity_bps"],
        # Die Gebuehrenvereinbarung ist Sache der Firma, nicht des IC-Pakets:
        # die bisher aktive Fassung wird unveraendert uebernommen (nie erfunden).
        fee_model_json=getattr(current, "fee_model_json", None),
        notes=(f"Aus Referenzpaket {package.package_id} v{package.package_version} "
               f"(IC-Freigabe, Pruefwert {package.content_sha256[:12]})"),
        created_by=actor.id,
        created_at=now,
        updated_at=now,
    )
    db.add(policy)
    db.flush()
    for row in payload["house_matrix"]:
        db.add(HouseMatrix(id=new_uuid(), policy_id=policy.id, is_active=1, created_at=now, updated_at=now, **row))
    for block in payload["building_blocks"]:
        db.add(BuildingBlock(id=new_uuid(), policy_id=policy.id, is_active=1, created_at=now, updated_at=now, **block))
    db.flush()
    db.refresh(policy)
    policy.ic_release_ref = format_release_ref(package.id, policy.policy_line_id, policy_release_fingerprint(policy))
    policy.ic_released_at = now
    db.flush()
    return policy


def approve_reference_package(db: Session, package: ReferencePackage, actor: Any, *,
                              seen_sha256: str) -> OptimizerPolicy:
    """Vier-Augen-Freigabe genau des gesehenen Inhalts. Legt eine neue, nicht
    aktive Policy-Version mit IC-Bindung an und ersetzt eine fruehere Freigabe
    derselben Paketlinie (SUPERSEDED)."""
    if package.status != STATUS_SUBMITTED:
        raise _state_error("Freigegeben werden kann nur ein eingereichtes Paket.")
    approver = decision_actor(db, actor)
    if _same_person_as_earlier_actor(db, approver, package):
        raise ReferencePackageError(
            ReasonCode.IC_FOUR_EYES_REQUIRED,
            "Vier-Augen-Prinzip: wer das Paket vorbereitet oder eingereicht hat, darf es nicht freigeben -- "
            "auch nicht mit einem zweiten Konto. Die Freigabe braucht eine zweite berechtigte Person.",
            http_status=409,
        )
    if str(seen_sha256 or "") != package.content_sha256:
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_HASH_MISMATCH,
            "Der gesehene Pruefwert passt nicht zum eingereichten Paket. Bitte die Vorschau neu laden.",
            http_status=409,
        )
    payload = _stored_payload(package)
    _assert_no_placeholder_evidence(payload)
    if _release_compromised(db, package):
        raise ReferencePackageError(
            ReasonCode.IC_FOUR_EYES_REQUIRED,
            "Ein an der Vorbereitung beteiligtes Konto ist als kompromittiert gemeldet. "
            "Das Paket muss neu erfasst werden.",
            http_status=409,
        )
    now = _utc_now()
    previous = db.query(ReferencePackage).filter(
        ReferencePackage.package_id == package.package_id,
        ReferencePackage.status == STATUS_RELEASED,
        ReferencePackage.id != package.id,
    ).with_for_update().all()
    for old in previous:
        old.status = STATUS_SUPERSEDED
        old.superseded_at = now
        old.superseded_by_id = package.id
        old.updated_at = now
        _record_decision(db, old, "SUPERSEDE", approver, f"Ersetzt durch Version {package.package_version}", now)
    db.flush()
    policy = _materialize_policy(db, payload, package, approver, now)
    package.status = STATUS_RELEASED
    package.released_by = approver.id
    package.released_at = now
    package.materialized_policy_id = policy.id
    package.updated_at = now
    try:
        db.flush()
    except IntegrityError as exc:
        raise_if_check_violation(exc)  # CHECK-Verstoss -> zentraler 422, kein Konflikt
        raise ReferencePackageError(
            ReasonCode.REFERENCE_PACKAGE_CONFLICT,
            "Gleichzeitig wurde eine andere Fassung dieser Paketlinie freigegeben. Bitte neu laden.",
            http_status=409,
        ) from exc
    _record_decision(db, package, "APPROVE", approver, None, now)
    return policy


def reject_reference_package(db: Session, package: ReferencePackage, actor: Any, *,
                             reason: Any) -> ReferencePackage:
    if package.status not in (STATUS_DRAFT, STATUS_SUBMITTED):
        raise _state_error("Abgelehnt werden kann nur ein Entwurf oder ein eingereichtes Paket.")
    reason_text = _require_reason(reason, "Eine Ablehnung")
    actor = decision_actor(db, actor)
    now = _utc_now()
    package.status = STATUS_REJECTED
    package.rejected_by = actor.id
    package.rejected_at = now
    package.rejection_reason = reason_text
    package.updated_at = now
    _record_decision(db, package, "REJECT", actor, reason_text, now)
    return package


def revoke_reference_package(db: Session, package: ReferencePackage, actor: Any, *, reason: Any) -> list[str]:
    """Widerruf einer Freigabe: loest die IC-Bindung aller daraus entstandenen
    Policy-Versionen (jede Neuberechnung ist danach in Produktion gesperrt);
    Kanaele/Siegel, die auf der Freigabe beruhen, sperrt
    ``assert_release_still_valid``. Historische Dokumente bleiben unveraendert.
    Liefert die IDs der entbundenen Policy-Versionen."""
    if package.status not in (STATUS_RELEASED, STATUS_SUPERSEDED):
        raise _state_error("Widerrufen werden kann nur eine erteilte Freigabe.")
    reason_text = _require_reason(reason, "Ein Widerruf")
    actor = decision_actor(db, actor)
    now = _utc_now()
    unbound: list[str] = []
    for policy in db.query(OptimizerPolicy).filter(OptimizerPolicy.ic_release_ref.like(f"{package.id}:%")).all():
        policy.ic_release_ref = None
        policy.ic_released_at = None
        policy.updated_at = now
        unbound.append(policy.id)
    package.status = STATUS_REVOKED
    package.revoked_by = actor.id
    package.revoked_at = now
    package.revocation_reason = reason_text
    package.updated_at = now
    _record_decision(db, package, "REVOKE", actor, reason_text, now)
    return unbound


def release_package_status(db: Session, ref: Any) -> str | None:
    """Wirksamer Status des an ``ic_release_ref`` gebundenen Pakets (None =
    keines). Hat ein inzwischen als kompromittiert gemeldetes Konto an der
    Freigabe mitgewirkt, gilt sie als ``COMPROMISED`` (wirkt wie ein Widerruf)."""
    parsed = parse_release_ref(ref)
    if parsed is None:
        return None
    package = db.get(ReferencePackage, parsed[0])
    if package is None:
        return None
    if _release_compromised(db, package):
        return EFFECTIVE_STATUS_COMPROMISED
    return package.status


def assert_policy_activatable(db: Session | None, policy: Any, *, production_mode: bool) -> None:
    """Aktivierung: eine an eine Freigabe gebundene Policy nur, solange diese
    gilt und nicht ersetzt ist; die Gebuehrenvereinbarung muss lesbar und in
    Produktion vollstaendig sein."""
    ref = getattr(policy, "ic_release_ref", None)
    if ref:
        status = release_package_status(db, ref) if db is not None else None
        if status in (None, STATUS_REVOKED, EFFECTIVE_STATUS_COMPROMISED):
            raise ReferencePackageError(
                ReasonCode.IC_RELEASE_REVOKED,
                "Diese Policy-Version beruht auf einer widerrufenen IC-Freigabe und kann nicht aktiviert werden.",
                http_status=409,
            )
        if status == STATUS_SUPERSEDED:
            raise ReferencePackageError(
                ReasonCode.IC_RELEASE_SUPERSEDED,
                "Diese Policy-Version beruht auf einer ersetzten IC-Freigabe. "
                "Bitte die Policy-Version der neueren Freigabe aktivieren.",
                http_status=409,
            )
    try:
        agreement = parse_fee_model_json(getattr(policy, "fee_model_json", None), allow_legacy=True)
    except FeeAgreementInvalid as exc:
        raise ReferencePackageError(ReasonCode.FEE_AGREEMENT_INVALID, str(exc), http_status=422) from exc
    if production_mode:
        gaps = fee_agreement_gaps(agreement)
        if gaps:
            raise ReferencePackageError(
                ReasonCode.FEE_AGREEMENT_INCOMPLETE,
                "Die Gebührenvereinbarung ist unvollständig; ohne sie wird die Policy nicht aktiviert.",
                http_status=409,
                extra={"problems": gaps},
            )
