"""H-351 #1176: Logik, Kalibrierung und Ratchet des gepaarten Foundation-
Laufzeit-Sentinels (scripts/wallclock/paired_sentinel.py).

Methodenwechsel F17: die klassenblinde Grenze ``elapsed_ms <= 15000`` des
frueheren pytest-Sentinels ist ersetzt durch (1) Median der gepaarten
Quotienten Kopf/Basis <= 1.15, Basis = Merge-Base im selben Job, und (2) eine
je Runnerklasse unabhaengig kalibrierte absolute Grenze. Beide muessen
halten; fehlende Basis, unbekannte Klasse, Ergebnisabweichung und
Zeitueberschreitung sind nie gruen.

Die Messlogik wird hier mit simulierten Messungen (fester Seed) geprueft --
die echte Messung laeuft im CI-Job "Backend Foundation Wallclock Sentinel
(paired)" (Beleg-Artefakt foundation-paired-sentinel).
"""
from __future__ import annotations

import importlib.util
import json
import math
import random
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "wallclock" / "paired_sentinel.py"
CALIBRATION = REPO_ROOT / "scripts" / "wallclock" / "runner_classes.json"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
JOB = "backend-foundation-sentinel"


def _load():
    spec = importlib.util.spec_from_file_location("ares_paired_sentinel", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ps = _load()
CAL = json.loads(CALIBRATION.read_text(encoding="utf-8"))
SLOW_CLASS = "Linux/x86_64/AMD EPYC 7763 64-Core Processor/4cpu"
FAST_CLASS = "Linux/x86_64/AMD EPYC 9V45 96-Core Processor/4cpu"
HASH = "a" * 64


def _runner(class_id: str) -> dict:
    return {"class_id": class_id}


def _sim_probe(*, base_ms: float, factor: float, seed: int, noise: float = 0.04,
               drift_per_call: float = 0.0, head_hash: str = HASH, base_hash: str = HASH,
               fail: dict | None = None):
    """Simulierte Messung: lognormales Rauschen je Lauf, optional lineare
    Drift der Maschine ueber die Zeit (die Abwechslung muss sie aufheben)."""
    rng = random.Random(seed)
    state = {"n": 0}

    def probe(tree: str) -> dict:
        state["n"] += 1
        if fail and fail.get(tree) == state["n"]:
            raise TimeoutError("Messung > 600 s")
        level = base_ms * (1.0 + drift_per_call * state["n"])
        ms = level * (factor if tree == "head" else 1.0) * math.exp(rng.gauss(0.0, noise))
        if ms > 15000:
            verdict, notes = "red", ["elapsed_ms > 15000"]
        elif ms > 8000:
            verdict, notes = "yellow", ["8000 < elapsed_ms <= 15000"]
        else:  # echte Notiz des gruenen Verdikts (CI-Lauf 52607676568)
            verdict, notes = "green", ["Methodology-Schwellen erfuellt"]
        return {"elapsed_ms": int(ms), "payload_sha256": head_hash if tree == "head" else base_hash,
                "verdict": verdict, "verdict_notes": notes}

    return probe


def _decide(probe, class_id=FAST_CLASS, base_sha="b" * 40, pairs=None):
    rel = CAL["relative"]
    ms = ps.run_schedule(probe, pairs=pairs or rel["pairs"], warmup=rel["warmup_per_tree"])
    return ps.evaluate(ms, CAL, _runner(class_id), base_sha=base_sha), ms


# --- Pflichtfaelle des Auftrags ---------------------------------------------

@pytest.mark.parametrize("class_id,base_ms", [(FAST_CLASS, 6000), (SLOW_CLASS, 14300)])
def test_head_slowed_by_30_percent_is_red(class_id, base_ms):
    for seed in range(40):
        result, _ = _decide(_sim_probe(base_ms=base_ms, factor=1.30, seed=seed), class_id)
        assert result["status"] == "FAIL", (seed, result)
        assert any(f.startswith("relative:") for f in result["failures"]), result


@pytest.mark.parametrize("class_id,base_ms", [(FAST_CLASS, 6000), (SLOW_CLASS, 14300)])
def test_same_code_with_noise_and_drift_is_green(class_id, base_ms):
    for seed in range(200):
        result, _ = _decide(
            _sim_probe(base_ms=base_ms, factor=1.0, seed=seed, noise=0.05, drift_per_call=0.01), class_id
        )
        assert result["status"] == "PASS", (seed, result)
        assert 0.85 < result["median_ratio"] < 1.15


def test_missing_base_is_red():
    result, _ = _decide(_sim_probe(base_ms=6000, factor=1.0, seed=1), base_sha=None)
    assert result["status"] == "FAIL"
    assert any(f.startswith("base_missing") for f in result["failures"])
    # keine einzige gueltige Basismessung (alle Basislaeufe scheitern)
    def no_base(tree):
        if tree == "base":
            raise RuntimeError("worktree fehlt")
        return {"elapsed_ms": 6000, "payload_sha256": HASH, "verdict": "green", "verdict_notes": []}
    result, _ = _decide(no_base)
    assert result["status"] == "FAIL"
    assert any(f.startswith("base_missing") for f in result["failures"])
    assert any(f.startswith("too_few_pairs") for f in result["failures"])


def test_unknown_runner_class_is_red():
    result, _ = _decide(_sim_probe(base_ms=6000, factor=1.0, seed=2), class_id="Linux/x86_64/Neue CPU/4cpu")
    assert result["status"] == "FAIL"
    assert any(f.startswith("unknown_runner_class") for f in result["failures"])
    # auch ohne Messungen (main() misst bei unbekannter Klasse gar nicht)
    empty = ps.evaluate([], CAL, _runner("Linux/x86_64/Neue CPU/4cpu"), base_sha="b" * 40)
    assert empty["status"] == "FAIL"


# --- weitere Nie-gruen-Faelle ---------------------------------------------

def test_result_mismatch_between_base_and_head_is_red():
    result, _ = _decide(_sim_probe(base_ms=6000, factor=1.0, seed=3, head_hash="c" * 64))
    assert result["status"] == "FAIL"
    assert any(f.startswith("result_mismatch") for f in result["failures"])


def test_unstable_result_within_a_tree_is_red():
    hashes = iter(["a" * 64, "d" * 64] * 20)

    def probe(tree):
        return {"elapsed_ms": 6000, "payload_sha256": next(hashes) if tree == "head" else HASH, "verdict": "green", "verdict_notes": []}
    result, _ = _decide(probe)
    assert result["status"] == "FAIL"
    assert any(f.startswith("result_unstable") for f in result["failures"])


def test_timeout_of_one_measurement_is_red():
    result, ms = _decide(_sim_probe(base_ms=6000, factor=1.0, seed=4, fail={"head": 5}))
    assert result["status"] == "FAIL"
    assert any("TimeoutError" in f for f in result["failures"])
    assert sum(1 for m in ms if m.error) == 1


def test_absolute_limit_holds_independently_of_ratio():
    # Basis und Kopf gleich langsam (Quotient ~1) -- trotzdem rot ueber der Klassengrenze.
    limit = CAL["classes"][FAST_CLASS]["abs_limit_ms"]
    result, _ = _decide(_sim_probe(base_ms=limit * 1.2, factor=1.0, seed=5, noise=0.01))
    assert result["status"] == "FAIL"
    assert [f for f in result["failures"] if f.startswith("absolute:")]
    assert not [f for f in result["failures"] if f.startswith("relative:")]


def test_fachlich_red_head_is_red():
    def probe(tree):
        red = tree == "head"
        return {"elapsed_ms": 6000, "payload_sha256": HASH, "verdict": "red" if red else "green",
                "verdict_notes": ["n_hard_unreachable_st > 0"] if red else ["Methodology-Schwellen erfuellt"]}
    result, _ = _decide(probe)
    assert result["status"] == "FAIL"
    assert any(f.startswith("head_verdict_fachlich_rot") for f in result["failures"])


@pytest.mark.parametrize("verdict,notes,red", [
    ("green", ["Methodology-Schwellen erfuellt"], False),
    ("yellow", ["8000 < elapsed_ms <= 15000"], False),
    ("red", ["elapsed_ms > 15000"], False),  # nur Laufzeit: entscheidet der Sentinel selbst
    ("red", ["elapsed_ms > 15000", "total_drift_bps > 500"], True),
    (None, [], True),
])
def test_fachlich_rot_uses_verdict_not_only_notes(verdict, notes, red):
    m = ps.Measurement("head", "pair", 0, 6000, HASH, notes, verdict=verdict)
    assert ps.fachlich_rot(m) is red


def test_schedule_is_fixed_warmup_then_alternating_pairs():
    calls = []

    def probe(tree):
        calls.append(tree)
        return {"elapsed_ms": 6000, "payload_sha256": HASH, "verdict": "green", "verdict_notes": []}
    ms = ps.run_schedule(probe, pairs=5, warmup=1)
    assert calls == ["base", "head", "base", "head", "head", "base", "base", "head", "head", "base", "base", "head"]
    assert [m.phase for m in ms[:2]] == ["warmup", "warmup"]
    # Aufwaermlaeufe zaehlen nicht in die Quotienten
    result = ps.evaluate(ms, CAL, _runner(FAST_CLASS), base_sha="b" * 40)
    assert len(result["ratios"]) == 5


def test_runner_class_detection_from_cpuinfo(tmp_path):
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text("processor\t: 0\nmodel name\t: AMD EPYC 7763 64-Core Processor\n", encoding="utf-8")
    runner = ps.detect_runner_class(str(cpuinfo))
    assert runner["cpu_model"] == "AMD EPYC 7763 64-Core Processor"
    assert runner["class_id"].endswith("/AMD EPYC 7763 64-Core Processor/%dcpu" % runner["nproc"])
    assert ps.runner_class_id("Linux", "x86_64", "AMD  EPYC 7763 64-Core Processor", 4) == SLOW_CLASS


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_base_is_merge_base_with_target(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "update-ref", "refs/remotes/origin/develop", base)
    # HEAD == Zielstand ohne Elternteil: keine Basis -> base_missing (rot)
    assert ps.resolve_base("develop", cwd=tmp_path)[0] is None
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "head")
    assert ps.resolve_base("develop", cwd=tmp_path)[0] == base
    assert ps.resolve_base("gibt-es-nicht", cwd=tmp_path)[0] is None


def test_probe_runner_uses_absolute_output_path(tmp_path, monkeypatch):
    """Regression CI-Lauf 52603907569: relativer Workdir + cwd im Baum ->
    Probe fand ihren Ausgabepfad nicht, alle 12 Messungen rot."""
    seen = {}

    def fake_run(cmd, cwd, env, **kw):
        seen["cwd"], seen["out"] = cwd, env["ARES_WALLCLOCK_PROBE_OUT"]
        assert "DB_PATH" not in env and env["OMP_NUM_THREADS"] == "1"
        Path(env["ARES_WALLCLOCK_PROBE_OUT"]).write_text(
            json.dumps({"elapsed_ms": 1, "payload_sha256": HASH, "verdict": "green", "verdict_notes": []}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", "/irgendwo/live.db")
    monkeypatch.setattr(ps.subprocess, "run", fake_run)
    (tmp_path / "tree" / "ares-backend").mkdir(parents=True)
    probe = ps.make_probe_runner({"head": tmp_path / "tree"}, sys.executable, 5, Path("rel-runs"))
    (tmp_path / "rel-runs").mkdir()
    assert probe("head")["elapsed_ms"] == 1
    assert Path(seen["out"]).is_absolute()


@pytest.mark.parametrize("env,expected", [
    ({"ARES_SENTINEL_TARGET": "tester/x", "GITHUB_BASE_REF": "develop"}, "tester/x"),
    ({"GITHUB_BASE_REF": "main"}, "main"),
    ({}, "develop"),
])
def test_target_precedence_integration_branch_first(monkeypatch, tmp_path, env, expected):
    """Versionierter Integrationszweig vor dem GitHub-Ziel; ohne beides develop.
    Ohne kalibrierte Klasse misst main() nicht und ist rot -- hier zaehlt nur
    das Ziel im Beleg."""
    for key in ("ARES_SENTINEL_TARGET", "GITHUB_BASE_REF"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ps, "detect_runner_class", lambda: {"class_id": "Linux/x86_64/Neue CPU/4cpu"})
    monkeypatch.setattr(ps, "resolve_base", lambda target, remote="origin": (None, "test"))
    monkeypatch.setattr(ps, "_git", lambda *a, **k: "f" * 40)
    out = tmp_path / "ev.json"
    assert ps.main(["--out", str(out), "--workdir", str(tmp_path / "w")]) == 1
    ev = json.loads(out.read_text(encoding="utf-8"))
    assert ev["target"] == expected
    assert ev["result"]["status"] == "FAIL"
    assert any(f.startswith("unknown_runner_class") for f in ev["result"]["failures"])
    assert any(f.startswith("base_missing") for f in ev["result"]["failures"])


# --- Kalibrierung + Ratchet -------------------------------------------------

# Ratchet: hoechstens diese Werte. Eine Grenze steigt nur, wenn diese Tabelle
# UND runner_classes.json im selben Review geaendert werden. Eine neue Klasse
# braucht ebenfalls einen Eintrag hier.
RATCHET_ABS_LIMIT_MS = {
    "Linux/x86_64/AMD EPYC 7763 64-Core Processor/4cpu": 16800,
    "Linux/x86_64/AMD EPYC 9V45 96-Core Processor/4cpu": 9800,
    "Linux/x86_64/AMD EPYC 9V74 80-Core Processor/4cpu": 15000,
    "Linux/x86_64/INTEL(R) XEON(R) PLATINUM 8573C/4cpu": 12800,
    "Linux/x86_64/Intel(R) Xeon(R) 6973P-C/4cpu": 10000,
    "Linux/x86_64/Intel(R) Xeon(R) 6975P-C/4cpu": 9200,
    "Linux/x86_64/Intel(R) Xeon(R) Platinum 8370C CPU @ 2.80GHz/4cpu": 16600,
}
RATCHET_MAX_MEDIAN_RATIO = 1.15
RATCHET_MIN_PAIRS = 5


def test_ratchet_limits_never_rise_without_review():
    assert set(CAL["classes"]) <= set(RATCHET_ABS_LIMIT_MS), "neue Klasse ohne Ratchet-Eintrag"
    for class_id, cls in CAL["classes"].items():
        assert cls["abs_limit_ms"] <= RATCHET_ABS_LIMIT_MS[class_id], class_id
    rel = CAL["relative"]
    assert rel["max_median_ratio"] <= RATCHET_MAX_MEDIAN_RATIO
    assert rel["min_pairs"] >= RATCHET_MIN_PAIRS and rel["pairs"] >= rel["min_pairs"]
    assert rel["warmup_per_tree"] >= 1
    assert 0 < rel["per_measurement_timeout_s"] <= 600


def test_calibration_follows_its_documented_rule():
    """Jede Grenze ist aus den versionierten Beobachtungen reproduzierbar --
    eine erhoehte Grenze ohne neue (belegte) Daten faellt hier auf."""
    import csv
    import statistics

    margin = 1.10
    assert "x 1.1" in CAL["absolute_calibration"]["rule"]
    obs_path = REPO_ROOT / CAL["absolute_calibration"]["observations_file"]
    with obs_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == CAL["absolute_calibration"]["n_runs"]
    assert len({r["run_id"] for r in rows}) == len(rows), "jede CI-Ausfuehrung hoechstens einmal"
    by_class: dict[str, list[int]] = {}
    for r in rows:
        class_id = ps.runner_class_id("Linux", r["arch"], r["cpu_model"], int(r["nproc"]))
        by_class.setdefault(class_id, []).append(int(r["elapsed_ms"]))
    expected = {k: sorted(v) for k, v in by_class.items() if len(v) >= 10}
    assert set(CAL["classes"]) == set(expected)
    for class_id, cls in CAL["classes"].items():
        v = expected[class_id]
        assert cls["n_observations"] == len(v), class_id
        assert (cls["observed_min_ms"], cls["observed_max_ms"]) == (v[0], v[-1]), class_id
        assert cls["observed_p50_ms"] == int(statistics.median(v)), class_id
        assert cls["observed_p90_ms"] == v[int(0.9 * (len(v) - 1))], class_id
        assert cls["abs_limit_ms"] == int(math.ceil(v[-1] * margin / 100.0) * 100), class_id
        assert ps.runner_class_id("Linux", "x86_64", cls["cpu_model"], cls["nproc"]) == class_id


def test_calibration_file_is_owner_reviewed():
    owners = (REPO_ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    assert any(line.split()[:1] == ["/scripts/wallclock/"] for line in owners.splitlines())


# --- Workflow ----------------------------------------------------------------

@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_paired_sentinel_job_is_blocking_and_uploads_evidence(workflow):
    job = workflow["jobs"][JOB]
    assert job["runs-on"] == "ubuntu-latest"
    for key, value in ps.PINNED_ENV.items():
        if key != "PYTHONHASHSEED":
            assert job["env"][key] == value
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0  # Merge-Base braucht die Historie
    step = next(s for s in job["steps"] if "paired_sentinel.py" in (s.get("run") or ""))
    run = step["run"]
    assert "--out" in run and "--rerun" not in run and "--target" not in run
    # Zielbranch der Basis ist versioniert im Workflow festgelegt
    assert step["env"]["ARES_SENTINEL_TARGET"].strip()
    uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert uploads and uploads[0]["if"] == "always()"
    assert uploads[0]["with"]["name"] == "foundation-paired-sentinel"
    # Pflicht: das Aggregat "Backend Tests" haengt am Sentinel-Job
    aggregate = workflow["jobs"]["pytest"]
    assert JOB in aggregate["needs"]
    gate = next(s for s in aggregate["steps"] if s.get("name") == "All test jobs succeeded")
    assert 'test "$SENTINEL" = success' in gate["run"]


def test_old_fixed_15000_sentinel_is_gone():
    smoke = (REPO_ROOT / "ares-backend" / "tests" / "test_stage8_foundation_smoketest.py").read_text(encoding="utf-8")
    assert "def test_foundation_wallclock_budget_sentinel" not in smoke
    assert "elapsed <= 15000" not in smoke
