"""H-226 B0: Register fuer Selbstbetrieb und Integration.

Prueft die drei maschinenlesbaren B0-Register und ihre Dokumentation:

* ``config/bank_operating_values.json`` – externe Betriebswerte. Das Repo
  traegt keinen einzigen Wert; jeder Eintrag hat Entscheidungstraeger und
  typisierten Sperrcode (keine erfundenen Defaults).
* ``config/bank_data_authority.json`` – Datenhoheit je Feldgruppe. Jede
  genannte Tabelle existiert im Modell; versiegelte Staende und die
  Auditkette sind fuer Fremdsysteme nicht schreibbar; Auffangregel ist
  Quarantaene.
* ``config/bank_threat_model.json`` – STRIDE je Vertrauensgrenze. Jede
  Grenze hat Missbrauchsfaelle, jedes Bau-Paket B1..B9 hat Faelle, und
  ``existing`` verlangt einen vorhandenen Testnachweis.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
CONFIG = BACKEND / "config"
OPERATING = CONFIG / "bank_operating_values.json"
AUTHORITY = CONFIG / "bank_data_authority.json"
THREATS = CONFIG / "bank_threat_model.json"
ADR = REPO / "docs" / "adr" / "ADR-016-bank-selbstbetrieb-integration.md"
OVERVIEW = REPO / "docs" / "bank" / "README.md"

PACKAGES = tuple(f"B{i}" for i in range(10))
BUILD_PACKAGES = PACKAGES[1:]
REASON_CODE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
STRIDE = set("STRIDE")


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["register_version"]
    return data


def _model_tables() -> set[str]:
    """Alle Tabellennamen aus den Modellquellen, ohne Import-Seiteneffekte."""
    names: set[str] = set()
    literal = re.compile(r'__tablename__\s*=\s*"([a-z0-9_]+)"')
    constant = re.compile(r'^[A-Z_]*TABLE\s*=\s*"([a-z0-9_]+)"', re.MULTILINE)
    for src in (BACKEND / "models").glob("*.py"):
        text = src.read_text(encoding="utf-8")
        names.update(literal.findall(text))
        names.update(constant.findall(text))
    return names


# ---------------------------------------------------------------------------
# Betriebswerte
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def operating() -> dict:
    return _load(OPERATING)


def test_operating_register_is_fail_closed(operating):
    assert operating["policy"] == "fail_closed"
    assert operating["values"], "Register darf nicht leer sein"


def test_repo_carries_no_operating_value(operating):
    """Kein erfundener Default: Werte kommen nur aus der Installation."""
    for entry in operating["values"]:
        assert entry["value"] is None, entry["id"]
        assert entry["evidence_ref"] is None, entry["id"]


def test_operating_entries_are_complete_and_unique(operating):
    ids = [e["id"] for e in operating["values"]]
    assert len(ids) == len(set(ids)), Counter(ids).most_common(3)
    allowed = set(operating["decided_by_values"])
    for e in operating["values"]:
        assert e["package"] in PACKAGES, e["id"]
        assert e["decided_by"] in allowed, e["id"]
        assert REASON_CODE.match(e["block_reason"]), e["id"]
        assert len(e["purpose"]) >= 20, e["id"]
    codes = [e["block_reason"] for e in operating["values"]]
    assert len(codes) == len(set(codes)), "Sperrcode doppelt vergeben"


def test_every_package_with_external_values_is_covered(operating):
    covered = {e["package"] for e in operating["values"]}
    assert covered == set(PACKAGES), sorted(set(PACKAGES) - covered)


def test_contract_reason_codes_from_h226_are_registered(operating):
    codes = {e["block_reason"] for e in operating["values"]}
    for code in (
        "MACHINE_TOKEN_POLICY_MISSING",
        "EXTERNAL_MFA_ASSURANCE_INSUFFICIENT",
        "IDEMPOTENCY_POLICY_MISSING",
        "RATE_LIMIT_POLICY_MISSING",
        "DB_TLS_IDENTITY_REQUIRED",
    ):
        assert code in codes, code


def test_legal_values_are_never_institute_alone(operating):
    """Rechtsfragen werden nicht als reine Technikwerte gefuehrt."""
    for e in operating["values"]:
        if e["id"].startswith("legal."):
            assert e["decided_by"] in {"legal", "owner_and_institute"}, e["id"]


# ---------------------------------------------------------------------------
# Datenhoheit
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def authority() -> dict:
    return _load(AUTHORITY)


def test_authority_classes_are_the_three_decided_ones(authority):
    assert set(authority["authority_classes"]) == {
        "ares_exclusive", "external_claim", "connector_matrix",
    }
    for name, cls in authority["authority_classes"].items():
        assert REASON_CODE.match(cls["block_reason"]), name


def test_authority_tables_exist_in_models(authority):
    known = _model_tables()
    missing = sorted(
        (g["id"], t) for g in authority["field_groups"] for t in g["tables"]
        if t not in known
    )
    assert not missing, missing


def test_field_groups_unique_and_classified(authority):
    ids = [g["id"] for g in authority["field_groups"]]
    assert len(ids) == len(set(ids))
    classes = set(authority["authority_classes"])
    for g in authority["field_groups"]:
        assert g["class"] in classes, g["id"]
        assert g["tables"], g["id"]


def test_no_table_has_conflicting_authority(authority):
    seen: dict[str, str] = {}
    for g in authority["field_groups"]:
        for t in g["tables"]:
            assert seen.setdefault(t, g["class"]) == g["class"], t


@pytest.mark.parametrize("group", [
    "audit.chain", "documents.signed", "advice.decisions",
    "advice.risk_profile", "client.kyc_decisions", "product.eligibility",
])
def test_sealed_and_decision_groups_are_ares_exclusive(authority, group):
    by_id = {g["id"]: g for g in authority["field_groups"]}
    assert by_id[group]["class"] == "ares_exclusive"


def test_kyc_input_is_claim_not_decision(authority):
    by_id = {g["id"]: g for g in authority["field_groups"]}
    assert by_id["client.kyc_claims"]["class"] == "external_claim"


def test_conflict_rules_fail_closed(authority):
    rules = {r["case"]: r for r in authority["conflict_rules"]}
    assert rules["unlisted_combination"]["behaviour"] == "quarantine"
    assert rules["external_tombstone"]["behaviour"] != "delete"
    assert "delete" not in {r["behaviour"] for r in rules.values()}
    assert rules["change_touches_sealed_record"]["reason_code"] == "SEALED_RECORD_IMMUTABLE"
    for r in rules.values():
        assert REASON_CODE.match(r["reason_code"]), r["case"]


# ---------------------------------------------------------------------------
# Bedrohungsmodell
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def threats() -> dict:
    return _load(THREATS)


def test_trust_boundaries_unique(threats):
    ids = [b["id"] for b in threats["trust_boundaries"]]
    assert ids == [f"TB-{i:02d}" for i in range(1, len(ids) + 1)]
    assert len(ids) >= 10


def test_every_boundary_has_abuse_cases(threats):
    used = {c["boundary"] for c in threats["abuse_cases"]}
    for b in threats["trust_boundaries"]:
        assert b["id"] in used, b["id"]


def test_abuse_cases_complete(threats):
    boundaries = {b["id"] for b in threats["trust_boundaries"]}
    ids = [c["id"] for c in threats["abuse_cases"]]
    assert len(ids) == len(set(ids))
    for c in threats["abuse_cases"]:
        assert c["boundary"] in boundaries, c["id"]
        assert c["stride"] in STRIDE, c["id"]
        assert c["package"] in BUILD_PACKAGES, c["id"]
        assert c["status"] in {"existing", "planned"}, c["id"]
        assert len(c["control"]) >= 20, c["id"]


def test_all_stride_categories_and_build_packages_covered(threats):
    assert {c["stride"] for c in threats["abuse_cases"]} == STRIDE
    assert {c["package"] for c in threats["abuse_cases"]} == set(BUILD_PACKAGES)


def test_existing_controls_point_to_real_tests(threats):
    for c in threats["abuse_cases"]:
        if c["status"] == "existing":
            ref = REPO / c["evidence"]
            assert ref.is_file(), c["id"]
            assert ref.name.startswith("test_"), c["id"]
        else:
            assert c["evidence"] is None, c["id"]


# ---------------------------------------------------------------------------
# Dokumentation
# ---------------------------------------------------------------------------

def test_adr_016_has_required_sections_and_decisions():
    text = ADR.read_text(encoding="utf-8")
    for section in ("Status", "Kontext", "Entscheidung", "Konsequenzen"):
        assert section in text
    for n in range(1, 17):
        assert f"| E{n} |" in text, f"E{n}"
    for path in (OPERATING, AUTHORITY, THREATS):
        assert path.name in text or path.name in OVERVIEW.read_text(encoding="utf-8")


def test_overview_references_every_register_and_boundary(threats):
    text = OVERVIEW.read_text(encoding="utf-8")
    for path in (OPERATING, AUTHORITY, THREATS):
        assert path.relative_to(REPO).as_posix() in text
    assert "test_h226_b0_bank_foundations.py" in text
    for b in threats["trust_boundaries"]:
        assert b["id"] in text, b["id"]
    assert "NO-GO für echte Kunden" in text
