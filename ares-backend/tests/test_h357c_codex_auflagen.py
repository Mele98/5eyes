"""h357c: Codex-Auflagen H-357 (C-H357-05..08) und H-372 (C-H372-02).

* C-H357-05 (#1176): ``run_fee_origin`` ergab ``agreed_mandate`` bei gleichem
  Gebuehrenhash auch mit einer Beleg-ID aus Leerzeichen oder ``"v": true``.
  Jetzt verlangen Leser und Schreiber kanonische, nichtleere Kennungen und den
  exakten Fassungstyp; der gespeicherte Text ist genau die kanonische Form.
* C-H357-06 (#1193): Runbook-Satz zur NYSE-Tabelle 2028 als historische
  Extraktion; Xetra 2028 (Aenderungsvorbehalt) ist ab 1.10.2027 vor dem
  ersten Einsatz erneut abzugleichen (Faelligkeit im Kalenderstatus).
* C-H357-07 (#1191): ``evaluate`` meldete PASS bei Hash ``null``/``null``.
  Jeder Hash ist vor dem Vergleich 64 Hexzeichen; null, leer, Kurzform oder
  eine fehlende Messung sind rot.
* C-H357-08 (#1191): Grenzen ueber 15000 ms mit expliziter Budgetfreigabe,
  Verteilung/Trend je Klasse dokumentiert (keine Nachkalibrierung), Merge-Base
  je Lauf gegen die freigegebene Basis gesichert.
* C-H372-02: keine Leerzeile am Ende von routers/nav_history.py.

Alle Tests sind an feste Daten gebunden (keine Wanduhr).
"""
from __future__ import annotations

import csv
import importlib.util
import json
import statistics
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

import core.fee_agreement as fa
from tests.test_audit_z1_strategy_gates import session_factory  # noqa: F401  (Fixture, Temp-DB)

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FIRM, UNDOC = "firm_policy_not_mandate_specific", "agreement_origin_undocumented"
FEES = json.dumps({"default_advisory_fee_bps": 100, "custody_fee_bps": 20})
SHA = fa.agreement_record_sha256(FEES)


def _canon(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _policy_ev(**over) -> dict:
    body = {"v": 1, "kind": fa.RUN_FEE_SOURCE_POLICY, "id": "p1", "version": 3, "fee_agreement_sha256": SHA}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


def _mandate_ev(**over) -> dict:
    body = {"v": 1, "kind": fa.RUN_FEE_SOURCE_MANDATE, "id": "v-1", "mandate_id": "m1", "fee_agreement_sha256": SHA}
    body.update(over)
    return {k: v for k, v in body.items() if v is not _DROP}


_DROP = object()


def _origin(evidence_json, *, policy="p1", mandate="m1"):
    return fa.run_fee_origin(evidence_json, FEES, run_mandate_id=mandate, run_policy_id=policy, mandate_id=mandate)


# ---------------------------------------------------------------------------
# C-H357-05: Leser
# ---------------------------------------------------------------------------
def test_canonical_policy_evidence_stays_firm_policy():
    """Positivkontrolle: die kanonische Form (wie der Schreiber) belegt."""
    written = fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", FEES, version=3)
    assert written == _canon(_policy_ev())
    assert _origin(written) == FIRM


@pytest.mark.parametrize("label,body", [
    ("Codex: ID nur Leerzeichen", _policy_ev(id=" ")),
    ("ID mit Rand", _policy_ev(id=" p1")),
    ("ID mit Tab", _policy_ev(id="p1\t")),
    ("ID mit NBSP", _policy_ev(id="p1\u00a0")),
    ("ID mit Nullbreite", _policy_ev(id="p1\u200b")),
    ("ID leer", _policy_ev(id="")),
    ("ID Zahl", _policy_ev(id=1)),
    ("Codex: Fassung true", _policy_ev(v=True)),
    ("Fassung 1.0", _policy_ev(v=1.0)),
    ("Fassung Text", _policy_ev(v="1")),
    ("Fassung fehlt", _policy_ev(v=_DROP)),
    ("Policy-Version true", _policy_ev(version=True)),
    ("Policy-Version 0", _policy_ev(version=0)),
    ("Policy-Version Text", _policy_ev(version="3")),
    ("fremdes Feld", _policy_ev(note="x")),
    ("Policy-Beleg mit Mandat", _policy_ev(mandate_id="m1")),
    ("Pruefwert Grossschrift", _policy_ev(fee_agreement_sha256=SHA.upper())),
])
def test_reader_rejects_non_canonical_policy_evidence(label, body):
    """Die Policy-Kennung des Laufs ist jeweils genau die des Belegs (sonst
    waere schon der Kennungsvergleich rot und die Formpruefung unbelegt)."""
    raw = _canon(body)
    run_policy = body["id"] if isinstance(body.get("id"), str) and body["id"] else str(body.get("id"))
    assert _origin(raw, policy=run_policy) == UNDOC, label


def test_codex_control_whitespace_id_matches_a_whitespace_policy():
    """Codex H-357: auch wenn die Policy-Kennung des Laufs selbst nur aus
    Leerzeichen besteht, belegt ein solcher Beleg nichts."""
    assert _origin(_canon(_policy_ev(id=" ")), policy=" ") == UNDOC


@pytest.mark.parametrize("label,raw", [
    ("doppelter Schluessel", '{"fee_agreement_sha256":"%s","id":" ","id":"p1","kind":"optimizer_policy",'
                             '"v":1,"version":3}' % SHA),
    ("Leerraum im Text", json.dumps(_policy_ev(), sort_keys=True)),
    ("Schluessel unsortiert", json.dumps(_policy_ev(), separators=(",", ":"))),
])
def test_reader_requires_the_exact_canonical_text(label, raw):
    assert json.loads(raw)["id"] == "p1"
    assert _origin(raw) == UNDOC, label


@pytest.mark.parametrize("label,body,ok", [
    ("kanonisch", _mandate_ev(), True),
    ("mit Fassung und Datensatz-Pruefwert", _mandate_ev(version=2, record_sha256="c" * 64), True),
    ("Codex: ID nur Leerzeichen", _mandate_ev(id="   "), False),
    ("Codex: Fassung true", _mandate_ev(v=True), False),
    ("Mandat nur Leerzeichen", _mandate_ev(mandate_id=" "), False),
    ("Mandat fehlt", _mandate_ev(mandate_id=_DROP), False),
    ("Mandat mit Rand", _mandate_ev(mandate_id="m1 "), False),
    ("Datensatz-Pruefwert kurz", _mandate_ev(record_sha256="c" * 63), False),
    ("Fassung true", _mandate_ev(version=True), False),
])
def test_mandate_evidence_form(label, body, ok):
    """Form des Mandatsbelegs; die Bindung an den Datensatz (PK-33) kommt
    danach und ersetzt diese Pruefung nicht."""
    raw = _canon(body)
    assert fa.run_fee_origin_evidence_ok(raw, json.loads(raw), SHA) is ok, label
    if not ok:
        assert _origin(raw) == UNDOC, label


def test_validator_needs_a_real_agreement_hash():
    raw = _canon(_policy_ev())
    assert fa.run_fee_origin_evidence_ok(raw, json.loads(raw), SHA) is True
    assert fa.run_fee_origin_evidence_ok(raw, json.loads(raw), SHA[:-1]) is False
    assert fa.run_fee_origin_evidence_ok(raw, json.loads(raw), None) is False


# ---------------------------------------------------------------------------
# C-H357-05: Schreiber
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,kwargs", [
    ("ID nur Leerzeichen", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id=" ")),
    ("ID mit Rand", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id="p1 ")),
    ("ID Zahl", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id=7)),
    ("Fassung true", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id="p1", version=True)),
    ("Fassung 0", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id="p1", version=0)),
    ("Fassung Text", dict(kind=fa.RUN_FEE_SOURCE_POLICY, source_id="p1", version="3")),
    ("Mandat nur Leerzeichen", dict(kind=fa.RUN_FEE_SOURCE_MANDATE, source_id="v-1", mandate_id=" ")),
    ("Mandats-ID mit Tab", dict(kind=fa.RUN_FEE_SOURCE_MANDATE, source_id="v-1\t", mandate_id="m1")),
])
def test_writer_refuses_non_canonical_ids_and_version_types(label, kwargs):
    kind, source_id = kwargs.pop("kind"), kwargs.pop("source_id")
    assert fa.run_fee_origin_evidence(kind, source_id, FEES, **kwargs) is None, label


def test_writer_keeps_the_valid_forms():
    assert fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", FEES) == _canon(_policy_ev(version=_DROP))
    assert json.loads(fa.run_fee_origin_evidence(fa.RUN_FEE_SOURCE_POLICY, "p1", FEES, version=1))["version"] == 1


def test_db_run_with_whitespace_id_or_true_version_is_undocumented(session_factory):  # noqa: F811
    """Echte Lauf-Zeile (kein Wegpatchen): der Kostenausweis liest die
    Herkunft ueber ``recommendation_run_fee_origin``."""
    from models.allocation import OptimizerPolicy
    from models.review import RecommendationRun
    from tests.test_cost_disclosure_frozen_evidence import _certified_mandate, _payload

    _adv, mid, run_id = _certified_mandate(session_factory, suffix="h357c")
    with session_factory() as db:
        run = db.get(RecommendationRun, run_id)
        run.fee_assumptions_json = db.get(OptimizerPolicy, run.policy_id).fee_model_json
        sha, policy_id = fa.agreement_record_sha256(run.fee_assumptions_json), run.policy_id
        db.commit()
    assert sha
    seen = {}
    for label, body in (
        ("kanonisch", {"v": 1, "kind": fa.RUN_FEE_SOURCE_POLICY, "id": policy_id, "fee_agreement_sha256": sha}),
        ("ID Leerzeichen", {"v": 1, "kind": fa.RUN_FEE_SOURCE_MANDATE, "id": " ", "mandate_id": mid,
                            "fee_agreement_sha256": sha}),
        ("Fassung true", {"v": True, "kind": fa.RUN_FEE_SOURCE_MANDATE, "id": "v-1", "mandate_id": mid,
                          "fee_agreement_sha256": sha}),
    ):
        with session_factory() as db:
            db.get(RecommendationRun, run_id).fee_origin_json = _canon(body)
            db.commit()
        seen[label] = _payload(session_factory, mid)["fee_origin"]
    assert seen == {"kanonisch": FIRM, "ID Leerzeichen": UNDOC, "Fassung true": UNDOC}


# ---------------------------------------------------------------------------
# C-H357-06: Kalender
# ---------------------------------------------------------------------------
def test_runbook_marks_the_nyse_2028_sentence_as_historical_extraction():
    doc = (REPO / "docs" / "HANDELSKALENDER_JAHRESPFLEGE.md").read_text(encoding="utf-8")
    assert "Widerspruch in der Quelle" not in doc
    assert "Historische Extraktion, kein Quellenfehler (C-H357-06)" in doc
    assert "«Tuesday, July 4» mit hochgestellter Fussnote 5" in doc
    assert "wird der Quelle kein Fehler unterstellt" in doc
    assert "vor dem ersten Einsatz 2028" in doc and "CALENDAR_RECHECK_BEFORE_USE" in doc


@pytest.mark.parametrize("today,due,overdue", [
    (date(2027, 9, 30), False, False), (date(2027, 10, 1), True, False),
    (date(2027, 12, 31), True, False), (date(2028, 1, 1), True, True), (date(2028, 1, 3), True, True),
])
def test_xetra_2028_recheck_is_due_before_first_use(today, due, overdue):
    from services.trading_calendar import calendar_maintenance_status

    st = calendar_maintenance_status(today)
    xetr = st["venues"]["XETR"]
    assert xetr["confirmed_through_year"] == 2028 and xetr["next_year"] == 2029
    assert xetr["confirmation_due"] is False  # Pflege 2029 erst ab 1.10.2028
    assert xetr["recheck_years"] == ([{"year": 2028, "due_from": "2027-10-01", "overdue": overdue}] if due else [])
    assert ("XETR" in st["due_venues"]) is due
    assert st["confirmation_due"] is due


def test_xetra_recheck_notice_names_year_and_deadline():
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import calendar_maintenance_status

    due = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2027, 12, 31)))
    assert ("Handelskalender 2028 (Xetra) erneut abgleichen: Die Börse behält sich Änderungen vor; vor dem ersten "
            "Einsatz 2028 bis 31.12.2027 gegen den veröffentlichten Jahreskalender prüfen und ausliefern.") in due
    late = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2028, 1, 3)))
    assert "Handelskalender 2028 (Xetra) nicht erneut abgeglichen" in late
    assert "XETR" not in due + late
    assert "Handelskalender 2029 (Xetra)" not in due + late


def test_recheck_does_not_extend_or_cut_the_reach(monkeypatch):
    """Unbestimmt ist nie ein Schliessungsbeleg; der Vorbehalt aendert weder
    Reichweite noch Handelstage. Ohne Eintrag kein Hinweis."""
    import services.trading_calendar as tc

    assert tc.CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE == {"XNYS": 2028, "XLON": 2028, "XSWX": 2027, "XETR": 2028}
    for venue, year in tc.CALENDAR_RECHECK_BEFORE_USE:
        assert year <= tc.CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[venue] and (venue, year) in tc.CALENDAR_YEAR_SOURCES
    assert tc.is_trading_day("XETR", date(2028, 5, 1)) is False
    assert tc.is_trading_day("XETR", date(2028, 5, 2)) is True
    assert tc.is_trading_day("XSWX", date(2028, 5, 2)) is None
    monkeypatch.setattr(tc, "CALENDAR_RECHECK_BEFORE_USE", {})
    assert tc.calendar_maintenance_status(date(2027, 12, 31))["due_venues"] == ["XSWX"]


# ---------------------------------------------------------------------------
# C-H357-07 / C-H357-08: Sentinel
# ---------------------------------------------------------------------------
SCRIPT = REPO / "scripts" / "wallclock" / "paired_sentinel.py"
CALIBRATION = REPO / "scripts" / "wallclock" / "runner_classes.json"
CAL = json.loads(CALIBRATION.read_text(encoding="utf-8"))
FAST = "Linux/x86_64/AMD EPYC 9V45 96-Core Processor/4cpu"
A64, B64 = "a" * 64, "b" * 64


def _ps():
    spec = importlib.util.spec_from_file_location("ares_paired_sentinel_h357c", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ps = _ps()


def _ms(base_hash, head_hash, *, base_ms=6000, head_ms=6000, pairs=5, drop=None, elapsed=None):
    out = []
    for tree, h, ms in (("base", base_hash, base_ms), ("head", head_hash, head_ms)):
        out.append(ps.Measurement(tree, "warmup", None, ms, h, [], verdict="green"))
    for i in range(pairs):
        for tree, h, ms in (("base", base_hash, base_ms), ("head", head_hash, head_ms)):
            if drop == (tree, i):
                continue
            value = elapsed if elapsed is not None and (tree, i) == ("head", 0) else ms
            out.append(ps.Measurement(tree, "pair", i, value, h, [], verdict="green"))
    return out


def _eval(ms, cal=CAL, base_check=None):
    return ps.evaluate(ms, cal, {"class_id": FAST}, base_sha="b" * 40, base_check=base_check)


def test_codex_control_values_64_hex():
    """Codex hash357.py: 64-stellige Kontrollwerte -- gleich PASS, verschieden FAIL."""
    assert _eval(_ms(A64, A64))["status"] == "PASS"
    res = _eval(_ms(A64, B64))
    assert res["status"] == "FAIL" and any(f.startswith("result_mismatch") for f in res["failures"])


@pytest.mark.parametrize("label,base_hash,head_hash", [
    ("Codex: null/null", None, None),
    ("leer/leer", "", ""),
    ("Kurzform", "abc", "abc"),
    ("63 Zeichen", "a" * 63, "a" * 63),
    ("65 Zeichen", "a" * 65, "a" * 65),
    ("Grossschrift", "A" * 64, "A" * 64),
    ("kein Hex", "g" * 64, "g" * 64),
    ("Zahl", 7, 7),
    ("nur Kopf null", A64, None),
    ("nur Basis leer", "", A64),
])
def test_invalid_hash_is_always_red(label, base_hash, head_hash):
    res = _eval(_ms(base_hash, head_hash))
    assert res["status"] == "FAIL", label
    assert any(f.startswith("hash_invalid") for f in res["failures"]), (label, res["failures"])


@pytest.mark.parametrize("label,kwargs", [
    ("Laufzeit fehlt", dict(elapsed=None, drop=("head", 0))),
    ("Laufzeit None ohne Fehler", dict(elapsed=_DROP)),
    ("Laufzeit true", dict(elapsed=True)),
    ("Laufzeit 0", dict(elapsed=0)),
])
def test_missing_measurement_is_always_red(label, kwargs):
    if kwargs.get("elapsed") is _DROP:
        ms = _ms(A64, A64)
        next(m for m in ms if m.tree == "head" and m.phase == "pair").elapsed_ms = None
    else:
        ms = _ms(A64, A64, **kwargs)
    res = _eval(ms)
    assert res["status"] == "FAIL", label
    assert any(f.startswith("measurement_missing") for f in res["failures"]), (label, res["failures"])


def test_missing_pair_half_is_red_even_above_min_pairs():
    cal = json.loads(json.dumps(CAL))
    cal["relative"]["min_pairs"] = 4  # nur fuer diese Probe: genug vollstaendige Paare
    res = _eval(_ms(A64, A64, drop=("head", 2)), cal)
    assert res["status"] == "FAIL"
    assert "measurement_missing: Paar 2 unvollstaendig" in res["failures"]
    assert _eval(_ms(A64, A64), cal)["status"] == "PASS"


def _check(**over):
    facts = dict(target="tester/2026-12-27a", base_sha="c" * 40, target_sha="d" * 40, base_in_target=True,
                 anchor_is_ancestor=True)
    facts.update(over)
    policy = facts.pop("policy", CAL["base_policy"])
    return ps.check_base(policy, **facts)


@pytest.mark.parametrize("label,over,code", [
    ("anderes Ziel", dict(target="develop"), "base_target_not_approved"),
    ("Basis nicht im Ziel", dict(base_in_target=False), "base_not_in_target"),
    ("Anker kein Vorfahre", dict(anchor_is_ancestor=False), "base_not_approved"),
    ("Anker nicht feststellbar", dict(anchor_is_ancestor=None), "base_not_approved"),
    ("keine Freigabe versioniert", dict(policy=None), "base_policy_missing"),
    ("Anker kurz", dict(policy={"approved_target": "tester/2026-12-27a", "approved_anchor_sha": "e741309f"}),
     "base_policy_missing"),
])
def test_base_is_secured_against_the_approved_base(label, over, code):
    chk = _check(**over)
    assert chk["ok"] is False and any(f.startswith(code) for f in chk["failures"]), (label, chk)
    res = _eval(_ms(A64, A64), base_check=chk)
    assert res["status"] == "FAIL" and any(f.startswith(code) for f in res["failures"])


def test_approved_base_passes_and_is_logged():
    chk = _check()
    assert chk["ok"] is True and chk["failures"] == []
    res = _eval(_ms(A64, A64), base_check=chk)
    assert res["status"] == "PASS" and res["base_check"]["base_sha"] == "c" * 40
    assert res["base_check"]["approved_anchor_sha"] == "e741309f53e6d456c67dfd22001d64404b4dc7a1"


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_git_base_facts_in_a_real_repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "tester")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "old")
    old = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "anchor")
    anchor = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "update-ref", "refs/remotes/origin/tester", anchor)
    policy = {"approved_target": "tester", "approved_anchor_sha": anchor}
    ok = ps.git_base_facts(policy, "tester", "origin", anchor, cwd=tmp_path)
    assert ok == {"target_sha": anchor, "base_in_target": True, "anchor_is_ancestor": True}
    stale = ps.git_base_facts(policy, "tester", "origin", old, cwd=tmp_path)
    assert stale["base_in_target"] is True and stale["anchor_is_ancestor"] is False
    assert ps.check_base(policy, target="tester", base_sha=old, **stale)["ok"] is False
    assert ps.git_base_facts(policy, "fehlt", "origin", anchor, cwd=tmp_path)["target_sha"] is None


def test_main_logs_base_check_in_the_evidence(monkeypatch, tmp_path):
    monkeypatch.setattr(ps, "detect_runner_class", lambda: {"class_id": "Linux/x86_64/Neue CPU/4cpu"})
    monkeypatch.setattr(ps, "resolve_base", lambda target, remote="origin": ("c" * 40, "merge-base test"))
    monkeypatch.setattr(ps, "_git", lambda *a, **k: "f" * 40)
    monkeypatch.setattr(ps, "git_base_facts", lambda *a, **k: {"target_sha": "d" * 40, "base_in_target": True,
                                                               "anchor_is_ancestor": False})
    monkeypatch.setenv("ARES_SENTINEL_TARGET", "tester/2026-12-27a")
    out = tmp_path / "ev.json"
    assert ps.main(["--out", str(out), "--workdir", str(tmp_path / "w")]) == 1
    ev = json.loads(out.read_text(encoding="utf-8"))
    assert ev["base_sha"] == "c" * 40 and ev["target_sha"] == "d" * 40
    assert ev["base_check"]["ok"] is False
    assert any(f.startswith("base_not_approved") for f in ev["result"]["failures"])


def test_workflow_target_equals_the_approved_target():
    wf = yaml.safe_load((REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8"))
    step = next(s for s in wf["jobs"]["backend-foundation-sentinel"]["steps"]
                if "paired_sentinel.py" in (s.get("run") or ""))
    assert step["env"]["ARES_SENTINEL_TARGET"] == CAL["base_policy"]["approved_target"]
    assert len(CAL["base_policy"]["approved_anchor_sha"]) == 40


def test_sentinel_never_recalibrates_itself():
    src = SCRIPT.read_text(encoding="utf-8")
    assert "CALIBRATION_FILE.write" not in src and "runner_classes.json\", \"w" not in src
    assert src.count("CALIBRATION_FILE") == 3  # Definition, Lesen, Pruefwert im Beleg


def test_limits_above_15000_carry_an_explicit_budget_approval():
    above = {k: c for k, c in CAL["classes"].items() if c["abs_limit_ms"] > 15000}
    assert {k: c["abs_limit_ms"] for k, c in above.items()} == {
        "Linux/x86_64/AMD EPYC 7763 64-Core Processor/4cpu": 16800,
        "Linux/x86_64/Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz/4cpu": 16600,
    }
    for class_id, cls in CAL["classes"].items():
        approval = cls.get("budget_approval")
        if cls["abs_limit_ms"] <= 15000:
            assert approval is None, class_id
            continue
        assert approval["loosening_ms"] == cls["abs_limit_ms"] - 15000
        assert approval["decided"] == "2026-12-31" and "H-284" in approval["record"]
        assert f"max {cls['observed_max_ms']} ms" in approval["reason"]
        assert f"{cls['distribution']['over_15000']} von {cls['n_observations']}" in approval["reason"]


def test_distribution_and_trend_are_reproducible_from_the_observations():
    with (REPO / CAL["absolute_calibration"]["observations_file"]).open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(ps.runner_class_id("Linux", r["arch"], r["cpu_model"], int(r["nproc"])), []).append(
            (r["created_at_utc"], int(r["run_id"]), int(r["elapsed_ms"])))
    for class_id, cls in CAL["classes"].items():
        v = sorted(by[class_id])
        ms = [x for *_, x in v]
        s, n, h = sorted(ms), len(ms), len(ms) // 2
        assert cls["distribution"] == {
            "p10_ms": s[int(0.10 * (n - 1))], "p25_ms": s[int(0.25 * (n - 1))], "p50_ms": int(statistics.median(s)),
            "p75_ms": s[int(0.75 * (n - 1))], "p90_ms": s[int(0.90 * (n - 1))],
            "over_15000": sum(1 for x in s if x > 15000),
        }, class_id
        assert cls["trend"] == {"first_utc": v[0][0], "last_utc": v[-1][0],
                                "median_first_half_ms": int(statistics.median(ms[:h])),
                                "median_second_half_ms": int(statistics.median(ms[h:]))}, class_id
        assert cls["distribution"]["p50_ms"] == cls["observed_p50_ms"]
        assert cls["distribution"]["p90_ms"] == cls["observed_p90_ms"]


# ---------------------------------------------------------------------------
# C-H372-02
# ---------------------------------------------------------------------------
def test_nav_history_router_ends_with_exactly_one_newline():
    raw = (BACKEND / "routers" / "nav_history.py").read_bytes()
    assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
