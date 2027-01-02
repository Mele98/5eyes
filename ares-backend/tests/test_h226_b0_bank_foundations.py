"""H-226 B0: Register fuer Selbstbetrieb und Integration (nach H-232).

Prueft die drei maschinenlesbaren B0-Register und ihre Dokumentation ueber
Validator-Funktionen; jede Vertragsregel hat eine Mutations-Gegenprobe, die
zeigt, dass der Validator eine gezielt eingebaute Verletzung erkennt.

* ``config/bank_operating_values.json`` – externe Betriebswerte: das Repo
  traegt keinen Wert; jeder Eintrag hat Entscheidungstraeger und Sperrcode;
  die sicherheitskritischen Entscheide aus H-232 sind vorhanden; der
  KEK-Ausfall bietet keine Ausfallfrist (ADR-016 E13).
* ``config/bank_data_authority.json`` – Datenhoheit je Feldgruppe: umgesetzte
  Gruppen zeigen auf existierende Tabellen, geplante Gruppen (Konten/Depots,
  Transaktionen) haben keine Tabellen und sperren bis B6.
* ``config/bank_threat_model.json`` – STRIDE je Vertrauensgrenze (Fall oder
  begruendete Disposition), ``existing`` nur mit konkreten Testfunktionen,
  Zulassungsgates (Kundendaten erst nach B5, Importe erst nach B6).
"""
from __future__ import annotations

import copy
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
STRIDE = frozenset("STRIDE")
REQUIRED_DECISIONS = frozenset({
    "governance.responsibility_matrix_approval",
    "idp.jwks_cache_policy",
    "machine.credential_rotation_policy",
    "kms.dek_cache_policy",
    "events.replay_policy",
    "worker.lease_policy",
    "ops.privileged_read_audit_policy",
})
SEALED_GROUPS = ("audit.chain", "documents.signed", "advice.decisions", "advice.risk_profile",
                 "client.kyc_decisions", "product.eligibility", "planning.inputs")
GATES = {
    "bank_customer_data": {"B5"},
    "connector_import": {"B5", "B6"},
    "human_access": {"B3"},
    "machine_access": {"B4"},
}


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["register_version"]
    return data


def _model_tables() -> set[str]:
    names: set[str] = set()
    literal = re.compile(r'__tablename__\s*=\s*"([a-z0-9_]+)"')
    constant = re.compile(r'^[A-Z_]*TABLE\s*=\s*"([a-z0-9_]+)"', re.MULTILINE)
    for src in (BACKEND / "models").glob("*.py"):
        text = src.read_text(encoding="utf-8")
        names.update(literal.findall(text))
        names.update(constant.findall(text))
    return names


# ---------------------------------------------------------------------------
# Validatoren (geben Problemlisten zurueck; leer = Vertrag erfuellt)
# ---------------------------------------------------------------------------

def operating_problems(op: dict) -> list[str]:
    problems: list[str] = []
    if op.get("policy") != "fail_closed":
        problems.append("policy")
    rows = op["values"]
    ids = [r["id"] for r in rows]
    codes = [r["block_reason"] for r in rows]
    problems += [f"doppelte id {i}" for i, n in Counter(ids).items() if n > 1]
    problems += [f"doppelter Sperrcode {c}" for c, n in Counter(codes).items() if n > 1]
    allowed = set(op["decided_by_values"])
    for r in rows:
        if r["value"] is not None or r["evidence_ref"] is not None:
            problems.append(f"{r['id']}: Wert im Repo")
        if r["package"] not in PACKAGES:
            problems.append(f"{r['id']}: Paket")
        if r["decided_by"] not in allowed:
            problems.append(f"{r['id']}: Entscheidungstraeger")
        if r["id"].startswith(("legal.", "governance.")) and r["decided_by"] not in {"legal", "owner_and_institute"}:
            problems.append(f"{r['id']}: Rechts-/Governancefrage als Technikwert")
        if not REASON_CODE.match(r["block_reason"]):
            problems.append(f"{r['id']}: Sperrcode")
        if len(r["purpose"]) < 20:
            problems.append(f"{r['id']}: Zweck")
    if set(PACKAGES) - {r["package"] for r in rows}:
        problems.append("Paket ohne Betriebswert")
    missing = REQUIRED_DECISIONS - set(ids)
    if missing:
        problems.append(f"fehlende Entscheide {sorted(missing)}")
    outage = next((r for r in rows if r["id"] == "kms.outage_behaviour"), None)
    if outage is None or re.search(r"Lebensdauer|Frist|\b0\s*=", outage["purpose"]):
        problems.append("kms.outage_behaviour bietet eine Ausfallfrist (widerspricht E13)")
    return problems


def authority_problems(au: dict, known_tables: set[str]) -> list[str]:
    problems: list[str] = []
    classes = set(au["authority_classes"])
    if classes != {"ares_exclusive", "external_claim", "connector_matrix"}:
        problems.append("Klassen")
    groups = au["field_groups"]
    by_id = {g["id"]: g for g in groups}
    if len(by_id) != len(groups):
        problems.append("doppelte Gruppe")
    seen: dict[str, str] = {}
    for g in groups:
        if g["class"] not in classes:
            problems.append(f"{g['id']}: Klasse")
        status = g.get("model_status")
        if status == "implemented":
            if not g["tables"]:
                problems.append(f"{g['id']}: umgesetzt ohne Tabellen")
            problems += [f"{g['id']}: Tabelle {t} fehlt" for t in g["tables"] if t not in known_tables]
        elif status == "planned":
            if g["tables"]:
                problems.append(f"{g['id']}: geplant mit Tabellen")
            if g.get("package") not in BUILD_PACKAGES or not REASON_CODE.match(g.get("block_reason", "")):
                problems.append(f"{g['id']}: geplant ohne Paket/Sperrcode")
        else:
            problems.append(f"{g['id']}: model_status")
        for t in g["tables"]:
            if seen.setdefault(t, g["class"]) != g["class"]:
                problems.append(f"Tabelle {t} mit widerspruechlicher Klasse")
    for gid in ("holdings.accounts_and_depots", "holdings.transactions"):
        g = by_id.get(gid)
        if g is None or g["class"] != "connector_matrix" or g.get("model_status") != "planned" or g.get("package") != "B6":
            problems.append(f"{gid}: muss als geplante connector_matrix-Gruppe bis B6 sperren")
    for gid in SEALED_GROUPS:
        if by_id.get(gid, {}).get("class") != "ares_exclusive":
            problems.append(f"{gid}: nicht ares_exclusive")
    if by_id.get("client.kyc_claims", {}).get("class") != "external_claim":
        problems.append("client.kyc_claims: nicht external_claim")
    rules = {r["case"]: r for r in au["conflict_rules"]}
    if rules.get("unlisted_combination", {}).get("behaviour") != "quarantine":
        problems.append("Auffangregel nicht Quarantaene")
    if any("delete" in r["behaviour"] for r in rules.values()):
        problems.append("Konfliktregel loescht")
    if rules.get("change_touches_sealed_record", {}).get("reason_code") != "SEALED_RECORD_IMMUTABLE":
        problems.append("versiegelte Staende")
    return problems


def _test_function_exists(ref: str) -> bool:
    path, _, name = ref.partition("::")
    file = REPO / path
    return bool(name) and file.is_file() and re.search(rf"^(async )?def {re.escape(name)}\(", file.read_text(
        encoding="utf-8"), re.MULTILINE) is not None


def threat_problems(tm: dict) -> list[str]:
    problems: list[str] = []
    boundaries = tm["trust_boundaries"]
    ids = [b["id"] for b in boundaries]
    if ids != [f"TB-{i:02d}" for i in range(1, len(ids) + 1)] or len(ids) < 10:
        problems.append("Vertrauensgrenzen")
    cases = tm["abuse_cases"]
    case_ids = {c["id"] for c in cases}
    if len(case_ids) != len(cases):
        problems.append("doppelter Fall")
    by_boundary: dict[str, set[str]] = {}
    for c in cases:
        by_boundary.setdefault(c["boundary"], set()).add(c["stride"])
        if c["boundary"] not in ids or c["stride"] not in STRIDE or c["package"] not in BUILD_PACKAGES:
            problems.append(f"{c['id']}: Grenze/STRIDE/Paket")
        if len(c["control"]) < 20:
            problems.append(f"{c['id']}: Gegenmassnahme")
        if c["status"] == "existing":
            if not c["evidence"] or not c["evidence_tests"]:
                problems.append(f"{c['id']}: existing ohne Testnachweis")
            for ref in c["evidence"]:
                if not (REPO / ref).is_file() or not Path(ref).name.startswith("test_"):
                    problems.append(f"{c['id']}: Nachweisdatei {ref}")
            for ref in c["evidence_tests"]:
                if ref.partition("::")[0] not in c["evidence"] or not _test_function_exists(ref):
                    problems.append(f"{c['id']}: Testfunktion {ref}")
        elif c["status"] == "planned":
            if c["evidence"] or c["evidence_tests"]:
                problems.append(f"{c['id']}: planned mit Nachweis")
        else:
            problems.append(f"{c['id']}: status")
    for b in boundaries:
        dispositions = b.get("stride_dispositions", {})
        covered = by_boundary.get(b["id"], set())
        if covered | set(dispositions) != STRIDE:
            problems.append(f"{b['id']}: STRIDE-Luecke {sorted(STRIDE - covered - set(dispositions))}")
        for letter, d in dispositions.items():
            if letter in covered:
                problems.append(f"{b['id']}/{letter}: Disposition trotz Fall")
            if len(str(d.get("rationale", ""))) < 40:
                problems.append(f"{b['id']}/{letter}: Begruendung zu knapp")
            problems += [f"{b['id']}/{letter}: unbekannter Fall {r}" for r in d.get("covered_by", []) if r not in case_ids]
    gates = {g["gate"]: set(g["requires_completed"]) for g in tm.get("admission_gates", [])}
    for gate, needed in GATES.items():
        if not needed <= gates.get(gate, set()):
            problems.append(f"Gate {gate} ohne {sorted(needed)}")
    return problems


def doc_problems(adr: str, overview: str, tm: dict) -> list[str]:
    problems: list[str] = []
    for text, name in ((adr, "ADR"), (overview, "Uebersicht")):
        if re.search(r"(?:nach|erst nach) B0[–-]B3", text):
            problems.append(f"{name}: Bankdaten nach B0-B3")
        if not ("B5" in text and "B6" in text):
            problems.append(f"{name}: Gates B5/B6 fehlen")
    for section in ("**Status:**", "**Datum:**", "**Sprint:**", "Kontext", "Entscheidung", "Konsequenzen"):
        if section not in adr:
            problems.append(f"ADR: {section}")
    problems += [f"ADR: E{n}" for n in range(1, 17) if f"| E{n} |" not in adr]
    if "Architektur entschieden" in overview or "Vorschlag" not in overview:
        problems.append("Uebersicht: Verantwortungsmatrix nicht als Vorschlag")
    if "governance.responsibility_matrix_approval" not in overview:
        problems.append("Uebersicht: Freigabewert fehlt")
    for path in (OPERATING, AUTHORITY, THREATS):
        if path.relative_to(REPO).as_posix() not in overview:
            problems.append(f"Uebersicht: {path.name}")
    problems += [f"Uebersicht: {b['id']}" for b in tm["trust_boundaries"] if b["id"] not in overview]
    if "NO-GO für echte Kunden" not in overview:
        problems.append("Uebersicht: Statuszeile")
    return problems


# ---------------------------------------------------------------------------
# Fixtures und Ist-Pruefung
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def operating() -> dict:
    return _load(OPERATING)


@pytest.fixture(scope="module")
def authority() -> dict:
    return _load(AUTHORITY)


@pytest.fixture(scope="module")
def threats() -> dict:
    return _load(THREATS)


@pytest.fixture(scope="module")
def tables() -> set[str]:
    return _model_tables()


@pytest.fixture(scope="module")
def docs() -> tuple[str, str]:
    return ADR.read_text(encoding="utf-8"), OVERVIEW.read_text(encoding="utf-8")


def test_operating_register_contract(operating):
    assert operating_problems(operating) == []


def test_authority_register_contract(authority, tables):
    assert authority_problems(authority, tables) == []


def test_threat_model_contract(threats):
    assert threat_problems(threats) == []


def test_documentation_contract(docs, threats):
    assert doc_problems(*docs, threats) == []


def test_contract_reason_codes_from_h226_are_registered(operating):
    codes = {r["block_reason"] for r in operating["values"]}
    for code in ("MACHINE_TOKEN_POLICY_MISSING", "EXTERNAL_MFA_ASSURANCE_INSUFFICIENT",
                 "IDEMPOTENCY_POLICY_MISSING", "RATE_LIMIT_POLICY_MISSING", "DB_TLS_IDENTITY_REQUIRED"):
        assert code in codes, code


# ---------------------------------------------------------------------------
# Mutations-Gegenproben: jede Verletzung muss erkannt werden
# ---------------------------------------------------------------------------

def _row(data: dict, key: str, value: str) -> dict:
    return next(r for r in data[key] if r["id"] == value)


OPERATING_MUTATIONS = {
    "Wert eingetragen": lambda d: _row(d, "values", "machine.token_policy").update(value=900),
    "Evidenz ohne Freigabe": lambda d: _row(d, "values", "ops.service_targets").update(evidence_ref="x"),
    "Entscheid fehlt": lambda d: d["values"].remove(_row(d, "values", "worker.lease_policy")),
    "Ausfallfrist": lambda d: _row(d, "values", "kms.outage_behaviour").update(
        purpose="Lebensdauer entschluesselter DEKs waehrend Ausfall (0 = sofort sperren)"),
    "Rechtsfrage als Technik": lambda d: _row(d, "values", "legal.data_residency").update(decided_by="institute"),
    "Sperrcode doppelt": lambda d: _row(d, "values", "db.timeouts").update(block_reason="DB_POOL_POLICY_MISSING"),
}


@pytest.mark.parametrize("mutation", sorted(OPERATING_MUTATIONS))
def test_operating_validator_detects(operating, mutation):
    data = copy.deepcopy(operating)
    OPERATING_MUTATIONS[mutation](data)
    assert operating_problems(data), mutation


AUTHORITY_MUTATIONS = {
    "Auditkette fremd schreibbar": lambda d: _row(d, "field_groups", "audit.chain").update(
        {"class": "connector_matrix"}),
    "geplante Gruppe mit Tabelle": lambda d: _row(d, "field_groups", "holdings.transactions").update(tables=["clients"]),
    "Transaktionen fehlen": lambda d: d["field_groups"].remove(_row(d, "field_groups", "holdings.transactions")),
    "unbekannte Tabelle": lambda d: _row(d, "field_groups", "client.identity")["tables"].append("h226_missing"),
    "Konfliktregel loescht": lambda d: d["conflict_rules"][0].update(behaviour="delete"),
    "KYC-Eingang als Entscheid": lambda d: _row(d, "field_groups", "client.kyc_claims").update({"class": "ares_exclusive"}),
}


@pytest.mark.parametrize("mutation", sorted(AUTHORITY_MUTATIONS))
def test_authority_validator_detects(authority, tables, mutation):
    data = copy.deepcopy(authority)
    AUTHORITY_MUTATIONS[mutation](data)
    assert authority_problems(data, tables), mutation


def _boundary(d: dict, bid: str) -> dict:
    return next(b for b in d["trust_boundaries"] if b["id"] == bid)


THREAT_MUTATIONS = {
    "Disposition entfernt": lambda d: _boundary(d, "TB-02")["stride_dispositions"].pop("D"),
    "Begruendung leer": lambda d: _boundary(d, "TB-05")["stride_dispositions"]["T"].update(rationale="ok"),
    "Verweis auf unbekannten Fall": lambda d: _boundary(d, "TB-08")["stride_dispositions"]["R"].update(
        covered_by=["AC-999"]),
    "Fall einer Grenze entfernt": lambda d: d["abuse_cases"].remove(_row(d, "abuse_cases", "AC-41")),
    "existing ohne Testfunktion": lambda d: _row(d, "abuse_cases", "AC-33").update(
        evidence_tests=["ares-backend/tests/test_postgres_audit_chain_rls_live.py::test_does_not_exist"]),
    "existing ohne Nachweis": lambda d: _row(d, "abuse_cases", "AC-09").update(evidence=[], evidence_tests=[]),
    "planned mit Nachweis": lambda d: _row(d, "abuse_cases", "AC-20").update(
        evidence=["ares-backend/tests/test_h224_security_hardening.py"]),
    "Kundendaten vor B5": lambda d: next(g for g in d["admission_gates"] if g["gate"] == "bank_customer_data")
    ["requires_completed"].remove("B5"),
    "Import vor B6": lambda d: next(g for g in d["admission_gates"] if g["gate"] == "connector_import")
    ["requires_completed"].remove("B6"),
}


@pytest.mark.parametrize("mutation", sorted(THREAT_MUTATIONS))
def test_threat_validator_detects(threats, mutation):
    data = copy.deepcopy(threats)
    THREAT_MUTATIONS[mutation](data)
    assert threat_problems(data), mutation


@pytest.mark.parametrize(("which", "old", "new"), [
    ("adr", "abgeschlossenem **B5**", "abgeschlossenem B0–B3 ... erst nach B0–B3"),
    ("overview", "**Vorschlag**", "Architektur entschieden"),
    ("overview", "governance.responsibility_matrix_approval", "Freigabe"),
])
def test_documentation_validator_detects(docs, threats, which, old, new):
    adr, overview = docs
    if which == "adr":
        assert old in adr
        adr = adr.replace(old, new)
    else:
        assert old in overview
        overview = overview.replace(old, new)
    assert doc_problems(adr, overview, threats)
