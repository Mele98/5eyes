"""h357c: Codex-Auflagen H-357 (C-H357-06..08) und H-372 (C-H372-02).

* C-H357-05 (#1176) uebernimmt pk33c auf #1197 (Koordinator 31.12.).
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

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
_DROP = object()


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
    assert xetr["recheck_years"] == ([{"year": 2028, "due_from": "2027-10-01", "overdue": overdue,
                                       "blocks_use": overdue}] if due else [])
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
    """Unbestimmt ist nie ein Schliessungsbeleg; vor Beginn des Jahres aendert
    der Vorbehalt weder Reichweite noch Handelstage (ab Beginn ohne Abgleich:
    unbestimmt, siehe H-379 unten). Ohne Eintrag kein Hinweis."""
    import services.trading_calendar as tc

    assert tc.CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE == {"XNYS": 2028, "XLON": 2028, "XSWX": 2027, "XETR": 2028}
    for venue, year in tc.CALENDAR_RECHECK_BEFORE_USE:
        assert year <= tc.CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[venue] and (venue, year) in tc.CALENDAR_YEAR_SOURCES
    with _at(2027, 12, 31, 12, 0):
        assert tc.is_trading_day("XETR", date(2028, 5, 1)) is False
        assert tc.is_trading_day("XETR", date(2028, 5, 2)) is True
        assert tc.is_trading_day("XSWX", date(2028, 5, 2)) is None
    monkeypatch.setattr(tc, "CALENDAR_RECHECK_BEFORE_USE", {})
    assert tc.calendar_maintenance_status(date(2027, 12, 31))["due_venues"] == ["XSWX"]
    with _at(2028, 1, 2, 10, 0):  # Eintrag nach dem Abgleich entfernt: wieder bestimmt
        assert tc.is_trading_day("XETR", date(2028, 5, 2)) is True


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


# ---------------------------------------------------------------------------
# H-379 A1208-01: Laufzeit als Rohwert ueber den Produktweg (run_schedule)
# ---------------------------------------------------------------------------
def _schedule(head_value, *, base_value=6000, drop_key=False):
    def probe(tree):
        r = {"elapsed_ms": base_value if tree == "base" else head_value, "payload_sha256": A64,
             "verdict": "green", "verdict_notes": []}
        if drop_key and tree == "head":
            r.pop("elapsed_ms")
        return r
    rel = CAL["relative"]
    return ps.run_schedule(probe, pairs=int(rel["pairs"]), warmup=int(rel["warmup_per_tree"]))


def test_product_path_control_6000_ms_is_green():
    result = _eval(_schedule(6000))
    assert result["status"] == "PASS", result
    assert result["head_ms"] == [6000] * 5 and result["median_ratio"] == 1.0


@pytest.mark.parametrize("label,head_value", [
    ("true", True), ("false", False), ("string", "6000"), ("float_fraction", 6900.99),
    ("float_integral", 6000.0), ("nan", float("nan")), ("inf", float("inf")), ("zero", 0),
    ("negative", -5), ("none", None), ("list", [6000]),
])
def test_product_path_invalid_elapsed_is_red(label, head_value):
    """Prueferprobe sent1208b: ``true`` -> 1 ms, ``"6000"`` und ``6900.99``
    (abgeschnitten genau 1.15) waren ueber ``run_schedule`` gruen."""
    ms = _schedule(head_value)
    assert all(m.elapsed_ms is head_value or m.tree == "base" for m in ms)  # keine Umwandlung
    result = _eval(ms)
    assert result["status"] == "FAIL", (label, result)
    assert any(f.startswith("measurement_missing: head/") for f in result["failures"]), result


def test_product_path_missing_elapsed_key_is_red():
    result = _eval(_schedule(6000, drop_key=True))
    assert result["status"] == "FAIL"
    assert any(f.startswith("measurement_missing: head/pair/0") for f in result["failures"])


def test_truncation_boundary_6900_99_is_not_rounded_into_the_limit():
    """1.15 ist die Grenze; 6900.99/6000 = 1.1502 ist darueber. Nie 6900."""
    assert 6900.99 / 6000 > CAL["relative"]["max_median_ratio"] == 1.15
    result = _eval(_ms(A64, A64, head_ms=6900.99))
    assert result["status"] == "FAIL" and result["head_ms"] == []


# ---------------------------------------------------------------------------
# H-379 A1208-02: Messbericht entspricht genau dem festen Ablauf
# ---------------------------------------------------------------------------
def _slow(tree, phase, pair, ms=90000):
    return ps.Measurement(tree, phase, pair, ms, A64, [], verdict="green")


@pytest.mark.parametrize("label,mutate,code", [
    ("five_slow_duplicates_before", lambda ms: [_slow("head", "pair", i) for i in range(5)] + ms,
     "measurement_duplicate: head/pair/0"),
    ("one_slow_duplicate_pair_0", lambda ms: ms[:2] + [_slow("head", "pair", 0)] + ms[2:],
     "measurement_duplicate: head/pair/0"),
    ("duplicate_base_after", lambda ms: ms + [_slow("base", "pair", 4, 6000)], "measurement_duplicate: base/pair/4"),
    ("pair_7_outside", lambda ms: ms + [_slow("base", "pair", 7, 1), _slow("head", "pair", 7, 100000)],
     "measurement_unexpected: base/pair/7"),
    ("pair_minus_1", lambda ms: ms + [_slow("head", "pair", -1)], "measurement_unexpected: head/pair/-1"),
    ("pair_bool", lambda ms: ms + [_slow("head", "pair", True)], "measurement_unexpected: head/pair/True"),
    ("pair_none", lambda ms: ms + [_slow("head", "pair", None)], "measurement_unexpected: head/pair/None"),
    ("no_warmup", lambda ms: [m for m in ms if m.phase != "warmup"], "measurement_unexpected: base/warmup: 0"),
    ("head_warmup_missing", lambda ms: [m for m in ms if (m.tree, m.phase) != ("head", "warmup")],
     "measurement_unexpected: head/warmup: 0"),
    ("two_warmups", lambda ms: [_slow("head", "warmup", None, 6000)] + ms, "measurement_unexpected: head/warmup: 2"),
    ("warmup_with_pair", lambda ms: [ps.Measurement("base", "warmup", 0, 6000, A64, [], verdict="green")]
     + [m for m in ms if (m.tree, m.phase) != ("base", "warmup")], "measurement_unexpected: base/warmup/0"),
    ("unknown_tree", lambda ms: ms + [_slow("other", "pair", 0)], "measurement_unexpected: other/pair/0"),
    ("unknown_phase", lambda ms: ms + [_slow("head", "cooldown", None)], "measurement_unexpected: head/cooldown"),
])
def test_report_not_matching_the_schedule_is_red(label, mutate, code):
    ms = _ms(A64, A64)
    assert _eval(ms)["status"] == "PASS"
    result = _eval(mutate(list(ms)))
    assert result["status"] == "FAIL", (label, result)
    assert any(f.startswith(code) for f in result["failures"]), (label, result["failures"])


def test_schedule_of_run_schedule_has_no_schedule_failure():
    rel = CAL["relative"]
    for pairs, warmup in ((5, 1), (6, 2)):
        ms = ps.run_schedule(lambda tree: {"elapsed_ms": 6000, "payload_sha256": A64, "verdict": "green"},
                             pairs=pairs, warmup=warmup)
        assert ps.schedule_failures(ms, pairs=pairs, warmup_per_tree=warmup) == []
    assert (rel["pairs"], rel["warmup_per_tree"]) == (5, 1)


# ---------------------------------------------------------------------------
# H-379 A1208-03: check_base ohne Basis
# ---------------------------------------------------------------------------
def test_check_base_without_base_is_not_ok():
    pol = CAL["base_policy"]
    got = ps.check_base(pol, target=pol["approved_target"], base_sha=None, target_sha=None,
                        base_in_target=None, anchor_is_ancestor=None)
    assert got["ok"] is False
    assert got["failures"] == ["base_missing: keine Basis (Merge-Base) bestimmt"]


# ---------------------------------------------------------------------------
# H-379 A1208-04 / CIO-Entscheid: ueberfaelliger Vorbehalt schaltet fail-closed
# ---------------------------------------------------------------------------
_UTC = __import__("datetime").timezone.utc


def _at(*args):
    import datetime as dt
    import time_machine
    return time_machine.travel(dt.datetime(*args, tzinfo=_UTC), tick=False)


@pytest.mark.parametrize("utc,zurich_day,overdue", [
    ((2027, 12, 31, 22, 59), date(2027, 12, 31), False),  # 23:59 in Zuerich
    ((2027, 12, 31, 23, 0), date(2028, 1, 1), True),  # 00:00 in Zuerich, UTC noch 31.12.
    ((2028, 1, 2, 10, 0), date(2028, 1, 2), True),
])
def test_recheck_overdue_by_zurich_calendar_day(utc, zurich_day, overdue):
    import services.trading_calendar as tc

    with _at(*utc):
        assert tc.calendar_today() == zurich_day
        assert tc.recheck_overdue("XETR", 2028) is overdue
        assert tc.calendar_maintenance_status(tc.calendar_today())["venues"]["XETR"]["recheck_years"][0][
            "blocks_use"] is overdue


def test_overdue_recheck_makes_xetra_2028_undetermined_not_open_or_closed():
    import services.trading_calendar as tc

    with _at(2027, 12, 31, 12, 0):
        assert tc.is_trading_day("XETR", date(2028, 5, 1)) is False
        assert tc.is_trading_day("XETR", date(2028, 5, 2)) is True
        assert tc.last_trading_day("XETR", 2028) == date(2028, 12, 29)
    with _at(2028, 1, 2, 10, 0):
        for day in (date(2028, 1, 3), date(2028, 5, 1), date(2028, 5, 2), date(2028, 12, 29)):
            assert tc.is_trading_day("XETR", day) is None, day
        assert tc.venue_holidays("XETR", 2028) is None
        assert tc.last_trading_day("XETR", 2028) is None
        # nur das Jahr unter Vorbehalt an diesem Platz
        assert tc.is_trading_day("XETR", date(2027, 12, 30)) is True
        assert tc.last_trading_day("XETR", 2027) == date(2027, 12, 30)
        assert tc.is_trading_day("XNYS", date(2028, 7, 4)) is False
        assert tc.last_trading_day("XNYS", 2028) == date(2028, 12, 29)
        assert tc.last_trading_day("NAV-CAL:XETR+DEC31", 2028) == date(2028, 12, 31)


def test_overdue_recheck_blocks_the_year_typed():
    from services import backtest_year_coverage as cov

    with _at(2027, 12, 31, 12, 0):
        days, why = cov.series_year_ends({"eq": "XETR", "us": "XNYS"}, 2028)
        assert why is None and days == {"eq": date(2028, 12, 29), "us": date(2028, 12, 29)}
    with _at(2028, 1, 2, 10, 0):
        assert cov.series_year_ends({"eq": "XETR", "us": "XNYS"}, 2028) == (None, "calendar_recheck_overdue")
        assert cov.series_year_ends({"us": "XNYS"}, 2028)[1] is None
        assert cov.series_year_ends({"eq": "XETR"}, 2027)[1] is None
        assert cov.series_year_ends({"ch": "XSWX"}, 2028) == (None, "calendar_not_confirmed")
        assert "calendar_recheck_overdue" in cov.CALENDAR_REASONS
        dates = [date(2027, 12, 30), date(2028, 6, 30), date(2028, 12, 29)]
        got = cov.daily_year_coverage(dates, {"eq": "XETR"})
        year = next(y for y in got["years"] if y["year"] == 2028)
        assert year["full"] is False and "calendar_recheck_overdue" in year["reasons"]
        assert cov.calendar_blocked_years(got) == [2028]


def test_overdue_recheck_texts():
    from core.customer_terms import (
        _INCOMPLETE_REASON_SHORT,
        _partial_year_reason,
        trading_calendar_maintenance_notice,
        trading_calendar_missing_text,
    )
    from services.trading_calendar import calendar_maintenance_status

    assert _INCOMPLETE_REASON_SHORT["calendar_recheck_overdue"] == "Handelskalender nicht erneut abgeglichen"
    assert _partial_year_reason("calendar_recheck_overdue", {}) == (
        "Handelskalender für dieses Jahr nicht erneut abgeglichen, Börsentage unbestimmt")
    text = trading_calendar_missing_text([{"year": 2028, "reasons": ["calendar_recheck_overdue"]}], 4, 5)
    assert "ist der Handelskalender nicht erneut abgeglichen, die Börsentage sind unbestimmt" in text
    late = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2028, 1, 3)))
    assert ("Handelskalender 2028 (Xetra) nicht erneut abgeglichen: Die Börse behält sich Änderungen vor. Bis zum "
            "Abgleich gelten die Börsentage 2028 dieses Platzes als unbestimmt: Backtests, die sie brauchen, sind "
            "gesperrt, und neue Tageskurse erhalten keinen Beobachtungsstatus.") in late
    due = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2027, 12, 31)))
    assert "unbestimmt" not in due


def test_router_uses_the_zurich_calendar_day():
    src = (BACKEND / "routers" / "system.py").read_text(encoding="utf-8")
    assert "calendar_maintenance_status(calendar_today())" in src
    assert "calendar_maintenance_status(datetime.utcnow" not in src
    tc_src = (BACKEND / "services" / "trading_calendar.py").read_text(encoding="utf-8")
    assert 'CALENDAR_TZ = ZoneInfo("Europe/Zurich")' in tc_src


def test_runbook_names_the_fail_closed_rule():
    doc = (REPO / "docs" / "HANDELSKALENDER_JAHRESPFLEGE.md").read_text(encoding="utf-8")
    assert "ohne Abgleich schaltet der Vorbehalt fail-closed** (CIO-Entscheid H-379)" in doc
    assert "`calendar_recheck_overdue`" in doc
